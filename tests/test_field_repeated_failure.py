"""Synthetic field recovery regressions using the real builder and planner."""

from types import SimpleNamespace

import pytest
from test_boulder_plan_cache_geometry import H, W, _object, _state
from test_planner_fossil_step import _FakeGraph
from test_summit_strength_boulder import _armed_snapshot

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionResult, ActionStatus, ExecutionKind, Tap, WaitUntil
from pokegent.actions._exec.registry import Arg, ExecutorRegistry, ExecutorSpec, VerifierRegistry
from pokegent.actions.field.attempts import (
    AttemptLedger,
    capability_signature,
    field_failure_scope,
    typed_action_key,
)
from pokegent.actions.field.builder import TALK_TO, FieldBuilder
from pokegent.actions.field.macros import executor_specs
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


def _runner(*, actor=None, interaction=None, no_progress_window=64, ledger=None):
    snap = _armed_snapshot()
    state = snap.map.model_copy(update={"warps": (_warp(0, 1, 10),)})
    source = SimpleNamespace(snapshot=snap.model_copy(update={"map": state}), scene=FIELD)
    source.read_snapshot = lambda: source.snapshot
    goals = SimpleNamespace(view=GoalView("invented_goal", revision=1))
    goals.current = lambda: goals.view
    builders = BuilderRegistry()
    builders.register_family(
        "field",
        FieldBuilder(ledger, field_menu=False) if ledger is not None
        else FieldBuilder(field_menu=False),
    )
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


def test_battle_interruptions_retire_only_the_current_attempts_macro_cleanup_row():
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

    # Two GENUINE earlier failures on this key, as the macro's own failure path writes them
    # (the runner's typed window is separate evidence and does not touch the attempt ledger).
    for _ in range(2):
        builder.ledger.record_failure(key, "step_failed")
    assert builder.ledger.failures(key) == 2

    # The third attempt is interrupted by a battle: the macro staged its bounded ``no_warp``
    # cleanup row against this exact decision, and only that row may be discarded.
    frame = runner._perceive().frame
    builder.ledger.record_failure(key, "no_warp", cleanup=True, attempt=frame.decision_id)
    assert builder.ledger.failures(key) == 2  # staging is not durable failure evidence
    runner._record_result(
        frame,
        warp_id,
        ActionResult(
            status=ActionStatus.INTERRUPTED,
            error_code=ErrorCode.E_INTERRUPTED_SCENE,
            interrupted_scene="battle.message",
        ),
    )

    # The two genuine failures survive, with their own reason.
    assert builder.ledger.failures(key) == 2
    assert builder.ledger.reason(key) == "step_failed"
    warp = runner._perceive().frame.get(warp_id)
    assert warp.chooseable
    assert warp.facts.get("selection_reason") != "repeated_failure"
    # One more genuine failure retires the option, as bounded recovery requires.
    builder.ledger.record_failure(key, "step_failed")
    assert builder.ledger.failures(key) == 3
    assert builder.ledger.hidden(key)


def test_an_interrupted_attempt_without_a_macro_cleanup_row_changes_nothing():
    runner, source, _ = _runner()
    builder = runner.perceiver.builders.for_scene("field.free")
    assert isinstance(builder, FieldBuilder)
    key = builder.ledger.key(
        "warp:91:7:0",
        (source.snapshot.map.identity.group, source.snapshot.map.identity.number),
        capability_signature(source.snapshot),
    )

    # A genuine earlier failure on this key (as the macro's failure path writes it).
    builder.ledger.record_failure(key, "step_failed")
    assert builder.ledger.failures(key) == 1

    # An interruption that never reached the macro's cleanup must not retire anything.
    runner._record_result(
        runner._perceive().frame,
        "warp:91:7:0",
        ActionResult(
            status=ActionStatus.INTERRUPTED,
            error_code=ErrorCode.E_INTERRUPTED_SCENE,
            interrupted_scene="battle.action_menu",
        ),
    )
    assert builder.ledger.failures(key) == 1


