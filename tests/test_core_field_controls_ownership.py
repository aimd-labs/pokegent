"""Core field controls need positively observed ready input ownership (#673, PR #683 review).

The primitive walk/face/press offer and its revalidation follow the real field detector and
builder: ``gPlayerAvatar.preventStep`` must be observed False (true or unknown withholds), and an
active or pending forced move (pret ``field_player_avatar.c`` ``player_step`` /
``TryDoMetatileBehaviorForcedMovement``) withholds the controls without making every ice tile
permanently unavailable. ``PLAYER_AVATAR_FLAG_CONTROLLABLE`` alone never decides an ordinary
tile. Synthetic RAM only: no ROM, no save.
"""

import pytest
from test_core_field_controls import _Field, _planner_blind, _start
from test_field_start_menu_entry import _ScriptedPerceiver

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus
from pokegent.actions._exec.registry import ExecutorRegistry, StepContext, VerifierRegistry
from pokegent.actions.field import controls, macros, verify
from pokegent.actions.field import evidence as E
from pokegent.actions.field.builder import FieldBuilder
from pokegent.actions.field.detect import build_detectors
from pokegent.games.gen3.firered.maps import map_constants as K
from pokegent.options.registry import BuildContext
from pokegent.pipeline import Observation

ICE_METATILE, WALL_METATILE = 1, 2
WALL = K.MAPGRID_COLLISION_MASK


# -- synthetic RAM ------------------------------------------------------------------------------


def _field(snap, **update):
    ui = snap.ui
    return snap.model_copy(update={"ui": ui.model_copy(update={
        "field": ui.field.model_copy(update=update),
    })})  # fmt: skip


def _player(snap, **update):
    state = snap.map
    player = state.player.model_copy(update=update)
    return snap.model_copy(update={"map": state.model_copy(update={"player": player})})


def _at(snap, x, y, facing="E"):
    return _player(snap, x=x, y=y, avatar_x=x, avatar_y=y, save_x=x, save_y=y,
                   prev_x=x, prev_y=y, facing=facing)  # fmt: skip


def _tiles(snap, ice=(), walls=()):
    """Put MB_ICE metatiles at ``ice`` and impassable blocks at ``walls``."""
    state = snap.map
    grid = state.grid
    blocks = list(grid.blocks)
    for x, y in ice:
        blocks[(y + K.MAP_OFFSET) * grid.columns + x + K.MAP_OFFSET] = ICE_METATILE
    for x, y in walls:
        blocks[(y + K.MAP_OFFSET) * grid.columns + x + K.MAP_OFFSET] = WALL_METATILE | WALL
    attributes = (*grid.attributes, (ICE_METATILE, K.MB["MB_ICE"]), (WALL_METATILE, 0))
    grid = grid.model_copy(update={"blocks": tuple(blocks), "attributes": attributes})
    # MapState caches decoded tiles: rebuild it from its fields
    return snap.model_copy(update={
        "map": type(state).model_validate({**state.model_dump(), "grid": grid.model_dump()}),
    })  # fmt: skip


def _idle(snap=None, *, flag=False):
    """An idle overworld frame with input observed ready (preventStep False)."""
    snap = _start() if snap is None else snap
    snap = _field(snap, prevent_step=False, controllable_flag=flag, forced_movement=False)
    return _player(snap, controllable_flag=flag)


def _scene(snap):
    """The scene the real field detectors claim for ``snap`` (most specific first)."""
    claims = [d.detect(snap) for d in sorted(build_detectors(), key=lambda d: -d.specificity)]
    claims = [c for c in claims if c is not None]
    assert claims, "no field detector claims this frame"
    return claims[0]


def _build(snap):
    scene = _scene(snap)
    draft = FieldBuilder(field_menu=False).build(BuildContext(snapshot=snap, scene=scene))
    return scene, draft


def _ctl(draft):
    return {o.id for o in draft.options if o.chooseable and o.id.startswith("ctl:")}


def _offered(snap):
    scene, draft = _build(snap)
    free = macros._free_field_observation(Observation(snap, scene))
    return scene, draft, free


def _assert_offered(snap):
    scene, draft, free = _offered(snap)
    assert scene.scene_id == E.FREE and not scene.busy, scene.evidence
    assert {"ctl:walk:N:1", "ctl:press:a"} <= _ctl(draft)
    assert "withheld" not in draft.context["controls"]
    assert free is True
    assert E.input_withheld(snap) is None


