"""Synthetic field recovery regressions using the real builder and planner."""

from types import SimpleNamespace

import pytest
from test_boulder_plan_cache_geometry import H, W, _object, _state
from test_planner_fossil_step import _FakeGraph
from test_summit_strength_boulder import _armed_snapshot

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionResult, ActionStatus, ExecutionKind, Tap, WaitUntil
from pokegent.actions._exec.registry import Arg, ExecutorRegistry, ExecutorSpec, VerifierRegistry
from pokegent.actions.field.attempts import capability_signature
from pokegent.actions.field.builder import TALK_TO, FieldBuilder
from pokegent.actions.field.verify import verifier_specs
from pokegent.errors import ErrorCode
from pokegent.events import EventType, MemoryEventLog
from pokegent.games.gen3.firered.maps import boulders as solver
from pokegent.games.gen3.firered.maps.map_behaviors import MB
from pokegent.games.gen3.firered.maps.map_schema import WarpInfo
from pokegent.games.gen3.firered.reader.schemas import VarTable
from pokegent.goals.models import Objective, Target
from pokegent.goals.source import GoalView
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.loop import Runner, RunnerConfig
from pokegent.navigation.adapter import NavigationAdapter
from pokegent.navigation.models import (
    NavigationEdge,
    NavigationNode,
    NavigationPlan,
    NavigationRequirement,
    NavigationTarget,
)
from pokegent.options.models import Legality
from pokegent.options.registry import BuildContext, BuilderRegistry
from pokegent.pipeline import Perceiver
from pokegent.state.scenes import DetectorRegistry, FunctionDetector, PriorityClass, SceneResult

FIELD = SceneResult(scene_id="field.free", confidence=1)
PUSH = "strength:1"


def _runner(*, actor=None, interaction=None, no_progress_window=64):
    snap = _armed_snapshot()
    state = snap.map.model_copy(update={"warps": (_warp(0, 1, 10),)})
    source = SimpleNamespace(snapshot=snap.model_copy(update={"map": state}), scene=FIELD)
    source.read_snapshot = lambda: source.snapshot
    goals = SimpleNamespace(view=GoalView("invented_goal", revision=1))
    goals.current = lambda: goals.view
    builders = BuilderRegistry()
    builders.register_family("field", FieldBuilder(field_menu=False))
    verifiers = VerifierRegistry()
    for spec in verifier_specs():
        verifiers.register(spec)
    builders.bind_verifiers(verifiers)
    detectors = DetectorRegistry([
        FunctionDetector("synthetic", PriorityClass.FIELD, lambda _: source.scene),
    ])
    perceiver = Perceiver(source, detectors, builders, goal=goals)
    if actor is None:
        executor = SimpleNamespace(perceiver=perceiver)
    else:
        executors = ExecutorRegistry()
        timeout = WaitUntil(lambda _: False, max_frames=2, check_every=1)
        executors.register(ExecutorSpec(
            TALK_TO, ExecutionKind.MACRO, interaction or (lambda _: (Tap("a"), timeout)),
            args={"local_id": Arg(int)},
            verify_on_interrupt=False,
        ))
        executor = Executor(actor, executors, verifiers, perceiver=perceiver)
    runner = Runner(
        perceiver=perceiver,
        executor=executor,
        decider=SimpleNamespace(),
        events=MemoryEventLog("synthetic"),
        config=RunnerConfig(no_progress_window=no_progress_window),
    )
    return runner, source, goals


def _fail(runner, code, *, option_id=PUSH, status=ActionStatus.TIMED_OUT, **facts):
    frame = runner._perceive().frame
    assert frame.get(option_id).chooseable
    runner._record_result(frame, option_id, ActionResult(status=status, error_code=code, **facts))
    return frame


