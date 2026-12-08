"""A repeated permanent registry/emulator rejection pauses with a stable, code-naming reason.

Issue #133 slice: ``E_UNKNOWN_EXECUTOR_REF`` / ``E_BAD_ARGS`` / ``E_UNKNOWN_POSTCONDITION`` /
``E_EMULATOR`` rejections on the same (scene, option, fingerprint) are structural, not transient.
Before this fix they were counted only by the generic attempt guard, whose stop reason never names
the failure code, and a CONTINUE sink could churn the run to ``max_steps``. These tests use the
real Runner with synthetic frames and a fake executor that returns the rejection directly; they
never touch a provider, network, emulator or wall clock, and the assertions pin only fixed
tokens (error codes, option ids) in public output.
"""

import pytest
from test_probe_primitives import snapshot

from pokegent.actions._exec.models import ActionResult
from pokegent.errors import ErrorCode
from pokegent.events import EventType, MemoryEventLog
from pokegent.loop import (
    EscalationAction,
    EscalationResponse,
    PauseOnEscalation,
    RecordingEscalationSink,
    Runner,
    RunnerConfig,
    RunStatus,
    stop_message,
)
from pokegent.options.models import ChoiceResult, DecisionFrame, Legality, Option, fingerprint
from pokegent.pipeline import Perception, PerceptionKind
from pokegent.state.scenes import SceneResult

SCENE = "field.free"
OPTION = "walk"
PERMANENT_CODES = (
    ErrorCode.E_UNKNOWN_EXECUTOR_REF,
    ErrorCode.E_BAD_ARGS,
    ErrorCode.E_UNKNOWN_POSTCONDITION,
    ErrorCode.E_EMULATOR,
)


class _AgentDecider:
    supervisor_control = False
    external_control = False

    def __init__(self, choice=OPTION):
        self.choice = choice

    def decide(self, _frame):
        return ChoiceResult(option_id=self.choice, provider_id="agent", model_id="m1")


class _RejectingExecutor:
    """Executor stand-in: every call is rejected with the same permanent code, no input."""

    actor = None
    last_emulator_frame = None
    perceiver = True
    executors = {}

    def __init__(self, code):
        self.code = code
        self.calls = 0

    def execute(self, frame, option_id):
        self.calls += 1
        return ActionResult.rejected(
            self.code, f"synthetic {self.code.value}", option_id=option_id
        )


class _Perceiver:
    """Stable, tracked scene with one constant fingerprint: the attempt keys never change."""

    def __init__(self):
        self.seq = 0

    def perceive(self, decision_id, *_args, **_kwargs):
        self.seq += 1
        snap = snapshot()
        frame = DecisionFrame(
            decision_id=str(decision_id),
            run_id="synthetic",
            snapshot_seq=self.seq,
            scene_id=SCENE,
            scene_confidence=1,
            state_fingerprint=fingerprint(SCENE, seq=snap.snapshot_seq),
            options=(Option(id=OPTION, label=OPTION, legality=Legality.LEGAL,
                            executor_ref="test.action"),),
        )
        return Perception(
            PerceptionKind.READY, snap, SceneResult(scene_id=SCENE, confidence=1), frame
        )


def _run(code, *, sink=None, max_steps=20, no_progress_limit=8):
    events = MemoryEventLog("synthetic")
    executor = _RejectingExecutor(code)
    runner = Runner(
        decider=_AgentDecider(),
        executor=executor,
        events=events,
        perceiver=_Perceiver(),
        escalation=sink if sink is not None else PauseOnEscalation(),
        config=RunnerConfig(max_steps=max_steps, no_progress_limit=no_progress_limit),
    )
    return runner.run(), events, executor


# -- positive contract: the pause names the real failure code -------------------------------------


@pytest.mark.parametrize("code", PERMANENT_CODES)
def test_permanent_rejection_pauses_with_the_failure_code_in_stop_details(code):
    summary, events, executor = _run(code)

    # Terminal recovery limit: SAFE_PAUSE regardless of the sink's answer.
    assert summary.status is RunStatus.SAFE_PAUSE
    assert summary.verdict == "no_progress"
    # Three repeats bound the run well before the generic attempt guard (limit 8) or max_steps.
    assert executor.calls == 3
    assert summary.stop_details["error_code"] == code.value
    assert summary.stop_details["option_id"] == OPTION
    assert summary.stop_details["repeats"] == 3
    assert code.value in stop_message(summary.stop_reason, summary.stop_details)
    assert "walk" in stop_message(summary.stop_reason, summary.stop_details)


@pytest.mark.parametrize("code", PERMANENT_CODES)
def test_permanent_rejection_escalation_request_carries_the_failure_code(code):
    sink = RecordingEscalationSink()
    _run(code, sink=sink)

    requests = [r for r in sink.requests]
    assert len(requests) == 1
    assert requests[0].error_code is code
    assert requests[0].details["error_code"] == code.value


@pytest.mark.parametrize("code", PERMANENT_CODES)
def test_permanent_rejection_stuck_event_names_the_code(code):
    _summary, events, _executor = _run(code)

    stuck = events.of_type(EventType.PROGRESS_STUCK)
    assert stuck, "the permanent rejection must surface a progress.stuck verdict"
    assert stuck[-1].outcome == "rejected_choice"
    assert stuck[-1].details["error_code"] == code.value


