"""Router loop (spec 5.4), dependency-injected. No agent, no model, no randomness.

One iteration = perceive -> classify -> (wait | diagnose+escalate | decide) -> execute -> record.

* invalid snapshot       SAFE_PAUSE event, bounded settle-and-reread, never an input;
* busy scene             bounded wait through the executor; a wait that never ends escalates;
* unknown / unsupported  diagnostics event, NO input, escalation event (after bounded settle
                         retries for "unknown", which may be a transition frame);
* no chooseable option   bounded settle, then escalation;
* exactly one option     executed without calling the decider (``decision.forced``);
* otherwise              decider called; the answer is validated against the frame (id in the
                         chooseable set, decision id current) before anything is executed;
* execution              always through the re-validating executor; the outcome feeds the
                         progress counters, the coverage report and the event log.

Safety nets that bound every loop: ``max_steps``, ``deadline_s``, the ``no_progress`` counter
keyed by (scene, option, state fingerprint), the busy-streak limit, and the invalid-choice limit.
agent plugs in later behind :class:`EscalationSink`; the runner never calls it on the button path
except through that interface at an escalation point.

Objectives (M3.2, contracts v1.3). With an :class:`~pokegent.goals.source.ObjectiveSession` the
goal is dynamic: the session reads the objective file at the start of every iteration (a bad file
keeps the last valid objective and becomes a ``runtime.degraded`` warning), the tracker evaluates
probes on every perception. A finished objective never starts a new free-roaming decision
(``field.free``): ``on_objective_done`` is ``hold`` (default, stay alive without input and poll
the file), ``pause`` (stop with ``WAITING_OBJECTIVE``) or ``continue`` (clear the completed
revision and keep playing in this run).
"""

from __future__ import annotations

import logging
import re
import sys
import threading
import time
import traceback
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Protocol

from pokegent.actions._exec.executor import Executor, drain_battle_log
from pokegent.actions._exec.models import ActionResult, ActionStatus
from pokegent.actions._exec.observation import (
    ObservationTooLarge,
    StuckObservation,
    observation_from_frame,
    write_observation,
)
from pokegent.actions._exec.registry import runs_itself
from pokegent.actions.battle.state import BattleEpisode
from pokegent.actions.field import bike
from pokegent.actions.field.builder import ENTER_WARP, FieldBuilder
from pokegent.actions.menu.system_flow.evidence_endgame import null_save_reset
from pokegent.errors import ErrorCode
from pokegent.events import EventSink, EventType, battle_raw_details
from pokegent.frozen import freeze
from pokegent.games.gen3.firered.reader.schemas import StateSnapshot
from pokegent.goals.source import ObjectiveSession, is_objective_rejection
from pokegent.history import DEFAULT_KEEP, MAX_KEEP, DecisionHistory
from pokegent.options.diagnostics import bounded_pause_reasons
from pokegent.options.ineffective import sink_ineffective
from pokegent.options.models import (
    AgentHandoffTimeout,
    ChoiceResult,
    Decider,
    DeciderTimeout,
    DecisionFrame,
    Legality,
    PayloadLeakError,
    RejectedChoiceLimit,
    StaleDecision,
    check_choice,
    to_system_one_payload,
    without_leaks,
)
from pokegent.options.registry import (
    BuilderRegistry,
    option_target_key,
    relevant_state_signature,
)
from pokegent.pipeline import (
    Perceiver,
    Perception,
    PerceptionKind,
    SnapshotSource,
    is_transient_invalid,
)
from pokegent.recovery import (
    ProgressMonitor,
    ineffective_eligible,
    ineffective_option_eligible,
    semantic_progress_signature,
)
from pokegent.state.catalog import SceneCatalog
from pokegent.state.scenes import (
    ConfirmPolicy,
    DetectorRegistry,
    SceneCoverageReport,
    SceneResult,
    readable,
)

#: Rejections that mean "the world moved on since the decision" (coverage counter ``stale``).
STALE_CODES = frozenset(
    {
        ErrorCode.E_STALE_SNAPSHOT,
        ErrorCode.E_SCENE_CHANGED,
        ErrorCode.E_FINGERPRINT_CHANGED,
        ErrorCode.E_OPTION_GONE,
        ErrorCode.E_OPTION_CHANGED,
        ErrorCode.E_SCENE_BUSY,
    }
)

#: Rejections that mean "this choice can never work as offered" (issue #133): the executor or
#: postcondition registry does not know the option, its arguments are structurally invalid, or
#: the actor itself failed. ``PERMANENT_REJECTED_LIMIT`` repeats on the same
#: (scene, option, code, target, arguments) within one objective/map scope stop the run with
#: the real failure code in the stop reason and escalation - not the generic no-progress churn.
#: Deliberately excludes STALE_CODES (transient by design, their own counter and semantics)
#: and E_POSTCONDITION_NOT_MET (its own counter) and execution-phase codes that may follow
#: real input.
PERMANENT_REJECTED_CODES = frozenset(
    {
        ErrorCode.E_UNKNOWN_EXECUTOR_REF,
        ErrorCode.E_BAD_ARGS,
        ErrorCode.E_UNKNOWN_POSTCONDITION,
        ErrorCode.E_EMULATOR,
    }
)

#: How many identical permanent rejections on one scoped key end the run. A repeated structural
#: failure is a hard recovery limit: even a CONTINUE-answering sink may not churn it (mirrors
#: the second-exhausted-window rule); the terminal policy is the existing SAFE_PAUSE one.
PERMANENT_REJECTED_LIMIT = 3

#: Typed recovery reasons for no-progress verdicts (issue #133). Every bounded recovery stop or
#: pause names one of these reasons in the ``progress.stuck`` details, the escalation request and
#: ``summary.stop_details`` (key ``recovery_reason``). A typed reason states only what the run
#: actually observed; prerequisite or replacement suggestions stay with the supervising agent.
RECOVERY_REASON_NO_EFFECT = "no_effect_action"
RECOVERY_REASON_BLOCKED = "blocked_path"
RECOVERY_REASON_MAP_CYCLE = "map_cycle"
RECOVERY_REASON_EMULATOR = "emulator_failure"
RECOVERY_REASON_UNKNOWN_SCENE = "scene_unknown"
RECOVERY_REASON_UNSUPPORTED = "prompt_unsupported"
RECOVERY_REASON_DECISION_LIMIT = "decision_limit"
RECOVERY_REASON_OPTION_LOOP = "option_loop"
RECOVERY_REASON_ALTERNATING = "alternating_without_progress"
RECOVERY_REASON_EXIT_CYCLE = "exit_cycle"
RECOVERY_REASON_RECOVERY_EXHAUSTED = "recovery_window_exhausted"
RECOVERY_REASON_NO_BUILDER = "no_builder"
RECOVERY_REASON_OBJECTIVE_REVIEW = "objective_review"
RECOVERY_REASON_UNKNOWN = "unknown"


def _blocked_path_reason(kind: EscalationKind, details: Mapping) -> str:
    """Typed recovery reason for an escalation: an explicit observation wins, then the kind."""
    explicit = details.get("recovery_reason")
    if isinstance(explicit, str) and explicit:
        return explicit
    if kind is EscalationKind.NO_PROGRESS:
        # The no-progress detectors already name their verified class in details; anything
        # reaching the escalation without one is an unproductive action.
        return RECOVERY_REASON_NO_EFFECT
    if kind is EscalationKind.BUSY_STUCK:
        return "scene_busy_stuck"
    if kind is EscalationKind.UNKNOWN_SCENE:
        return RECOVERY_REASON_UNKNOWN_SCENE
    if kind is EscalationKind.UNSUPPORTED_SCENE or kind is EscalationKind.ESCALATE_SCENE:
        return RECOVERY_REASON_UNSUPPORTED
    if kind is EscalationKind.NO_BUILDER:
        return RECOVERY_REASON_NO_BUILDER
    if kind is EscalationKind.NO_LEGAL_OPTION:
        return "no_legal_option"
    if kind is EscalationKind.OBJECTIVE_REVIEW:
        return RECOVERY_REASON_OBJECTIVE_REVIEW
    return RECOVERY_REASON_UNKNOWN


def _executor_args_key(option) -> tuple:
    """Hashable identity of an option's executor arguments for the permanent rejection key.

    ``E_BAD_ARGS`` is about THIS call shape: a different argument set is a different attempt,
    not a continuation of the previous one. Only plain JSON-ish values reach this key.
    """
    args = getattr(option, "executor_args", None) or {}
    return tuple(sorted((str(k), repr(v)) for k, v in dict(args).items()))


def stop_message(reason: str, details: Mapping[str, Any]) -> str:
    """Render the single operator-facing INFO line emitted at the end of every run."""
    if reason == "max_steps":
        return f"stopped: max_steps reached ({details['max_steps']})"
    if reason == "objective_satisfied":
        return f"stopped: objective satisfied ({details['objective_id']})"
    if reason == "interrupted":
        return "stopped: interrupted"
    if reason == "error":
        return f"stopped: error {details['status']}"
    if reason == "deadline":
        return "stopped: deadline reached"
    if reason == "no_progress":
        return f"stopped: no progress ({details['reason']})"
    if reason == "provider_configuration":
        return f"stopped: provider configuration requires owner review: {details['error']}"
    if reason == "escalated":
        reasons = details.get("reasons")
        if (
            isinstance(reasons, (list, tuple))
            and reasons
            and all(isinstance(item, str) for item in reasons)
        ):
            return f"stopped: escalated ({details['kind']}: {'; '.join(reasons)})"
        return f"stopped: escalated ({details['kind']})"
    return f"stopped: {reason}"


# -- escalation (agent plugs in here later) -------------------------------------------------------

#: Realtime decision idle: how long the game must stay unchanged before a frame is offered.
DECISION_SETTLE_S = 0.3
#: Unsettled frames in a row before freezing anyway. They cost no decider call, so they get their
#: own budget: counted like stale answers they froze about ten times as often.
DECISION_UNSETTLED_LIMIT = 10


class _Unsettled(StaleDecision):
    """The frame changed before it was offered to the decider."""


class EscalationKind(str, Enum):
    UNKNOWN_SCENE = "unknown_scene"
    UNSUPPORTED_SCENE = "unsupported_scene"
    ESCALATE_SCENE = "escalate_scene"  # catalog row whose only answer is escalation
    NO_BUILDER = "no_builder"
    NO_LEGAL_OPTION = "no_legal_option"
    OBJECTIVE_REVIEW = "objective_review"
    NO_PROGRESS = "no_progress"
    BUSY_STUCK = "busy_stuck"
    DECIDER_FAILED = "decider_failed"
    SNAPSHOT_INVALID = "snapshot_invalid"


#: escalations that mean "the system cannot act in this scene" (what the scene budget counts)
_CANNOT_ACT_KINDS = frozenset(
    {
        EscalationKind.UNKNOWN_SCENE,
        EscalationKind.UNSUPPORTED_SCENE,
        EscalationKind.ESCALATE_SCENE,
        EscalationKind.NO_BUILDER,
        EscalationKind.NO_LEGAL_OPTION,
    }
)


#: Busy waits (two game seconds each) after which the open mode asks the agent. Long enough for a
#: scene that plays by itself; after a button on such a screen the next look comes sooner.
HAND_OVER_AFTER, HAND_OVER_AGAIN = 60, 5
HAND_OVER_FRAMES = 30
#: no agent to take the buttons, or no readable game
_STILL_STOPS = frozenset({
    ErrorCode.E_DECIDER_FAILED, ErrorCode.E_DECIDER_TIMEOUT, ErrorCode.E_SNAPSHOT_INVALID,
})


class EscalationAction(str, Enum):
    CONTINUE = "continue"  # the sink did what it could; re-perceive and go on
    PAUSE = "pause"  # stop the loop in a safe state (the supervisor resumes it)
    STOP = "stop"


@dataclass(frozen=True)
class EscalationRequest:
    kind: EscalationKind
    scene_id: str | None
    step: int
    error_code: ErrorCode | None = None
    details: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EscalationResponse:
    action: EscalationAction
    note: str = ""


class EscalationSink(Protocol):
    """Receives structured escalation requests. It must not press buttons or write the emulator."""

    def escalate(self, request: EscalationRequest) -> EscalationResponse: ...


class PauseOnEscalation:
    """Default sink: record nothing and pause at an escalation point."""

    def escalate(self, request: EscalationRequest) -> EscalationResponse:
        return EscalationResponse(EscalationAction.PAUSE, "default sink pauses")


class RecordingEscalationSink:
    """Keeps every request (tests, dry runs) and answers with a fixed or scripted action."""

    def __init__(
        self,
        action: EscalationAction = EscalationAction.PAUSE,
        script: list[EscalationAction] | None = None,
    ) -> None:
        self.requests: list[EscalationRequest] = []
        self._action = action
        self._script = list(script or [])

    def escalate(self, request: EscalationRequest) -> EscalationResponse:
        self.requests.append(request)
        action = self._script.pop(0) if self._script else self._action
        return EscalationResponse(action, "recorded")


# -- configuration and results --------------------------------------------------------------------


class RunStatus(str, Enum):
    MAX_STEPS = "max_steps"
    DEADLINE = "deadline"
    SAFE_PAUSE = "safe_pause"  # invalid snapshot / unsupported ROM; supervisor decides
    PAUSED = "paused"  # an escalation answered PAUSE
    STOPPED = "stopped"  # an escalation answered STOP
    ESCALATED = "escalated"  # local/System One stopped for its supervising agent
    #: the active objective is achieved (or ended early) and nothing newer is in the file; the run
    #: ``pause`` remains available for callers that need the legacy stop-at-completion behavior.
    WAITING_OBJECTIVE = "waiting_objective"
    #: a stop was requested from outside (SIGTERM/SIGINT via ``Runner.stop_event``): the run ended
    #: between two iterations, ``final.state`` is written, a supervisor may restart it with new code
    INTERRUPTED = "interrupted"


ON_OBJECTIVE_DONE = ("pause", "hold", "continue")
#: scenes where a finished objective does not start a new decision (the free overworld)
IDLE_SCENE_IDS = frozenset({"field.free", "dialog.end"})
# Field-menu surfaces whose action-bearing decisions count toward the progress detector.
_FIELD_MENU_SCENES = frozenset(
    {
        "menu.open",
        "menu.start",
        "party.list",
        "party.action",
        "party.reorder",
        "party.held_item",
        "party.mail",
        "bag.items",
        "bag.key_items",
        "bag.poke_balls",
        "bag.tms_hms",
        "bag.berries",
        "tm.list",
        "move.list",
    }
)
WHITEOUT_SCENE_ID = "system.whiteout"


@dataclass(frozen=True)
class RunnerConfig:
    run_id: str = ""
    goal_id: str | None = None
    max_steps: int = 1000
    deadline_s: float | None = None
    #: Same (scene, option, fingerprint) attempted this many times inside the window => escalate.
    no_progress_limit: int = 8
    no_progress_window: int = 64
    #: True (open mode): what the runner cannot solve goes to the agent, with the buttons and a note
    #: (``trouble``, ``without_progress``), and never ends the run. Only an unreadable game or a
    #: lost agent still stops it.
    hand_over: bool = False
    #: option_loop detector (issue #35): distinct option ids allowed across the full
    #: ``loop_window * loop_min_cycles`` verified-decision interval, and min signature
    #: revisits (returns to a previously-visited state) required to call it a closed loop.
    loop_window: int = 64
    loop_distinct_limit: int = 2
    loop_signature_limit: int = 4
    loop_min_cycles: int = 3
    #: Default-off #133 guard: three identical three-action/two-map blocks (9 verified decisions).
    exit_cycle_guard: bool = False
    invalid_retries: int = 2
    unknown_retries: int = 2
    settle_frames: int = 2
    busy_wait_frames: int = 120
    busy_wait_wall_s: float = 5.0
    busy_stuck_limit: int = 20
    decider_retries: int = 1
    invalid_choice_limit: int = 3
    #: Bounded recent choices for the decider only; zero disables.
    decision_history: int = DEFAULT_KEEP
    #: After this many stale idle decisions at a decision point, decide with time frozen.
    decision_idle_stale_limit: int = 3
    # Keep enough same-frame failures to suppress sibling option ids (PC party
    # actions can expose six targets) until the frame context changes.
    recent_failed_keep: int = 64
    confirm_scenes: bool = True
    #: Consecutive transient invalid frames (``party/mon_bad_checksum``, WP1c) the perceiver
    #: tolerates before the read counts as real; only used when the runner builds the perceiver.
    transient_invalid_frames: int = 4
    #: What a finished objective does at the next free-roaming decision: ``hold`` (default) stays
    #: alive without input and polls the file; ``pause`` stops with ``WAITING_OBJECTIVE``;
    #: ``continue`` atomically clears the completed revision and keeps playing. Only matters with
    #: an objective session.
    on_objective_done: str = "hold"
    #: ``hold``: frames advanced (no input) and seconds slept between two polls of the file.
    hold_idle_frames: int = 8
    hold_poll_s: float = 0.25
    #: Headless/maintenance opt-out: a satisfied objective success probe does not stop (nor hold)
    #: the loop; the run plays on until ``max_steps``/``deadline`` or an escalation. An objective
    #: that ended early (``abort_if``) still finishes the run. Default off: the run stops with
    #: ``WAITING_OBJECTIVE`` as always. Top-level: ``run.ignore_objective`` / CLI flag.
    ignore_objective: bool = False
    #: Escalations about the SAME scene the system cannot act in (unknown, unsupported, no builder,
    #: escalation-only, no legal option) that a supervisor may answer ``continue`` before the run
    #: stops with ``SAFE_PAUSE`` (the counter restarts after an applied action). Without it an
    #: unknown screen repeats forever when a test sink explicitly continues (pre-fork replays:
    #: 120 iterations, 40 escalations, no input). 0 disables the budget.
    scene_escalation_budget: int = 6
    #: ``forced`` preserves the historical single-option shortcut; ``off`` asks the decider for
    #: every action-bearing frame and only auto-runs pure waits/animation advances.
    autoplay: str = "off"
    system1_outage: str = "wait"
    system1_max_outage_s: float = 0.0

    def __post_init__(self) -> None:
        if (isinstance(self.decision_history, bool)
                or not isinstance(self.decision_history, int)
                or not 0 <= self.decision_history <= MAX_KEEP):
            raise ValueError(f"decision_history must be an integer from 0 to {MAX_KEEP}")
        if (type(self.decision_idle_stale_limit) is not int
                or self.decision_idle_stale_limit < 1):
            raise ValueError("decision_idle_stale_limit must be an integer >= 1")
        if not isinstance(self.exit_cycle_guard, bool):
            raise ValueError("exit_cycle_guard must be a bool")
        if self.system1_outage not in ("wait", "pause"):
            raise ValueError("system1_outage must be wait|pause")
        if self.system1_max_outage_s < 0:
            raise ValueError("system1_max_outage_s must be >= 0")
        for name in (
            "max_steps",
            "no_progress_limit",
            "no_progress_window",
            "loop_window",
            "loop_distinct_limit",
            "loop_signature_limit",
            "loop_min_cycles",
            "settle_frames",
            "busy_wait_frames",
            "busy_stuck_limit",
            "invalid_choice_limit",
        ):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be >= 1")
        for name in (
            "invalid_retries",
            "unknown_retries",
            "decider_retries",
            "recent_failed_keep",
            "transient_invalid_frames",
            "hold_idle_frames",
            "hold_poll_s",
            "scene_escalation_budget",
        ):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be >= 0")
        if self.on_objective_done not in ON_OBJECTIVE_DONE:
            raise ValueError(f"on_objective_done must be one of {ON_OBJECTIVE_DONE}")
        if self.autoplay != "off":
            raise ValueError("autoplay=forced was removed: the decider owns action selection")
        if self.deadline_s is not None and self.deadline_s <= 0:
            raise ValueError("deadline_s must be positive")