@pytest.mark.parametrize("code,status", [
    (ErrorCode.E_WAIT_TIMEOUT_FRAMES, ActionStatus.TIMED_OUT),
    (ErrorCode.E_POSTCONDITION_NOT_MET, ActionStatus.UNCERTAIN),
])
@pytest.mark.parametrize("change", ["boulder", "map", "objective"])
def test_two_identical_field_failures_block_the_option_until_scope_changes(code, status, change):
    runner, source, goals = _runner()
    first_frame = _fail(runner, code, status=status)
    old_frame = _fail(runner, code, status=status)
    assert first_frame.state_fingerprint == old_frame.state_fingerprint
    frame = runner._perceive().frame
    blocked = frame.get(PUSH)
    assert blocked.legality is Legality.UNAVAILABLE
    assert blocked.facts["reason"] == "repeated_failure"
    assert code.value in blocked.facts["history_hint"]
    assert PUSH not in frame.all_chooseable_ids()

    fresh = runner.perceiver.perceive("revalidate", confirm=False)
    assert fresh.frame.get(PUSH).legality is Legality.UNAVAILABLE
    alternative = "warp:91:7:0"
    assert Executor._revalidate(frame, alternative, fresh) is None
    assert Executor._revalidate(old_frame, PUSH, fresh)[0] is ErrorCode.E_FINGERPRINT_CHANGED

    original = source.snapshot
    if change == "boulder":
        moved = (_object(1, 4, 9),)
        source.snapshot = original.model_copy(update={
            "map": original.map.model_copy(update={"objects": moved}),
        })
    elif change == "map":
        identity = original.map.identity.model_copy(update={"number": 8})
        source.snapshot = original.model_copy(update={
            "map": original.map.model_copy(update={"identity": identity}),
        })
    else:
        goals.view = GoalView("invented_goal", revision=2)
    rearmed = runner._perceive().frame.get(PUSH)
    assert rearmed.chooseable
    assert rearmed.facts.get("selection_reason") != "repeated_failure"
    if change != "objective":
        source.snapshot = original
        assert runner._perceive().frame.get(PUSH).chooseable


def test_repeated_failure_demotes_a_conditional_strength_approach():
    runner, source, _ = _runner()
    walls = [(x, y) for x in range(W) for y in (9, 11)]
    npc = _object(2, 3, 10, role="other").model_copy(
        update={"movement_type_name": "wander_up_and_down", "range_y": 2},
    )
    state = _state(walls=walls, extra_objects=(npc,)).model_copy(
        update={"strength_active": True},
    )
    source.snapshot = source.snapshot.model_copy(update={"map": state})

    for _ in range(2):
        frame = _fail(runner, ErrorCode.E_WAIT_TIMEOUT_FRAMES)
        assert frame.get(PUSH).legality is Legality.CONDITIONAL
        assert frame.get(PUSH).facts["blocked_by_npc"] is True

    frame = runner._perceive().frame
    blocked = frame.get(PUSH)
    assert blocked.legality is Legality.UNAVAILABLE
    assert blocked.facts["reason"] == "repeated_failure"
    assert blocked.executor_ref is None
    assert PUSH not in frame.all_chooseable_ids()


def test_mixed_errors_progress_and_battle_interruptions_do_not_count_as_identical_failures():
    runner, _, _ = _runner()
    _fail(runner, ErrorCode.E_WAIT_TIMEOUT_FRAMES)
    _fail(runner, ErrorCode.E_POSTCONDITION_NOT_MET, status=ActionStatus.UNCERTAIN)
    _fail(runner, ErrorCode.E_WAIT_TIMEOUT_FRAMES, progressed=True)
    _fail(runner, ErrorCode.E_INTERRUPTED_SCENE, status=ActionStatus.INTERRUPTED,
          interrupted_scene="battle.action_menu")
    assert runner._perceive().frame.get(PUSH).chooseable