def test_public_stop_output_leaks_no_executor_detail():
    secret = "executor 'battle.move' is not registered at /private/rom/path.srs"
    events = MemoryEventLog("synthetic")
    executor = _RejectingExecutor(ErrorCode.E_UNKNOWN_EXECUTOR_REF)
    original = executor.execute

    def leaky(frame, option_id):
        result = original(frame, option_id)
        return result.model_copy(update={"reason": secret, "failure_reason": secret})

    executor.execute = leaky
    runner = Runner(
        decider=_AgentDecider(), executor=executor, events=events,
        perceiver=_Perceiver(), config=RunnerConfig(max_steps=20),
    )
    summary = runner.run()

    public = repr(summary.stop_details) + stop_message(summary.stop_reason, summary.stop_details)
    assert secret not in public and "/private/rom" not in public
    assert summary.stop_details["error_code"] == ErrorCode.E_UNKNOWN_EXECUTOR_REF.value


# -- CONTINUE sink: the verdict is a hard recovery limit, not churn --------------------------------


@pytest.mark.parametrize("code", PERMANENT_CODES)
def test_continue_sink_cannot_churn_past_the_permanent_rejection(code):
    class ContinueSink:
        def __init__(self):
            self.requests = []

        def escalate(self, request):
            self.requests.append(request)
            return EscalationResponse(EscalationAction.CONTINUE, "continue")

    sink = ContinueSink()
    summary, _events, executor = _run(code, sink=sink, max_steps=20)

    # Before the fix this churned to max_steps with generic E_NO_PROGRESS requests only.
    assert summary.status is RunStatus.SAFE_PAUSE
    assert executor.calls == 3
    assert len(sink.requests) == 1
    assert sink.requests[0].error_code is code


# -- negative controls: existing typed handling must not change ------------------------------------


def test_stale_code_keeps_its_untyped_three_repeat_stop():
    # STALE_CODES stay retryable-by-design: the 3-repeat stop exists but keeps its
    # generic E_NO_PROGRESS shape (no error_code added) - unchanged behavior.
    summary, _events, executor = _run(ErrorCode.E_SCENE_BUSY)

    assert summary.status is RunStatus.ESCALATED  # non-terminal: sink still answers
    assert executor.calls == 3
    assert summary.stop_details == {
        "reason": f"repeated action without progress: {OPTION} (3 repeats)",
        "option_id": OPTION,
        "repeats": 3,
        "agent_frames": 3,
    }
    assert "error_code" not in summary.stop_details


def test_transient_unknown_code_falls_through_to_the_generic_attempt_guard():
    # A REJECTED code outside both sets (here E_NOT_CHOOSEABLE) keeps the old path:
    # no_progress_limit=2 inside no_progress_window, generic E_NO_PROGRESS verdict.
    summary, _events, executor = _run(
        ErrorCode.E_NOT_CHOOSEABLE, max_steps=20, no_progress_limit=2
    )

    assert summary.status is RunStatus.ESCALATED
    assert executor.calls == 2
    assert summary.stop_details["reason"] == (
        f"repeated action without progress: {OPTION} (2 repeats)"
    )
    assert "error_code" not in summary.stop_details


def test_postcondition_code_keeps_its_own_counter():
    # E_POSTCONDITION_NOT_MET is handled by its dedicated guard, not the permanent set.
    summary, _events, executor = _run(ErrorCode.E_POSTCONDITION_NOT_MET, no_progress_limit=8)

    assert summary.status is RunStatus.ESCALATED
    # The dedicated counter (limit no_progress_limit) fires, before the attempt guard could.
    assert executor.calls == 8
    assert "error_code" not in summary.stop_details


def test_applied_action_after_rejections_rearms_the_permanent_counter():
    # Two permanent rejections, then an applied action (progress), then more rejections:
    # the permanent counter must have been cleared by the APPLIED result, so the run
    # stays bounded (the generic attempt guard stops it at 8 in-window repeats, the
    # same bound main shows) - and once the permanent guard exists, its typed 3-repeat
    # verdict fires first with the real code.
    events = MemoryEventLog("synthetic")

    class FlakyExecutor(_RejectingExecutor):
        def __init__(self):
            super().__init__(ErrorCode.E_BAD_ARGS)
            self.applied_at = 3

        def execute(self, frame, option_id):
            if self.calls + 1 == self.applied_at:
                self.calls += 1
                return ActionResult(status="applied", option_id=option_id, progressed=True,
                                    verified_outcome=True)
            return super().execute(frame, option_id)

    executor = FlakyExecutor()
    runner = Runner(
        decider=_AgentDecider(), executor=executor, events=events,
        perceiver=_Perceiver(), config=RunnerConfig(max_steps=20),
    )
    summary = runner.run()

    # Typed verdict fires at the 3rd post-apply rejection: 2 rejects + apply + 3 rejects.
    assert summary.status is RunStatus.SAFE_PAUSE
    assert executor.calls == 6
    assert summary.stop_details["error_code"] == ErrorCode.E_BAD_ARGS.value
