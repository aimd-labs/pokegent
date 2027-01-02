"""Core field controls (#673): primitive actions that do not depend on the option planner.

The #661 shape: the planner's route search drops the Ruin Valley door warp and the Cut action,
so the frame offers neither. The controls alone must still let the agent walk to the braille
tile, face it, use Cut and enter the opened door. Synthetic RAM only: no ROM, no save.
"""

from types import SimpleNamespace

import pytest
from test_field_start_menu_entry import START_MENU, _ScriptedPerceiver, _ui
from test_ruin_valley_cut_door import (
    BRAILLE_TILE,
    FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE,
    OPTION_ID,
    _at_cut_gate,
    _state,
)

from addons.system_one import hybrid
from addons.system_one.hybrid import HybridDecider
from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionResult, ActionStatus, Tap
from pokegent.actions._exec.registry import ExecutorRegistry, StepContext, VerifierRegistry
from pokegent.actions.field import controls, macros, verify
from pokegent.actions.field.builder import PICK_UP, TALK_TO, FieldBuilder
from pokegent.errors import ErrorCode
from pokegent.games.gen3 import mechanics_ids as I
from pokegent.games.gen3.firered.maps.map_schema import MapObject
from pokegent.games.gen3.firered.reader.schemas import FlagSet
from pokegent.options.models import (
    ChoiceResult,
    DecisionFrame,
    Legality,
    Option,
    PayloadLeakError,
    assert_payload_clean,
    fingerprint,
    to_system_one_payload,
)
from pokegent.options.registry import BuildContext, FrameDraft
from pokegent.pipeline import Observation, Perceiver
from pokegent.state.scenes import SceneResult

FREE = SceneResult(scene_id="field.free", confidence=1, detector="synthetic")
DOTTED_HOLE = (3, 67)
DOOR = (24, 24)


def _start():
    """Ruin Valley at (20, 30) facing south, a Cut carrier with the Cascade Badge, door shut."""
    return _at_cut_gate((I.MOVE_CUT, 0, 0, 0))


def _planner_blind(monkeypatch):
    """Model the #661 truncation: the planner offers no door warp and no Cut action at all."""

    def nothing(_self, ctx):
        return FrameDraft(options=(), state_fingerprint=fingerprint("field.free", x=1))

    monkeypatch.setattr(FieldBuilder, "_free", nothing)


def _frame_options(snap, scene=FREE, *, planner=True):
    builder = FieldBuilder(field_menu=True, planner=planner)
    return builder.build(BuildContext(snapshot=snap, scene=scene)).options


def _ids(options):
    return {option.id for option in options if option.chooseable}


# -- offer -------------------------------------------------------------------------------------


def test_controls_are_offered_when_the_planner_offers_nothing(monkeypatch):
    _planner_blind(monkeypatch)
    ids = _ids(_frame_options(_start()))

    assert OPTION_ID not in ids and "warp:3:61:0" not in ids
    assert {f"ctl:walk:{d}:{n}" for d in "NSWE" for n in controls.WALK_STEPS} <= ids
    # Facing south already: only the three other turns.
    assert {"ctl:face:N", "ctl:face:W", "ctl:face:E"} <= ids and "ctl:face:S" not in ids
    assert {"ctl:press:a", "ctl:press:b", "ctl:press:start", "ctl:field_move:cut"} <= ids
    # Readable for an agent: a handful of controls, not one per step count.
    assert len([i for i in ids if i.startswith("ctl:")]) <= 4 * len(controls.WALK_STEPS) + 12


def test_start_is_not_offered_when_field_menus_are_disabled(monkeypatch):
    _planner_blind(monkeypatch)
    builder = FieldBuilder(field_menu=False)
    builder.field_menu = False
    ids = _ids(builder.build(BuildContext(snapshot=_start(), scene=FREE)).options)
    assert "ctl:press:start" not in ids and "ctl:press:a" in ids


def test_controls_join_the_planner_options_without_replacing_them():
    options = _frame_options(_start())
    ids = _ids(options)
    assert OPTION_ID in ids  # the ordinary planner offer stays
    assert "ctl:walk:N:1" in ids
    planner = [o.id for o in options if not controls.is_control(o)]
    assert [o.id for o in options][: len(planner)] == planner  # controls come last


def test_field_moves_need_a_carrier_and_the_badge(monkeypatch):
    _planner_blind(monkeypatch)
    no_badge = _at_cut_gate((I.MOVE_CUT, 0, 0, 0), badge=False)
    no_carrier = _at_cut_gate((I.MOVE_STRENGTH, 0, 0, 0))
    assert "ctl:field_move:cut" not in _ids(_frame_options(no_badge))
    assert "ctl:field_move:cut" not in _ids(_frame_options(no_carrier))
    assert "ctl:walk:N:1" in _ids(_frame_options(no_carrier))


