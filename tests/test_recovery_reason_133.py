"""Typed recovery reasons on bounded no-progress verdicts (issue #133).

Every recorded live failure that recovers or pauses must carry a typed ``recovery_reason`` in
the ``progress.stuck`` details, the escalation request and ``summary.stop_details``. The reason
names only the observed failure class (map cycle, no-effect action, emulator rejection, blocked
path); prerequisite or replacement suggestions stay with the supervising agent and no unknown
fact is ever recorded. Synthetic frames and stand-in executor only: no ROM, saves, network,
provider or wall clock.
"""

from types import SimpleNamespace

import pytest
from test_probe_primitives import snapshot

from pokegent.actions._exec.models import ActionResult
from pokegent.errors import ErrorCode
from pokegent.events import EventType, MemoryEventLog
from pokegent.loop import (
    RECOVERY_REASON_BLOCKED,
    RECOVERY_REASON_EMULATOR,
    RECOVERY_REASON_MAP_CYCLE,
    RECOVERY_REASON_NO_EFFECT,
    RECOVERY_REASON_UNKNOWN_SCENE,
    RECOVERY_REASON_UNSUPPORTED,
    EscalationAction,
    EscalationKind,
    PauseOnEscalation,
    RecordingEscalationSink,
    Runner,
    RunnerConfig,
    RunStatus,
)
from pokegent.options.models import ChoiceResult, DecisionFrame, Legality, Option, fingerprint
from pokegent.pipeline import Perception, PerceptionKind
from pokegent.state.scenes import SceneResult

SCENE = "field.free"
OPTION = "walk"


def _stuck_reasons(events):
    return [e.details.get("recovery_reason") for e in events.of_type(EventType.PROGRESS_STUCK)]


def _escalation_runner(events, sink):
    """Minimal Runner for a direct ``_escalate`` call: stand-in executor, no game inputs."""
    executor = SimpleNamespace(
        perceiver=True, last_emulator_frame=None, bind_perceiver=lambda _p: None,
        executors={}, actor=None,
        execute=lambda frame, option: ActionResult.rejected(
            ErrorCode.E_EMULATOR, "unused", option_id=option),
    )
    return Runner(
        decider=_AgentDecider(), executor=executor, events=events,
        perceiver=_Perceiver(), escalation=sink,
    )


# -- no-effect action: the attempt guard exhausts with a typed reason ---------


class _AgentDecider:
    supervisor_control = False
    external_control = False

    def __init__(self, choice=OPTION):
        self.choice = choice

    def decide(self, _frame):
        return ChoiceResult(option_id=self.choice, provider_id="agent", model_id="m1")


class _RejectingExecutor:
    perceiver = True
    last_emulator_frame = None
    executors = {}
    actor = None

    def bind_perceiver(self, _perceiver):
        pass

    def __init__(self, code):
        self.code = code
        self.calls = 0

    def execute(self, frame, option_id):
        self.calls += 1
        return ActionResult.rejected(
            self.code, f"synthetic {self.code.value}", option_id=option_id
        )


class _Perceiver:
    def __init__(self, *, scene=SCENE):
        self.seq = 0
        self.scene = scene

    def perceive(self, decision_id, *_args, **_kwargs):
        self.seq += 1
        snap = snapshot()
        frame = DecisionFrame(
            decision_id=str(decision_id), run_id="synthetic", snapshot_seq=self.seq,
            scene_id=self.scene, scene_confidence=1,
            state_fingerprint=fingerprint(self.scene, seq=snap.snapshot_seq),
            context={"map": "Pallet Town"},
            options=(Option(id=OPTION, label=OPTION, legality=Legality.LEGAL,
                            executor_ref="test.action"),),
        )
        return Perception(PerceptionKind.READY, snap,
                          SceneResult(scene_id=self.scene, confidence=1), frame)


def _run(executor, *, scene=SCENE, perceiver=None, max_steps=20, no_progress_limit=8):
    events = MemoryEventLog("synthetic")
    runner = Runner(
        decider=_AgentDecider(), executor=executor, events=events,
        perceiver=perceiver if perceiver is not None else _Perceiver(scene=scene),
        config=RunnerConfig(max_steps=max_steps, no_progress_limit=no_progress_limit),
    )


    return runner.run(), events


