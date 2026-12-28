"""Typed recovery reasons on bounded no-progress verdicts (issue #133).

Every recorded live failure that recovers or pauses must carry a typed ``recovery_reason`` in
the ``progress.stuck`` details, the escalation request and ``summary.stop_details``. The reason
names only the observed failure class (the detector kind, or a map cycle only with two-map
evidence); prerequisite or replacement suggestions stay with the supervising agent and no
unknown fact is ever recorded. Synthetic frames and stand-in executor only: no ROM, saves,
network, provider or wall clock.
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_probe_primitives import snapshot

from pokegent.actions._exec.models import ActionResult
from pokegent.errors import ErrorCode
from pokegent.events import EventType, MemoryEventLog
from pokegent.loop import (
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
from pokegent.recovery import ProgressMonitor
from pokegent.state.scenes import SceneResult

SCENE = "field.free"
OPTION = "walk"


def _stuck_reasons(events):
    return [e.details.get("recovery_reason") for e in events.of_type(EventType.PROGRESS_STUCK)]


def _escalation_runner(events, sink):
    """Minimal Runner for a direct ``_report_no_progress`` call: no game inputs."""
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


class _CyclingDecider(_AgentDecider):
    """Pick a different option each time so the per-option attempt guard cannot fire."""

    def __init__(self, options):
        super().__init__()
        self.options = tuple(options)
        self.index = 0

    def decide(self, _frame):
        option_id = self.options[self.index % len(self.options)]
        self.index += 1
        return ChoiceResult(option_id=option_id, provider_id="agent", model_id="m1")


class _RejectingExecutor:
    perceiver = True
    last_emulator_frame = None
    executors = {}
    actor = None

    def bind_perceiver(self, _perceiver):
        pass

    def settle(self, _frames):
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
    def __init__(self, *, scene=SCENE, options=(OPTION,), kind=PerceptionKind.READY,
                 context=None):
        self.seq = 0
        self.scene = scene
        self.options = tuple(options)
        self.kind = kind
        self.context = dict(context or {})

    def perceive(self, decision_id, *_args, **_kwargs):
        self.seq += 1
        snap = snapshot()
        frame = DecisionFrame(
            decision_id=str(decision_id), run_id="synthetic", snapshot_seq=self.seq,
            scene_id=self.scene, scene_confidence=1,
            state_fingerprint=fingerprint(self.scene, seq=snap.snapshot_seq),
            context=self.context,
            options=tuple(
                Option(id=key, label=key, legality=Legality.LEGAL, executor_ref="test.action")
                for key in self.options
            ),
        )
        return Perception(self.kind, snap,
                          SceneResult(scene_id=self.scene, confidence=1), frame)


def _run(executor, *, scene=SCENE, perceiver=None, decider=None, sink=None,
         max_steps=20, no_progress_limit=8):
    events = MemoryEventLog("synthetic")
    runner = Runner(
        decider=decider if decider is not None else _AgentDecider(),
        executor=executor, events=events,
        perceiver=perceiver if perceiver is not None else _Perceiver(scene=scene),
        escalation=sink,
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
    assert summary.stop_details["recovery_reason"] == "no_effect_action"
    assert _stuck_reasons(events) == ["no_effect_action"]


def test_repeated_emulator_rejection_pauses_with_typed_recovery_reason():
    summary, events = _run(_RejectingExecutor(ErrorCode.E_EMULATOR))

    assert summary.status is RunStatus.SAFE_PAUSE
    assert summary.stop_details["error_code"] == ErrorCode.E_EMULATOR.value
    assert summary.stop_details["recovery_reason"] == "emulator_failure"
    assert _stuck_reasons(events)[-1] == "emulator_failure"


# -- loop detectors: map cycle only with two-map evidence -------------------


def _option_loop(map_keys):
    """Feed a real closed option loop whose observed maps are ``map_keys``."""
    monitor = ProgressMonitor(8, now=0.0, loop_window=4, loop_min_cycles=2)
    for index in range(8):
        signature = "SA" if index % 2 == 0 else "SB"
        monitor.observe(signature, now=float(index), iteration=index,
                        map_key=map_keys[index % len(map_keys)])
        monitor.note_decision(
            verified=True, option_id="walk:a" if index % 2 == 0 else "walk:b")
    reason = monitor.loop_reason()
    assert reason is not None and reason.startswith("option_loop:")
    return monitor, reason


@pytest.mark.parametrize(
    ("map_keys", "expected"),
    [
        (((0, 0),), "option_loop"),
        (((0, 0), (0, 1)), "map_cycle"),
    ],
)
def test_option_loop_is_map_cycle_only_with_two_map_evidence(map_keys, expected):
    # A menu or repeated option on one map is an option loop, not a map cycle. The same
    # detector verdict over two exact maps is a map cycle.
    monitor, reason = _option_loop(map_keys)
    events = MemoryEventLog("synthetic")
    runner = _escalation_runner(events, PauseOnEscalation())
    runner._progress = monitor
    frame = _Perceiver().perceive("d1").frame
    status = runner._report_no_progress(reason, frame)

    assert status is not None
    stuck = events.of_type(EventType.PROGRESS_STUCK)
    assert stuck[-1].details["recovery_reason"] == expected
    assert runner._stop_reason_override[1]["recovery_reason"] == expected


def _option_loop_with_maps(map_keys):
    """Feed a closed option loop with one explicit observed map identity per decision."""
    monitor = ProgressMonitor(8, now=0.0, loop_window=4, loop_min_cycles=2)
    for index, map_key in enumerate(map_keys):
        signature = "SA" if index % 2 == 0 else "SB"
        monitor.observe(signature, now=float(index), iteration=index, map_key=map_key)
        monitor.note_decision(
            verified=True, option_id="walk:a" if index % 2 == 0 else "walk:b")
    reason = monitor.loop_reason()
    assert reason is not None and reason.startswith("option_loop:")
    return monitor, reason


@pytest.mark.parametrize(
    ("map_keys", "expected"),
    [
        # One-way A -> B, then a long B-only option loop: two identities, never a return.
        (((0, 0), (0, 0), (0, 1), (0, 1), (0, 1), (0, 1), (0, 1), (0, 1)),
         "option_loop"),
        # An observed departure to B and a verified return to A is a real map cycle.
        (((0, 0), (0, 0), (0, 1), (0, 1), (0, 0), (0, 0), (0, 1), (0, 1)),
         "map_cycle"),
        # Unknown identities split the evidence instead of bridging a cycle proof.
        (((0, 0), None, (0, 1), None, (0, 0), None, (0, 1), None),
         "option_loop"),
    ],
)
def test_option_loop_map_cycle_requires_a_verified_return(map_keys, expected):
    monitor, reason = _option_loop_with_maps(map_keys)
    events = MemoryEventLog("synthetic")
    runner = _escalation_runner(events, PauseOnEscalation())
    runner._progress = monitor
    frame = _Perceiver().perceive("d1").frame
    status = runner._report_no_progress(reason, frame)

    assert status is not None
    stuck = events.of_type(EventType.PROGRESS_STUCK)
    assert stuck[-1].details["recovery_reason"] == expected
    assert runner._stop_reason_override[1]["recovery_reason"] == expected


def test_stale_map_excursion_then_current_single_map_loop_is_not_map_cycle():
    # An old A -> B -> A excursion in the full interval must not name the CURRENT failure
    # map_cycle when the recurrence band that proves the option loop never leaves A.
    map_keys = ((0, 0), (0, 0), (0, 1), (0, 1),
                (0, 0), (0, 0), (0, 0), (0, 0))
    monitor, reason = _option_loop_with_maps(map_keys)
    assert monitor.map_cycle_proven(reason) is False

    events = MemoryEventLog("synthetic")
    runner = _escalation_runner(events, PauseOnEscalation())
    runner._progress = monitor
    frame = _Perceiver().perceive("d1").frame
    status = runner._report_no_progress(reason, frame)

    assert status is not None
    stuck = events.of_type(EventType.PROGRESS_STUCK)
    assert stuck[-1].details["recovery_reason"] == "option_loop"
    assert runner._stop_reason_override[1]["recovery_reason"] == "option_loop"


# -- generic decision exhaustion and the hybrid window are not map cycles ---


def test_real_decision_exhaustion_names_decision_limit_not_map_cycle():
    options = ("walk:a", "walk:b", "walk:c")
    executor = SimpleNamespace(
        perceiver=True, last_emulator_frame=None, bind_perceiver=lambda _p: None,
        executors={}, actor=None,
        execute=lambda frame, option: ActionResult(
            status="applied", option_id=option, progressed=False, verified_outcome=True),
    )
    summary, events = _run(
        executor,
        perceiver=_Perceiver(options=options),
        decider=_CyclingDecider(options),
        no_progress_limit=2,
    )

    assert summary.status is RunStatus.ESCALATED
    assert summary.stop_details["reason"].startswith("decision_limit:")
    assert summary.stop_details["recovery_reason"] == "decision_limit"
    assert _stuck_reasons(events) == ["decision_limit"]


def test_hybrid_recovery_exhaustion_names_the_observed_window():
    events = MemoryEventLog("synthetic")
    runner = Runner(
        decider=_AgentDecider(), executor=_RejectingExecutor(ErrorCode.E_EMULATOR),
        events=events, perceiver=_Perceiver(),
        config=RunnerConfig(max_steps=5, no_progress_limit=2),
    )
    runner._hybrid_no_progress_active = True
    runner._hybrid_recovery_decisions = runner.config.no_progress_limit

    summary = runner.run()

    assert summary.status is RunStatus.SAFE_PAUSE
    assert summary.stop_details["reason"] == "agent recovery window exhausted"
    assert summary.stop_details["recovery_reason"] == "recovery_window_exhausted"
    assert _stuck_reasons(events) == ["recovery_window_exhausted"]


# -- scene escalations: the kind, not the scene prefix, names the reason -----


@pytest.mark.parametrize(
    ("kind", "scene", "code", "expected"),
    [
        (EscalationKind.NO_BUILDER, SCENE, ErrorCode.E_NO_BUILDER,
         "no_builder"),
        (EscalationKind.OBJECTIVE_REVIEW, SCENE, None,
         "objective_review"),
        (EscalationKind.NO_LEGAL_OPTION, SCENE, ErrorCode.E_NO_LEGAL_OPTION,
         "no_legal_option"),
        (EscalationKind.UNKNOWN_SCENE, "scene.unknown", ErrorCode.E_SCENE_UNKNOWN,
         "scene_unknown"),
        (EscalationKind.UNSUPPORTED_SCENE, "menu.unknown", ErrorCode.E_SCENE_UNSUPPORTED,
         "prompt_unsupported"),
        (EscalationKind.NO_LEGAL_OPTION, "menu.start", ErrorCode.E_NO_LEGAL_OPTION,
         "no_legal_option"),
        (EscalationKind.SNAPSHOT_INVALID, SCENE, None, "unknown"),
        (EscalationKind.DECIDER_FAILED, SCENE, None, "unknown"),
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


def test_field_no_options_is_blocked_path_only_with_route_evidence():
    # A field frame is not a navigation blocked path by prefix alone: only the builder's
    # observed blocked_route makes it one; otherwise it stays the ordinary no-options verdict.
    for context, expected in (
        ({"blocked_route": "synthetic blocked route"}, "blocked_path"),
        ({}, "no_legal_option"),
    ):
        sink = RecordingEscalationSink(EscalationAction.PAUSE)
        executor = _RejectingExecutor(ErrorCode.E_EMULATOR)
        summary, _ = _run(
            executor,
            perceiver=_Perceiver(options=(), kind=PerceptionKind.NO_OPTIONS, context=context),
            sink=sink,
            max_steps=4,
            no_progress_limit=2,
        )
        assert summary.status is RunStatus.ESCALATED
        assert sink.requests[0].details["recovery_reason"] == expected


def test_menu_scenes_have_their_own_no_progress_budget():
    # A single party-menu errand costs several decisions before it can change the state
    # (live-1170 05:31:23Z: open_start .. give, cancel x3 -> decision_limit:8, issue #1003).
    # Menu scenes therefore leave the field budget alone and have their own bound.
    options = tuple(f"party:row{i}" for i in range(20))
    executor = SimpleNamespace(
        perceiver=True, last_emulator_frame=None, bind_perceiver=lambda _p: None,
        executors={}, actor=None,
        execute=lambda frame, option: ActionResult(
            status="applied", option_id=option, progressed=False, verified_outcome=True),
    )
    summary, events = _run(
        executor,
        scene="party.list",
        perceiver=_Perceiver(scene="party.list", options=options),
        decider=_CyclingDecider(options),
        max_steps=40,
        no_progress_limit=2,
    )

    assert summary.status is RunStatus.ESCALATED
    assert summary.stop_details["reason"].startswith("menu_decision_limit:")
    assert summary.stop_details["recovery_reason"] == "decision_limit"


class _MenuResetPerceiver(_Perceiver):
    """Menu frames whose RAM snapshot gains flag 7 after `progress_at` perceivies."""

    def __init__(self, *, progress_at, **kw):
        super().__init__(**kw)
        self.progress_at = progress_at

    def perceive(self, decision_id, *args, **kwargs):
        perception = super().perceive(decision_id, *args, **kwargs)
        if self.seq > self.progress_at:
            return replace(perception, snapshot=snapshot(flag=True))
        return perception


def test_runner_menu_budget_resets_on_observed_ram_progress():
    # Sixteen menu decisions would trip the menu budget; a RAM-observed state change
    # (flag 7 set) resets it, so the run stops only after a fresh 16 menu decisions.
    options = tuple(f"party:row{i}" for i in range(40))
    executor = SimpleNamespace(
        perceiver=True, last_emulator_frame=None, bind_perceiver=lambda _p: None,
        executors={}, actor=None,
        execute=lambda frame, option: ActionResult(
            status="applied", option_id=option, progressed=False, verified_outcome=True),
    )
    summary, events = _run(
        executor,
        scene="party.list",
        perceiver=_MenuResetPerceiver(progress_at=10, scene="party.list", options=options),
        decider=_CyclingDecider(options),
        max_steps=60,
        no_progress_limit=2,
    )

    assert summary.status is RunStatus.ESCALATED
    assert summary.stop_details["reason"].startswith("menu_decision_limit:")
    assert summary.iterations > 16