@pytest.mark.parametrize("change", ["script", "locked", "menu", "forced", "scene"])
def test_controls_are_withheld_without_a_controllable_avatar(change, monkeypatch):
    _planner_blind(monkeypatch)
    snap = _start()
    ui = snap.ui
    scene = FREE
    if change == "script":
        ui = ui.model_copy(update={"script": ui.script.model_copy(update={"running": True})})
    elif change == "locked":
        script = ui.script.model_copy(update={"controls_locked": True})
        ui = ui.model_copy(update={"script": script})
    elif change == "menu":
        ui = _ui(start=START_MENU, menu_type="start_menu")
    elif change == "forced":
        ui = ui.model_copy(update={"field": ui.field.model_copy(update={"forced_movement": True})})
    else:
        scene = SceneResult(scene_id="field.free", confidence=1, busy=True, detector="synthetic")
    snap = snap.model_copy(update={"ui": ui})
    draft = FieldBuilder(field_menu=False).build(BuildContext(snapshot=snap, scene=scene))
    assert not any(o.id.startswith("ctl:") for o in draft.options)
    # never silent: the draft says why (options.built publishes it as controls_withheld)
    assert isinstance(draft.context["controls"]["withheld"], str)


def _with_player(snap, **update):
    player = snap.map.player.model_copy(update=update)
    return snap.model_copy(update={"map": snap.map.model_copy(update={"player": player})})


def test_controls_are_offered_on_an_idle_frame_whatever_the_avatar_controllable_bit(monkeypatch):
    """Live 11.12. (Icefall Cave, maps 1:110-112): PLAYER_AVATAR_FLAG_CONTROLLABLE is 0 on most idle
    overworld frames, so gating on it withheld the controls after every field action."""
    _planner_blind(monkeypatch)
    for flag in (False, True):
        snap = _with_player(_start(), controllable_flag=flag)
        draft = FieldBuilder(field_menu=False).build(BuildContext(snapshot=snap, scene=FREE))
        assert {"ctl:walk:N:1", "ctl:press:a"} <= _ids(draft.options), flag
        assert "withheld" not in draft.context["controls"]


@pytest.mark.parametrize(("update", "reason"), [
    ({"moving": True}, "player moving"),
    ({"forced": True}, "forced movement"),
])  # fmt: skip

def test_a_moving_or_forced_avatar_withholds_the_controls_with_a_reason(
    update, reason, monkeypatch
):
    _planner_blind(monkeypatch)
    snap = _with_player(_start(), **update)
    draft = FieldBuilder(field_menu=False).build(BuildContext(snapshot=snap, scene=FREE))
    assert not any(o.id.startswith("ctl:") for o in draft.options)
    assert draft.context["controls"] == {"withheld": reason}


def test_the_observation_names_position_facing_and_surroundings():
    draft = FieldBuilder(field_menu=False).build(BuildContext(snapshot=_start(), scene=FREE))
    facts = draft.context["controls"]
    assert facts["map"] == {"group": 3, "number": 61, "name": "Six Island, Ruin Valley"}
    assert facts["position"] == [20, 30] and facts["facing"] == "S"
    assert set(facts["ahead"]) == set("NSWE")
    assert facts["warps"] == [{"x": 24, "y": 24, "to": "Six Island, Dotted Hole 1F"}]


def _object(local_id, role, x, y):
    return MapObject(
        local_id=local_id, graphics_id=1, role=role, x=x, y=y, elevation=3, movement_type=0,
        movement_type_name=None, range_x=0, range_y=0, trainer_type=0, trainer_range=0,
        script_ptr=None, hidden_flag_id=0, hidden_flag_set=False, source="template",
        blocks_tile=True,
    )  # fmt: skip


def _populated():
    """The #661 start with an NPC and an item ball on the map, as on most live field frames."""
    snap = _start()
    objects = (_object(1, "npc", 22, 30), _object(2, "item_ball", 18, 33))
    return snap.model_copy(update={"map": snap.map.model_copy(update={"objects": objects})})


def _leaky_planner_options():
    """Planner options whose executor arguments carry ``local_id`` and other internal tokens."""
    return (
        Option(id="talk:1", label="Talk to the person", legality=Legality.LEGAL,
               executor_ref=TALK_TO, executor_args={"local_id": 1}),
        Option(id="item:2", label="Pick up the item", legality=Legality.LEGAL,
               executor_ref=PICK_UP, executor_args={"local_id": 2}),
        Option(id="object:3", label="Walk to the object", legality=Legality.LEGAL,
               executor_ref="field.walk_to",
               executor_args={"x": 18, "y": 33, "local_id": 2, "stable_key": "map_object"}),
    )  # fmt: skip


