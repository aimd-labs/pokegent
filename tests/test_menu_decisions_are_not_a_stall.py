"""Menu navigation is decisions, not a stall: browsing a party must not kill the run.

Live shape (runs live-0754 / live-0777): after a field action the agent opened the
start menu, walked its party list, cancelled out and closed it - six or seven
distinct option ids, none of them repeating, and a field fingerprint that by
definition cannot see menu state.  ``ProgressMonitor.decision_limit`` counted
those decisions against the same bound as a grind, reached 8 and the runner
escalated ``E_NO_PROGRESS`` with ``reason: "decision_limit:8"``.  The supervisor
then rolled the run over, and the successor resumed inside the very menu that
tripped the guard, so the cycle could repeat.

The bound has to stay, but it must be spent where the fingerprint can observe
work: a field grind.  Menu scenes therefore get their own, larger budget
(``no_progress_limit * 3`` by default) reported as ``menu_limit:<n>`` so a menu
that is genuinely stuck is still stopped, just not before an ordinary party
screen or a TM teach can finish.

These tests drive the real Runner with synthetic frames and a fake executor: no
ROM, no provider, no emulator, no wall clock.
"""

from test_probe_primitives import snapshot

from pokegent.actions._exec.models import ActionResult
from pokegent.events import EventType, MemoryEventLog
from pokegent.loop import PauseOnEscalation, Runner, RunnerConfig, RunStatus
from pokegent.options.models import ChoiceResult, DecisionFrame, Legality, Option
from pokegent.pipeline import Perception, PerceptionKind
from pokegent.state.scenes import SceneResult

FINGERPRINT = "sha256:" + "0" * 64  # constant: nothing durable ever changes
PARTY = (
    "start:pokemon",
    "party:aaaaaaaa",
    "party_action:cancel",
    "party:cancel",
    "start:exit",
    "open_start",
)


class _Decider:
    supervisor_control = False
    external_control = False

    def decide(self, frame):
        return ChoiceResult(option_id=frame.options[0].id, provider_id="agent", model_id="m1")


class _NoOpExecutor:
    """Applied and verified, yet no durable change: exactly a menu round trip."""

    actor = None
    last_emulator_frame = None
    perceiver = True
    executors = {}

    def __init__(self):
        self.calls = 0

    def execute(self, frame, option_id):
        self.calls += 1
        return ActionResult(
            status="applied", option_id=option_id, progressed=False, verified_outcome=True
        )


class _CyclingPerceiver:
    """One scene, a rotating set of distinct legal options, one constant fingerprint."""

    def __init__(self, scene_id, option_ids):
        self.seq = 0
        self.scene_id = scene_id
        self.option_ids = tuple(option_ids)

    def goal_view(self):
        return None

    def perceive(self, decision_id, *_args, **_kwargs):
        self.seq += 1
        snap = snapshot()
        option_id = self.option_ids[(self.seq - 1) % len(self.option_ids)]
        frame = DecisionFrame(
            decision_id=str(decision_id),
            run_id="synthetic",
            snapshot_seq=self.seq,
            scene_id=self.scene_id,
            scene_confidence=1,
            goal_id=None,
            goal_revision=None,
            state_fingerprint=FINGERPRINT,
            context={"map": "Kindle Road"},
            options=(
                Option(
                    id=option_id,
                    label=option_id,
                    legality=Legality.LEGAL,
                    executor_ref="field.menu",
                    executor_args={},
                ),
            ),
        )
        return Perception(
            PerceptionKind.READY, snap, SceneResult(scene_id=self.scene_id, confidence=1), frame
        )


def _run(perceiver, *, max_steps=40, no_progress_limit=8):
    events = MemoryEventLog("synthetic")
    runner = Runner(
        decider=_Decider(),
        executor=_NoOpExecutor(),
        events=events,
        perceiver=perceiver,
        escalation=PauseOnEscalation(),
        config=RunnerConfig(max_steps=max_steps, no_progress_limit=no_progress_limit),
    )
    return runner.run(), events


# -- positive contract: a party/menu round trip is not a stall -----------------------------------


def test_party_navigation_does_not_trip_the_decision_limit():
    summary, events = _run(_CyclingPerceiver("party.list", PARTY), max_steps=20)

    # Before the fix: stopped at the 8th decision with reason "decision_limit:8".
    assert summary.status is RunStatus.MAX_STEPS
    assert not events.of_type(EventType.PROGRESS_STUCK)


def test_start_menu_navigation_does_not_trip_the_decision_limit():
    summary, events = _run(_CyclingPerceiver("menu.start", PARTY), max_steps=20)

    assert summary.status is RunStatus.MAX_STEPS
    assert not events.of_type(EventType.PROGRESS_STUCK)


# -- the bound still exists, it is just larger for menus ------------------------------------------


def test_menu_scene_still_stops_on_its_own_larger_budget():
    summary, events = _run(_CyclingPerceiver("party.list", PARTY), max_steps=80)

    assert summary.status is RunStatus.ESCALATED
    assert summary.verdict in {"no_progress", "escalated"}
    stuck = events.of_type(EventType.PROGRESS_STUCK)[-1]
    assert stuck.details["reason"] == "menu_limit:24"
    # Typed recovery reasons exist on the next line only; a main-based recut has no such key.
    if "recovery_reason" in stuck.details:
        assert stuck.details["recovery_reason"] == "decision_limit"


# -- control: the field bound is unchanged --------------------------------------------------------


def test_field_scene_grind_still_stops_at_the_field_limit():
    summary, events = _run(
        _CyclingPerceiver("field.free", ("walk:n", "walk:s", "walk:e", "walk:w", "face:n")),
        max_steps=40,
    )

    assert summary.status is RunStatus.ESCALATED
    stuck = events.of_type(EventType.PROGRESS_STUCK)[-1]
    assert stuck.details["reason"] == "decision_limit:8"