def test_an_interruption_does_not_retire_a_different_options_failure_evidence():
    runner, source, _ = _runner()
    builder = runner.perceiver.builders.for_scene("field.free")
    assert isinstance(builder, FieldBuilder)
    warp_id = "warp:91:7:0"
    key = builder.ledger.key(
        warp_id,
        (source.snapshot.map.identity.group, source.snapshot.map.identity.number),
        capability_signature(source.snapshot),
    )
    other = builder.ledger.key(
        PUSH,
        (source.snapshot.map.identity.group, source.snapshot.map.identity.number),
        capability_signature(source.snapshot),
    )

    frame = runner._perceive().frame
    # A previous attempt on another key dropped on a timeout: its cleanup row is committed as a
    # real failure.  The current attempt's row must be discarded without touching that key.
    builder.ledger.record_failure(
        other, "no_warp", cleanup=True, attempt="previous-decision",
    )
    assert builder.ledger.finalize_cleanup(other, "previous-decision")
    builder.ledger.record_failure(key, "no_warp", cleanup=True, attempt=frame.decision_id)

    runner._record_result(
        frame,
        warp_id,
        ActionResult(
            status=ActionStatus.INTERRUPTED,
            error_code=ErrorCode.E_INTERRUPTED_SCENE,
            interrupted_scene="battle.message",
        ),
    )
    assert builder.ledger.failures(key) == 0
    assert builder.ledger.failures(other) == 1


def test_the_near_entry_battle_control_is_retained():
    """The near-entry control from the original PR: three battle interruptions on an entry
    warp, each with a dropped-macro cleanup row, never block the entry point.
    """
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
        # A dropped macro stages its bounded cleanup reason for this exact attempt before the
        # runner observes the battle handoff; the interruption discards only this attempt's row.
        builder.ledger.record_failure(key, "no_warp", cleanup=True, attempt=frame.decision_id)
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


def test_a_dropped_timeout_then_a_clean_interruption_keeps_the_timeout_failure():
    """A prior dropped-generator timeout is durable; a later no-row interruption cannot retire
    it."""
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

    first = runner._perceive().frame
    builder.ledger.record_failure(key, "no_warp", cleanup=True, attempt=first.decision_id)
    runner._record_result(
        first,
        warp_id,
        ActionResult(
            status=ActionStatus.TIMED_OUT,
            error_code=ErrorCode.E_WAIT_TIMEOUT_FRAMES,
        ),
    )
    assert builder.ledger.failures(key) == 1
    assert builder.ledger.reason(key) == "no_warp"
    assert builder.ledger.entries[key].total == 1

    # The next attempt reaches no macro cleanup at all before the battle handoff.
    second = runner._perceive().frame
    runner._record_result(
        second,
        warp_id,
        ActionResult(
            status=ActionStatus.INTERRUPTED,
            error_code=ErrorCode.E_INTERRUPTED_SCENE,
            interrupted_scene="battle.message",
        ),
    )
    assert builder.ledger.failures(key) == 1
    assert builder.ledger.reason(key) == "no_warp"
    assert builder.ledger.entries[key].total == 1


@pytest.mark.parametrize(
    ("typed_progress", "failures", "reason"),
    [(False, 3, "no_warp"), (True, 2, "step_failed")],
)
def test_generator_local_cleanup_progress_never_resets_prior_failures(
    typed_progress, failures, reason,
):
    """Only the runner's typed progress decides; a macro's own ``progressed`` does not reset."""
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

    for _ in range(2):
        builder.ledger.record_failure(key, "step_failed")
    assert builder.ledger.failures(key) == 2
    assert builder.ledger.reason(key) == "step_failed"
    total = builder.ledger.entries[key].total

    frame = runner._perceive().frame
    builder.ledger.record_failure(
        key, "no_warp", progressed=True, cleanup=True, attempt=frame.decision_id,
    )
    assert builder.ledger.failures(key) == 2
    assert builder.ledger.reason(key) == "step_failed"
    runner._record_result(
        frame,
        warp_id,
        ActionResult(
            status=ActionStatus.TIMED_OUT,
            error_code=ErrorCode.E_WAIT_TIMEOUT_FRAMES,
            progressed=typed_progress,
        ),
    )

    assert builder.ledger.failures(key) == failures
    assert builder.ledger.reason(key) == reason
    assert builder.ledger.entries[key].total == total + (not typed_progress)