def _live_frame(draft, extra=()):
    return DecisionFrame.from_options(
        (*draft.options, *extra), decision_id="dec-7f3a9c", run_id="run-2b81e4", snapshot_seq=1,
        scene_id="field.free", scene_confidence=1.0, state_fingerprint=draft.state_fingerprint,
        context=dict(draft.context),
    )  # fmt: skip


def test_controls_observation_passes_the_payload_guard_with_real_planner_options():
    """Hotfix: ``local_id`` in the observation tripped the leak guard on every field frame.

    ``local_id`` is also an executor-argument name of talk/pick-up options, so the guard read
    the observation as an internal reference and every run died on its first field frame.
    """
    draft = FieldBuilder(field_menu=True).build(BuildContext(snapshot=_populated(), scene=FREE))
    frame = _live_frame(draft, _leaky_planner_options())
    facts = frame.context["controls"]
    assert [o["npc"] for o in facts["objects"]] == [1, 2]
    assert facts["objects"][1]["kind"] == "item ball"
    assert any(o.executor_args.get("local_id") for o in frame.options)
    assert any(controls.is_control(o) for o in frame.options)

    agent_payload = to_system_one_payload(frame)  # what the agent bridge serves
    assert_payload_clean(agent_payload, frame)
    assert "controls" in agent_payload["state"]
    system_one_frame = hybrid._planner_frame(frame)
    assert_payload_clean(to_system_one_payload(system_one_frame), system_one_frame)

    # The regression shape still fails closed: the guard itself is unchanged.
    leaky = dict(frame.context, controls={**facts, "objects": [{"local_id": 1}]})
    with pytest.raises(PayloadLeakError):
        to_system_one_payload(_live_frame(FrameDraft(
            options=frame.options, state_fingerprint=frame.state_fingerprint, context=leaky,
        )))  # fmt: skip


def test_controls_observation_uses_only_plain_words():
    """Every key is a lowercase word and no text value is an identifier, so no executor
    argument (``snake_case`` names, map constants) can ever collide with it."""
    draft = FieldBuilder(field_menu=True).build(BuildContext(snapshot=_populated(), scene=FREE))

    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                assert key.isalpha() and key.islower() or key in "NSWE", key
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, str):
            assert "_" not in value and ":" not in value, value

    walk(draft.context["controls"])


def test_controls_bypass_the_ranking_cap():
    planner = tuple(
        Option(id=f"tile:{n}", label=f"Tile {n}", legality=Legality.LEGAL,
               executor_ref="field.walk_to", facts={"steps": n})
        for n in range(30)
    )  # fmt: skip
    ctl = tuple(o for o in _frame_options(_start()) if controls.is_control(o))
    visible, hidden = Perceiver._meaningful_alternatives(
        "field.free", (*planner, *ctl), (), max_visible_options=15
    )
    assert [o.id for o in visible[-len(ctl):]] == [o.id for o in ctl]
    assert len(visible) == 15 + len(ctl)
    assert not any(controls.is_control(o) for o in hidden)


def test_control_failures_never_demote_the_control():
    builder = FieldBuilder(field_menu=False)
    snap = _start()
    frame = DecisionFrame.from_options(
        _frame_options(snap), decision_id="d1", run_id="r", snapshot_seq=1,
        scene_id="field.free", scene_confidence=1.0,
        state_fingerprint="sha256:" + "0" * 64,
    )  # fmt: skip
    failed = SimpleNamespace(
        status=ActionStatus.UNCERTAIN, error_code=ErrorCode.E_POSTCONDITION_NOT_MET,
        interrupted_scene=None, progressed=False, non_positional_progress=None,
    )  # fmt: skip
    for _ in range(4):
        builder.record_action_result(snap, frame, "ctl:walk:N:1", failed, window=8)
    assert "ctl:walk:N:1" in _ids(builder.build(BuildContext(snapshot=snap, scene=FREE)).options)


# -- replay through the real executor -----------------------------------------------------------