def test_no_effect_action_pauses_with_typed_recovery_reason():
    # Applied but never progresses: before this fix the stop details carried no recovery reason.
    executor = SimpleNamespace(
        perceiver=True, last_emulator_frame=None, bind_perceiver=lambda _p: None,
        executors={}, actor=None,
        execute=lambda frame, option: ActionResult(
            status="applied", option_id=option, progressed=False, verified_outcome=True),
    )
    summary, events = _run(executor, no_progress_limit=2)

    # Non-terminal verdict: the pause/escalation policy stays the existing one.
    assert summary.status is RunStatus.ESCALATED
    assert summary.verdict == "no_progress"
    assert summary.stop_details["recovery_reason"] == RECOVERY_REASON_NO_EFFECT
    assert _stuck_reasons(events) == [RECOVERY_REASON_NO_EFFECT]


def test_repeated_emulator_rejection_pauses_with_typed_recovery_reason():
    summary, events = _run(_RejectingExecutor(ErrorCode.E_EMULATOR))

    assert summary.status is RunStatus.SAFE_PAUSE
    assert summary.stop_details["error_code"] == ErrorCode.E_EMULATOR.value
    assert summary.stop_details["recovery_reason"] == RECOVERY_REASON_EMULATOR
    assert _stuck_reasons(events)[-1] == RECOVERY_REASON_EMULATOR


# -- map cycle: the verified loop guard reports the typed reason ------------


def test_verified_loop_guard_reports_map_cycle_recovery_reason():
    # The detector verdicts (decision_limit / option_loop / alternating_without_progress /
    # exit_cycle) are verified closed loops: the reported verdict names the map cycle.
    events = MemoryEventLog("synthetic")
    runner = _escalation_runner(events, PauseOnEscalation())
    frame = _Perceiver().perceive("d1").frame
    status = runner._report_no_progress("option_loop:options=2,sigs=2,returns=3,window=192",
                                        frame)

    assert status is not None
    stuck = events.of_type(EventType.PROGRESS_STUCK)
    assert stuck[-1].details["recovery_reason"] == RECOVERY_REASON_MAP_CYCLE
    assert runner._stop_reason_override[1]["recovery_reason"] == RECOVERY_REASON_MAP_CYCLE


# -- blocked path: scene escalations carry the typed reason -----------------


@pytest.mark.parametrize(
    ("kind", "scene", "code", "expected"),
    [
        (EscalationKind.NO_LEGAL_OPTION, SCENE, ErrorCode.E_NO_LEGAL_OPTION,
         RECOVERY_REASON_BLOCKED),
        (EscalationKind.UNKNOWN_SCENE, "scene.unknown", ErrorCode.E_SCENE_UNKNOWN,
         RECOVERY_REASON_UNKNOWN_SCENE),
        (EscalationKind.UNSUPPORTED_SCENE, "menu.unknown", ErrorCode.E_SCENE_UNSUPPORTED,
         RECOVERY_REASON_UNSUPPORTED),
        (EscalationKind.NO_LEGAL_OPTION, "menu.start", ErrorCode.E_NO_LEGAL_OPTION,
         "no_legal_option"),
    ],
)
def test_scene_escalation_details_carry_the_typed_recovery_reason(kind, scene, code, expected):
    # The stop path must recover-or-pause with a clear reason: the escalation the sink answers
    # names the failure class even when the sink says CONTINUE.
    events = MemoryEventLog("synthetic")
    sink = RecordingEscalationSink(EscalationAction.PAUSE)
    runner = _escalation_runner(events, sink)
    status = runner._escalate(kind, scene, code, {"scene": scene})

    # A plain (non-supervisor) decider escalates; the typed reason must be in the request the
    # sink answers regardless of the answer.
    assert status is RunStatus.ESCALATED
    assert sink.requests[0].details["recovery_reason"] == expected