class GameClearObserver(Protocol):
    """Observe exactly once when a usable snapshot shows the cleared game.

    ``pokegent.actions.menu.system_flow.facts.GameClearWatch`` is the one
    in use.
    """

    def observe(self, snapshot: StateSnapshot) -> bool: ...


@dataclass
class ProgressCounters:
    realtime_idle_while_deciding: int = 0
    stale_decisions: int = 0
    frozen_decisions: int = 0
    iterations: int = 0
    actions_applied: int = 0
    actions_verified: int = 0
    actions_rejected: int = 0
    actions_interrupted: int = 0
    actions_failed: int = 0  # timed_out + uncertain
    forced: int = 0
    assisted: int = 0
    decided: int = 0
    #: Frames handed to the external agent (agent mode and hybrid escalations).
    agent_frames: int = 0
    invalid_choices: int = 0
    busy_waits: int = 0
    unknown_scenes: int = 0
    unsupported_scenes: int = 0
    invalid_snapshots: int = 0
    escalations: int = 0
    stuck: int = 0
    #: one-frame settles the perceiver spent on transient invalid reads (observation, no input)
    transient_invalid_settled: int = 0
    #: objective bookkeeping: store warnings and iterations spent holding for a new objective
    objective_reviews: int = 0
    objective_warnings: int = 0
    objective_idle: int = 0
    observation_errors: int = 0

    def as_dict(self) -> dict[str, int]:
        return dict(self.__dict__)


@dataclass(frozen=True)
class RunSummary:
    status: RunStatus
    iterations: int
    counters: dict[str, int]
    coverage: dict[str, Any]
    last_scene: str | None
    review_pending: bool = False
    #: the objective block of ``summary.json`` (``None`` without an objective session)
    objective: dict[str, Any] | None = None
    #: ``progress.game_cleared`` was emitted in this run (the game was cleared before or during it)
    game_cleared: bool = False
    #: Operator-facing reason for the terminal status, also carried by runtime.stopped.
    stop_reason: str = ""
    stop_details: dict[str, Any] = field(default_factory=dict)
    #: Machine-readable supervisor disposition written to ``summary.json``.
    verdict: str = "other"


# -- the runner -----------------------------------------------------------------------------------


ALTERNATING_HOLD_FRAMES = 24


def alternating_hold_records(reason: str | None, since: int, now: int) -> tuple[dict, ...]:
    if reason is None or now - since > ALTERNATING_HOLD_FRAMES:
        return ()
    return ({"scene_id": "loop_guard", "alternating": reason},)