class _Field:
    """Scripted game: direction taps turn or step one tile; a stubbed Cut opens the door."""

    min_fps = 60.0
    wall_slack_s = 5.0

    def __init__(self, snap, blocked=frozenset()):
        self.snap = snap
        self.blocked = set(blocked)
        self.taps = []
        self.frames = 0

    def observe(self):
        return Observation(self.snap, FREE)

    def _place(self, x, y, facing, map_key=None):
        state = self.snap.map
        if map_key is not None:
            state = _state(map_key=map_key, name="SixIsland_DottedHole_1F")
        player = state.player.model_copy(update={
            "x": x, "y": y, "avatar_x": x, "avatar_y": y, "save_x": x, "save_y": y,
            "facing": facing,
        })  # fmt: skip
        self.snap = self.snap.model_copy(update={
            "map": state.model_copy(update={"player": player}),
        })  # fmt: skip

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        self.taps.append(buttons)
        delta = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
        facing = {"up": "N", "down": "S", "left": "W", "right": "E"}
        player = self.snap.map.player
        if buttons in delta:
            if player.facing != facing[buttons]:
                self._place(player.x, player.y, facing[buttons])
            else:
                dx, dy = delta[buttons]
                to = (player.x + dx, player.y + dy)
                if to == DOOR and self._door_open():
                    self._place(5, 5, "N", map_key=DOTTED_HOLE)
                elif to not in self.blocked and to != DOOR:
                    self._place(*to, player.facing)
        elif buttons == "cut":
            # pret CutMoveRuinValleyCheck: on the braille tile, facing north, flag clear.
            if (player.x, player.y) == BRAILLE_TILE and player.facing == "N":
                self.snap = self.snap.model_copy(update={
                    "flags": FlagSet(set_ids=(FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE,)),
                })  # fmt: skip
        self._tick(hold_frames + wait_frames)
        return hold_frames

    def _tick(self, frames):
        now = (self.snap.emulator_frame or 0) + frames
        self.snap = self.snap.model_copy(update={"emulator_frame": now})

    def _door_open(self):
        flags = self.snap.flags
        return flags is not None and flags.is_set(FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE)

    def advance_frames(self, frames):
        self.frames += frames
        self._tick(frames)
        return frames

    def release_all(self):
        return None


@pytest.fixture
def run(monkeypatch):
    def party_cut(_self, _ctx):
        yield Tap("cut")  # stands in for START -> party -> Cut, covered by the Flash tests

    monkeypatch.setattr(macros.FieldMacros, "_use_party_field_move", party_cut)
    executors, verifiers = ExecutorRegistry(), VerifierRegistry()
    for spec in macros.executor_specs():
        executors.register(spec)
    for spec in verify.verifier_specs():
        verifiers.register(spec)

    def choose(game, option_id, *, planner=True):
        options = {o.id: o for o in _frame_options(game.snap, planner=planner) if o.chooseable}
        assert option_id in options, sorted(options)  # offered on the fresh frame
        option = options[option_id]
        executor = Executor(
            game, executors, verifiers, _ScriptedPerceiver(game.observe),
            clock=lambda: 0.0, interrupt_requested=lambda: False,
        )  # fmt: skip
        ctx = StepContext(option, option.executor_args, None, game.snap, FREE)
        return executor._run(
            executors.get(option.executor_ref), verifiers.get(option.postcondition_ref), ctx, {}
        )

    return choose


@pytest.mark.parametrize("mode", ["planner_blind", "core"])
def test_issue_661_sealed_door_is_passable_through_controls_alone(run, mode, monkeypatch):
    """Planner blind (#661 truncation) and core mode (planner off) both reach Dotted Hole."""
    if mode == "planner_blind":
        _planner_blind(monkeypatch)
    planner = mode != "core"

    def run(game, option_id, _run=run):
        return _run(game, option_id, planner=planner)

    game = _Field(_start())
    for option_id in ("ctl:walk:E:4", "ctl:walk:N:4", "ctl:walk:N:1"):
        result = run(game, option_id)
        assert result.status is ActionStatus.APPLIED, (option_id, result.reason)
        assert result.verified_outcome is True
    player = game.snap.map.player
    assert ((player.x, player.y), player.facing) == (BRAILLE_TILE, "N")

    # The door is still shut: walking north is a typed, bounded failure, not a stall.
    blocked = run(game, "ctl:walk:N:1")
    assert blocked.status is ActionStatus.UNCERTAIN
    assert blocked.error_code is ErrorCode.E_POSTCONDITION_NOT_MET
    assert blocked.failure_reason == "blocked"

    cut = run(game, "ctl:field_move:cut")
    assert cut.status is ActionStatus.APPLIED, cut.reason
    assert game.snap.flags.is_set(FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE)

    entered = run(game, "ctl:walk:N:1")
    assert entered.status is ActionStatus.APPLIED, entered.reason
    ident = game.snap.map.identity
    assert (ident.group, ident.number) == DOTTED_HOLE