def test_battle_interruptions_clear_the_macro_cleanup_failure_on_an_accepted_warp():
    runner, source, _ = _runner()
    builder = runner.perceiver.builders.for_scene("field.free")
    assert isinstance(builder, FieldBuilder)
    warp_id = "warp:91:7:0"
    state = source.snapshot.map
    key = builder.ledger.key(
        warp_id,
        (state.identity.group, state.identity.number),
        capability_signature(source.snapshot),
    )

    for _ in range(3):
        frame = runner._perceive().frame
        assert frame.get(warp_id).chooseable
        # A dropped macro records its bounded cleanup reason before the runner observes the
        # battle handoff, so the ledger temporarily has a failure row for the same attempt.
        builder.ledger.record_failure(key, "no_warp")
        runner._record_result(
            frame,
            warp_id,
            ActionResult(
                status=ActionStatus.INTERRUPTED,
                error_code=ErrorCode.E_INTERRUPTED_SCENE,
                interrupted_scene="battle.message",
            ),
        )

    warp = runner._perceive().frame.get(warp_id)
    assert warp.chooseable
    assert warp.facts.get("selection_reason") != "repeated_failure"
    assert builder.ledger.failures(key) == 0


def _place(source, xy, **map_updates):
    source.snapshot = source.snapshot.model_copy(update={
        "map": source.snapshot.map.model_copy(update={
            "player": _state(player=xy).player,
            **map_updates,
        }),
    })


def test_alternating_strength_failures_survive_the_grass_battle_cycle():
    taps = []

    def interaction(ctx):
        local_id = ctx.args["local_id"]
        if local_id == 2:
            return (Tap("a"),)  # The actual field verifier sees that the boulder stayed put.
        if local_id == 3:
            return Tap("down"), WaitUntil(lambda _: True, max_frames=1)
        return Tap("a"), WaitUntil(lambda _: False, max_frames=2, check_every=1)

    def tap(buttons, *_):
        taps.append(buttons)
        if buttons == "down":
            _place(source, (2, 11))
            source.scene = SceneResult(scene_id="battle.message", confidence=1)

    actor = SimpleNamespace(tap=tap, advance_frames=lambda _: None, release_all=lambda: None)
    runner, source, _ = _runner(actor=actor, interaction=interaction)
    state = _state(
        walls=((1, 11), (3, 11), (1, 12), (3, 12), (1, 13), (3, 13), (2, 14)),
        extra_objects=(_object(2, 6, 9), _object(3, 2, 13)),
    )
    blocks = list(state.grid.blocks)
    blocks[(11 + 7) * (W + 14) + 2 + 7] = 3 | (3 << 12)
    grid = state.grid.model_copy(update={
        "blocks": tuple(blocks), "attributes": (*state.grid.attributes, (3, MB["MB_TALL_GRASS"])),
    })
    _place(source, (2, 10), grid=grid, objects=state.objects)
    strength_2, strength_3 = "strength:2", "strength:3"
    initial = runner._perceive().frame
    assert initial.get(strength_3).facts["grass_tiles"] > 0

    for cycle in range(2):
        for action in (PUSH, strength_2, strength_3):
            frame = runner._perceive().frame
            assert frame.get(action).chooseable
            runner._act(frame, action, source="decider")
        assert runner._perceive().scene.scene_id == "battle.message"
        source.scene = FIELD  # The game returns control after the wild battle.
        source.snapshot = source.snapshot.model_copy(update={
            "vars": VarTable(nonzero=((0x4000, cycle + 1),)),
        })
        runner._perceive()
        _place(source, (2, 10))

    assert taps == ["a", "a", "down"] * 2
    assert [
        event.details["error_code"] for event in runner.events.of_type(EventType.ACTION_FAILED)
    ] == [ErrorCode.E_WAIT_TIMEOUT_FRAMES.value, ErrorCode.E_POSTCONDITION_NOT_MET.value] * 2
    assert [
        event.details["option_id"] for event in runner.events.of_type(EventType.ACTION_INTERRUPTED)
    ] == [strength_3] * 2
    fresh = runner._perceive().frame
    for action in (PUSH, strength_2):
        assert fresh.get(action).facts["reason"] == "repeated_failure"
        assert action not in fresh.all_chooseable_ids()
    assert fresh.get(strength_3).chooseable