def _assert_withheld(snap, reason):
    scene, draft, free = _offered(snap)
    assert scene.scene_id == E.FREE and scene.busy, scene.evidence  # the classifier agrees
    assert not _ctl(draft)
    assert draft.context["controls"] == {"withheld": reason}  # telemetry names the cause
    assert free is False
    assert E.input_withheld(snap) == reason


# -- ordinary idle tiles: the 0x20 bit never decides -------------------------------------------


@pytest.mark.parametrize("flag", [False, True])
def test_ordinary_idle_tile_offers_the_controls_whatever_the_controllable_bit(flag, monkeypatch):
    _planner_blind(monkeypatch)
    _assert_offered(_idle(flag=flag))


@pytest.mark.parametrize("flag", [False, True])
@pytest.mark.parametrize(("prevent", "reason"), [
    (True, "step input held by the game"),
    (None, "step input unknown"),
])  # fmt: skip
def test_prevent_step_true_or_unknown_withholds_the_controls(flag, prevent, reason, monkeypatch):
    _planner_blind(monkeypatch)
    snap = _field(_idle(flag=flag), prevent_step=prevent)
    _assert_withheld(snap, reason)
    assert _scene(snap).evidence["phase"] == "prevent_step"


def test_withheld_reason_checks_ownership_even_on_a_non_busy_scene():
    """Revalidation and the builder ask the same question even if a scene were claimed ready."""
    snap = _field(_idle(), prevent_step=True)
    ready = _scene(_idle())
    assert controls.withheld_reason(snap, ready) == "step input held by the game"
    assert controls.withheld_reason(_idle(), ready) is None


# -- forced movement: pre / pending / active / post --------------------------------------------

ICE = ((21, 30), (22, 30), (23, 30))


def test_standing_next_to_ice_is_ordinary(monkeypatch):
    _planner_blind(monkeypatch)
    _assert_offered(_tiles(_idle(), ice=ICE))  # pre: (20, 30) is plain floor


def test_a_pending_slide_withholds_the_controls(monkeypatch):
    """On ice with the 0x20 bit clear and the slide path open, the game moves the avatar
    before it reads the keypad."""
    _planner_blind(monkeypatch)
    snap = _at(_tiles(_idle(flag=False), ice=ICE), 21, 30, "E")
    _assert_withheld(snap, "forced movement pending")
    assert _scene(snap).evidence["phase"] == "forced_movement_pending"


def test_an_active_slide_withholds_the_controls(monkeypatch):
    _planner_blind(monkeypatch)
    snap = _at(_tiles(_idle(), ice=ICE), 22, 30, "E")
    snap = _field(snap, forced_movement=True)
    _scene_, draft, free = _offered(snap)
    assert _scene_.busy and not _ctl(draft) and free is False
    assert draft.context["controls"] == {"withheld": "forced movement"}


def test_after_the_slide_the_controls_return(monkeypatch):
    _planner_blind(monkeypatch)
    _assert_offered(_at(_tiles(_idle(), ice=ICE), 24, 30, "E"))  # post: plain floor, flag clear


def test_ice_against_a_wall_stays_playable(monkeypatch):
    """The push collides: pret clears the forced flag and reads the keypad."""
    _planner_blind(monkeypatch)
    snap = _at(_tiles(_idle(flag=False), ice=ICE, walls=((24, 30),)), 23, 30, "E")
    _assert_offered(snap)


def test_arriving_on_ice_with_the_controllable_bit_set_is_playable(monkeypatch):
    """Map arrival / return to field sets 0x20: the tile check is skipped for the next step."""
    _planner_blind(monkeypatch)
    _assert_offered(_at(_tiles(_idle(flag=True), ice=ICE), 21, 30, "E"))


def test_unknown_controllable_bit_on_ice_withholds(monkeypatch):
    _planner_blind(monkeypatch)
    snap = _at(_tiles(_idle(), ice=ICE), 21, 30, "E")
    snap = _field(snap, controllable_flag=None)
    _assert_withheld(snap, "forced movement unknown")


# -- bounded walking stops on ownership changes ----------------------------------------------


HOLD_POLLS = 3