def test_walk_stops_at_the_first_blocked_step_within_its_budget(run):
    game = _Field(_start(), blocked={(23, 30)})
    result = run(game, "ctl:walk:E:4")
    assert result.status is ActionStatus.APPLIED
    assert (game.snap.map.player.x, game.snap.map.player.y) == (22, 30)
    # One turn, two steps, one refused step: never the full four.
    assert game.taps == ["right", "right", "right", "right"]


def test_face_and_press_are_verified(run):
    game = _Field(_start())
    turned = run(game, "ctl:face:W")
    assert turned.status is ActionStatus.APPLIED and game.snap.map.player.facing == "W"
    pressed = run(game, "ctl:press:a")
    assert pressed.status is ActionStatus.APPLIED and game.taps[-1] == "a"


def test_control_args_are_bounded():
    specs = {spec.ref: spec for spec in macros.executor_specs()}
    walk = specs[controls.WALK]
    assert walk.check_args({"direction": "N", "steps": controls.MAX_WALK_STEPS}) is None
    assert walk.check_args({"direction": "N", "steps": controls.MAX_WALK_STEPS + 1}) is not None
    assert walk.check_args({"direction": "NE", "steps": 1}) is not None
    assert walk.max_inputs == controls.MAX_WALK_STEPS + 1
    press = specs[controls.PRESS]
    assert press.check_args({"button": "L"}) is not None
    move = specs[controls.FIELD_MOVE]
    assert move.check_args({"party_slot": 0, "move_id": I.MOVE_FLY}) is not None


# -- hybrid: System One keeps its planner view; an empty planner set goes to the agent ----------


def _hybrid(monkeypatch, claim):
    seen = []

    class Bridge:
        port = 19760

        def __init__(self, *args, **kwargs):
            self.offers = []

        def bind_agent_request(self, callback):
            self.callback = callback

        def offer(self, offered, **kwargs):
            self.offers.append((offered, kwargs))
            return ChoiceResult(option_id="ctl:walk:N:1", confidence=1.0, provider_id="agent")

        def record_action_result(self, *args, **kwargs):
            pass

    monkeypatch.setattr(hybrid, "ExternalDecider", Bridge)

    def decide(frame):
        seen.append(frame)
        return claim

    system1 = SimpleNamespace(decide=decide, health=lambda: SimpleNamespace(state="closed"))
    decider = HybridDecider(system1, port=19760, external_timeout=1)
    return decider, seen


def _decision_frame(options):
    draft_options = tuple(options)
    return DecisionFrame.from_options(
        draft_options, decision_id="d1", run_id="r", snapshot_seq=1, scene_id="field.free",
        scene_confidence=1.0, state_fingerprint="sha256:" + "0" * 64,
        context={"controls": {"position": [1, 2]}},
    )  # fmt: skip


def test_hybrid_escalates_a_controls_only_frame_without_calling_system_one(monkeypatch):
    decider, seen = _hybrid(monkeypatch, None)
    ctl = [o for o in _frame_options(_start()) if controls.is_control(o)]
    result = decider.decide(_decision_frame(ctl))
    assert seen == []
    offered, kwargs = decider.external.offers[0]
    assert kwargs["metadata"]["escalation_reason"] == "no_planner_option"
    assert "ctl:walk:N:1" in offered.chooseable_ids()
    assert result.option_id == "ctl:walk:N:1"


def test_hybrid_system_one_sees_only_planner_options(monkeypatch):
    claim = ChoiceResult(option_id=OPTION_ID, confidence=0.99, probabilities={OPTION_ID: 0.99},
                         provider_id="mock", model_id="mock", decision_id="d1")  # fmt: skip
    decider, seen = _hybrid(monkeypatch, claim)
    options = [o for o in _frame_options(_start()) if o.chooseable]
    result = decider.decide(_decision_frame(options))
    assert result.option_id == OPTION_ID
    assert not any(o.id.startswith("ctl:") for o in seen[0].options)
    assert "controls" not in seen[0].context


def test_no_progress_recovery_hands_the_agent_the_controls(monkeypatch):
    """System One saw only planner options; a no-progress verdict gives the agent the controls."""
    claim = ChoiceResult(option_id=OPTION_ID, confidence=0.99, probabilities={OPTION_ID: 0.99},
                         provider_id="mock", model_id="mock", decision_id="d1")  # fmt: skip
    decider, seen = _hybrid(monkeypatch, claim)
    frame = _decision_frame([o for o in _frame_options(_start()) if o.chooseable])
    assert decider.request_no_progress_recovery() is True
    decider.decide(frame)
    assert seen == []
    offered, kwargs = decider.external.offers[0]
    assert kwargs["metadata"]["escalation_reason"] == "no_progress"
    assert {"ctl:walk:N:1", "ctl:field_move:cut", OPTION_ID} <= set(offered.chooseable_ids())