def test_strength_failures_follow_the_approach_past_a_walking_npc():
    runner, source, _ = _runner()
    code = ErrorCode.E_WAIT_TIMEOUT_FRAMES
    boulder = source.snapshot.map.objects[0]
    npc = _object(2, 2, 6, role="other").model_copy(update={"range_y": 2})
    _place(source, (2, 10), objects=(boulder, npc))
    _fail(runner, code)
    _place(source, (3, 10), objects=(boulder, npc.model_copy(update={"y": 7})))
    _fail(runner, code)
    assert runner._perceive().frame.get(PUSH).facts["reason"] == "repeated_failure"

    _place(source, (4, 9))  # North side is a different approach.
    assert runner._perceive().frame.get(PUSH).chooseable
    _place(source, (3, 10))
    assert runner._perceive().frame.get(PUSH).facts["reason"] == "repeated_failure"


def test_failed_strength_approach_counts_when_only_the_avatar_moved_closer():
    def tap(*_):
        _place(source, (3, 10))

    actor = SimpleNamespace(tap=tap, advance_frames=lambda _: None, release_all=lambda: None)
    runner, source, _ = _runner(actor=actor)
    for _ in range(2):
        frame = runner._perceive().frame
        assert frame.get(PUSH).chooseable
        runner._act(frame, PUSH, source="decider")

    failures = runner.events.of_type(EventType.ACTION_FAILED)
    assert [event.details["error_code"] for event in failures] == [
        ErrorCode.E_WAIT_TIMEOUT_FRAMES.value,
    ] * 2
    assert runner._perceive().frame.get(PUSH).facts["reason"] == "repeated_failure"


def test_repeated_failure_expires_after_the_recovery_window():
    runner, _, _ = _runner(no_progress_window=3)
    code = ErrorCode.E_WAIT_TIMEOUT_FRAMES
    _fail(runner, code)
    _fail(runner, code)
    assert runner._perceive().frame.get(PUSH).facts["reason"] == "repeated_failure"

    alternative = "warp:91:7:0"
    for _ in range(3):
        frame = runner._perceive().frame
        runner._record_result(frame, alternative, ActionResult(status=ActionStatus.APPLIED))
    assert runner._perceive().frame.get(PUSH).chooseable


@pytest.mark.parametrize("outcome", ["applied", "progressed"])
def test_same_action_success_or_progress_clears_previous_failure(outcome):
    runner, _, _ = _runner()
    code = ErrorCode.E_WAIT_TIMEOUT_FRAMES
    frame = _fail(runner, code)
    result = (
        ActionResult(status=ActionStatus.APPLIED, verified_outcome=True)
        if outcome == "applied"
        else ActionResult(status=ActionStatus.TIMED_OUT, error_code=code, progressed=True)
    )
    runner._record_result(frame, PUSH, result)
    _fail(runner, code)
    assert runner._perceive().frame.get(PUSH).chooseable


def test_story_route_cannot_reoffer_a_blocked_option(monkeypatch):
    runner, _, _ = _runner()
    warp = "warp:91:7:0"
    _fail(runner, ErrorCode.E_WAIT_TIMEOUT_FRAMES, option_id=warp)
    _fail(runner, ErrorCode.E_WAIT_TIMEOUT_FRAMES, option_id=warp)

    start = NavigationNode(91, 7, 2, 10)
    trigger = NavigationNode(91, 7, 1, 10)
    arrival = NavigationNode(91, 10, 3, 3)
    requirement = NavigationRequirement("invented", "story flag", False, "flag")
    gate = NavigationEdge(
        "gate:invented", start, trigger, "gate", 1, (requirement,),
        executor_target=(("triggerable", True), ("at", (trigger.x, trigger.y))),
    )
    crossing = NavigationEdge(warp, trigger, arrival, "warp", 1)
    plan = NavigationPlan(start, NavigationTarget(91, 10), 2, (gate, crossing), gate.unmet)
    graph = _FakeGraph(names={(91, 7): "InventedBoulder2F", (91, 10): "InventedRoom10"})
    graph.scripted_warp_arrival = lambda *args: None
    adapter = NavigationAdapter(graph)
    monkeypatch.setattr(adapter, "plan_result", lambda *a, **k: SimpleNamespace(
        plan=plan, unknown_reason=None,
    ))
    runner.perceiver.builders.for_scene(FIELD.scene_id).navigation = adapter

    frame = runner._perceive().frame
    assert frame.get(warp).legality is Legality.UNAVAILABLE
    assert frame.get(warp).facts["reason"] == "repeated_failure"
    assert warp not in frame.all_chooseable_ids()


