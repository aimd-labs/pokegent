"""A verified, repeatable field macro is work - not a no-progress stall.

Live shape (Kindle Road Seadra hunt, runs live-0774/0775/0776): the rod cast
(``executor_ref == "field.fish"``) was offered, executed and verified on the same
field fingerprint again and again while the hunt waited for a bite.  A cast that
bites nothing changes nothing durable, so the generic guard's premise - "same
option, same fingerprint, no progress => stuck" - is wrong for it: the macro really
ran, advanced the emulator through a bounded verifier and reported ``applied``.
Before this fix the 8th identical cast escalated ``E_NO_PROGRESS`` with
``repeated action without progress: <option> (8 repeats)`` and the supervisor rolled
the run over mid-grind.

These tests use the real Runner with synthetic frames and a fake executor: no ROM,
no provider, no emulator, no wall clock.  The negative controls pin that the guard
stays armed for ordinary options and for a cast that does not verify.
"""

from test_probe_primitives import snapshot

from pokegent.actions._exec.models import ActionResult
from pokegent.errors import ErrorCode
from pokegent.events import EventType, MemoryEventLog
from pokegent.loop import PauseOnEscalation, Runner, RunnerConfig, RunStatus
from pokegent.options.models import ChoiceResult, DecisionFrame, Legality, Option
from pokegent.pipeline import Perception, PerceptionKind
from pokegent.state.scenes import SceneResult

SCENE = "field.free"
CAST = "item:264:none"
ROD = "field.fish"
FINGERPRINT = "sha256:" + "0" * 64  # constant: the field state never changes


class _Decider:
    supervisor_control = False
    external_control = False

    def __init__(self, choice=CAST):
        self.choice = choice

    def decide(self, _frame):
        return ChoiceResult(option_id=self.choice, provider_id="agent", model_id="m1")


class _CastExecutor:
    """Every cast is applied and verified yet changes no durable state (nothing bit)."""

    actor = None
    last_emulator_frame = None
    perceiver = True
    executors = {}

    def __init__(self, *, verified=True):
        self.calls = 0
        self.verified = verified

    def execute(self, frame, option_id):
        self.calls += 1
        return ActionResult(
            status="applied",
            option_id=option_id,
            progressed=False,
            verified_outcome=self.verified,
        )


class _RejectingExecutor(_CastExecutor):
    def execute(self, frame, option_id):
        self.calls += 1
        return ActionResult.rejected(
            ErrorCode.E_NOT_CHOOSEABLE, "synthetic rejection", option_id=option_id
        )


class _Perceiver:
    """One legal option, one constant fingerprint: the attempt key never changes."""

    def __init__(self, *, executor_ref=ROD, option_id=CAST):
        self.seq = 0
        self.executor_ref = executor_ref
        self.option_id = option_id

    def goal_view(self):
        return None

    def perceive(self, decision_id, *_args, **_kwargs):
        self.seq += 1
        snap = snapshot()
        frame = DecisionFrame(
            decision_id=str(decision_id),
            run_id="synthetic",
            snapshot_seq=self.seq,
            scene_id=SCENE,
            scene_confidence=1,
            goal_id=None,
            goal_revision=None,
            state_fingerprint=FINGERPRINT,
            context={"map": "Kindle Road"},
            options=(
                Option(
                    id=self.option_id,
                    label=self.option_id,
                    legality=Legality.LEGAL,
                    executor_ref=self.executor_ref,
                    executor_args={"item": 264},
                ),
            ),
        )
        return Perception(
            PerceptionKind.READY, snap, SceneResult(scene_id=SCENE, confidence=1), frame
        )


def _run(executor, *, perceiver=None, choice=CAST, max_steps=20, no_progress_limit=8):
    events = MemoryEventLog("synthetic")
    runner = Runner(
        decider=_Decider(choice),
        executor=executor,
        events=events,
        perceiver=perceiver if perceiver is not None else _Perceiver(),
        escalation=PauseOnEscalation(),
        config=RunnerConfig(max_steps=max_steps, no_progress_limit=no_progress_limit),
    )
    return runner.run(), events


# -- positive contract: a verified repeatable cast keeps the run alive -----------------------------