class Runner:
    #: open mode: why the last actions counted as no progress, until the next action
    _without_progress: str | None = None
    #: open mode: why the runner gave up on the screen the agent now has the buttons of
    _handed_over: str | None = None
    #: the same, as it was when the screen on offer was read
    _perceived_as: str | None = None

    def __init__(
        self,
        *,
        decider: Decider,
        executor: Executor,
        events: EventSink,
        perceiver: Perceiver | None = None,
        reader: SnapshotSource | None = None,
        detectors: DetectorRegistry | None = None,
        builders: BuilderRegistry | None = None,
        catalog: SceneCatalog | None = None,
        escalation: EscalationSink | None = None,
        clock: Callable[[], float] = time.monotonic,
        config: RunnerConfig | None = None,
        coverage: SceneCoverageReport | None = None,
        objectives: ObjectiveSession | None = None,
        sleep: Callable[[float], None] = time.sleep,
        game_clear: GameClearObserver | None = None,
        observation_path: str | None = None,
    ) -> None:
        self.config = config or RunnerConfig()
        self.decider = decider
        self.executor = executor
        self.events = events
        self._observation_path = observation_path or self._default_observation_path(events)
        self._observation_seq = 0
        self._observation_logged_errors: set[type[Exception]] = set()
        self._last_battle_context: dict[str, Any] | None = None
        self.escalation: EscalationSink = escalation or PauseOnEscalation()
        self.clock = clock
        self.coverage = coverage if coverage is not None else SceneCoverageReport()
        self.counters = ProgressCounters()
        if perceiver is None:
            if reader is None or detectors is None or builders is None:
                raise ValueError("give either a perceiver or reader + detectors + builders")
            cat = catalog if catalog is not None else detectors.catalog
            perceiver = Perceiver(
                reader,
                detectors,
                builders,
                run_id=self.config.run_id,
                goal_id=self.config.goal_id,
                catalog=cat,
                confirm=(
                    ConfirmPolicy(scene_ids=cat.confirm_ids())
                    if cat is not None and self.config.confirm_scenes
                    else None
                ),
                transient_retries=self.config.transient_invalid_frames,
            )
        self.perceiver = perceiver
        if executor.perceiver is None:
            executor.bind_perceiver(perceiver)
        self.objectives = objectives
        self._sleep = sleep
        #: the cleared-game watch (``None``: nothing is emitted) and whether it already fired
        self._game_clear = game_clear
        self.game_cleared = False
        self._first_snapshot_seq: int | None = None
        self._holding = False
        self._briefing_public_events: deque[dict[str, Any]] = deque(maxlen=5)
        self._last_snapshot: StateSnapshot | None = None
        self._last_bike_on_position: tuple[int, int, int, int, int] | None = None
        if objectives is not None:
            perceiver.bind_goal(objectives)
            objectives.attach_sink(self._objective_sink)
        self._blocked_route_fingerprints: OrderedDict[str, None] = OrderedDict()
        #: callbacks ``fn(iteration)`` after every finished iteration (checkpoints); a failing one
        #: is reported as ``runtime.degraded`` and never stops the run
        self.after_iteration: list[Callable[[int], None]] = []
        #: set from a signal handler or a supervisor: the loop ends before the next iteration
        self.stop_event = threading.Event()
        # consecutive escalations per scene the system cannot act in (reset by an applied action)
        self._scene_escalations: dict[str, int] = {}
        self._decision_seq = 0
        self._previous: SceneResult | None = None
        self._entered: str | None = None
        #: the battle episode that is open and still owes its one outcome row
        self._battle_episode: BattleEpisode | None = None
        self._frame_no: int | None = None
        self._last_snapshot = None
        self.history = DecisionHistory(self.config.decision_history)
        self._recent_failed: deque[dict[str, Any]] = deque(
            maxlen=max(1, self.config.recent_failed_keep)
        )
        # A failed warp can open a dialog before the next field frame. Keep its verified
        # map-unchanged result outside the scene-family failure deque so transitions cannot erase
        # the evidence before the route returns to this door.
        self._warp_blocks: deque[dict[str, Any]] = deque(maxlen=20)
        # A battle can change the fingerprint and produce verified progress while the same
        # warp approach keeps failing. Keep this count across battle scenes on the source map.
        # Keyed by (goal id, goal revision, warp option): at the cap the warp stays blocked
        # until an explicit new objective revision (the recovery interface) or a verified
        # success of the same warp; ordinary battle/menu progress never re-arms it.
        self._warp_battle_interrupts: dict[tuple[str | None, int | None, str], int] = {}
        self._warp_battle_map: tuple[int, int] | None = None
        self._alternating_hold: tuple[str | None, int] = (None, 0)
        # Dialog-block repetitions survive the field -> dialog -> field handoff. Ordinary execution
        # failures deliberately retain their existing reset policy.
        self._dialog_blocks: deque[dict[str, Any]] = deque(maxlen=20)
        self._attempts: dict[tuple[str, str, str, str], deque[int]] = {}
        self._views: set[tuple[str, tuple[str, ...]]] = set()  # menu pages seen since progress
        self._postcondition_attempts: dict[tuple[str, str], int] = {}
        self._postcondition_scope: tuple[tuple[str | None, int | None], object] | None = None
        self._unknown_streak = 0
        self._no_options_streak = 0
        self._busy_streak = 0
        self._invalid_choice_streak = 0
        self._rejected_choice_attempts: dict[tuple[str, str, ErrorCode], int] = {}
        #: permanent rejection accounting (issue #133): scoped per objective revision + map,
        #: keyed per (scene, option, code, target, arguments). Distinct from the transient
        #: ``_rejected_choice_attempts`` above, whose semantics stay unchanged.
        self._permanent_rejection_attempts: dict[tuple, int] = {}
        self._permanent_rejection_scope: tuple[tuple[str | None, int | None], object] | None = None
        self._progress = ProgressMonitor(
            self.config.no_progress_limit,
            now=self.clock(),
            loop_window=self.config.loop_window,
            loop_distinct_limit=self.config.loop_distinct_limit,
            loop_signature_limit=self.config.loop_signature_limit,
            loop_min_cycles=self.config.loop_min_cycles,
            exit_cycle_guard=self.config.exit_cycle_guard,
        )
        # Loop evidence belongs to one objective revision: a new objective must not inherit
        # a closed-loop suspicion collected under the previous one.
        self._loop_goal_key: dict[str, Any] | None = None
        self._last_perception: Perception | None = None
        self._last_frame: DecisionFrame | None = None
        self._pending_objective_key: tuple[str, int] | None = None
        self._stop_reason_override: tuple[str, dict[str, Any]] | None = None
        self._verdict = "other"
        self._hybrid_no_progress_active = False
        self._hybrid_recovery_decisions = 0
        self._objective_lock = threading.RLock()
        self._decision_idle = None
        # Keep budgets across animated fingerprint changes and scene alternation until an
        # action reaches the normal progress/rejection/recovery accounting.
        self._decision_stales: dict[tuple, int] = {}
        # Scene-independent consecutive guard-stale count for the realtime frozen fallback.
        # The scene_churn seen at cave/battle text transitions must NOT reset the budget
        # (issue 609), so the freeze gate uses this streak rather than the per-(scene,goal)
        # dict. It is cleared on an applied action and on any successful decision.
        self._decision_stale_streak = 0
        self._decision_unsettled_streak = 0
        self.counters.realtime_idle_while_deciding = int(bool(getattr(
            getattr(self.executor, "actor", None), "realtime_idle_while_deciding", False
        )))
        bind_valid = getattr(self.decider, "bind_decision_valid", None)
        if callable(bind_valid):
            bind_valid(
                lambda: self._decision_idle is None or not self._decision_idle.changed.is_set()
            )
        bind_liveness = getattr(self.decider, "bind_wait_liveness", None)
        if callable(bind_liveness):
            bind_liveness(self._agent_wait_liveness)
        refresh_pending = getattr(self.decider, "bind_pending_frame", None)
        if callable(refresh_pending):
            refresh_pending(self._refresh_pending_frame)
        objective_status = getattr(self.decider, "bind_objective_status", None)
        if callable(objective_status) and self.objectives is not None:
            objective_status(
                lambda: {
                    "objective_done": self.objectives.completed,
                    "objective_id": (
                        self.objectives.objective.objective_id
                        if self.objectives.objective is not None
                        else None
                    ),
                    "objective_revision": (
                        self.objectives.objective.revision
                        if self.objectives.objective is not None
                        else None
                    ),
                    "waiting_for_objective": (
                        self.config.on_objective_done == "hold"
                        and (
                            self.objectives.done or self.objectives.hold_waiting_reason is not None
                        )
                    ),
                }
            )

    @staticmethod
    def _default_observation_path(events: EventSink) -> str | None:
        directory = getattr(events, "directory", None)
        return str(directory / "adapter-observation.json") if directory is not None else None

    # -- public -----------------------------------------------------------------------------------

    def run(self) -> RunSummary:
        cfg = self.config
        started = self.clock()
        self._emit(
            EventType.RUNTIME_STARTED,
            details={
                "max_steps": cfg.max_steps,
                "deadline_s": cfg.deadline_s,
                "goal_id": cfg.goal_id,
                "no_progress_limit": cfg.no_progress_limit,
                "realtime_idle_while_deciding": bool(
                    self.counters.realtime_idle_while_deciding
                ),
                "decision_idle_stale_limit": cfg.decision_idle_stale_limit,
                **(
                    {
                        "objective_file": str(self.objectives.store.path),
                        "on_objective_done": cfg.on_objective_done,
                    }
                    if self.objectives is not None
                    else {}
                ),
            },
        )
        status = RunStatus.MAX_STEPS
        run_iterations = 0
        while run_iterations < cfg.max_steps:
            if self.stop_event.is_set():
                status = RunStatus.INTERRUPTED
                break
            if cfg.deadline_s is not None and self.clock() - started >= cfg.deadline_s:
                status = RunStatus.DEADLINE
                break
            was_holding = self._holding
            polling_completed_objective = (
                was_holding and self.objectives is not None and self.objectives.completed
            )
            held_revision = (
                self.objectives.objective.revision
                if self.objectives is not None and self.objectives.objective is not None
                else None
            )
            stop = self._iteration()
            # Polling a held objective keeps the run alive, but is not a decision
            # iteration and must not consume the max_steps budget.
            revision_changed = (
                self.objectives is not None
                and self.objectives.objective is not None
                and self.objectives.objective.revision != held_revision
            )
            if not polling_completed_objective or not self._holding or revision_changed:
                run_iterations += 1
                self.counters.iterations += 1
                self._run_after_iteration()
            if stop is not None:
                status = stop
                break
        reason, reason_details = self.stop_reason(status)
        reason_details = {**reason_details, "agent_frames": self.counters.agent_frames}
        self.counters.transient_invalid_settled = getattr(self.perceiver, "transient_settled", 0)
        self._emit(
            EventType.RUNTIME_STOPPED,
            outcome=status.value,
            details={
                "stop_reason": reason,
                **reason_details,
                "iterations": self.counters.iterations,
                "counters": self.counters.as_dict(),
            },
        )
        session = self.objectives
        return RunSummary(
            status,
            self.counters.iterations,
            self.counters.as_dict(),
            self.coverage.to_dict(),
            self._previous.scene_id if self._previous else None,
            review_pending=session.review_pending if session is not None else False,
            objective=session.snapshot() if session is not None else None,
            game_cleared=self.game_cleared,
            stop_reason=reason,
            stop_details=reason_details,
            verdict=self._verdict,
        )

    def request_stop(self) -> None:
        """Request the next safe-boundary stop and wake a blocked decider, if supported."""
        self.stop_event.set()
        cancel = getattr(self.decider, "cancel", None)
        if callable(cancel):
            try:
                cancel()
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "decider cancellation failed during stop: %s", type(exc).__name__
                )

    def stop_reason(self, status: RunStatus) -> tuple[str, dict[str, Any]]:
        """The end-of-run stop reason in operator vocabulary (live findings 2026-10-18, the INFO
        line the CLI and ``run()`` print): ``objective_satisfied`` (the success probes are met —
        possibly already true at the start — with the objective id/revision),
        ``max_steps`` (with the count), ``interrupted``,
        ``deadline``, ``error`` (SAFE_PAUSE/PAUSED/STOPPED). A run that ends for another reason
        while its objective is already completed carries ``goal_met`` plus the ids."""
        if self._stop_reason_override is not None:
            return self._stop_reason_override
        if status is RunStatus.WAITING_OBJECTIVE and self.objectives is not None:
            ids = self._objective_ids()
            if self.objectives.completed:
                return "objective_satisfied", ids
            return "waiting_objective", ids
        details: dict[str, Any] = {}
        if self.objectives is not None and self.objectives.completed:
            details.update(self._objective_ids(), goal_met=True)
        if status is RunStatus.MAX_STEPS:
            return "max_steps", {
                **details,
                "steps": self.counters.iterations,
                "max_steps": self.config.max_steps,
            }
        if status is RunStatus.INTERRUPTED:
            return "interrupted", details
        if status is RunStatus.DEADLINE:
            return "deadline", details
        return "error", {**details, "status": status.value}

    def _run_after_iteration(self) -> None:
        for callback in self.after_iteration:
            try:
                callback(self.counters.iterations)
            except Exception as exc:  # an optional aid (checkpoints) must not stop the game
                self._emit(
                    EventType.RUNTIME_DEGRADED,
                    details={
                        "component": "after_iteration",
                        "reason": f"{type(exc).__name__}: {exc}"[:200],
                    },
                )

    # -- one iteration ----------------------------------------------------------------------------

    def _next_decision_id(self) -> str:
        self._decision_seq += 1
        return f"d-{self._decision_seq:06d}"

    def _perceive(self) -> Perception:
        perception = self.perceiver.perceive(
            self._next_decision_id(),
            self._previous,
            (*self._recent_failed, *self._warp_blocks, *self._dialog_blocks,
             *alternating_hold_records(*self._alternating_hold, self._decision_seq)),
            **({"hand_over": self._handed_over} if self._handed_over else {}),
            **({"ask": True} if self._without_progress else {}),
        )
        self._perceived_as = self._handed_over
        if perception.frame is not None and "trouble" not in perception.frame.context:
            self._handed_over = None  # an ordinary screen again
        if self._without_progress is not None and perception.frame is not None:
            note = f"{self._without_progress}. Nothing lasting has changed; try something else."
            perception = replace(perception, frame=perception.frame.model_copy(
                update={"context": freeze({**perception.frame.context, "without_progress": note})}))
        fact = self._progress.repeat_fact(perception.snapshot, self._objective_ids())
        if fact and perception.frame is not None and perception.frame.scene_id.startswith("field."):
            context = freeze({**perception.frame.context, "repeat_without_progress": fact})
            perception = replace(perception, frame=perception.frame.model_copy(
                update={"context": context}))
        on_field = perception.frame is not None and ineffective_eligible(perception.frame.scene_id)
        counts, fresh = self._progress.ineffective_options(
            semantic_progress_signature(perception.snapshot, perception.frame)
            if perception.snapshot.usable and on_field else None
        )
        for option_id, count in fresh.items():
            position = self._player_position(perception.snapshot)
            if position is None and perception.snapshot.player is not None:
                player = perception.snapshot.player
                position = (player.map_group, player.map_num, player.x, player.y, None)
            self._emit(
                EventType.OPTIONS_INEFFECTIVE,
                scene_id=perception.scene.scene_id,
                details={
                    "option_id": option_id, "count": count,
                    "map": list(position[:2]) if position is not None else None,
                    "position": list(position[2:4]) if position is not None else None,
                    "objective_id": None, **self._objective_ids(),
                },
            )
        if counts and perception.frame is not None:
            frame = perception.frame
            updates = {}
            for name in ("options", "all_options", "diagnostics"):
                updates[name] = tuple(
                    option.model_copy(update={"facts": freeze({
                        **option.facts, "ineffective": True,
                        "ineffective_count": counts[option.id],
                    })}) if option.id in counts else option
                    for option in getattr(frame, name)
                )
            updates["options"] = sink_ineffective(updates["options"], counts)
            perception = replace(perception, frame=frame.model_copy(update=updates))
        if perception.snapshot.emulator_frame is not None:
            self._frame_no = perception.snapshot.emulator_frame
        self._last_snapshot = perception.snapshot
        return perception

    def _iteration(self) -> RunStatus | None:
        if self.objectives is not None:
            stop = self._objective_refresh()
            if stop is not None:
                return stop
        try:
            perception = self._perceive()
            wait = getattr(self.perceiver, "wait_for_picture", None)
            if callable(wait) and perception.frame is not None and wait(perception.frame):
                perception = self._perceive()
        except Exception as exc:  # reader/actor failure: fail closed, no input
            self.counters.invalid_snapshots += 1
            self._emit(
                EventType.RUNTIME_PAUSED,
                outcome="safe_pause",
                details={
                    "reason": "SAFE_PAUSE",
                    "cause": f"{type(exc).__name__}: {exc}",
                    "traceback": traceback.format_exc(),
                },
            )
            return RunStatus.SAFE_PAUSE

        perception = self._guard_immediate_bike_off(perception)
        self._last_snapshot = perception.snapshot
        self._last_perception = perception

        if self.stop_event.is_set():
            return RunStatus.INTERRUPTED

        if perception.kind is PerceptionKind.INVALID:
            recovered = self._recover_invalid(perception)
            if recovered is None:
                return RunStatus.SAFE_PAUSE
            perception = recovered
            self._last_snapshot = perception.snapshot
            self._last_perception = perception

        observed_at = self.clock()
        map_key = self._snapshot_map_key(perception.snapshot)
        if (perception.scene.scene_id.startswith("field.")
                and map_key is not None and map_key != self._warp_battle_map):
            self._warp_battle_map = map_key
            self._warp_battle_interrupts.clear()
        progressed = self._progress.observe(
            semantic_progress_signature(perception.snapshot, perception.frame),
            now=observed_at,
            iteration=self.counters.iterations,
            map_key=map_key,
        )
        self._note_new_view(perception.frame, progressed, observed_at)
        # The objective refresh above may have adopted a new id/revision. Retire loop evidence
        # from the previous objective BEFORE the loop check so a genuine new objective is never
        # stopped by old recurrences; the monitor still resets on durable progress as before.
        loop_goal_key = self._objective_ids()
        if loop_goal_key != self._loop_goal_key:
            self._loop_goal_key = loop_goal_key
            self._warp_battle_interrupts.clear()
            self._alternating_hold = (None, 0)
            self._progress.reset_window(
                now=observed_at, iteration=self.counters.iterations, clear_loop=True
            )
        # Position changes reset the field monitor, but only executor-proven durable
        # progress may finish/rearm an agent recovery window (see _execute).
        if (
            self._hybrid_no_progress_active
            and self._hybrid_recovery_decisions >= self.config.no_progress_limit
        ):
            return self._report_no_progress("agent recovery window exhausted", perception.frame)
        # Loop detection is INDEPENDENT of progressed: a warp ping changes position on every
        # step (progressed=True) yet is a closed client loop.  Surface it as a stall even though
        # the semantic signature resets the window each step (issue #35).  It must NOT fire while
        # a hybrid recovery window is active — an active recovery owns the bound, and re-firing
        # here would SAFE_PAUSE before the agent could execute a single recovery action.
        if (
            not self._hybrid_no_progress_active
            and not (self.objectives is not None and self.objectives.done)
            and self._progress_tracks_scene(perception.scene.scene_id)
        ):
            loop_due = self._progress.loop_reason()
            if loop_due is None:
                loop_due = self._progress.exit_cycle_reason()
            if loop_due is None:
                loop_due = self._progress.alternating_reason()
            if loop_due is not None:
                if loop_due.startswith("alternating_without_progress"):
                    self._alternating_hold = (loop_due, self._decision_seq)
                return self._report_no_progress(loop_due, perception.frame)
        if (
            not progressed
            and not (self.objectives is not None and self.objectives.done)
            and self._progress_tracks_scene(perception.scene.scene_id)
        ):
            due = self._progress.due_reason()
            if due is not None:
                return self._report_no_progress(due, perception.frame)

        scene = perception.scene
        self._note_scene(perception)
        self._observe_game_clear(perception)
        kind = perception.kind

        if self.objectives is not None:
            objective_before = self._objective_ids()
            stop = self._objective_observe(perception)
            if stop is not None:
                return stop
            if self._objective_ids() != objective_before or self.objectives.superseded():
                return None  # changed or cleared objective: re-perceive before offering input
            if self._objective_waits(perception):
                return self._wait_for_objective(perception)
            self._leave_hold()

        if self.objectives is not None and perception.frame is not None:
            blocked = perception.frame.context.get("blocked_route")
            fingerprint = perception.frame.state_fingerprint
            if isinstance(blocked, str) and fingerprint not in self._blocked_route_fingerprints:
                self._blocked_route_fingerprints[fingerprint] = None
                self._blocked_route_fingerprints.move_to_end(fingerprint)
                if len(self._blocked_route_fingerprints) > 256:
                    self._blocked_route_fingerprints.popitem(last=False)

        if kind is PerceptionKind.PAUSE:
            self._emit(
                EventType.RUNTIME_PAUSED,
                scene_id=scene.scene_id,
                outcome="safe_pause",
                details={"reason": "SAFE_PAUSE", "scene": scene.scene_id},
            )
            return RunStatus.SAFE_PAUSE
        if kind is PerceptionKind.BUSY:
            return self._handle_busy(perception)
        if self._handed_over is None and not (self.config.hand_over and perception.scene.busy):
            self._busy_streak = 0
        if kind is PerceptionKind.UNKNOWN:
            return self._handle_unknown(perception)
        self._unknown_streak = 0
        if kind is not PerceptionKind.NO_OPTIONS:
            self._no_options_streak = 0
        if kind is PerceptionKind.UNSUPPORTED or kind is PerceptionKind.NO_BUILDER:
            return self._handle_unsupported(perception)
        if kind is PerceptionKind.ESCALATE:
            return self._handle_escalate_scene(perception)
        if kind is PerceptionKind.NO_OPTIONS:
            return self._handle_no_options(perception)
        assert perception.frame is not None
        return self._handle_ready(perception)

    # -- invalid snapshot -------------------------------------------------------------------------

    def _recover_invalid(self, perception: Perception) -> Perception | None:
        if (self.game_cleared and self._entered == "system.credits"
                and null_save_reset(perception.snapshot)):
            # The reset can precede any recognizable UI callback. Advance no buttons and
            # require the existing detector/reader rules to prove a successor within 1500 frames.
            self._emit(EventType.RUNTIME_RECOVERING, details={"action": "post_credits_reset"})
            settled = self.executor.wait_until(
                lambda obs: readable(obs.snapshot, obs.scene) or not null_save_reset(obs.snapshot),
                max_frames=1500, max_wall_s=90.0, chunk=30,
            )
            if settled.satisfied:
                again = self._perceive()
                if again.kind is not PerceptionKind.INVALID:
                    self._emit(EventType.RUNTIME_RECOVERED,
                               details={"action": "post_credits_reset"})
                    return again
        reasons = [f"{e.subsystem}/{e.code}" for e in perception.snapshot.health.read_errors]
        self.counters.invalid_snapshots += 1
        transient = is_transient_invalid(
            perception.snapshot, getattr(self.perceiver, "transient_codes", frozenset())
        )
        if not transient:
            self._emit(
                EventType.RUNTIME_PAUSED,
                scene_id=perception.scene.scene_id,
                outcome="safe_pause",
                details={"reason": "SAFE_PAUSE", "read_errors": reasons},
            )
        for attempt in range(1, self.config.invalid_retries + 1):
            self._emit(
                EventType.RUNTIME_RECOVERING,
                details={"attempt": attempt, "action": "settle_and_reread"},
            )
            self.executor.settle(self.config.settle_frames)
            try:
                again = self._perceive()
            except Exception:
                continue
            if again.kind is not PerceptionKind.INVALID:
                self._emit(EventType.RUNTIME_RECOVERED, details={"attempts": attempt})
                self._emit(EventType.RUNTIME_RESUMED)
                return again
        self._emit(
            EventType.RUNTIME_BLOCKED,
            outcome="safe_pause",
            details={
                "reason": "snapshot stayed invalid",
                "read_errors": reasons,
                "retries": self.config.invalid_retries,
            },
        )
        if transient:
            self._emit(
                EventType.RUNTIME_PAUSED,
                scene_id=perception.scene.scene_id,
                outcome="safe_pause",
                details={"reason": "SAFE_PAUSE", "read_errors": reasons},
            )
        self._escalate(
            EscalationKind.SNAPSHOT_INVALID,
            perception.scene.scene_id,
            ErrorCode.E_SNAPSHOT_INVALID,
            {"read_errors": reasons},
            terminal=True,
        )
        return None

    # -- progress detection --------------------------------------------------------------------

    @staticmethod
    def _progress_tracks_scene(scene_id: str | None) -> bool:
        return scene_id == "field.free" or scene_id in _FIELD_MENU_SCENES

    def _finish_no_progress_recovery(self, *, clear_loop: bool = False) -> None:
        if not self._hybrid_no_progress_active:
            return
        self._hybrid_no_progress_active = False
        self._hybrid_recovery_decisions = 0
        self._attempts.clear()
        self._postcondition_attempts.clear()
        self._rejected_choice_attempts.clear()
        self._permanent_rejection_attempts.clear()
        # A completed recovery (durable progress observed) retires the closed-loop
        # suspicion so the detector re-arms instead of reopening immediately
        # (issue #35 review gap 2).  Loop evidence is retired only when that progress
        # was genuinely non-positional: a two-map warp ping is ``progressed`` on every
        # action yet is exactly the loop, so it must not clear the evidence.
        self._progress.reset_window(now=self.clock(), iteration=self.counters.iterations,
                                    clear_loop=clear_loop)
        notify = getattr(self.decider, "notify_progress", None)
        if callable(notify):
            notify()

    def _no_progress_recovery_reason(self, reason: str) -> str:
        """Classify a bounded no-progress verdict by the detector evidence it observed."""
        if reason == "agent recovery window exhausted":
            return RECOVERY_REASON_RECOVERY_EXHAUSTED
        if reason.startswith(("decision_limit:", "menu_decision_limit:")):
            return RECOVERY_REASON_DECISION_LIMIT
        if reason.startswith("option_loop:"):
            return (RECOVERY_REASON_MAP_CYCLE if self._progress.map_cycle_proven(reason)
                    else RECOVERY_REASON_OPTION_LOOP)
        if reason.startswith("alternating_without_progress:"):
            return (RECOVERY_REASON_MAP_CYCLE if self._progress.map_cycle_proven(reason)
                    else RECOVERY_REASON_ALTERNATING)
        if reason.startswith("exit_cycle:"):
            return (RECOVERY_REASON_MAP_CYCLE if self._progress.map_cycle_proven(reason)
                    else RECOVERY_REASON_EXIT_CYCLE)
        return RECOVERY_REASON_UNKNOWN

    def _report_no_progress(self, reason: str, frame: DecisionFrame | None) -> RunStatus | None:
        """Report a detector verdict, then escalate through the bounded hybrid recovery gate."""
        scene_id = frame.scene_id if frame is not None else None
        self.counters.stuck += 1
        details = {
            "reason": reason,
            "decisions_since_progress": self._progress.decisions_since_progress,
            "menu_decisions_since_progress": self._progress.menu_decisions_since_progress,
            "last_progress_iteration": self._progress.last_progress_iteration,
            # The typed reason names the detector's actual observation (issue #133), never an
            # inferred cause: only loop evidence with two exact maps is a map cycle.
            "recovery_reason": self._no_progress_recovery_reason(reason),
            **self._objective_ids(),
        }
        self._stop_reason_override = ("no_progress", {"reason": reason, **details})
        self._verdict = "no_progress"
        self._emit(
            EventType.PROGRESS_STUCK,
            scene_id=scene_id,
            outcome="no_progress",
            details=details,
        )
        return self._escalate(
            EscalationKind.NO_PROGRESS,
            scene_id,
            ErrorCode.E_NO_PROGRESS,
            details,
        )

    def _stop_stuck(
        self,
        kind: EscalationKind,
        scene_id: str | None,
        code: ErrorCode,
        details: Mapping[str, Any],
        *,
        terminal: bool = False,
    ) -> RunStatus | None:
        """Escalate a detector verdict through the bounded hybrid recovery gate."""
        if kind is EscalationKind.NO_PROGRESS:
            reason = str(details.get("reason") or "repeated action without progress")
            option_id = details.get("option_id")
            repeats = details.get("repeats")
            if option_id is not None and f"{option_id} (" not in reason:
                reason = f"{reason}: {option_id} ({repeats} repeats)"
            self._stop_reason_override = ("no_progress", {"reason": reason, **dict(details)})
            self._verdict = "no_progress"
        return self._escalate(kind, scene_id, code, details, terminal=terminal)

    # -- scene bookkeeping ------------------------------------------------------------------------

    def _track_battle_episode(self, perception: Perception) -> None:
        """Keep the open battle episode current, one frame at a time.

        A battle scene enters the episode (or, while one is already open, means a new battle has
        started and the old debt is dropped). Any other scene is where the exit is read, and it is
        read on every frame rather than only when the scene changes: the debt must not outlive the
        window in which its byte still belongs to it.
        """
        family = perception.scene.scene_id.split(".", 1)[0]
        if family == "battle":
            if perception.scene.scene_id == "battle.entering":
                # A battle entry is explicit session invalidation: any open episode –
                # spent or not – is replaced by the new battle's debt. Tail scenes
                # (message/ended/...) stay in the open episode below.
                self._battle_episode = BattleEpisode(
                    ident=perception.snapshot.snapshot_seq, in_battle=True
                )
                return
            if self._battle_episode is not None and self._battle_episode.in_battle:
                return
            self._battle_episode = BattleEpisode(
                ident=perception.snapshot.snapshot_seq, in_battle=True
            )
            return
        if self._battle_episode is None:
            return
        if (
            perception.kind in (PerceptionKind.UNKNOWN, PerceptionKind.UNSUPPORTED)
            and self._battle_episode.spent
        ):
            # The latch already emitted this battle's row; an unreadable frame has no scene
            # evidence, so it neither retires the episode nor lets a later ``battle.ended``
            # re-open it and double-report. Only a corroborated exit retires a spent
            # episode (see ``_close_battle_episode``).
            return
        # An unreadable frame cannot confirm an open episode's exit (the debt is counted
        # and may be dropped past the bound), and a battle scene that follows one belongs
        # to a NEW battle.
        self._battle_episode.in_battle = False
        self._close_battle_episode(perception.scene.scene_id, perception)

    def _note_scene(self, perception: Perception) -> None:
        scene = perception.scene
        self._track_battle_episode(perception)
        if scene.scene_id != self._entered:
            family = scene.scene_id.split(".", 1)[0]
            previous_family = self._entered.split(".", 1)[0] if self._entered is not None else None
            if previous_family is not None and previous_family != family:
                # Failed executor metadata is only meaningful inside one scene
                # family. Do not suppress the next battle decision because a
                # prior action was interrupted by a dialog transition.
                self._recent_failed.clear()
            self._entered = scene.scene_id
            if scene.scene_id == "battle.ended":
                from pokegent.actions.battle.reader import battle_of

                block = battle_of(perception.snapshot)
                episode = self._battle_episode
                if episode is not None and block is not None and not episode.spent:
                    # Both emission paths share the latch: an episode that produced its row keeps
                    # it, so a message frame followed by another ``battle.ended`` is not a second
                    # battle. A frame with no settled outcome records nothing and does not spend
                    # the debt -- the exit frame still carries the label.
                    if self._emit_battle_outcome(
                        scene.scene_id, block.outcome, after_battle=False
                    ):
                        episode.spent = True
            self._emit(
                EventType.SCENE_ENTERED,
                scene_id=scene.scene_id,
                details={
                    "confidence": scene.confidence,
                    "busy": scene.busy,
                    "detector": scene.detector,
                    "kind": perception.kind.value,
                },
            )
        if perception.kind not in (PerceptionKind.UNKNOWN, PerceptionKind.UNSUPPORTED):
            self._previous = scene

    #: ``gBattleOutcome`` value the reader returns when it could not read a settled outcome.
    _NO_OUTCOME = 0

    def _close_battle_episode(self, scene_id: str, perception: Perception) -> None:
        """Close the open battle episode from the exit frame's carried ``gBattleOutcome``.

        Only a positively corroborated exit closes it. A frame without UI evidence reports
        ``valid=False`` and says nothing either way, and a block that still claims a battle is not
        an exit at all; both leave the debt open (the frame is counted, and past
        :data:`BATTLE_EPISODE_MAX_UNRESOLVED` the episode is dropped rather than closed by a byte
        the next battle will overwrite). A frame older than the battle means the state was
        restored, so the episode is dropped too: its outcome is not in this timeline any more.
        """
        from pokegent.actions.battle.reader import battle_of

        episode = self._battle_episode
        if episode is None:
            return
        if not episode.describes(perception.snapshot.snapshot_seq):
            self._battle_episode = None
            return
        if episode.spent:
            # ``battle.ended`` already recorded this battle; the exit frame owes nothing.
            self._battle_episode = None
            return
        block = battle_of(perception.snapshot)
        if (
            block is None
            or not block.valid
            or block.active
            or block.last_outcome == self._NO_OUTCOME
        ):
            # No corroborated exit with a settled label: the frame is counted, and the debt is
            # kept only while a label can still arrive for it.
            if episode.withhold():
                self._battle_episode = None
            return
        self._emit_battle_outcome(scene_id, block.last_outcome, after_battle=True)
        self._battle_episode = None

    #: ``OUTCOME_NAMES`` label -> the event a settled battle outcome is recorded as.
    _OUTCOME_EVENTS: dict[str, EventType] = {
        "won": EventType.BATTLE_WON,
        "lost": EventType.BATTLE_LOST,
        "ran": EventType.BATTLE_FLED,
        "caught": EventType.BATTLE_CAUGHT,
    }

    def _emit_battle_outcome(self, scene_id: str, code: int, *, after_battle: bool) -> bool:
        """Record how one battle ended. ``after_battle`` marks the rows closed from the exit frame
        (``last_outcome``) instead of a sampled ``battle.ended`` scene. Returns whether a row was
        written: with no settled outcome the episode keeps owing one."""
        from pokegent.actions.battle.state import OUTCOME_NAMES

        outcome = OUTCOME_NAMES.get(code)
        event_type = self._OUTCOME_EVENTS.get(outcome) if outcome is not None else None
        if event_type is None:
            return False
        details: dict[str, Any] = {"battle_outcome": outcome}
        if after_battle:
            details["after_battle"] = True
        self._emit(event_type, scene_id=scene_id, outcome=outcome, details=details)
        return True

    # -- game clear -------------------------------------------------------------------------------

    def _observe_game_clear(self, perception: Perception) -> None:
        """``progress.game_cleared`` ONCE per run, at the first usable snapshot with
        ``FLAG_SYS_GAME_CLEAR`` set (it is set at the START of the Hall of Fame and stays set).
        ``at_start`` says the game was already cleared when this run began (a state saved after the
        ending). A broken watch is ``runtime.degraded``, never a stop."""
        watch = self._game_clear
        if watch is None or self.game_cleared:
            return
        try:
            if self._first_snapshot_seq is None:
                self._first_snapshot_seq = perception.snapshot.snapshot_seq
            fired = watch.observe(perception.snapshot)
        except Exception as exc:  # an optional fact must not stop the game
            self._game_clear = None
            self._emit(
                EventType.RUNTIME_DEGRADED,
                details={
                    "component": "game_clear_watch",
                    "reason": f"{type(exc).__name__}: {exc}"[:200],
                },
            )
            return
        if not fired:
            return
        self.game_cleared = True
        self._emit(
            EventType.PROGRESS_GAME_CLEARED,
            scene_id=perception.scene.scene_id,
            outcome="game_cleared",
            details={
                "flag": "FLAG_SYS_GAME_CLEAR",
                "snapshot_seq": perception.snapshot.snapshot_seq,
                "iteration": self.counters.iterations,
                "at_start": watch.first_snapshot_seq == self._first_snapshot_seq,
            },
        )

    # -- busy -------------------------------------------------------------------------------------

    def _handle_busy(self, perception: Perception) -> RunStatus | None:
        self.coverage.recognized(perception.scene.scene_id)
        self.counters.busy_waits += 1
        outcome = self.executor.wait_while_busy(
            self.config.busy_wait_frames, self.config.busy_wait_wall_s
        )
        if self.stop_event.is_set():
            return RunStatus.INTERRUPTED
        if outcome.satisfied:
            self._busy_streak = 0
            return None
        self._busy_streak += 1
        limit = HAND_OVER_AFTER if self.config.hand_over else self.config.busy_stuck_limit
        if self._busy_streak >= limit:
            self.counters.stuck += 1
            self._emit(
                EventType.PROGRESS_STUCK,
                scene_id=perception.scene.scene_id,
                outcome="busy",
                details={
                    "busy_streak": self._busy_streak,
                    "waited_frames": outcome.frames,
                    **self._objective_ids(),
                },
            )
            self._busy_streak = max(0, limit - HAND_OVER_AGAIN)
            return self._stop_stuck(
                EscalationKind.BUSY_STUCK,
                perception.scene.scene_id,
                ErrorCode.E_BUSY_STUCK,
                {"waited_frames": outcome.frames, "recovery_reason": "scene_busy_stuck"},
            )
        return None

    # -- unknown / unsupported / escalate-only / no options ---------------------------------------

    def _diagnostics(self, perception: Perception) -> dict[str, Any]:
        detection = perception.detection
        ui = perception.snapshot.ui
        return {
            "scene": perception.scene.scene_id,
            "evidence": dict(perception.scene.evidence),
            #: what the screen looks like, so an unknown scene can be classified without a replay
            "ui": (
                {
                    "callback": ui.callback_id,
                    "tasks": list(ui.task_signatures),
                    "menu": ui.menu_type,
                    "printer": ui.text_printer,
                    "controls_locked": ui.controls_locked,
                    "in_battle": ui.main.in_battle,
                }
                if ui is not None and ui.valid
                else None
            ),
            "claims": [
                {
                    "detector": c.detector,
                    "scene": c.result.scene_id,
                    "confidence": c.result.confidence,
                    "priority": int(c.priority),
                }
                for c in (detection.candidates if detection else ())
            ],
            "detector_errors": list(detection.errors) if detection else [],
            "confirmed_over": list(perception.confirmed_over),
            "state_hash": perception.snapshot.state_hash,
            "map": [perception.snapshot.player.map_group, perception.snapshot.player.map_num]
            if perception.snapshot.player
            else None,
        }

    def _handle_unknown(self, perception: Perception) -> RunStatus | None:
        self._unknown_streak += 1
        self.coverage.unknown(perception.scene.scene_id)
        self.counters.unknown_scenes += 1
        if self._unknown_streak == 1 or self._unknown_streak > self.config.unknown_retries:
            self._emit(
                EventType.SCENE_UNKNOWN,
                scene_id=perception.scene.scene_id,
                outcome="no_input",
                details={**self._diagnostics(perception), "streak": self._unknown_streak},
            )
        recover = getattr(self.decider, "request_unknown_scene_recovery", None)
        recovery_accepted = (
            not perception.scene.busy
            and perception.frame is not None
            and (
                self._hybrid_no_progress_active
                or self._unknown_streak > self.config.unknown_retries
            )
            and callable(recover)
            and recover()
        )
        # Only an accepted decision may bypass settles inside an active recovery window.
        # Busy fades/warps have no frame and still need the normal settle-and-reread budget.
        if not recovery_accepted and self._unknown_streak <= self.config.unknown_retries:
            self.executor.settle(self.config.settle_frames)  # may be a transition frame; no input
            return None
        self._unknown_streak = 0
        if recovery_accepted:
            if not self._hybrid_no_progress_active:
                self._hybrid_no_progress_active = True
                self._hybrid_recovery_decisions = 0
                self._progress.reset_window(now=self.clock(), iteration=self.counters.iterations,
                                            clear_loop=True)
            return self._handle_ready(perception)
        if self._keys_offered(perception):
            return self._handle_ready(perception)
        return self._escalate(
            EscalationKind.UNKNOWN_SCENE,
            perception.scene.scene_id,
            ErrorCode.E_SCENE_UNKNOWN,
            self._diagnostics(perception),
        )

    def _handle_unsupported(self, perception: Perception) -> RunStatus | None:
        if self._keys_offered(perception):
            return self._handle_ready(perception)
        if self.config.hand_over and perception.scene.busy:
            return self._handle_busy(perception)  # let it play out, then the agent gets the keys
        no_builder = perception.kind is PerceptionKind.NO_BUILDER
        self.coverage.unsupported(perception.scene.scene_id)
        self.counters.unsupported_scenes += 1
        self._emit(
            EventType.SCENE_UNSUPPORTED,
            scene_id=perception.scene.scene_id,
            outcome="no_input",
            details={
                **self._diagnostics(perception),
                "reason": "no_builder" if no_builder else "catalog",
            },
        )
        return self._escalate(
            EscalationKind.NO_BUILDER if no_builder else EscalationKind.UNSUPPORTED_SCENE,
            perception.scene.scene_id,
            ErrorCode.E_NO_BUILDER if no_builder else ErrorCode.E_SCENE_UNSUPPORTED,
            self._diagnostics(perception),
        )

    def _keys_offered(self, perception: Perception) -> bool:
        """Nothing typed can be chosen, but the open mode offers the buttons (actions/keys.py)."""
        frame = perception.frame
        return (
            getattr(self.perceiver, "keys", None) is not None
            and frame is not None
            and any(option.executor_ref == "keys.tap" for option in frame.options)
        )

    def _handle_escalate_scene(self, perception: Perception) -> RunStatus | None:
        if self._keys_offered(perception):
            return self._handle_ready(perception)
        if self.config.hand_over and perception.scene.busy:
            return self._handle_busy(perception)
        self.coverage.recognized(perception.scene.scene_id)
        self.counters.unknown_scenes += 1
        self._emit(
            EventType.SCENE_UNKNOWN,
            scene_id=perception.scene.scene_id,
            outcome="no_input",
            details={**self._diagnostics(perception), "reason": "escalation_only_scene"},
        )
        return self._escalate(
            EscalationKind.ESCALATE_SCENE,
            perception.scene.scene_id,
            ErrorCode.E_SCENE_UNKNOWN,
            self._diagnostics(perception),
        )

    def _handle_no_options(self, perception: Perception) -> RunStatus | None:
        frame = perception.frame
        assert frame is not None
        self.coverage.recognized(frame.scene_id)
        self._emit_options_built(perception)
        self._no_options_streak += 1
        if self._no_options_streak <= self.config.unknown_retries:
            self.executor.settle(self.config.settle_frames)
            return None
        self._no_options_streak = 0
        if self._keys_offered(perception):
            return self._handle_ready(perception)
        reasons = bounded_pause_reasons(frame)
        blocked_route = frame.context.get("blocked_route")
        details = {
            "diagnostics": [
                {
                    "id": o.id,
                    "legality": o.legality.value,
                    **({"reason": o.facts["reason"]} if "reason" in o.facts else {}),
                }
                for o in frame.diagnostics
            ]
        }
        if isinstance(blocked_route, str) and blocked_route:
            # A field no-options frame is only a blocked path when the builder observed one.
            details["recovery_reason"] = RECOVERY_REASON_BLOCKED
        return self._escalate(
            EscalationKind.NO_LEGAL_OPTION,
            frame.scene_id,
            ErrorCode.E_NO_LEGAL_OPTION,
            details,
            pause_details={"reasons": list(reasons)} if reasons else None,
        )

    # -- ready: decide and act --------------------------------------------------------------------

    def _emit_options_built(self, perception: Perception) -> None:
        frame = perception.frame
        assert frame is not None
        battle_details = {}
        if frame.scene_id.startswith("battle."):
            self._last_battle_context = {
                key: frame.context[key]
                for key in ("your_pokemon", "opposing_pokemon", "your_party_able_to_battle")
                if key in frame.context
            }
            block = getattr(perception.snapshot, "battle", None)
            if block is not None:
                battle_details["battle_raw"] = battle_raw_details(
                    block, perception.snapshot.snapshot_seq
                )
        controls = frame.context.get("controls")
        if isinstance(controls, Mapping) and isinstance(controls.get("withheld"), str):
            # core field controls (#673) were withheld on this frame: say why, never silently
            battle_details["controls_withheld"] = controls["withheld"]
        self._emit(
            EventType.OPTIONS_BUILT,
            scene_id=frame.scene_id,
            request_id=frame.decision_id,
            details={
                "chooseable": list(frame.chooseable_ids()),
                "diagnostics": [
                    {
                        "id": o.id,
                        "legality": o.legality.value,
                        **({"reason": o.facts["reason"]} if "reason" in o.facts else {}),
                    }
                    for o in frame.diagnostics
                ],
                "snapshot_seq": frame.snapshot_seq,
                "fingerprint": frame.state_fingerprint,
                "wrong_verbs": list(perception.wrong_verbs),
                **battle_details,
            },
        )

    def _publish_observation(
        self,
        frame: DecisionFrame,
        *,
        stuck_kind: str | None = None,
        details: Mapping[str, Any] | None = None,
        verification: Mapping[str, Mapping[str, Any]] | None = None,
        payload_leak: Mapping[str, str] | None = None,
    ) -> None:
        """Publish the shared sidecar from frame data already held by the runner."""
        if self._observation_path is None:
            return
        self._observation_seq += 1
        stuck = (
            StuckObservation(kind=stuck_kind, details=dict(details or {}))
            if stuck_kind is not None
            else None
        )
        try:
            loss = None
            if frame.scene_id == WHITEOUT_SCENE_ID and self._last_battle_context:
                member = self._last_battle_context.get("your_pokemon")
                opponent = self._last_battle_context.get("opposing_pokemon")
                member_match = re.search(r"Lv(\d+)", str(member))
                opponent_match = re.search(r"Lv(\d+)", str(opponent))
                loss = {
                    "reason": "e4_blackout",
                    "member": member,
                    "opponent": opponent,
                    "levels": {
                        "member": int(member_match.group(1)) if member_match else None,
                        "opponent": int(opponent_match.group(1)) if opponent_match else None,
                    },
                }
            write_observation(
                self._observation_path,
                observation_from_frame(
                    frame,
                    seq=self._observation_seq,
                    stuck=stuck,
                    verification=verification,
                    # Verification/stuck writes describe the completed action's frame.  Reusing
                    # the last OPTIONS_BUILT model would publish a stale menu after a scene or
                    # snapshot transition.
                    payload_leak=payload_leak,
                    loss=loss,
                ),
            )
        except ObservationTooLarge as exc:
            self._emit(
                EventType.RUNTIME_DEGRADED,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                outcome=exc.diagnostic,
                details={"diagnostic": exc.diagnostic},
            )
        except OSError as exc:
            self._emit(
                EventType.RUNTIME_DEGRADED,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                details={"component": "adapter_observation", "reason": str(exc)[:200]},
            )
        except Exception as exc:
            self.counters.observation_errors += 1
            error_type = type(exc)
            if error_type not in self._observation_logged_errors:
                self._observation_logged_errors.add(error_type)
                logging.getLogger(__name__).warning(
                    "adapter observation failed (%s): %s", error_type.__name__, str(exc)[:200]
                )
            self._emit(
                EventType.RUNTIME_DEGRADED,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                details={"component": "adapter_observation", "reason": error_type.__name__},
            )

    def _handle_ready(self, perception: Perception) -> RunStatus | None:
        frame = perception.frame
        assert frame is not None
        self._last_frame = frame
        self.history.observe(frame, self._goal_key(frame))
        note_text = getattr(self.decider, "note_text", None)
        if callable(note_text):  # what the game said after the last result was recorded
            note_text(drain_battle_log(self.perceiver))
        update_briefing = getattr(self.decider, "update_briefing", None)
        if callable(update_briefing):
            update_briefing(
                perception.snapshot,
                tables=getattr(self.perceiver, "tables", None),
                world=getattr(self.perceiver, "world", None),
                events=self._briefing_events(),
                frame=frame,
            )
        self.coverage.recognized(frame.scene_id)
        if perception.wrong_verbs:
            self.coverage.wrong_options(frame.scene_id, len(perception.wrong_verbs))
        self._emit_options_built(perception)
        # Pure waits and animation settles are observations, not agent choices.  They may run
        # without a decider; every action-bearing option still belongs to the decider.
        forced = frame.forced_option()
        # A step that keeps failing here is the agent's to judge, even when it is the only one.
        if (forced is not None and not perception.scene.is_unknown
                and self._without_progress is None):
            if runs_itself(self.executor.executors, forced):
                return self._act(
                    frame,
                    forced.id,
                    source="autoplay",
                    autoplay_reason="pure_non_decision",
                )
        with self._objective_lock:
            objective = self.objectives.objective if self.objectives is not None else None
            self._pending_objective_key = (
                (objective.objective_id, objective.revision) if objective is not None else None
            )
            stale_goal = self.objectives is not None and (
                objective is None
                or frame.goal_id != objective.objective_id
                or (frame.goal_revision is not None and frame.goal_revision != objective.revision)
            )
        # Hybrid may admit one uniquely proven route step before a provider; residual cases fall
        # through to the existing decider/veto path and the normal actor still verifies.
        route = getattr(self.decider, "deterministic_route_step", None)
        if not stale_goal and callable(route):
            route_choice = route(frame)
            if route_choice is not None and check_choice(frame, route_choice) is None:
                step = frame.get(route_choice.option_id)
                self.counters.decided += 1
                self._emit(
                    EventType.DECISION_ROUTE,
                    scene_id=frame.scene_id,
                    request_id=frame.decision_id,
                    provider=route_choice.provider_id or None,
                    outcome="accepted",
                    details={
                        "option_id": route_choice.option_id,
                        "decided_by": "route",
                        "executor_ref": getattr(step, "executor_ref", None),
                        "reason": "deterministic_route_step",
                    },
                )
                return self._act(frame, route_choice.option_id, source="route")
        self._route_owned_decision = None
        chosen = self._decide(frame)
        if isinstance(chosen, RunStatus):
            return chosen
        if chosen is None:
            return None
        frame, option_id = chosen
        self.counters.decided += 1
        source = "route" if self._route_owned_decision == frame.decision_id else "decider"
        return self._act(frame, option_id, source=source)

    @staticmethod
    def _snapshot_map_key(snapshot: StateSnapshot) -> tuple[int, int] | None:
        """Exact (group, number) only from a usable, verified and consistent snapshot."""
        if getattr(snapshot, "usable", False) is not True:
            return None
        state = getattr(snapshot, "map", None)
        identity = getattr(state, "identity", None)
        if identity is None or getattr(identity, "identity_verified", None) is not True:
            return None
        player = getattr(state, "player", None)
        if player is None or getattr(player, "position_consistent", None) is not True:
            return None
        position = Runner._player_position(snapshot)
        if position is None:
            return None
        group, number = position[0], position[1]
        if type(group) is not int or type(number) is not int:
            return None
        return (group, number)

    @staticmethod
    def _player_position(snapshot: StateSnapshot) -> tuple[int, int, int, int, int] | None:
        state = snapshot.map
        player = state.player if state is not None else None
        if state is None or player is None:
            return None
        return (
            state.identity.group,
            state.identity.number,
            player.avatar_x,
            player.avatar_y,
            player.elevation,
        )

    def _guard_immediate_bike_off(self, perception: Perception) -> Perception:
        """Do not bounce straight back off a newly mounted bike on the same tile.

        The block is only safe while the player still has another way to move.  On a shoreline
        where every walk is blocked and Surf is unavailable while biking, removing ``bike_off``
        would freeze a mounted run with no legal movement option (live Four Island deadlock).
        """
        if self._last_bike_on_position is None or perception.frame is None:
            return perception
        if self._player_position(perception.snapshot) != self._last_bike_on_position:
            self._last_bike_on_position = None
            return perception
        bike_off = perception.frame.get("bike_off")
        if bike_off is None or bike_off not in perception.frame.chooseable():
            return perception
        if not any(
            bike.moves_player(option)
            for option in perception.frame.chooseable()
            if option.id != "bike_off"
        ):
            # Dismounting is the only remaining way to move: never hide it.
            return perception
        facts = dict(bike_off.facts)
        facts["repetition"] = "bike_on was just chosen; no tile movement followed"
        blocked = bike_off.model_copy(
            update={
                "legality": Legality.UNAVAILABLE,
                "facts": facts,
                "executor_ref": None,
                "postcondition_ref": None,
            }
        )
        frame = perception.frame.model_copy(
            update={
                "options": tuple(o for o in perception.frame.options if o.id != "bike_off"),
                "diagnostics": (*perception.frame.diagnostics, blocked),
            }
        )
        return replace(
            perception,
            frame=frame,
            kind=(PerceptionKind.READY if frame.chooseable() else PerceptionKind.NO_OPTIONS),
        )

    def _briefing_events(self) -> list[dict[str, Any]]:
        """Return the incrementally maintained notable event view."""
        return list(self._briefing_public_events)

    def _call_decider(self, frame: DecisionFrame):
        actor = getattr(self.executor, "actor", None)
        if not getattr(actor, "realtime_idle_while_deciding", False):
            return self.decider.decide(frame)
        # Freeze once the scene-independent consecutive guard-stale streak reaches the
        # limit. The per-(scene,goal) dict still feeds reporting/metrics, but scene churn at
        # cave/battle transitions must not reset the budget (issue 609).
        if (self._decision_stale_streak >= self.config.decision_idle_stale_limit
                or self._decision_unsettled_streak >= DECISION_UNSETTLED_LIMIT):
            self.counters.frozen_decisions += 1
            self._emit(
                EventType.DECISION_SYSTEMONE_REQUESTED,
                scene_id=frame.scene_id, request_id=frame.decision_id,
                details={"idle_fallback": "frozen", "consecutive_stales":
                         self._decision_stale_streak + self._decision_unsettled_streak},
            )
            return self.decider.decide(frame)
        guard = self.perceiver.source.decision_guard(
            frame.snapshot_seq,
            allow_invalid_core=bool(
                self._last_perception and self._last_perception.scene.core_invalid
            ),
        )

        def stale(cls, message: str) -> StaleDecision:
            # Carry the guard's account of which observable field paths moved (telemetry).
            error = cls(message)
            change = getattr(guard, "idle_change", ())
            if change:
                error.idle_change = tuple(change)
            return error

        idle = None
        try:
            with actor.decision_wait(guard) as idle:
                self._decision_idle = idle
                if DECISION_SETTLE_S and idle.changed.wait(DECISION_SETTLE_S):
                    # Offer nothing the game is still changing: an answer to it could only
                    # arrive after the frame is gone.
                    raise stale(_Unsettled, "observable state changed during decision idle")
                result = self.decider.decide(frame)
        except _Unsettled:
            raise
        except Exception:
            if idle is not None and idle.changed.is_set():
                raise stale(
                    StaleDecision, "observable state changed during decision idle"
                ) from None
            raise
        finally:
            self._decision_idle = None
        if idle.changed.is_set():
            raise stale(StaleDecision, "observable state changed during decision idle")
        return result

    def _decide(self, frame: DecisionFrame) -> tuple[DecisionFrame, str] | RunStatus | None:
        """The frame paired with its validated option, ``None``, or a terminal status."""
        if self.config.hand_over:
            frame = without_leaks(frame)
        try:
            to_system_one_payload(frame)  # fail closed: a leaky builder never reaches a provider
        except PayloadLeakError as exc:
            leak = exc.as_dict()
            logging.getLogger(__name__).warning(
                "System One payload leak: %s=%s", leak["kind"], leak["token"]
            )
            self._publish_observation(frame, payload_leak=leak)
            self._emit(
                EventType.DECISION_SYSTEMONE_INVALID,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                outcome=ErrorCode.E_PAYLOAD_LEAK.value,
                details=leak,
            )
            return self._escalate(
                EscalationKind.DECIDER_FAILED,
                frame.scene_id,
                ErrorCode.E_PAYLOAD_LEAK,
                {"payload_leak": leak},
            )
        shown = self._history_frame(frame)
        self._emit(
            EventType.DECISION_SYSTEMONE_REQUESTED,
            scene_id=frame.scene_id,
            request_id=frame.decision_id,
            details={
                "criteria": list(shown.chooseable_ids()),
                "deadline_ms": frame.deadline_ms,
            },
        )
        result = None
        last_error: Exception | None = None
        outage_started: float | None = None
        outage_attempt = 0
        attempt = 0
        while True:
            attempt += 1
            t0 = self.clock()
            try:
                result = self._call_decider(shown)
                elapsed_ms = (self.clock() - t0) * 1000.0
                take_frame = getattr(self.decider, "take_decided_frame", None)
                if callable(take_frame):
                    adopted = take_frame()
                    if adopted is not None:
                        # External/hybrid return the shown copy unless the goal rebuilt it.
                        if adopted is not shown:
                            frame = adopted
                            self.history.observe(frame, self._goal_key(frame))
                        shown = adopted
                # A successful (non-stale) decision ends any stale streak; the next
                # decision starts from a clear budget.
                self._decision_stale_streak = 0
                self._decision_unsettled_streak = 0
                break
            except RejectedChoiceLimit as exc:
                last_decision = getattr(self.decider, "last_decision", None)
                if isinstance(last_decision, dict):
                    self._emit_shadow_observation(shown, last_decision, None)
                self.counters.invalid_choices += 1
                self.counters.stuck += 1
                details = {
                    "reason": (
                        f"repeated rejected choice {exc.option_id}: "
                        f"{exc.code.value} ({exc.repeats} identical)"
                    ),
                    "option_id": exc.option_id,
                    "repeats": exc.repeats,
                    "error_code": exc.code.value,
                    **self._objective_ids(),
                }
                self._emit(
                    EventType.PROGRESS_STUCK,
                    scene_id=frame.scene_id,
                    outcome="rejected_choice",
                    details=details,
                )
                return self._stop_stuck(
                    EscalationKind.NO_PROGRESS,
                    frame.scene_id,
                    exc.code,
                    details,
                    terminal=True,
                )
            except StaleDecision as exc:
                key = (frame.scene_id, self._goal_key(frame))
                self._decision_stales[key] = self._decision_stales.get(key, 0) + 1
                # Consecutive guard-stale streak survives scene churn so the frozen fallback
                # still arms at a cave/battle text transition (issue 609) instead of the
                # per-(scene,goal) count always resetting to zero.
                if isinstance(exc, _Unsettled):
                    self._decision_unsettled_streak += 1
                else:
                    self._decision_stale_streak += 1
                self.counters.stale_decisions += 1
                self.coverage.stale(frame.scene_id)
                last_decision = getattr(self.decider, "last_decision", None)
                if isinstance(last_decision, dict):
                    self._emit_shadow_observation(shown, last_decision, None)
                discard = getattr(self.decider, "discard_stale_decision", None)
                if callable(discard):
                    discard()
                details: dict[str, Any] = {
                    "reason": str(exc),
                    "consecutive_stales": self._decision_stales[key],
                    "phase": "settle" if isinstance(exc, _Unsettled) else "idle",
                }
                change = getattr(exc, "idle_change", ())
                if change:
                    details["changed"] = list(change)
                self._emit(
                    EventType.OPTION_REJECTED, scene_id=frame.scene_id,
                    request_id=frame.decision_id, outcome=ErrorCode.E_STALE_DECISION.value,
                    details=details,
                )
                return None  # the next iteration perceives and offers a fresh state
            except DeciderTimeout as exc:
                if isinstance(exc, AgentHandoffTimeout):
                    # A bounded hybrid agent handoff expired with no authorized default.
                    # Pause before any System One attribution or another wait.
                    last_decision = getattr(self.decider, "last_decision", None)
                    if isinstance(last_decision, dict):
                        self._emit_shadow_observation(shown, last_decision, None)
                    return RunStatus.SAFE_PAUSE
                last_error = exc
                self._emit(
                    EventType.DECISION_SYSTEMONE_TIMEOUT,
                    scene_id=frame.scene_id,
                    request_id=frame.decision_id,
                    details={"attempt": attempt + 1},
                )
                if self.stop_event.is_set():
                    return RunStatus.INTERRUPTED
                if "interrupted" in str(exc).lower():
                    return RunStatus.INTERRUPTED
                if self._is_system1_transient(exc):
                    # ``pause`` controls the outage policy after the configured decision
                    # retries.  It must not turn a transient provider failure into a
                    # zero-retry path merely because the first attempt was slow.
                    if (
                        self.config.system1_outage == "pause"
                        and attempt < 1 + self.config.decider_retries
                        and not self._is_provider_timeout(exc)
                    ):
                        continue
                    retry, outage_started, outage_attempt = self._wait_for_system1_outage(
                        frame,
                        exc,
                        outage_started,
                        outage_attempt,
                        # A ProviderTimeout gets at least one explicit outage wait even when
                        # pause is configured; subsequent failures still honor that policy.
                        force_wait=self._is_provider_timeout(exc) and outage_attempt == 0,
                    )
                    if retry:
                        continue
                    if self.stop_event.is_set():
                        return RunStatus.INTERRUPTED
                    break
                if getattr(self.decider, "safe_pause_on_timeout", False):
                    return RunStatus.SAFE_PAUSE
                if attempt >= 1 + self.config.decider_retries:
                    break
            except PayloadLeakError as exc:
                last_error = exc
                leak = exc.as_dict()
                logging.getLogger(__name__).warning(
                    "System One payload leak: %s=%s", leak["kind"], leak["token"]
                )
                self._publish_observation(frame, payload_leak=leak)
                self._emit(
                    EventType.DECISION_SYSTEMONE_INVALID,
                    scene_id=frame.scene_id,
                    request_id=frame.decision_id,
                    outcome=ErrorCode.E_PAYLOAD_LEAK.value,
                    details=leak,
                )
                break
            except Exception as exc:  # DeciderError or a provider bug: no retry on a hard failure
                last_error = exc
                from addons.system_one.provider import ProviderConfigurationError

                if isinstance(exc, ProviderConfigurationError):
                    details = {"reason": "provider_configuration", "error": str(exc),
                               "status": exc.detail.get("status"),
                               "provider_reason": exc.detail.get("reason")}
                    self._verdict = "owner_review"
                    self._stop_reason_override = ("provider_configuration", details)
                    self._emit(EventType.RUNTIME_BLOCKED, outcome="provider_configuration",
                               details=details)
                    return RunStatus.SAFE_PAUSE
                if self.stop_event.is_set():
                    return RunStatus.INTERRUPTED
                if self._is_system1_transient(exc):
                    retry, outage_started, outage_attempt = self._wait_for_system1_outage(
                        frame, exc, outage_started, outage_attempt
                    )
                    if retry:
                        continue
                    if self.stop_event.is_set():
                        return RunStatus.INTERRUPTED
                    last_decision = getattr(self.decider, "last_decision", None)
                    if isinstance(last_decision, dict):
                        self._emit_shadow_observation(shown, last_decision, None)
                    break
                self._emit(
                    EventType.DECISION_SYSTEMONE_INVALID,
                    scene_id=frame.scene_id,
                    request_id=frame.decision_id,
                    outcome=ErrorCode.E_DECIDER_FAILED.value,
                    details={"error": f"{type(exc).__name__}: {exc}"},
                )
                last_decision = getattr(self.decider, "last_decision", None)
                if isinstance(last_decision, dict):
                    self._emit_shadow_observation(shown, last_decision, None)
                break
        if self.stop_event.is_set():
            return RunStatus.INTERRUPTED
        if result is None:
            code = (
                ErrorCode.E_DECIDER_TIMEOUT
                if isinstance(last_error, DeciderTimeout)
                else ErrorCode.E_PAYLOAD_LEAK
                if isinstance(last_error, PayloadLeakError)
                else ErrorCode.E_DECIDER_FAILED
            )
            details = (
                {"payload_leak": last_error.as_dict()}
                if isinstance(last_error, PayloadLeakError)
                else {"error": str(last_error)}
            )
            return self._escalate(
                EscalationKind.DECIDER_FAILED,
                frame.scene_id,
                code,
                details,
                pause_details={"reasons": list(self._lost_decider_reasons(last_error, code))},
            )

        frame = self._adopt_direct_request(frame, result)
        problem = check_choice(frame, result, allow_all=result.provider_id in {"agent", "external"})
        if problem is not None:
            last_decision = getattr(self.decider, "last_decision", None)
            if isinstance(last_decision, dict):
                self._emit_shadow_observation(frame, last_decision, None)
            self.counters.invalid_choices += 1
            self._invalid_choice_streak += 1
            self._emit(
                EventType.DECISION_SYSTEMONE_INVALID,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                provider=result.provider_id or None,
                outcome=problem.value,
                details={"option_id": result.option_id, "chooseable": list(frame.chooseable_ids())},
            )
            self._emit(
                EventType.OPTION_REJECTED,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                outcome=problem.value,
                details={"option_id": result.option_id, "source": "decider"},
            )
            if self._invalid_choice_streak >= self.config.invalid_choice_limit:
                self._invalid_choice_streak = 0
                return self._escalate(
                    EscalationKind.DECIDER_FAILED,
                    frame.scene_id,
                    problem,
                    {"option_id": result.option_id},
                )
            return None
        self._invalid_choice_streak = 0
        last_decision = getattr(self.decider, "last_decision", None)
        last_decision = last_decision if isinstance(last_decision, dict) else {}
        decided_by = last_decision.get("decided_by") or (
            "agent" if result.provider_id in {"agent", "external"} else "system1"
        )
        self._emit_shadow_observation(frame, last_decision, result)
        if decided_by == "agent":
            self.counters.agent_frames += 1
        if decided_by == "route" and last_decision.get("vetoed_by") == "route_step":
            # The runner owns this route-owned decision's completion evidence: reject the real
            # off-route claim with its own identity/timing, then accept the route step. No
            # accepted System One completion is emitted for the substituted choice.
            self._route_owned_decision = frame.decision_id
            real_option_id = last_decision.get("system1_option_id")
            self._emit(
                EventType.DECISION_SYSTEMONE_COMPLETED,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                provider=last_decision.get("system1_provider_id") or None,
                outcome="rejected",
                details={
                    "option_id": real_option_id,
                    "model_id": last_decision.get("system1_model_id"),
                    "confidence": last_decision.get("system1_confidence"),
                    "measured_ms": last_decision.get("system1_measured_ms"),
                    "vetoed_by": "route_step",
                },
            )
            step = frame.get(result.option_id)
            self._emit(
                EventType.DECISION_ROUTE,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                provider="route",
                outcome="accepted",
                details={
                    "option_id": result.option_id,
                    "decided_by": "route",
                    "executor_ref": getattr(step, "executor_ref", None),
                    "reason": "route_step_veto",
                },
            )
        else:
            self._emit(
                EventType.DECISION_AGENT_COMPLETED
                if decided_by == "agent"
                else EventType.DECISION_SYSTEMONE_COMPLETED,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                provider=result.provider_id or None,
                outcome="accepted",
                details={
                    "option_id": result.option_id,
                    "model_id": result.model_id,
                    "latency_ms": result.latency_ms,
                    "measured_ms": round(elapsed_ms, 3),
                    "late": elapsed_ms > frame.deadline_ms,
                    "confidence": result.confidence,
                    "truncated": result.truncated,
                    **(
                        {"decided_by": last_decision["decided_by"]}
                        if last_decision.get("decided_by")
                        else {}
                    ),
                    # A hybrid route-step veto replaces the System One claim; say so, and keep
                    # the claim that was not followed instead of a fabricated confidence.
                    **(
                        {"vetoed_by": last_decision["vetoed_by"]}
                        if last_decision.get("vetoed_by")
                        else {}
                    ),
                    **(
                        {
                            "system1_option_id": last_decision.get("system1_option_id"),
                            "system1_confidence": last_decision.get("system1_confidence"),
                        }
                        if "system1_option_id" in last_decision
                        and (decided_by == "agent" or last_decision.get("vetoed_by"))
                        else {}
                    ),
                },
            )
        if outage_attempt:
            self._emit(
                EventType.DECISION_SYSTEMONE_RECOVERED,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                provider="system1",
                outcome="recovered",
                details={"attempts": outage_attempt},
            )
        return frame, result.option_id

    def _adopt_direct_request(self, frame: DecisionFrame, result: ChoiceResult) -> DecisionFrame:
        """Free mode (#690): carry an agent's ``press`` on the frame as the shared walk control.

        Stage one of the direct-action log. The press is not checked against the candidate
        list; the executor revalidates it against fresh RAM before any input (stage two) and
        reports the verified movement outcome (stage three).
        """
        from pokegent.actions.field import direct

        take = getattr(self.decider, "take_direct_request", None)
        request = take() if callable(take) else None
        if request is None or result.provider_id not in {"agent", "external"}:
            return frame
        parsed = direct.parse_option_id(result.option_id)
        if parsed is None or getattr(self.decider, "free_actions", False) is not True:
            return frame
        offered = result.option_id in frame.all_chooseable_ids()
        self._emit(
            EventType.DIRECT_ACTION_REQUESTED,
            scene_id=frame.scene_id,
            request_id=frame.decision_id,
            provider=result.provider_id,
            outcome="requested",
            details={**request, "option_id": result.option_id, "offered": offered},
        )
        return direct.with_press(frame, *parsed)

    def _log_direct_result(self, frame: DecisionFrame, option_id: str, result: Any) -> None:
        """Stages two and three of the direct-action log for an executed press."""
        from pokegent.actions.field import direct

        if not direct.is_direct(frame.get(option_id)):
            return
        status = getattr(getattr(result, "status", None), "value", None)
        outcome = getattr(result, "movement_outcome", None) or (
            direct.REJECTED if status == "rejected" else direct.UNVERIFIED
        )
        base = {"scene_id": frame.scene_id, "request_id": frame.decision_id}
        error = getattr(result, "error_code", None)
        self._emit(
            EventType.DIRECT_ACTION_RESOLVED,
            outcome="rejected" if status == "rejected" else "accepted",
            details={
                "option_id": option_id,
                "reason": getattr(result, "reason", "") if status == "rejected" else "",
                "error_code": error.value if error is not None and status == "rejected" else None,
            },
            **base,
        )
        if status == "rejected":
            return
        self._emit(
            EventType.DIRECT_ACTION_OUTCOME,
            outcome=outcome,
            details={
                "option_id": option_id,
                "status": status,
                "verified": getattr(result, "verified_outcome", None),
                "interrupted_scene": getattr(result, "interrupted_scene", None),
                "failure_reason": getattr(result, "failure_reason", None),
            },
            **base,
        )

    def _emit_shadow_observation(
        self,
        frame: DecisionFrame,
        last_decision: Mapping[str, Any],
        chosen: ChoiceResult | None,
    ) -> None:
        """Emit the Runner-owned observation for a recorded zero-authority shadow claim."""
        shadow = last_decision.get("shadow")
        if not isinstance(shadow, Mapping):
            return
        observed_id = shadow.get("decision_id")
        if not isinstance(observed_id, str):
            return
        ok = shadow.get("outcome") == "ok"
        agreement: bool | None = None
        if ok and chosen is not None and self._same_shadow_frame(shadow, frame):
            agreement = chosen.option_id == shadow.get("option_id")
        self._emit(
            EventType.DECISION_SYSTEMONE_COMPLETED,
            scene_id=shadow.get("scene_id") or frame.scene_id,
            request_id=observed_id,
            provider=shadow.get("provider_id") or None,
            outcome="observed" if ok else "failed",
            details={
                "option_id": shadow.get("option_id"),
                "model_id": shadow.get("model_id"),
                "provider_id": shadow.get("provider_id"),
                "confidence": shadow.get("confidence"),
                "measured_ms": shadow.get("measured_ms"),
                "accepted": False,
                "authority": "shadow",
                # The identity the shadow claim was captured against, not the frame that
                # happens to be current now: an agent refresh must not rewrite it.
                "snapshot_seq": shadow.get("snapshot_seq"),
                "state_fingerprint": shadow.get("state_fingerprint"),
                "goal_id": shadow.get("goal_id"),
                "goal_revision": shadow.get("goal_revision"),
                "current_decision_id": frame.decision_id,
                "frame_matches_current": self._same_shadow_frame(shadow, frame),
                "agreement": agreement,
                "accuracy": "unknown",
                "agent_option_id": chosen.option_id if chosen is not None else None,
            },
        )

    @staticmethod
    def _same_shadow_frame(shadow: Mapping[str, Any], frame: DecisionFrame) -> bool:
        return (
            shadow.get("decision_id") == frame.decision_id
            and shadow.get("snapshot_seq") == frame.snapshot_seq
            and shadow.get("state_fingerprint") == frame.state_fingerprint
            and shadow.get("goal_id") == frame.goal_id
            and shadow.get("goal_revision") == frame.goal_revision
        )

    @staticmethod
    def _is_system1_transient(exc: Exception) -> bool:
        try:
            from addons.system_one.provider import CircuitOpen, ProviderTimeout, ProviderUnavailable

            transient = (CircuitOpen, ProviderTimeout, ProviderUnavailable)
        except ImportError:
            transient = ()
        return isinstance(exc, transient + (TimeoutError, ConnectionError))

    @staticmethod
    def _is_provider_timeout(exc: Exception) -> bool:
        try:
            from addons.system_one.provider import ProviderTimeout
        except ImportError:
            return False
        return isinstance(exc, ProviderTimeout)

    @staticmethod
    def _lost_decider_reasons(exc: Exception | None, code: ErrorCode) -> tuple[str, ...]:
        """Name a lost decider result with fixed tokens; never read exception data or text."""
        try:
            from addons.system_one.provider import (
                CircuitOpen,
                ProviderTimeout,
                ProviderUnavailable,
            )

            if isinstance(exc, ProviderTimeout):
                return ("provider_timeout",)
            if isinstance(exc, CircuitOpen):
                return ("circuit_open",)
            if isinstance(exc, ProviderUnavailable):
                return ("provider_unavailable",)
        except ImportError:
            pass
        return (code.value,)

    def _wait_for_system1_outage(
        self,
        frame: DecisionFrame,
        exc: Exception,
        started: float | None,
        attempt: int,
        *,
        force_wait: bool = False,
    ) -> tuple[bool, float, int]:
        """Wait before retrying the frozen frame; no emulator input means its fingerprint is safe.

        The emulator cannot advance without an input, so retrying this exact decision frame cannot
        select against a changed game state. A finite outage budget is checked again before sleep.
        """
        started = self.clock() if started is None else started
        attempt += 1
        elapsed = self.clock() - started
        max_outage = self.config.system1_max_outage_s
        if (self.config.system1_outage == "pause" and not force_wait) or (
            max_outage > 0 and elapsed >= max_outage
        ):
            self._emit(
                EventType.DECISION_SYSTEMONE_INVALID,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                provider="system1",
                outcome=ErrorCode.E_DECIDER_FAILED.value,
                details={"error": f"{type(exc).__name__}: {exc}"},
            )
            return False, started, attempt
        delay = min(30.0, 2.0 ** min(attempt - 1, 5))
        if max_outage > 0:
            delay = min(delay, max_outage - elapsed)
        if delay <= 0:
            self._emit(
                EventType.DECISION_SYSTEMONE_INVALID,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                provider="system1",
                outcome=ErrorCode.E_DECIDER_FAILED.value,
                details={"error": f"{type(exc).__name__}: outage budget exceeded"},
            )
            return False, started, attempt
        self._emit(
            EventType.DECISION_SYSTEMONE_WAITING,
            scene_id=frame.scene_id,
            request_id=frame.decision_id,
            provider="system1",
            outcome="waiting",
            public_visibility=True,
            details={
                "attempt": attempt,
                "next_retry_s": delay,
                "error": type(exc).__name__,
                "elapsed_s": round(elapsed, 3),
            },
        )
        if not self._sleep_interruptible(delay):
            if self.stop_event.is_set():
                return False, started, attempt
            self._emit(
                EventType.DECISION_SYSTEMONE_INVALID,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                provider="system1",
                outcome=ErrorCode.E_DECIDER_FAILED.value,
                details={"error": f"{type(exc).__name__}: outage budget exceeded"},
            )
            return False, started, attempt
        return True, started, attempt

    def _sleep_interruptible(self, seconds: float) -> bool:
        deadline = self.clock() + seconds
        while True:
            if self.stop_event.is_set():
                return False
            remaining = deadline - self.clock()
            if remaining <= 0:
                return True
            self._sleep(min(0.1, remaining))

    def _goal_view(self, frame: DecisionFrame):
        """The perceiver's goal view when it is the frame's goal (``None`` otherwise)."""
        view_of = getattr(self.perceiver, "goal_view", None)
        if not callable(view_of):
            return None
        try:
            view = view_of()
        except Exception:  # a broken goal source is goal-less (see Perceiver.goal_view)
            return None
        return view if view is not None and view.goal_id == frame.goal_id else None

    def _goal_key(self, frame: DecisionFrame) -> tuple[str | None, int | None]:
        """Which objective (id, revision) a frame was built under; reset when it changes."""
        view = self._goal_view(frame)
        return frame.goal_id, (view.revision if view is not None else None)

    def _history_frame(self, frame: DecisionFrame) -> DecisionFrame:
        shown = self.history.prepare(frame, self._goal_key(frame))
        if shown is not frame:
            try:
                to_system_one_payload(shown)
            except PayloadLeakError as exc:
                self.history.reset()
                self._emit(EventType.RUNTIME_DEGRADED, scene_id=frame.scene_id,
                           request_id=frame.decision_id, outcome=ErrorCode.E_PAYLOAD_LEAK.value,
                           details={"component": "decision_history", **exc.as_dict()})
                return frame
        return shown

    def _act(
        self,
        frame: DecisionFrame,
        option_id: str,
        *,
        source: str,
        autoplay_reason: str | None = None,
    ) -> RunStatus | None:
        if self.stop_event.is_set():
            return RunStatus.INTERRUPTED
        decision_action = source in {"decider", "route"}
        self._decision_stales.clear()
        self._decision_stale_streak = 0
        self._decision_unsettled_streak = 0
        if option_id == "bike_on":
            self._last_bike_on_position = (
                self._player_position(self._last_snapshot) if self._last_snapshot else None
            )
        else:
            self._last_bike_on_position = None
        option = frame.get(option_id)
        self._emit(
            EventType.ACTION_STARTED,
            scene_id=frame.scene_id,
            request_id=frame.decision_id,
            details={
                "option_id": option_id,
                "source": source,
                "executor_ref": getattr(option, "executor_ref", None),
            },
        )
        mark_autoplay = getattr(self.decider, "mark_autoplay", None)
        if source == "autoplay" and callable(mark_autoplay):
            mark_autoplay(frame, option_id, autoplay_reason or "autoplay")
        option_signature = (
            semantic_progress_signature(self._last_snapshot, frame)
            if self._last_snapshot is not None and self._last_snapshot.usable else None
        )
        warp_key = (
            (frame.goal_id, frame.goal_revision, option_id)
            if decision_action and option is not None and option.executor_ref == ENTER_WARP
            else None
        )
        warp_repeats = self._warp_battle_interrupts.get(warp_key, 0) if warp_key is not None else 0
        warp_retry_blocked = False
        try:
            # A pending external frame may have been rebuilt by the HTTP thread.  Keep the
            # objective session at that frame's revision while executor revalidation performs
            # its fresh perception; otherwise the field fingerprint can be compared against the
            # previous objective after the rebuilt frame has already been adopted.
            with self._objective_lock:
                if self.objectives is not None:
                    refreshed = self.objectives.refresh()
                    self._report_objective_warnings(refreshed)
                if warp_repeats >= self.config.no_progress_limit:
                    # Terminal escalation for this (map, objective revision): the only ways
                    # back are an explicit new objective revision adopted through the goal
                    # store or a verified success of this same warp (docs/contracts.md).
                    goal = self.objectives.objective if self.objectives is not None else None
                    current_goal = (goal.objective_id, goal.revision) if goal else (None, None)
                    warp_retry_blocked = self.objectives is None or current_goal == (
                        frame.goal_id, frame.goal_revision
                    )
                if warp_retry_blocked:
                    result = ActionResult.rejected(
                        ErrorCode.E_NO_PROGRESS, "warp_battle_retry_limit",
                        decision_id=frame.decision_id, option_id=option_id, executor_ref=ENTER_WARP,
                    )
                else:
                    result = self.executor.execute(frame, option_id)
        except Exception as exc:  # an executor bug must not become an input or a crash loop
            result = ActionResult.rejected(
                ErrorCode.E_EMULATOR,
                f"{type(exc).__name__}: {exc}",
                decision_id=frame.decision_id,
                option_id=option_id,
            )
        if self.executor.last_emulator_frame is not None:
            self._frame_no = self.executor.last_emulator_frame
        self._log_direct_result(frame, option_id, result)
        if warp_key is not None:
            if self._interrupted_by_battle(result) and result.inputs_applied:
                self._warp_battle_interrupts[warp_key] = warp_repeats + 1
            elif result.status is ActionStatus.APPLIED and result.verified_outcome is True:
                self._warp_battle_interrupts.pop(warp_key, None)
        option = frame.get(option_id)
        if (result.status is ActionStatus.APPLIED and option_signature is not None
                and ineffective_eligible(frame.scene_id)
                and (option is None or ineffective_option_eligible(option))):
            self._progress.note_applied_option(option_id, option_signature)
        if self._progress_tracks_scene(frame.scene_id) or self._hybrid_no_progress_active:
            self._progress.note_decision(
                verified=(
                    result.status is ActionStatus.APPLIED
                    and result.verified_outcome is True
                    or result.progressed is True
                    or self._interrupted_by_battle(result)
                ),
                option_id=option_id,
                cycle_verified=(
                    result.status is ActionStatus.APPLIED
                    and result.verified_outcome is True
                ),
                repeat_eligible=self._progress_tracks_scene(frame.scene_id),
                menu=frame.scene_id in _FIELD_MENU_SCENES,
            )
        self._record_dialog_block(frame, option_id, result, source=source)
        self._record_result(frame, option_id, result)
        if decision_action:
            self.history.record(frame, option_id, result, self._goal_key(frame))
        notify = getattr(self.decider, "record_action_result", None)
        clear_autoplay_pending = getattr(self.decider, "clear_autoplay_pending", None)
        try:
            if callable(notify):
                notify(frame, result)
        finally:
            if callable(clear_autoplay_pending):
                clear_autoplay_pending()
        action_failed = result.status is not ActionStatus.APPLIED
        self._publish_observation(
            frame,
            stuck_kind="action_failed" if action_failed else None,
            details=(
                {
                    "option_id": option_id,
                    "status": result.status.value,
                    "error_code": result.error_code.value if result.error_code else None,
                    "reason": result.reason,
                    **(
                        {"failure_reason": result.failure_reason}
                        if result.failure_reason is not None
                        else {}
                    ),
                }
                if action_failed
                else None
            ),
            verification={
                option_id: {
                    "status": (
                        "passed"
                        if result.verified_outcome is True
                        else "failed"
                        if result.status is not ActionStatus.APPLIED
                        else "pending"
                    ),
                    "reason": result.reason,
                }
            },
        )

        if warp_retry_blocked:
            details = {
                "reason": result.reason,
                "option_id": option_id,
                "repeats": warp_repeats,
                "recovery_reason": RECOVERY_REASON_BLOCKED,
                **self._objective_ids(),
            }
            self.counters.stuck += 1
            self._emit(EventType.PROGRESS_STUCK, scene_id=frame.scene_id,
                       request_id=frame.decision_id, outcome="no_progress", details=details)
            # Genuinely terminal once the per-warp cap is exhausted: a CONTINUE sink must not
            # re-offer the same rejected warp and re-escalate every iteration (reviewer P1 #613).
            return self._stop_stuck(EscalationKind.NO_PROGRESS, frame.scene_id,
                                    ErrorCode.E_NO_PROGRESS, details, terminal=True)

        if result.progressed is True:
            self._finish_no_progress_recovery(clear_loop=result.non_positional_progress is True)
        if self._hybrid_no_progress_active and decision_action:
            self._hybrid_recovery_decisions += 1

        rejected_key = (
            (frame.scene_id, option_id, result.error_code)
            if result.status is ActionStatus.REJECTED and result.error_code in STALE_CODES
            else None
        )
        permanent = (
            result.status is ActionStatus.REJECTED
            and result.error_code in PERMANENT_REJECTED_CODES
        )
        if permanent:
            # Permanent rejection accounting is scoped like the postcondition counter: a new
            # objective revision or map retires the evidence, so a fresh valid goal on a reused
            # option id cannot inherit stale rejections and terminal-pause on its first one.
            # The key also carries the option's arguments: E_BAD_ARGS is about THIS call shape.
            scope = (self._goal_key(frame), frame.context.get("map"))
            if scope != self._permanent_rejection_scope:
                self._permanent_rejection_scope = scope
                self._permanent_rejection_attempts.clear()
            option = frame.get(option_id)
            permanent_key = (
                frame.scene_id, option_id, result.error_code,
                option_target_key(option) if option is not None else option_id,
                _executor_args_key(option),
            )
            repeats = self._permanent_rejection_attempts.get(permanent_key, 0) + 1
            self._permanent_rejection_attempts[permanent_key] = repeats
            if repeats >= PERMANENT_REJECTED_LIMIT:
                self._permanent_rejection_attempts.pop(permanent_key, None)
                self.counters.stuck += 1
                details = {"option_id": option_id, "repeats": repeats, **self._objective_ids()}
                # A permanent registry/emulator rejection is structural: the stop reason and
                # the escalation carry the real failure code, not generic E_NO_PROGRESS
                # (issue #133). Transient STALE_CODES keep their shape and their counter.
                details["error_code"] = result.error_code.value
                details["recovery_reason"] = (
                    RECOVERY_REASON_EMULATOR
                    if result.error_code is ErrorCode.E_EMULATOR
                    else "rejected_choice"
                )
                details["reason"] = (
                    f"repeated rejected action {option_id}: "
                    f"{result.error_code.value} ({repeats} repeats)"
                )
                self._emit(
                    EventType.PROGRESS_STUCK,
                    scene_id=frame.scene_id,
                    request_id=frame.decision_id,
                    outcome="rejected_choice",
                    details=details,
                )
                self._publish_observation(
                    frame, stuck_kind="edges_exhausted", details={"option_id": option_id}
                )
                return self._stop_stuck(
                    EscalationKind.NO_PROGRESS,
                    frame.scene_id,
                    result.error_code,
                    details,
                    # A repeated structural failure is a hard recovery limit: even a
                    # CONTINUE-answering sink must not churn the run (issue #133). The
                    # terminal policy stays the existing one: SAFE_PAUSE, sink STOP included.
                    terminal=True,
                )
        elif rejected_key is not None:
            repeats = self._rejected_choice_attempts.get(rejected_key, 0) + 1
            self._rejected_choice_attempts[rejected_key] = repeats
            if repeats >= 3:
                self._rejected_choice_attempts.pop(rejected_key, None)
                self.counters.stuck += 1
                self._emit(
                    EventType.PROGRESS_STUCK,
                    scene_id=frame.scene_id,
                    request_id=frame.decision_id,
                    outcome="rejected_choice",
                    details={"option_id": option_id, "repeats": repeats, **self._objective_ids()},
                )
                self._publish_observation(
                    frame, stuck_kind="edges_exhausted", details={"option_id": option_id}
                )
                return self._stop_stuck(
                    EscalationKind.NO_PROGRESS,
                    frame.scene_id,
                    ErrorCode.E_NO_PROGRESS,
                    {"option_id": option_id, "repeats": repeats},
                )
        elif result.status is ActionStatus.APPLIED:
            for key in tuple(self._rejected_choice_attempts):
                if key[:2] == (frame.scene_id, option_id):
                    self._rejected_choice_attempts.pop(key, None)

        scope = (self._goal_key(frame), frame.context.get("map"))
        if scope != self._postcondition_scope:
            self._postcondition_scope = scope
            self._postcondition_attempts.clear()

        if result.error_code is ErrorCode.E_POSTCONDITION_NOT_MET:
            postcondition_key = (frame.scene_id, option_id)
            option = frame.get(option_id)
            limit = option.facts.get("postcondition_failure_limit") if option else None
            if self._note_postcondition_attempt(postcondition_key, limit=limit):
                self.counters.stuck += 1
                self._emit(
                    EventType.PROGRESS_STUCK,
                    scene_id=frame.scene_id,
                    request_id=frame.decision_id,
                    outcome="postcondition_failure",
                    details={
                        "option_id": option_id,
                        "repeats": self.config.no_progress_limit,
                        "scope": "objective+map",
                        "recovery_reason": "postcondition_failed",
                        **self._objective_ids(),
                    },
                )
                self._publish_observation(
                    frame,
                    stuck_kind="failed_postcondition",
                    details={"option_id": option_id},
                )
                self._postcondition_attempts.pop(postcondition_key, None)
                return self._stop_stuck(
                    EscalationKind.NO_PROGRESS,
                    frame.scene_id,
                    ErrorCode.E_NO_PROGRESS,
                    {"option_id": option_id, "repeats": self.config.no_progress_limit,
                     "recovery_reason": "postcondition_failed"},
                )
        elif result.status is ActionStatus.APPLIED:
            self._postcondition_attempts.pop((frame.scene_id, option_id), None)

        self._without_progress = None  # the agent has seen the note and acted on it
        if self._busy_streak:
            self._handed_over = None  # let the button work before asking again
        if result.progressed is True:
            self._attempts.clear()
            # Executor-proven durable progress retires the permanent rejection evidence too:
            # a real step forward means the structural suspicion is stale and must re-arm
            # (issue #133 review), exactly like every other failure counter here.
            self._permanent_rejection_attempts.clear()
            # Executor-proven durable progress retires loop evidence: a real step forward
            # means the closed-loop suspicion is stale and must re-arm (issue #35 review).
            # Retire ONLY on genuinely non-positional progress: a two-map warp ping changes
            # position (progressed=True) on every action yet is exactly the loop, so clearing
            # every action would blind the detector (#35 review R3 regression).
            self._progress.reset_window(
                now=self.clock(),
                iteration=self.counters.iterations,
                clear_loop=result.non_positional_progress is True,
            )

        text_wait_changed_state = (
            option is not None
            and option.executor_ref in {"dialog.wait_for_text", "dialog.advance_text"}
            and result.status is ActionStatus.APPLIED
            and result.verified_outcome is True
            and result.before_hash is not None
            and result.after_hash is not None
            and result.before_hash != result.after_hash
        )
        if decision_action and result.progressed is not True and not text_wait_changed_state:
            target_key = option_target_key(option) if option is not None else option_id
            key = (frame.scene_id, option_id, target_key, frame.state_fingerprint)
            if self._note_attempt(key):
                self.counters.stuck += 1
                self._emit(
                    EventType.PROGRESS_STUCK,
                    scene_id=frame.scene_id,
                    request_id=frame.decision_id,
                    outcome="no_progress",
                    details={
                        "option_id": option_id,
                        "fingerprint": frame.state_fingerprint,
                        "repeats": self.config.no_progress_limit,
                        "window": self.config.no_progress_window,
                        "recovery_reason": RECOVERY_REASON_NO_EFFECT,
                        **self._objective_ids(),
                    },
                )
                self._publish_observation(
                    frame, stuck_kind="edges_exhausted", details={"option_id": option_id}
                )
                self._attempts.pop(key, None)
                return self._stop_stuck(
                    EscalationKind.NO_PROGRESS,
                    frame.scene_id,
                    ErrorCode.E_NO_PROGRESS,
                    {"option_id": option_id, "repeats": self.config.no_progress_limit,
                     "recovery_reason": RECOVERY_REASON_NO_EFFECT},
                )
        return None

    def _note_attempt(self, key: tuple[str, str, str]) -> bool:
        """Record one attempt; True when the key reached ``no_progress_limit`` inside the window."""
        cfg = self.config
        history = self._attempts.setdefault(key, deque())
        history.append(self.counters.iterations)
        while history and self.counters.iterations - history[0] >= cfg.no_progress_window:
            history.popleft()
        if len(self._attempts) > 512:  # bounded memory: drop the oldest-touched keys
            for old in list(self._attempts)[:128]:
                if old != key:
                    self._attempts.pop(old, None)
        return len(history) >= cfg.no_progress_limit

    def _note_postcondition_attempt(
        self, key: tuple[str, str], *, limit: int | None = None
    ) -> bool:
        """Count failures until this option succeeds or its objective/map scope changes."""
        count = self._postcondition_attempts.get(key, 0) + 1
        self._postcondition_attempts[key] = count
        return count >= (limit if limit is not None else self.config.no_progress_limit)

    @staticmethod
    def _is_dialog_block(result: ActionResult) -> bool:
        return (
            result.status is ActionStatus.INTERRUPTED
            and result.error_code is ErrorCode.E_INTERRUPTED_SCENE
            and result.progressed is False
            and result.dialog_fingerprint is not None
        )

    @staticmethod
    def _interrupted_by_battle(result: ActionResult) -> bool:
        """A field macro handing control to a battle made meaningful progress."""
        return (
            result.status is ActionStatus.INTERRUPTED
            and result.error_code is ErrorCode.E_INTERRUPTED_SCENE
            and (result.interrupted_scene or "").startswith("battle.")
        )

    def _record_dialog_block(
        self,
        frame: DecisionFrame,
        option_id: str,
        result: ActionResult,
        *,
        source: str,
    ) -> None:
        """Keep consecutive dialog-only decider outcomes across their forced dialog scenes."""
        if source not in {"decider", "route"}:
            return
        if not self._is_dialog_block(result):
            return
        option = frame.get(option_id)
        record = {
            "option_id": option_id,
            "scene_id": frame.scene_id,
            "state_fingerprint": frame.state_fingerprint,
            "status": result.status.value,
            "error_code": result.error_code.value,
            "executor_ref": frame.get(option_id).executor_ref if frame.get(option_id) else None,
            "progressed": result.progressed,
            "dialog_fingerprint": result.dialog_fingerprint,
            "target_key": option_target_key(option) if option is not None else option_id,
            "goal_key": self._goal_key(frame),
            "relevant_state": relevant_state_signature(self._last_snapshot),
        }
        self._dialog_blocks.append(record)

    def _record_result(self, frame: DecisionFrame, option_id: str, result: ActionResult) -> None:
        if isinstance(self.objectives, ObjectiveSession):
            self.objectives.record_dex_action(frame, frame.get(option_id), result)
        if self._last_snapshot is not None and isinstance(self.perceiver, Perceiver):
            builder = self.perceiver.builders.for_scene(frame.scene_id)
            if isinstance(builder, FieldBuilder):
                builder.record_action_result(
                    self._last_snapshot, frame, option_id, result,
                    window=self.config.no_progress_window,
                )
        for index, step in enumerate(result.input_trace):
            if step.kind == "tap":
                self._emit(
                    EventType.ACTION_INPUT,
                    scene_id=frame.scene_id,
                    request_id=frame.decision_id,
                    details={
                        "index": index,
                        "buttons": list(step.buttons),
                        "hold_frames": step.hold_frames,
                        "wait_frames": step.wait_frames,
                    },
                )
        base = {
            "option_id": option_id,
            "status": result.status.value,
            "error_code": result.error_code.value if result.error_code else None,
            "reason": result.reason,
            "elapsed_frames": result.elapsed_frames,
            "before_hash": result.before_hash,
            "after_hash": result.after_hash,
            "verified": result.verified_outcome,
            "progressed": result.progressed,
            "dialog_fingerprint": result.dialog_fingerprint,
            "dialog_text": list(result.dialog_text),
            "inputs": sum(1 for s in result.input_trace if s.kind == "tap"),
        }
        status = result.status
        if status is ActionStatus.APPLIED:
            self._scene_escalations.clear()
            self.counters.actions_applied += 1
            if result.verified_outcome:
                self.counters.actions_verified += 1
                self.coverage.verified(frame.scene_id)
            self._emit(
                EventType.ACTION_VERIFIED,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                outcome=status.value,
                details=base,
            )
            self._record_applied_walk_refusal(frame, option_id, result)
            return
        if not self._is_dialog_block(result):
            option = frame.get(option_id)
            map_ = getattr(self._last_snapshot, "map", None)
            player = getattr(map_, "player", None)
            identity = getattr(map_, "identity", None)
            record = {
                "option_id": option_id,
                "scene_id": frame.scene_id,
                "state_fingerprint": frame.state_fingerprint,
                "status": status.value,
                "error_code": result.error_code.value if result.error_code else "",
                "executor_ref": option.executor_ref if option is not None else None,
                "progressed": result.progressed,
                "dialog_fingerprint": result.dialog_fingerprint,
                "interrupted_scene": result.interrupted_scene,
                "failure_reason": result.failure_reason or result.reason,
                "target_key": option_target_key(option) if option is not None else option_id,
                "goal_key": self._goal_key(frame),
                "relevant_state": relevant_state_signature(self._last_snapshot),
                "map_key": (identity.group, identity.number)
                if map_ is not None and identity is not None else None,
                "tile": (player.x, player.y)
                if map_ is not None and player is not None else None,
            }
            if (
                frame.scene_id == "field.free"
                and option_id.startswith("warp:")
                and "map_unchanged" in str(record["failure_reason"])
            ):
                self._warp_blocks.append(record)
            else:
                self._recent_failed.append(record)
        if status is ActionStatus.REJECTED:
            self.counters.actions_rejected += 1
            if result.error_code in STALE_CODES:
                self.coverage.stale(frame.scene_id)
            self._emit(
                EventType.OPTION_REJECTED,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                outcome=status.value,
                details=base,
            )
        elif status is ActionStatus.INTERRUPTED:
            self.counters.actions_interrupted += 1
            self._emit(
                EventType.ACTION_INTERRUPTED,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                outcome=status.value,
                details=base,
            )
        else:
            self.counters.actions_failed += 1
            self._emit(
                EventType.ACTION_FAILED,
                scene_id=frame.scene_id,
                request_id=frame.decision_id,
                outcome=status.value,
                details=base,
            )

    def _record_applied_walk_refusal(
        self, frame: DecisionFrame, option_id: str, result: ActionResult
    ) -> None:
        """Record a walk the game refused while the action was still ``APPLIED`` (#948/#950).

        A wall-bash is a tap the map declined: the executor returns ``APPLIED`` with no
        movement, so the old producer never wrote it to ``_recent_failed`` and the child
        re-offered the same direction first.  This captures only *walk* controls that did
        not move and that the game did not interrupt, and binds the refusal to the exact
        map + tile it happened on so the builder can demote it there and nowhere else.
        """
        if (
            self._last_snapshot is None
            or frame.scene_id != "field.free"
            or not option_id.startswith("ctl:walk:")
            or result.progressed is not False
            or result.interrupted_scene
        ):
            return
        map_ = getattr(self._last_snapshot, "map", None)
        player = getattr(map_, "player", None)
        identity = getattr(map_, "identity", None)
        if map_ is None or player is None or identity is None:
            return  # fail open: no provenance, no refusal record
        option = frame.get(option_id)
        self._recent_failed.append({
            "option_id": option_id,
            "scene_id": frame.scene_id,
            "state_fingerprint": frame.state_fingerprint,
            "status": ActionStatus.APPLIED.value,
            "error_code": "E_WALK_REFUSED",
            "executor_ref": option.executor_ref if option is not None else None,
            "progressed": False,
            "dialog_fingerprint": result.dialog_fingerprint,
            "interrupted_scene": None,
            "failure_reason": "walk refused (did not move)",
            "target_key": option_target_key(option) if option is not None else option_id,
            "goal_key": self._goal_key(frame),
            "relevant_state": relevant_state_signature(self._last_snapshot),
            "map_key": (identity.group, identity.number),
            "tile": (player.x, player.y),
        })

    def _note_new_view(self, frame: DecisionFrame | None, progressed: bool, now: float) -> None:
        """Open mode: reading through menus is no standstill as long as every page is a new one."""
        if progressed:
            self._views.clear()
        if not self.config.hand_over or frame is None or frame.scene_id.startswith("field."):
            return
        view = frame.state_fingerprint, tuple(frame.context.get("screen_text") or ())
        if view not in self._views:
            self._views.add(view)
            self._attempts.clear()
            self._progress.reset_window(now=now, iteration=self.counters.iterations)

    # -- escalation -------------------------------------------------------------------------------

    def _escalate(
        self,
        kind: EscalationKind,
        scene_id: str | None,
        code: ErrorCode | None,
        details: Mapping[str, Any],
        *,
        terminal: bool = False,
        pause_details: Mapping[str, Any] | None = None,
    ) -> RunStatus | None:
        if self.objectives is not None and kind in (EscalationKind.NO_PROGRESS,
                                                    EscalationKind.BUSY_STUCK):
            self.objectives.tracker.note_stuck({"source": kind.value, "scene": scene_id})
            review_status = self._dispatch_reviews()
            if review_status is not None:
                return review_status
        if self.config.hand_over and code is ErrorCode.E_NO_PROGRESS:
            self._without_progress = str(details.get("reason") or details.get("option_id") or kind)
            self._stop_reason_override, self._verdict = None, "other"
            for evidence in (self._attempts, self._postcondition_attempts,
                             self._rejected_choice_attempts, self._warp_battle_interrupts):
                evidence.clear()
            self._progress.reset_window(now=self.clock(), iteration=self.counters.iterations,
                                        clear_loop=True)
            return None
        if self.config.hand_over and code not in _STILL_STOPS:
            self._handed_over = f"The runner could not go on here: {kind.value}"
            self._stop_reason_override, self._verdict = None, "other"
            self._emit(EventType.RUNTIME_DEGRADED, scene_id=scene_id, outcome="handed_over",
                       details={"kind": kind.value, "error_code": code.value if code else None})
            settle = getattr(self.perceiver, "settle", None)
            if callable(settle):
                settle(HAND_OVER_FRAMES)  # nothing can change while no time passes
            return None
        self.counters.escalations += 1
        self.coverage.escalated(scene_id or "scene.unknown")
        # Every escalation the sink answers names its typed recovery reason (issue #133): a
        # recorded failure recovers or pauses with a clear reason instead of an untyped kind.
        details = {**details, "recovery_reason": _blocked_path_reason(kind, details)}
        self._emit(
            EventType.ESCALATION_REQUESTED,
            scene_id=scene_id,
            outcome=kind.value,
            details={
                "kind": kind.value,
                "error_code": code.value if code else None,
                **details,
            },
        )
        if kind is EscalationKind.NO_PROGRESS and not terminal:
            recover = getattr(self.decider, "request_no_progress_recovery", None)
            if self._hybrid_no_progress_active:
                # A second exhausted window must stop even if a custom sink says CONTINUE.
                terminal = True
            elif callable(recover) and recover():
                self._hybrid_no_progress_active = True
                self._hybrid_recovery_decisions = 0
                self._attempts.clear()
                self._postcondition_attempts.clear()
                self._rejected_choice_attempts.clear()
                self._permanent_rejection_attempts.clear()
                self._progress.reset_window(now=self.clock(), iteration=self.counters.iterations,
                                            clear_loop=True)
                self._stop_reason_override = None
                self._verdict = "other"
                return None
        request = EscalationRequest(kind, scene_id, self.counters.iterations, code, dict(details))
        response = self._ask_sink(request)
        if terminal:
            return RunStatus.SAFE_PAUSE
        status = self._apply_response(kind, response, pause_details=pause_details)
        if status is None and kind in _CANNOT_ACT_KINDS and self.config.scene_escalation_budget:
            key = scene_id or "scene.unknown"
            n = self._scene_escalations[key] = self._scene_escalations.get(key, 0) + 1
            if n >= self.config.scene_escalation_budget:
                self._emit(
                    EventType.RUNTIME_BLOCKED,
                    scene_id=scene_id,
                    outcome="scene_escalation_budget",
                    details={"kind": kind.value, "escalations": n, "scene": key},
                )
                return RunStatus.SAFE_PAUSE
        return status

    def _ask_sink(self, request: EscalationRequest) -> EscalationResponse:
        try:
            return self.escalation.escalate(request)
        except Exception as exc:  # a broken sink must not turn into inputs: pause
            self._emit(
                EventType.RUNTIME_DEGRADED,
                details={"escalation_sink": f"{type(exc).__name__}: {exc}"},
            )
            return EscalationResponse(EscalationAction.PAUSE, "sink failed")

    def _apply_response(
        self,
        kind: EscalationKind,
        response: EscalationResponse,
        *,
        pause_details: Mapping[str, Any] | None = None,
    ) -> RunStatus | None:
        if response.action is EscalationAction.CONTINUE:
            return None
        if response.action is EscalationAction.STOP:
            self._emit(EventType.RUNTIME_BLOCKED, outcome="stopped", details={"kind": kind.value})
            return RunStatus.STOPPED
        if self._verdict == "other":
            self._verdict = "escalated"
        if self._stop_reason_override is None:
            details: dict[str, Any] = {"kind": kind.value}
            if kind in (EscalationKind.NO_LEGAL_OPTION,
                        EscalationKind.DECIDER_FAILED) and pause_details:
                details.update(pause_details)
            self._stop_reason_override = ("escalated", details)
        if bool(
            getattr(self.decider, "supervisor_control", False)
            or getattr(self.decider, "external_control", False)
        ):
            self._emit(
                EventType.RUNTIME_PAUSED,
                outcome="safe_pause",
                details={"reason": "escalation", "kind": kind.value},
            )
            return RunStatus.SAFE_PAUSE
        self._emit(
            EventType.RUNTIME_BLOCKED,
            outcome="escalated",
            details={"kind": kind.value},
        )
        return RunStatus.ESCALATED

    # -- objectives (contracts v1.3) --------------------------------------------------------------

    def _objective_sink(self, event_type: str, details: Mapping[str, Any]) -> None:
        """The tracker's ``progress.*`` events go to the event log like any runner event."""
        self._emit(EventType(event_type), source="objective", details=dict(details))

    def _objective_ids(self) -> dict[str, Any]:
        obj = self.objectives.objective if self.objectives is not None else None
        return {} if obj is None else {"objective_id": obj.objective_id, "revision": obj.revision}

    def _objective_refresh(self) -> RunStatus | None:
        """Start of an iteration: read the file, report what was wrong with it, fix the goal."""
        session = self.objectives
        assert session is not None
        with self._objective_lock:
            refreshed = session.refresh()
            self._report_objective_warnings(refreshed)
        return None

    def _report_objective_warnings(self, refreshed: Any) -> None:
        for warning in refreshed.warnings:
            self.counters.objective_warnings += 1
            if is_objective_rejection(warning):
                field = warning.reasons[0].field if warning.reasons else "objective"
                print(
                    f"WARN objective rejected: {warning.code} {field}".rstrip(),
                    file=sys.stderr,
                    flush=True,
                )
            self._emit(
                EventType.RUNTIME_DEGRADED,
                source="objective",
                outcome=warning.code,
                details={
                    "component": "objective_store",
                    "code": warning.code,
                    "detail": warning.detail,
                    "revision": warning.revision,
                    "reasons": [r.as_dict() for r in warning.reasons],
                    "kept": (
                        self.objectives.objective.objective_id
                        if self.objectives is not None and self.objectives.objective
                        else None
                    ),
                },
            )

    def _refresh_pending_frame(self, frame: DecisionFrame) -> DecisionFrame | None:
        """Rebuild a pending decision against the same RAM snapshot after a goal revision."""
        with self._objective_lock:
            if self.objectives is None or self._last_snapshot is None:
                return None
            refreshed = self.objectives.refresh()
            self._report_objective_warnings(refreshed)
            objective = self.objectives.objective
            objective_key = (
                (objective.objective_id, objective.revision) if objective is not None else None
            )
            if objective_key == self._pending_objective_key:
                return None
            rebuilt = self.perceiver._perceive(
                frame.decision_id,
                self._previous,
                (),
                confirm=False,
                snapshot=self._last_snapshot,
                **({"hand_over": self._perceived_as} if self._perceived_as else {}),
            ).frame
            if rebuilt is not None and self.config.hand_over:
                kept = {key: frame.context[key] for key in ("party", "without_progress")
                        if key in frame.context}
                rebuilt = without_leaks(rebuilt.model_copy(
                    update={"context": freeze({**rebuilt.context, **kept})}))
            if rebuilt is not None:
                self.history.observe(rebuilt, self._goal_key(rebuilt))
                self._pending_objective_key = objective_key
            return rebuilt

    def _dispatch_reviews(self) -> RunStatus | None:
        session = self.objectives
        assert session is not None
        status = None
        for review in session.take_reviews():
            self.counters.objective_reviews = min(
                (1 << 31) - 1, self.counters.objective_reviews + 1)
            details = {"objective_id": review.objective_id, "revision": review.revision,
                       "trigger": "stuck", "review_pending": session.review_pending,
                       "trigger_details": dict(review.details)}
            self._emit(EventType.ESCALATION_REQUESTED, outcome="objective_review",
                       details={"kind": "objective_review", "error_code": None, **details})
            request = EscalationRequest(EscalationKind.OBJECTIVE_REVIEW, self._entered,
                                        self.counters.iterations, None, details)
            response = self._ask_sink(request)
            current = session.store.current()
            # A retired request cannot pause/stop a concurrent successor.
            if current is not None and (current.objective_id, current.revision) == (
                    review.objective_id, review.revision):
                status = status or self._apply_response(EscalationKind.OBJECTIVE_REVIEW, response)
        return status

    def _objective_observe(self, perception: Perception) -> RunStatus | None:
        session = self.objectives
        assert session is not None
        snapshot = perception.snapshot
        self._last_snapshot = snapshot
        with self._objective_lock:
            session.observe(
                snapshot,
                safe_boundary=self._objective_safe_boundary(perception),
                clear_completed=self.config.on_objective_done == "continue",
            )  # completion is recorded only at the safe boundary
        review_status = self._dispatch_reviews()
        if review_status is not None:
            return review_status
        if self._objective_safe_boundary(perception):
            with self._objective_lock:
                if session.story_complete_if_current():
                    self._emit(EventType.RUNTIME_PAUSED, source="objective",
                               outcome="story_complete",
                               details={"reason": "story_complete"})
                    return RunStatus.SAFE_PAUSE
        if session.fallback_error is not None and self._objective_safe_boundary(perception):
            self._emit(EventType.RUNTIME_PAUSED, source="objective", outcome="fallback_unavailable",
                       details={"reason": session.fallback_error})
            return RunStatus.SAFE_PAUSE
        return None

    @staticmethod
    def _objective_safe_boundary(perception: Perception) -> bool:
        """Fresh-RAM idle scene with known non-battle controls: the only handoff boundary."""
        if perception.kind not in (PerceptionKind.READY, PerceptionKind.NO_OPTIONS):
            return False
        if perception.scene.scene_id not in IDLE_SCENE_IDS:
            return False
        snapshot = perception.snapshot
        if not snapshot.usable:
            return False
        battle = getattr(snapshot, "battle", None)
        if getattr(battle, "active", False):
            return False
        ui = snapshot.ui
        if ui is not None:
            if not ui.valid or ui.main.in_battle is not False:
                return False
        return True

    def _objective_waits(self, perception: Perception) -> bool:
        """A finished objective does not start a new free-roaming decision."""
        session = self.objectives
        if session is None or self.config.on_objective_done == "continue":
            return False
        if not session.done and session.hold_waiting_reason is None:
            return False
        if self.config.ignore_objective and session.completed:
            return False  # headless opt-out: a satisfied success probe is not a stop
        return self._objective_safe_boundary(perception)

    def _wait_for_objective(self, perception: Perception) -> RunStatus | None:
        session = self.objectives
        assert session is not None
        obj = session.objective
        info = {
            "reason": "waiting_objective",
            "objective_id": obj.objective_id if obj else None,
            "revision": obj.revision if obj else None,
            "completed": session.completed,
            "on_objective_done": self.config.on_objective_done,
        }
        if session.hold_waiting_reason is not None:
            info["reason"] = "WAITING_OBJECTIVE"
            info["detail"] = session.hold_waiting_reason
        scene_id = perception.scene.scene_id
        if self.config.on_objective_done == "pause":
            self._emit(
                EventType.RUNTIME_PAUSED,
                scene_id=scene_id,
                outcome="waiting_objective",
                details=info,
            )
            return RunStatus.WAITING_OBJECTIVE
        # hold: alive, no input, one bounded look at the file per iteration
        self.counters.objective_idle += 1
        if not self._holding:
            self._holding = True
            self._emit(EventType.RUNTIME_PAUSED, scene_id=scene_id, outcome="holding", details=info)
        if self.config.hold_idle_frames:
            self.executor.settle(self.config.hold_idle_frames)
        if self.config.hold_poll_s:
            self._sleep(self.config.hold_poll_s)
        return None

    def _leave_hold(self) -> None:
        if self._holding:
            self._holding = False
            self._emit(EventType.RUNTIME_RESUMED, details={"reason": "objective_changed"})

    def _agent_wait_liveness(
        self, frame_id: str | None, since_frame_id: str | None, elapsed_s: float
    ) -> None:
        """Typed telemetry for an agent decision wait that is still open after one interval.

        The external decider keeps the published frame and keeps waiting for the agent's
        choice (a late answer is accepted). This observer only makes the long wait visible;
        it never retires the frame, never emits a choice, and never relaxes the identity.
        """
        details: dict[str, Any] = {
            "elapsed_s": round(elapsed_s, 3),
            "frame_id": frame_id,
        }
        if since_frame_id is not None:
            details["since_frame_id"] = since_frame_id
        self._emit(
            EventType.DECISION_SYSTEMONE_WAITING,
            provider="agent",
            outcome="waiting",
            request_id=frame_id,
            public_visibility=True,
            details=details,
        )

    # -- events -----------------------------------------------------------------------------------

    def _emit(self, type: EventType, **kw: Any) -> None:
        kw.setdefault("emulator_frame", self._frame_no)
        self.events.emit(type, **kw)
        event_type = type.value
        scene = kw.get("scene_id")
        kind = (
            event_type.removeprefix("battle.")
            if event_type in {"battle.caught", "battle.won", "battle.lost"}
            else "milestone"
            if event_type == "progress.milestone_completed"
            else "faint"
            if scene == "battle.faint"
            else "level_up"
            if scene == "battle.level_up"
            else None
        )
        if kind:
            self._briefing_public_events.append({"kind": kind, "outcome": kw.get("outcome")})