def test_a_real_mid_route_battle_interruption_keeps_prior_approach_failures():
    """Synthetic mid-route grass encounter through the normal executor/runner path (Refs #653).

    The player stands on a tall-grass tile adjacent to the grass patch, so the real
    ``field.walk_in_grass`` macro routes onto grass and the real ``Executor`` drops the macro
    mid-step when the encounter fires: the generator is closed in its awaiting phase (writing
    exactly one attempt-scoped ``no_warp`` cleanup row) and the runner records the typed
    ``E_INTERRUPTED_SCENE`` outcome.  Two genuine earlier failures on the same option key must
    survive the interruption, while the interruption itself adds no failure.
    """
    ledger = AttemptLedger()
    runner, source, goals = _runner(ledger=ledger)
    builder = runner.perceiver.builders.for_scene("field.free")
    assert isinstance(builder, FieldBuilder)
    state = source.snapshot.map
    # One connected tall-grass patch at (2, 9)-(3, 9); the player stands just south of it at
    # (2, 10) facing north, so the first macro step walks onto the grass.
    patches = {(2, 9), (3, 9)}
    blocks = list(state.grid.blocks)
    for x, y in patches:
        blocks[(y + 7) * (W + 14) + x + 7] = 3 | (3 << 12)
    grid = state.grid.model_copy(update={
        "blocks": tuple(blocks),
        "attributes": (*state.grid.attributes, (3, MB["MB_TALL_GRASS"])),
    })
    source.snapshot = source.snapshot.model_copy(update={
        "map": state.model_copy(update={
            "grid": grid, "warps": (), "objects": (), "strength_active": False,
        }),
    })
    options = builder.build(BuildContext(
        snapshot=source.snapshot, scene=FIELD
    )).options
    walk = next((o for o in options if o.id.startswith("grass:")), None)
    assert walk is not None, [o.id for o in options]

    # Two GENUINE earlier failures on the walk option (as the macro's failure path writes them).
    walk_key = ledger.key(
        walk.id,
        (state.identity.group, state.identity.number),
        capability_signature(source.snapshot),
    )
    for _ in range(2):
        ledger.record_failure(walk_key, "grass_walk_step_failed")
    assert ledger.failures(walk_key) == 2

    # The third attempt runs for real through the executor and is interrupted by the encounter
    # mid-route: the next observation after the first step claims the battle scene.
    taps: list[str] = []

    def tap(buttons, *_args, **_kwargs):
        taps.append(buttons)
        # The first step onto the tall-grass tile fires the encounter.
        source.scene = SceneResult(scene_id="battle.start", confidence=1)

    actor = SimpleNamespace(tap=tap, advance_frames=lambda _: None, release_all=lambda: None)
    executors = ExecutorRegistry()
    for spec in executor_specs(ledger=ledger):
        executors.register(spec)
    executor = Executor(
        actor, executors, VerifierRegistry(), perceiver=runner.perceiver,
        interrupt_requested=lambda: False,
    )
    runner.executor = executor

    frame = runner._perceive().frame
    assert frame.get(walk.id).chooseable
    result = executor.execute(frame, walk.id)
    assert result.status is ActionStatus.INTERRUPTED
    assert result.error_code is ErrorCode.E_INTERRUPTED_SCENE
    assert result.interrupted_scene == "battle.start"
    assert taps  # the macro really ran through the executor
    runner._record_result(frame, walk.id, result)

    # The interrupted attempt's own cleanup row was retired; the two genuine failures remain.
    assert ledger.failures(walk_key) == 2
    # The battle ends and control returns to the field: the option is still selectable with
    # 2/3 failures; one more genuine failure retires it (bounded recovery is not weakened).
    source.scene = FIELD
    assert runner._perceive().frame.get(walk.id).chooseable
    ledger.record_failure(walk_key, "grass_walk_step_failed")
    assert ledger.failures(walk_key) == 3
    assert ledger.hidden(walk_key)


def _seed_typed_failures(builder, source, frame, option_id, code):
    """Earlier typed evidence for the same option/approach, as two timeouts would leave it."""
    scope = field_failure_scope(source.snapshot, frame.goal_id, frame.goal_revision)
    assert scope is not None
    builder.ledger.observe_field_scope(scope)
    key = typed_action_key(source.snapshot, frame.get(option_id))
    for _ in range(2):
        builder.ledger.record_typed_outcome(
            scope, key, code, clear=False, window=64,
        )
    assert builder.ledger.repeated_failure(key) is code
    return key