def test_verified_rod_casts_do_not_count_as_no_progress():
    executor = _CastExecutor()
    summary, events = _run(executor, max_steps=20, no_progress_limit=8)

    # Before the fix: 8 casts, E_NO_PROGRESS, SAFE_PAUSE ("repeated action without progress").
    assert executor.calls == 20
    assert summary.status is RunStatus.MAX_STEPS
    assert summary.verdict != "no_progress"
    assert not events.of_type(EventType.PROGRESS_STUCK)


def test_verified_rod_casts_do_not_trip_the_decision_limit_either():
    # decision_limit tracks decisions since durable progress; an unchanged field state never
    # retires it, so the cast has to refresh the window itself or the run stops at step 9.
    executor = _CastExecutor()
    summary, _events = _run(executor, max_steps=12, no_progress_limit=2)

    assert executor.calls == 12
    assert summary.status is RunStatus.MAX_STEPS


# -- negative controls: the guard stays armed where it belongs -----------------------------------


def test_ordinary_option_still_stops_at_the_generic_limit():
    executor = _CastExecutor()
    summary, events = _run(
        executor,
        perceiver=_Perceiver(executor_ref="field.move", option_id="walk"),
        choice="walk",
    )

    assert summary.status is RunStatus.ESCALATED
    assert executor.calls == 8
    # The sink may answer the stop either way; the stuck evidence is the contract here.
    assert summary.verdict in {"no_progress", "escalated"}
    stuck = events.of_type(EventType.PROGRESS_STUCK)[-1]
    assert stuck.details["option_id"] == "walk"
    assert summary.stop_details["reason"].startswith("repeated action without progress")
    # Typed recovery reasons landed on the next line only; a main-based recut has no such key.
    if "recovery_reason" in stuck.details:
        assert stuck.details["recovery_reason"] == "no_effect_action"


def test_unverified_rod_cast_still_counts_as_a_stall():
    # A cast the executor could not prove is not work: the ordinary guard must bound it.
    executor = _RejectingExecutor()
    summary, _events = _run(executor)

    assert summary.status is RunStatus.ESCALATED
    assert summary.verdict == "no_progress"
    assert executor.calls == 8


def test_unverified_but_applied_rod_cast_still_counts_as_a_stall():
    executor = _CastExecutor(verified=False)
    summary, _events = _run(executor)

    assert summary.status is RunStatus.ESCALATED
    assert summary.verdict == "no_progress"
    assert executor.calls == 8


# -- the advisory ineffective-option counter must exempt the same proven work ----------------------
#
# Live-0783 (Three Island Berry Forest pond, 15:12:41Z): three verified rod casts on one unchanged
# field signature emitted ``options.ineffective`` for ``item:264:none`` with count 3, flagged the
# option ``ineffective`` and sank it to the end of the list the decider reads - the same wrong
# premise as the stall guard (a cast that bit nothing is the grind), in a second counter.


def test_verified_rod_casts_are_not_reported_ineffective():
    executor = _CastExecutor()
    summary, events = _run(executor, max_steps=6, no_progress_limit=8)

    assert executor.calls == 6
    assert summary.status is RunStatus.MAX_STEPS
    assert not events.of_type(EventType.OPTIONS_INEFFECTIVE)


def test_unverified_rod_cast_still_reads_ineffective():
    # Fail-closed: an applied cast the executor could not prove is not exempt from the counter.
    executor = _CastExecutor(verified=False)
    _summary, events = _run(executor, max_steps=5, no_progress_limit=8)

    hits = events.of_type(EventType.OPTIONS_INEFFECTIVE)
    assert [(h.details["option_id"], h.details["count"]) for h in hits] == [(CAST, 3)]


def test_ordinary_option_still_reads_ineffective():
    executor = _CastExecutor()
    _summary, events = _run(
        executor,
        perceiver=_Perceiver(executor_ref="field.move", option_id="walk"),
        choice="walk",
        max_steps=5,
        no_progress_limit=8,
    )

    hits = events.of_type(EventType.OPTIONS_INEFFECTIVE)
    assert [(h.details["option_id"], h.details["count"]) for h in hits] == [("walk", 3)]