class _OwnershipField(_Field):
    """The scripted field, observed through the real detectors; ``on_step`` may take input."""

    def __init__(self, snap, on_step, on_wait=None):
        super().__init__(snap)
        self.on_step = on_step
        self.on_wait = on_wait or (lambda snap: snap)  # the game finishes what it owns
        self.taps_while_withheld = 0
        self.waits = 0

    def observe(self):
        return Observation(self.snap, _scene(self.snap))

    def advance_frames(self, frames):
        self.waits += 1
        if self.waits > HOLD_POLLS:  # the game keeps what it owns for a few polls
            self.snap = self.on_wait(self.snap)
        return super().advance_frames(frames)

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        if E.input_withheld(self.snap) is not None:
            self.taps_while_withheld += 1
        before = self.snap.map.player
        out = super().tap(buttons, hold_frames, wait_frames)
        after = self.snap.map.player
        if (after.x, after.y) != (before.x, before.y):
            self.snap = self.on_step(self.snap)
            self.waits = 0
        return out


@pytest.fixture
def walk(monkeypatch):
    _planner_blind(monkeypatch)
    executors, verifiers = ExecutorRegistry(), VerifierRegistry()
    for spec in macros.executor_specs():
        executors.register(spec)
    for spec in verify.verifier_specs():
        verifiers.register(spec)

    def run(game, option_id):
        scene = _scene(game.snap)
        options = {o.id: o for o in _build(game.snap)[1].options if o.chooseable}
        assert option_id in options, sorted(options)
        option = options[option_id]
        executor = Executor(
            game, executors, verifiers, _ScriptedPerceiver(game.observe),
            clock=lambda: 0.0, interrupt_requested=lambda: False,
        )  # fmt: skip
        ctx = StepContext(option, option.executor_args, None, game.snap, scene)
        return executor._run(
            executors.get(option.executor_ref), verifiers.get(option.postcondition_ref), ctx, {}
        )

    return run


def test_walk_runs_its_full_budget_while_input_stays_owned(walk):
    game = _OwnershipField(_at(_idle(), 20, 30, "E"), on_step=lambda snap: snap)
    result = walk(game, "ctl:walk:E:4")
    assert result.status is ActionStatus.APPLIED
    assert (game.snap.map.player.x, game.snap.map.player.y) == (24, 30)
    assert game.taps == ["right"] * 4


def test_walk_stops_when_the_game_takes_the_step_input(walk):
    """preventStep turns True after the second step: no further press."""
    steps = []

    def hold_after_two(snap):
        steps.append(1)
        return _field(snap, prevent_step=True) if len(steps) == 2 else snap

    def release(snap):  # e.g. a field effect ends a few frames later
        return _field(snap, prevent_step=False)

    game = _OwnershipField(_at(_idle(), 20, 30, "E"), on_step=hold_after_two, on_wait=release)
    result = walk(game, "ctl:walk:E:8")
    assert result.status is ActionStatus.APPLIED
    assert (game.snap.map.player.x, game.snap.map.player.y) == (22, 30)
    assert game.taps == ["right", "right"]
    assert game.taps_while_withheld == 0


def test_walk_stops_on_a_pending_slide(walk):
    """Stepping onto open ice hands the next move to the game: the walk stops pressing."""
    snap = _at(_tiles(_idle(flag=False), ice=((22, 30), (23, 30))), 20, 30, "E")
    pending = []

    def on_step(s):
        if E.input_withheld(s) == "forced movement pending":
            pending.append((s.map.player.x, s.map.player.y))
        return s

    def slide(s):  # the game slides the avatar over the ice onto the floor at (24, 30)
        return _at(s, 24, 30, "E") if E.input_withheld(s) is not None else s

    game = _OwnershipField(snap, on_step=on_step, on_wait=slide)
    result = walk(game, "ctl:walk:E:8")
    assert result.status is ActionStatus.APPLIED
    assert pending == [(22, 30)]  # the walk reached the ice, then the slide owned the input
    assert game.taps == ["right", "right"]  # two presses, never the full eight
    assert game.taps_while_withheld == 0
    assert E.input_withheld(game.snap) == "forced movement pending"
    for _ in range(HOLD_POLLS + 1):  # the game slides on without input
        game.advance_frames(1)
    assert (game.snap.map.player.x, game.snap.map.player.y) == (24, 30)
    _assert_offered(game.snap)  # post: the next frame offers the controls again


@pytest.mark.parametrize(("prevent", "free"), [(False, True), (True, False), (None, False)])
def test_map_unavailable_frame_and_the_field_boundary_agree(prevent, free):
    """Some cave maps never read: the classifier keeps that frame non-busy when input is ready,
    and the macros' field-free boundary agrees; the primitive controls still need the map."""
    snap = _field(_idle(), prevent_step=prevent).model_copy(update={"map": None})
    scene = _scene(snap)
    assert scene.busy is (not free)
    assert macros._free_field_observation(Observation(snap, scene)) is free
    assert controls.withheld_reason(snap, scene) is not None