def test_dropped_generator_after_a_completed_step_keeps_earlier_typed_failures():
    """A timeout after a completed step is not a success: earlier typed failures survive."""
    runner, source, _ = _runner()
    builder = runner.perceiver.builders.for_scene("field.free")
    assert isinstance(builder, FieldBuilder)
    frame = runner._perceive().frame
    option = frame.get(PUSH)
    key = _seed_typed_failures(
        builder, source, frame, PUSH, ErrorCode.E_WAIT_TIMEOUT_FRAMES,
    )
    ledger_key = builder.ledger.key(
        PUSH,
        (source.snapshot.map.identity.group, source.snapshot.map.identity.number),
        capability_signature(source.snapshot),
    )
    builder.ledger.record_failure(
        ledger_key, "no_warp", cleanup=True, attempt=frame.decision_id,
    )

    runner._record_result(
        frame,
        PUSH,
        ActionResult(
            status=ActionStatus.TIMED_OUT,
            error_code=ErrorCode.E_WAIT_TIMEOUT_FRAMES,
            progressed=True,
        ),
    )

    assert option.chooseable  # the pre-action option really was offered
    assert builder.ledger.repeated_failure(key) is ErrorCode.E_WAIT_TIMEOUT_FRAMES
    assert runner._perceive().frame.get(PUSH).facts["reason"] == "repeated_failure"


def test_dropped_generator_later_tap_interruption_keeps_earlier_typed_failures():
    """Control: a later-tap interruption also leaves earlier typed failures in place."""
    runner, source, _ = _runner()
    builder = runner.perceiver.builders.for_scene("field.free")
    assert isinstance(builder, FieldBuilder)
    frame = runner._perceive().frame
    key = _seed_typed_failures(
        builder, source, frame, PUSH, ErrorCode.E_WAIT_TIMEOUT_FRAMES,
    )
    ledger_key = builder.ledger.key(
        PUSH,
        (source.snapshot.map.identity.group, source.snapshot.map.identity.number),
        capability_signature(source.snapshot),
    )
    builder.ledger.record_failure(
        ledger_key, "no_warp", cleanup=True, attempt=frame.decision_id,
    )

    runner._record_result(
        frame,
        PUSH,
        ActionResult(
            status=ActionStatus.INTERRUPTED,
            error_code=ErrorCode.E_INTERRUPTED_SCENE,
            interrupted_scene="dialog.message",
        ),
    )

    assert builder.ledger.repeated_failure(key) is ErrorCode.E_WAIT_TIMEOUT_FRAMES
    assert runner._perceive().frame.get(PUSH).facts["reason"] == "repeated_failure"


def test_battle_interrupted_objective_warp_is_reoffered_before_its_earlier_failures():
    """A battle handoff re-offers the same objective warp while its state is unchanged.

    The earlier typed failures are genuine, but they describe a route the battle cut off, not a
    completed attempt.  The next field frame must keep the warp chooseable (and as the route step)
    without deleting that bounded evidence.
    """
    runner, source, _ = _runner()
    builder = runner.perceiver.builders.for_scene("field.free")
    assert isinstance(builder, FieldBuilder)
    warp_id = "warp:91:7:0"
    frame = runner._perceive().frame
    assert frame.get(warp_id).chooseable
    runner._record_result(
        frame,
        warp_id,
        ActionResult(
            status=ActionStatus.INTERRUPTED,
            error_code=ErrorCode.E_INTERRUPTED_SCENE,
            interrupted_scene="battle.message",
        ),
    )
    key = _seed_typed_failures(
        builder, source, frame, warp_id, ErrorCode.E_WAIT_TIMEOUT_FRAMES,
    )

    warp = runner._perceive().frame.get(warp_id)
    assert warp.chooseable
    assert warp.facts["battle_interrupted_retry"] is True
    assert warp.facts["next_route_step"] is True
    assert builder.ledger.repeated_failure(key) is ErrorCode.E_WAIT_TIMEOUT_FRAMES


@pytest.mark.parametrize("legality", [Legality.LEGAL, Legality.UNAVAILABLE])
def test_interrupted_approach_pin_reoffers_the_warp_over_a_planner_boulder_stage(legality):
    """The #653 live shape: after the battle the planner prefers a boulder stage.

    Navigation may leave the objective warp legal-but-not-serving (route focus) or unavailable
    with a restorable selection reason.  The unchanged state must put it back as the next step,
    not silently request the boulder again.
    """
    runner, _, _ = _runner()
    builder = runner.perceiver.builders.for_scene("field.free")
    assert isinstance(builder, FieldBuilder)
    warp_id = "warp:91:7:0"
    frame = runner._perceive().frame
    runner._record_result(
        frame,
        warp_id,
        ActionResult(
            status=ActionStatus.INTERRUPTED,
            error_code=ErrorCode.E_INTERRUPTED_SCENE,
            interrupted_scene="battle.message",
        ),
    )
    frame = runner._perceive().frame  # Notes the retry at the post-battle state.
    warp = frame.get(warp_id)
    boulder = frame.get(PUSH)
    warp_facts = {
        **warp.facts,
        "serves_goal": False,
        "route_relation": "off route",
        "route_step": False,
        "next_route_step": False,
        "selection_reason": "route_focus",
        "selection_suppressed": True,
        "reason": "filtered: route_focus",
    }
    boulder_facts = {
        **boulder.facts,
        "serves_goal": True,
        "route_relation": "next route step",
        "route_step": True,
        "next_route_step": True,
        "on_route": True,
    }
    options = builder._pin_interrupted_approach([
        warp.model_copy(update={"legality": legality, "facts": warp_facts}),
        boulder.model_copy(update={"facts": boulder_facts}),
    ])

    warp, boulder = options
    assert warp.chooseable
    assert warp.facts["battle_interrupted_retry"] is True
    assert warp.facts["next_route_step"] is True
    assert warp.facts["serves_goal"] is True
    assert "selection_reason" not in warp.facts
    assert not boulder.facts["next_route_step"]