def _warp(index, x, dest):
    return WarpInfo(
        index=index, x=x, y=10, elevation=3, dest_group=91, dest_number=dest,
        dest_name=f"InventedRoom{dest}", dest_warp_id=0, dynamic=False,
        tile_behavior=MB["MB_NORMAL"], tile_kind="cave_door", trigger="step",
        trigger_direction=None,
    )


@pytest.mark.parametrize("limit", [None, "EXIT_STATES", "MAX_EXIT_PUSHES"])
def test_unavailable_boulder_route_preserves_independent_pushes_and_serving_exit(
    monkeypatch, limit,
):
    if limit is not None:
        monkeypatch.setattr(solver, limit, 0)
    snap = _armed_snapshot()
    walls = [(8, y) for y in range(H)] + [(x, y) for x in range(8) for y in (4, 6, 9, 11)]
    walls.remove((2, 9))
    walls.remove((2, 6))
    state = _state(walls=walls, extra_objects=(_object(2, 4, 5),)).model_copy(update={
        "warps": (_warp(0, 10, 9), _warp(1, 1, 9)),
        "strength_active": True,
    })
    snap = snap.model_copy(update={"map": state})
    target = "InventedRoom9"
    objective = Objective(objective_id="invented_goal", revision=1, kind="reach",
                          target=Target(map=target))
    resolved = ResolvedObjective(
        objective=objective, target=ResolvedTarget(group=91, number=9, map_name=target),
        probes=(),
    )
    start = NavigationNode(91, 7, 2, 10)
    trigger = NavigationNode(91, 7, 1, 10)
    arrival = NavigationNode(91, 9, 3, 3)
    crossing = NavigationEdge("warp:91:7:1", trigger, arrival, "warp", 1)
    plan = NavigationPlan(start, NavigationTarget(91, 9), 2, (crossing,), ())
    graph = _FakeGraph(names={(91, 7): "InventedBoulder2F", (91, 9): target})
    graph.scripted_warp_arrival = lambda *args: None
    adapter = NavigationAdapter(graph)
    monkeypatch.setattr(adapter, "plan_result", lambda *a, **k: SimpleNamespace(
        plan=plan, unknown_reason=None,
    ))
    builder = FieldBuilder(field_menu=False, objectives=lambda _: resolved, navigation=adapter)
    draft = builder.build(BuildContext(snapshot=snap, scene=FIELD, goal_id=objective.objective_id))
    options = {option.id: option for option in draft.options}
    diagnostic_id = "boulder_plan:InventedBoulder2F:warp:0"
    diagnostic = options[diagnostic_id]
    assert diagnostic.facts["reason"] == ("search_bound" if limit else "unsolvable")
    assert diagnostic.facts["serves_goal"] is False
    assert diagnostic.facts.get("route_step") is not True
    assert diagnostic.legality is Legality.UNAVAILABLE
    assert diagnostic.executor_ref is None
    assert all(option.id != diagnostic_id for option in draft.all_options)
    assert options["warp:91:7:1"].chooseable
    assert options["warp:91:7:1"].facts["serves_goal"] is True
    assert options["boulder_plan:InventedBoulder2F:switch:6:10"].chooseable
    assert options[PUSH].chooseable
    assert options["strength:2"].chooseable
