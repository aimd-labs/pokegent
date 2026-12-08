"""Synthetic field recovery regressions using the real builder and planner."""

from types import SimpleNamespace

import pytest
from test_boulder_plan_cache_geometry import H, _object, _state
from test_planner_fossil_step import _FakeGraph
from test_summit_strength_boulder import _armed_snapshot

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionResult, ActionStatus
from pokegent.actions._exec.registry import VerifierRegistry
from pokegent.actions.field.builder import FieldBuilder
from pokegent.actions.field.verify import verifier_specs
from pokegent.errors import ErrorCode
from pokegent.events import MemoryEventLog
from pokegent.games.gen3.firered.maps.map_behaviors import MB
from pokegent.games.gen3.firered.maps.map_schema import WarpInfo
from pokegent.goals.models import Objective, Target
from pokegent.goals.source import GoalView
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.loop import Runner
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


def _runner():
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
    runner = Runner(
        perceiver=perceiver,
        executor=SimpleNamespace(perceiver=perceiver),
        decider=SimpleNamespace(),
        events=MemoryEventLog("synthetic"),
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
    _fail(runner, code, status=status)
    old_frame = _fail(runner, code, status=status)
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
    assert runner._perceive().frame.get(PUSH).chooseable
    if change != "objective":
        source.snapshot = original
        assert runner._perceive().frame.get(PUSH).chooseable


def test_mixed_errors_progress_and_battle_interruptions_do_not_count_as_identical_failures():
    runner, _, _ = _runner()
    _fail(runner, ErrorCode.E_WAIT_TIMEOUT_FRAMES)
    _fail(runner, ErrorCode.E_POSTCONDITION_NOT_MET, status=ActionStatus.UNCERTAIN)
    _fail(runner, ErrorCode.E_WAIT_TIMEOUT_FRAMES, progressed=True)
    _fail(runner, ErrorCode.E_INTERRUPTED_SCENE, status=ActionStatus.INTERRUPTED,
          interrupted_scene="battle.action_menu")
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


@pytest.mark.parametrize("destination", [9, 10])
def test_unsolvable_boulder_route_blocks_loose_strength_pushes_for_that_goal(destination):
    snap = _armed_snapshot()
    state = _state(walls=[(8, y) for y in range(H)]).model_copy(update={
        "warps": (_warp(0, 10, 9), _warp(1, 1, 10)),
        "strength_active": True,
    })
    snap = snap.model_copy(update={"map": state})
    target = f"InventedRoom{destination}"
    objective = Objective(objective_id="invented_goal", revision=1, kind="reach",
                          target=Target(map=target))
    resolved = ResolvedObjective(
        objective=objective, target=ResolvedTarget(group=91, number=destination, map_name=target),
        probes=(),
    )
    builder = FieldBuilder(field_menu=False, objectives=lambda _: resolved)
    draft = builder.build(BuildContext(snapshot=snap, scene=FIELD, goal_id=objective.objective_id))
    options = {option.id: option for option in draft.options}
    assert options["boulder_plan:InventedBoulder2F:warp:0"].facts["reason"] == "unsolvable"
    assert options["warp:91:7:1"].chooseable
    assert options["boulder_plan:InventedBoulder2F:switch:6:10"].chooseable
    if destination == 9:
        assert options[PUSH].legality is Legality.UNAVAILABLE
        assert options[PUSH].facts["reason"] == "unsolvable_boulder_route"
        assert all(option.id != PUSH for option in draft.all_options)
    else:
        assert options[PUSH].legality is Legality.LEGAL