# -- core mode: the planner (System One's option list) is off ----------------------------------


def test_core_mode_builds_no_planner_options_and_never_plans(monkeypatch):
    class Navigation:
        def plan_result(self, *args, **kwargs):  # pragma: no cover - must not be called
            raise AssertionError("core mode must not plan a route")

    builder = FieldBuilder(field_menu=True, planner=False, navigation=Navigation())
    draft = builder.build(BuildContext(snapshot=_start(), scene=FREE))
    assert draft.options and all(controls.is_control(o) for o in draft.options)
    assert OPTION_ID not in _ids(draft.options)
    assert draft.context["controls"]["position"] == [20, 30]
    assert draft.state_fingerprint.startswith("sha256:")


def test_core_mode_attaches_the_same_map_info_observation():
    """#863 handoff parity: core mode must carry the #827 bounded map observation,
    not just the pretty map name, and it must equal the planner frame's facts."""
    snap = _populated()
    core = FieldBuilder(field_menu=True, planner=False).build(
        BuildContext(snapshot=snap, scene=FREE))
    planner = FieldBuilder(field_menu=True, planner=True).build(
        BuildContext(snapshot=snap, scene=FREE))
    assert "map_info" in core.context
    assert "map_info" in planner.context
    # Same bounded, policy-approved observation in both modes (no route search in core).
    assert core.context["map_info"] == planner.context["map_info"]
    info = core.context["map_info"]
    assert info["avatar"] == {"x": 20, "y": 30}
    assert {"tile", "neighbours", "avatar"} <= set(info)
    # #827/#690: only warp footprints, never destination knowledge.
    assert "dest" not in str(info)
    assert "dynamic" not in str(info)
    # Controls still ride along in core mode.
    assert any(controls.is_control(o) for o in core.options)


def test_core_mode_fingerprint_follows_position_and_facing():
    snap = _start()
    turned = snap.model_copy(update={"map": snap.map.model_copy(update={
        "player": snap.map.player.model_copy(update={"facing": "N"}),
    })})  # fmt: skip
    builder = FieldBuilder(planner=False)
    one = builder.build(BuildContext(snapshot=snap, scene=FREE)).state_fingerprint
    again = builder.build(BuildContext(snapshot=snap, scene=FREE)).state_fingerprint
    other = builder.build(BuildContext(snapshot=turned, scene=FREE)).state_fingerprint
    assert one == again != other


def test_field_family_registration_reads_the_planner_switch():
    from pokegent.actions import Registries
    from pokegent.actions.field.register import register

    def family(config):
        r = Registries.new()
        return register(detectors=r.detectors, builders=r.builders, executors=r.executors,
                        verifiers=r.verifiers, config=config)  # fmt: skip

    assert family({"planner": False}).builder.planner is False
    assert family({}).builder.planner is True
    with pytest.raises(ValueError, match="planner"):
        family({"planner": "off"})