@pytest.mark.parametrize("legality", [Legality.UNKNOWN, Legality.UNSUPPORTED])
def test_interrupted_approach_pin_does_not_promote_an_unproven_warp(legality):
    """#654 P1: the retry pin must NOT mint LEGAL for a warp it cannot prove.

    A warp whose legality is UNKNOWN (e.g. a closed/verification-pending door) has no proven
    path today; pinning it as the next LEGAL route step would hand the child a route into a
    dead end. UNSUPPORTED is the gated-move case and must likewise stay not-chooseable.
    Only a warp the planner can prove (LEGAL / CONDITIONAL / restorable UNAVAILABLE) is re-offered.
    """
    runner, _, _ = _runner()
    builder = runner.perceiver.builders.for_scene("field.free")
    assert isinstance(builder, FieldBuilder)
    warp_id = "warp:91:7:0"
    frame = runner._perceive().frame
    runner._record_result(
        frame,
        warp_id,
        ActionResult(
            status=ActionStatus.INTERRUPTED,
            error_code=ErrorCode.E_INTERRUPTED_SCENE,
            interrupted_scene="battle.message",
        ),
    )
    frame = runner._perceive().frame  # Notes the retry at the post-battle state.
    warp = frame.get(warp_id)
    boulder = frame.get(PUSH)
    warp_facts = {
        **warp.facts,
        "serves_goal": False,
        "route_relation": "off route",
        "route_step": False,
        "next_route_step": False,
        "selection_reason": "closed",
    }
    boulder_facts = {
        **boulder.facts,
        "serves_goal": True,
        "route_relation": "next route step",
        "route_step": True,
        "next_route_step": True,
        "on_route": True,
    }
    options = builder._pin_interrupted_approach([
        warp.model_copy(update={"legality": legality, "facts": warp_facts}),
        boulder.model_copy(update={"facts": boulder_facts}),
    ])

    warp, boulder = options
    assert not warp.chooseable
    assert warp.legality is legality
    # The pin neither mints a legal route step nor promotes the warp's legality; the boulder
    # stage is untouched and stays the next route step.
    assert boulder.facts["next_route_step"] is True


def test_battle_interrupted_warp_retry_names_a_moved_player_or_boulder():
    runner, source, _ = _runner()
    warp_id = "warp:91:7:0"
    frame = runner._perceive().frame
    runner._record_result(
        frame,
        warp_id,
        ActionResult(
            status=ActionStatus.INTERRUPTED,
            error_code=ErrorCode.E_INTERRUPTED_SCENE,
            interrupted_scene="battle.message",
        ),
    )
    runner._perceive()  # Battle ended: this is the post-battle field state.
    _place(source, (3, 10))
    moved_player = runner._perceive()
    assert moved_player.frame.get(warp_id).facts["battle_interrupted_blocked"] == (
        "player_moved"
    )
    assert moved_player.frame.context["interrupted_approach"] == {
        "option_id": warp_id,
        "reason": "player_moved",
    }

    _place(source, (2, 10))
    frame = runner._perceive().frame
    runner._record_result(
        frame,
        warp_id,
        ActionResult(
            status=ActionStatus.INTERRUPTED,
            error_code=ErrorCode.E_INTERRUPTED_SCENE,
            interrupted_scene="battle.message",
        ),
    )
    runner._perceive()  # Note the retry at the restored player tile first.
    _place(source, (2, 10), objects=(_object(1, 4, 9),))
    moved_boulder = runner._perceive()
    assert moved_boulder.frame.get(warp_id).facts["battle_interrupted_blocked"] == (
        "boulders_moved"
    )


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