def test_planner_off_requires_the_agent_decider(tmp_path):
    from pokegent.app import AppConfig, AppError
    from pokegent.user_config import load_user_config, to_legacy_config

    path = tmp_path / "run.yaml"
    path.write_text("decider: agent\nfield: {planner: false}\n", encoding="utf-8")
    user = load_user_config(path)
    assert to_legacy_config(user)["field"] == {"planner": False}
    path.write_text("decider: hybrid\nfield: {planner: false}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="requires decider agent"):
        load_user_config(path)
    with pytest.raises(AppError, match="planner"):
        AppConfig(planner="no")
    from pokegent.app import config_from_mapping

    assert config_from_mapping({"field": {"planner": False}}).planner is False
    assert config_from_mapping({}).planner is True


@pytest.mark.parametrize("decider,rejected", [("hybrid", True), ("system1", True),
                                              ("external", False)])  # fmt: skip
def test_run_entry_rejects_core_mode_for_system_one_deciders(tmp_path, decider, rejected):
    from pokegent.app import AppError, run_offline

    config = tmp_path / "run.yaml"
    config.write_text("field: {planner: false}\n", encoding="utf-8")
    kwargs = dict(state=tmp_path / "missing.state", out_dir=tmp_path / "out", decider=decider,
                  config_path=config, rom_path=tmp_path / "missing.gba", log=lambda *_: None)
    if rejected:
        with pytest.raises(AppError, match="planner"):
            run_offline(**kwargs)
        return
    # The agent alias passes the planner check; the fake inputs then fail later, never on it.
    try:
        report = run_offline(**kwargs)
    except AppError as exc:
        assert "planner" not in str(exc)
    else:
        assert "planner" not in str(getattr(report, "reason", ""))

# -- #948: a walk refused on this unchanged state is filtered, not re-offered first ---------


def _recent_walk_failure(snap, option_id, reason="walk refused (wall)", code=None):
    from pokegent.options.registry import relevant_state_signature

    map_ = getattr(snap, "map", None)
    player = getattr(map_, "player", None)
    identity = getattr(map_, "identity", None)
    row = {
        "option_id": option_id,
        "scene_id": "field.free",
        "relevant_state": relevant_state_signature(snap),
        "failure_reason": reason,
        "map_key": (identity.group, identity.number),
        "tile": (player.x, player.y),
    }
    if code:
        row["error_code"] = code
    return (row,)


def _snapshot_at(snap, dx=0, dy=0):
    """The same snapshot with the avatar displaced by (dx, dy) tiles (one tile further)."""
    map_ = snap.map
    player = map_.player
    moved = player.model_copy(update={"x": player.x + dx, "y": player.y + dy})
    return snap.model_copy(update={"map": map_.model_copy(update={"player": moved})})


def _walk_facts(draft, option_id):
    return {option.id: option.facts for option in draft.options}[option_id]


def test_recent_blocked_walk_is_filtered_but_still_choosable(monkeypatch):
    _planner_blind(monkeypatch)
    snap = _start()
    draft = FieldBuilder(field_menu=False).build(BuildContext(
        snapshot=snap, scene=FREE,
        recent_failed=_recent_walk_failure(snap, "ctl:walk:S:4", code="E_POSTCONDITION_NOT_MET"),
    ))
    facts = _walk_facts(draft, "ctl:walk:S:1")
    assert facts["selection_reason"] == "recent_walk_failure"
    assert facts["selection_suppressed"] is True
    assert "ctl:walk:S:1" in _ids(draft.options)  # never remove the last legal control
    # Other directions are unaffected.
    assert "selection_reason" not in _walk_facts(draft, "ctl:walk:N:1")
    assert "selection_reason" not in _walk_facts(draft, "ctl:walk:W:1")
    assert draft.context["controls"]["recent_walk_failures"] == ["S"]
    # The blocked direction is demoted: its walks come after every other control,
    # so a different direction is offered first (#950 QA: the order must change).
    ids = [option.id for option in draft.options if option.chooseable]
    blocked_index = max(i for i, option_id in enumerate(ids)
                        if option_id.startswith("ctl:walk:S:"))
    before = [option_id for option_id in ids if not option_id.startswith("ctl:walk:S:")]
    assert blocked_index > max(ids.index(option_id) for option_id in before)


def test_recent_blocked_walk_also_matches_the_wall_timeout_code(monkeypatch):
    _planner_blind(monkeypatch)
    snap = _start()
    draft = FieldBuilder(field_menu=False).build(BuildContext(
        snapshot=snap, scene=FREE,
        recent_failed=_recent_walk_failure(snap, "ctl:walk:S:1", reason="wall_limit"),
    ))
    assert _walk_facts(draft, "ctl:walk:S:4")["selection_reason"] == "recent_walk_failure"


def test_interrupted_walk_or_other_state_does_not_filter(monkeypatch):
    _planner_blind(monkeypatch)
    snap = _start()
    interrupted = _recent_walk_failure(snap, "ctl:walk:S:1", reason="no effect")
    draft = FieldBuilder(field_menu=False).build(BuildContext(
        snapshot=snap, scene=FREE, recent_failed=(
            {**interrupted[0], "interrupted_scene": "field.battle"},
        ),
    ))
    assert "selection_reason" not in _walk_facts(draft, "ctl:walk:S:1")
    stale = _recent_walk_failure(snap, "ctl:walk:S:1", reason="no effect")
    stale[0]["relevant_state"] = "other"
    draft = FieldBuilder(field_menu=False).build(BuildContext(
        snapshot=snap, scene=FREE, recent_failed=stale,
    ))
    assert "selection_reason" not in _walk_facts(draft, "ctl:walk:S:1")


def test_walk_refusal_is_bound_to_the_exact_tile(monkeypatch):
    """Twice against the same wall → hint; one tile further → no hint (#950 QA)."""
    _planner_blind(monkeypatch)
    snap = _start()
    # Two refused S-walks while standing here (the "twice against the same wall" case).
    twice = _recent_walk_failure(snap, "ctl:walk:S:1") + _recent_walk_failure(snap, "ctl:walk:S:4")
    draft = FieldBuilder(field_menu=False).build(BuildContext(
        snapshot=snap, scene=FREE, recent_failed=twice,
    ))
    assert _walk_facts(draft, "ctl:walk:S:1")["selection_reason"] == "recent_walk_failure"
    # One tile east of the refusal: same flags, same bag, same party — no hint.
    moved = _snapshot_at(snap, dx=1)
    draft = FieldBuilder(field_menu=False).build(BuildContext(
        snapshot=moved, scene=FREE, recent_failed=twice,
    ))
    assert "selection_reason" not in _walk_facts(draft, "ctl:walk:S:1")
    assert "recent_walk_failures" not in draft.context.get("controls", {})


def test_walk_failure_without_position_provenance_fails_open(monkeypatch):
    """A record with no map/tile never blocks: provenance is required (#950 QA)."""
    _planner_blind(monkeypatch)
    snap = _start()
    bare = _recent_walk_failure(snap, "ctl:walk:S:1")
    del bare[0]["map_key"]
    del bare[0]["tile"]
    draft = FieldBuilder(field_menu=False).build(BuildContext(
        snapshot=snap, scene=FREE, recent_failed=bare,
    ))
    assert "selection_reason" not in _walk_facts(draft, "ctl:walk:S:1")
    assert "recent_walk_failures" not in draft.context.get("controls", {})


def test_runner_records_applied_walk_refusal_with_position(monkeypatch):
    """The producer writes an APPLIED walk with no movement, bound to map+tile (#950 QA)."""
    from pokegent.events import MemoryEventLog
    from pokegent.loop import Runner, RunnerConfig

    snap = _start()
    run = Runner(
        decider=SimpleNamespace(decide=lambda frame: ChoiceResult(
            option_id="ctl:walk:N:1", confidence=1.0,
            model_id="test", provider_id="test", decision_id=frame.decision_id,
        )),
        executor=SimpleNamespace(perceiver=True, last_emulator_frame=None,
                                 execute=lambda frame, option_id: None),
        events=MemoryEventLog("synthetic"),
        perceiver=SimpleNamespace(), config=RunnerConfig(),
    )
    run._last_snapshot = snap
    frame = DecisionFrame(
        decision_id="d1", run_id="synthetic", snapshot_seq=1,
        scene_id="field.free", scene_confidence=1,
        state_fingerprint="sha256:" + "0" * 64,
        options=tuple(
            Option(id=key, label=key, legality=Legality.LEGAL, executor_ref="field.walk")
            for key in ("ctl:walk:S:1", "ctl:walk:N:1")
        ),
    )
    result = ActionResult(
        status="applied", option_id="ctl:walk:S:1", progressed=False,
        verified_outcome=False, executor_ref="field.walk",
    )
    run._record_result(frame, "ctl:walk:S:1", result)
    rows = tuple(run._recent_failed)
    assert len(rows) == 1
    row = rows[0]
    assert row["option_id"] == "ctl:walk:S:1"
    assert row["failure_reason"] == "walk refused (did not move)"
    assert row["map_key"] == (snap.map.identity.group, snap.map.identity.number)
    assert row["tile"] == (snap.map.player.x, snap.map.player.y)
    # The produced record demotes the direction at the same tile.
    draft = _build_south_walk(snap, rows)
    assert _walk_facts(draft, "ctl:walk:S:1")["selection_reason"] == "recent_walk_failure"
    moved = _build_south_walk(_snapshot_at(snap, dx=1), rows)
    assert "selection_reason" not in _walk_facts(moved, "ctl:walk:S:1")
    # And an APPLIED walk that DID move is not a refusal: no record.
    run._recent_failed.clear()
    moved_ok = ActionResult(
        status="applied", option_id="ctl:walk:N:1", progressed=True,
        verified_outcome=True, executor_ref="field.walk",
    )
    run._record_result(frame, "ctl:walk:N:1", moved_ok)
    assert not run._recent_failed


def _build_south_walk(snap, recent_failed):
    from pokegent.actions.field.builder import FieldBuilder
    from pokegent.options.registry import BuildContext

    return FieldBuilder(field_menu=False).build(BuildContext(
        snapshot=snap, scene=FREE, recent_failed=tuple(recent_failed),
    ))


def test_walks_are_plain_without_recent_failures():
    snap = _start()
    draft = FieldBuilder(field_menu=False).build(BuildContext(snapshot=snap, scene=FREE))
    ids = _ids(draft.options)
    assert {f"ctl:walk:{d}:{n}" for d in "NSWE" for n in controls.WALK_STEPS} <= ids
    assert all(
        "selection_reason" not in _walk_facts(draft, f"ctl:walk:{d}:1")
        for d in "NSWE"
    )
    assert "recent_walk_failures" not in draft.context.get("controls", {})
