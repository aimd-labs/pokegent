"""Exercise a typed warp through the runner, field builder and executor without a ROM."""

import pytest
from test_field_warp_trigger_seam import DEST, SOURCE, _player, _state, _warp
from test_lorelei_cave_door_walk_reach import _execution_snapshot

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ExecutionKind, Tap
from pokegent.actions._exec.registry import ExecutorRegistry, ExecutorSpec, VerifierRegistry
from pokegent.actions.field.builder import FieldBuilder
from pokegent.actions.field.macros import executor_specs
from pokegent.actions.field.verify import verifier_specs
from pokegent.events import EventType, MemoryEventLog
from pokegent.games.gen3.firered.maps.map_behaviors import MB
from pokegent.goals.source import ObjectiveSession
from pokegent.goals.store import ObjectiveStore
from pokegent.loop import (
    EscalationAction,
    RecordingEscalationSink,
    Runner,
    RunnerConfig,
    RunStatus,
)
from pokegent.options.models import ChoiceResult, DecisionFrame, Legality, Option
from pokegent.options.registry import BuildContext
from pokegent.pipeline import Observation, Perception, PerceptionKind
from pokegent.state.scenes import SceneResult

WARP_ID = f"warp:{SOURCE[0]}:{SOURCE[1]}:1"
BATTLE_ID = "battle_continue"


class _Approach:
    def __init__(self, *, land_after, change_goal, session=None, rearm_battles=()):
        ladder = _warp(1, 2, 0, 0, behavior=MB["MB_LADDER"], kind="ladder", trigger="step")
        self.source = _state((ladder,), (((2, 0), 2),))
        self.state = self.source
        self.land_after = land_after
        self.change_goal = change_goal
        self.session = session
        self.frames = 0
        self.battles = 0
        self.in_battle = False
        self.taps = []
        #: 1-based battle numbers (post-increment) whose approach step from the ladder is
        #: interrupted by a NEW wild battle instead of landing: the re-armed scenario.
        self.rearm_battles = set(rearm_battles)
        self.builder = FieldBuilder(field_menu=False)

    def bind_settle(self, _settle):
        pass

    def bind_goal(self, _goal):
        pass

    def observe(self):
        snap = _execution_snapshot(self.state, sequence=self.frames + 1, frames=self.frames)
        # Clearing an encounter can change progress evidence independently of the warp.
        player = snap.player.model_copy(update={"money": self.battles})
        snap = snap.model_copy(
            update={
                "player": player,
                "map": None if self.in_battle else self.state,
            }
        )
        scene_id = "battle.message" if self.in_battle else "field.free"
        scene = SceneResult(scene_id=scene_id, confidence=1)
        return Observation(snap, scene)

    def perceive(self, decision_id, previous=None, recent_failed=(), *, confirm=True):
        obs = self.observe()
        if self.session is not None:
            # Mirror the real perceiver: the goal a frame carries is the session's current
            # view, so the runner's cap check compares the frame against the adopted objective.
            view = self.session.current()
            goal_id = view.goal_id if view is not None else None
            goal_revision = view.revision if view is not None else None
        else:
            goal_id = "reach"
            goal_revision = 2 if self.change_goal and self.battles >= 2 else 1
        if self.in_battle:
            options = (
                Option(
                    id=BATTLE_ID,
                    label="Continue",
                    legality=Legality.LEGAL,
                    executor_ref="test.finish_battle",
                ),
            )
            fingerprint = "sha256:" + f"{self.frames:064x}"
        else:
            draft = self.builder.build(BuildContext(snapshot=obs.snapshot, scene=obs.scene))
            options = draft.options
            fingerprint = draft.state_fingerprint
        frame = DecisionFrame.from_options(
            options,
            decision_id=decision_id,
            run_id="synthetic",
            snapshot_seq=obs.snapshot.snapshot_seq,
            goal_id=goal_id,
            goal_revision=goal_revision,
            scene_id=obs.scene.scene_id,
            scene_confidence=1,
            state_fingerprint=fingerprint,
        )
        return Perception(PerceptionKind.READY, obs.snapshot, obs.scene, frame)

    def tap(self, buttons, hold, wait):
        self.taps.append(buttons)
        self.frames += hold + wait
        if self.in_battle:
            assert buttons == "a"
            self.battles += 1
            self.in_battle = False
            if self.battles == self.land_after:
                self.state = self.source.model_copy(update={"player": _player(2, 1)})
            return
        assert buttons == "up"
        if self.battles + 1 in self.rearm_battles:
            # A re-armed attempt from the ladder (y == 1) is interrupted by a NEW wild
            # battle instead of landing; the cap must then hold on the new revision.
            assert self.state.player.y == 1
            self.in_battle = True
            return
        if self.state.player.y == 1:
            arrived = _state((), identity=DEST)
            player = arrived.player.model_copy(update={"facing": "N"})  # still looking up
            self.state = arrived.model_copy(update={"player": player})
        else:
            self.in_battle = True

    def advance_frames(self, frames):
        self.frames += frames

    def release_all(self):
        pass

    def decide(self, frame):
        if self.in_battle:
            option_id = BATTLE_ID
        elif WARP_ID in frame.chooseable_ids():
            option_id = WARP_ID
        else:
            # The original harness contract: the synthetic decider always pushes the warp and
            # lets the runner detect the battle interruption (mirrors the pre-fix loop test).
            option_id = WARP_ID
        return ChoiceResult(option_id=option_id)


def _runner(io, events, *, session=None, escalation=None, **config):
    executors, verifiers = ExecutorRegistry(), VerifierRegistry()
    for spec in executor_specs():
        executors.register(spec)
    for spec in verifier_specs():
        verifiers.register(spec)
    executors.register(
        ExecutorSpec(
            "test.finish_battle",
            ExecutionKind.ATOMIC,
            lambda _ctx: Tap("a"),
            allowed_scenes=frozenset({"battle.message", "field.free"}),
        )
    )
    return Runner(
        decider=io,
        executor=Executor(io, executors, verifiers, perceiver=io),
        events=events,
        perceiver=io,
        objectives=session,
        escalation=escalation,
        config=RunnerConfig(no_progress_limit=2, **config),
    )


@pytest.mark.parametrize(
    ("land_after", "change_goal"),
    [(None, False), (1, False), (3, True)],
    ids=["repeated", "transient", "new_objective_revision"],
)
def test_typed_warp_replans_after_battle_but_bounded_on_repeat(land_after, change_goal):
    io = _Approach(land_after=land_after, change_goal=change_goal)
    events = MemoryEventLog("synthetic")

    summary = _runner(io, events).run()

    interrupts = events.of_type(EventType.ACTION_INTERRUPTED)
    assert interrupts[0].details["option_id"] == WARP_ID
    assert (
        interrupts[0].details["reason"].startswith("field approach interrupted by 'battle.message'")
    )
    if land_after is None:
        assert summary.stop_reason == "no_progress"
        assert summary.stop_details["reason"] == "warp_battle_retry_limit"
        assert summary.stop_details["option_id"] == WARP_ID
        assert len(interrupts) == io.battles == 2
        assert io.taps == ["up", "a", "up", "a"]
        rejected = events.of_type(EventType.OPTION_REJECTED)
        assert [e.details["reason"] for e in rejected] == ["warp_battle_retry_limit"]
    else:
        assert len(interrupts) == io.battles == land_after
        assert io.taps == ["up", "a"] * land_after + ["up"]
        assert any(
            e.details["option_id"] == WARP_ID and e.details["verified"] is True
            for e in events.of_type(EventType.ACTION_VERIFIED)
        )


def _hold_objective(revision):
    """An operator hold whose success probe stays unmet (the harness money never reaches 500)."""
    return dict(
        objective_id="hold_capped", revision=revision, kind="hold", set_by="operator",
        success_probes=[dict(kind="money_at_least", amount=500)],
    )


def test_capped_warp_escalates_without_an_explicit_objective_revision(tmp_path):
    """No mitigation: after the cap the runner escalates, and the remaining budget produces no
    further warp input at all."""
    store = ObjectiveStore(tmp_path / "objective.json")
    assert store.propose(_hold_objective(1)).accepted
    session = ObjectiveSession(store)
    io = _Approach(land_after=None, change_goal=False, session=session)
    events = MemoryEventLog("synthetic")
    sink = RecordingEscalationSink(EscalationAction.CONTINUE)
    runner = _runner(io, events, session=session, escalation=sink, max_steps=6,
                     hold_idle_frames=0, hold_poll_s=0)

    summary = runner.run()

    assert io.taps == ["up", "a", "up", "a"]
    assert summary.stop_reason == "no_progress"
    assert summary.stop_details["reason"] == "warp_battle_retry_limit"
    assert summary.stop_details["option_id"] == WARP_ID
    assert summary.stop_details["objective_id"] == "hold_capped"
    assert summary.stop_details["revision"] == 1
    assert len(sink.requests) >= 1
    assert all(r.kind.value == "no_progress" for r in sink.requests)
    rejected = events.of_type(EventType.OPTION_REJECTED)
    assert rejected
    assert all(e.details["reason"] == "warp_battle_retry_limit" for e in rejected)
    assert all(e.details["option_id"] == WARP_ID for e in rejected)


def test_capped_warp_reaches_terminal_gate_even_when_sink_continues(tmp_path):
    """Reviewer P1 (contract gap): once the per-warp battle-interrupt cap is exhausted the loop
    must reach a genuinely terminal state, not keep escalating the same rejected warp through a
    CONTINUE sink. A CONTINUE answer on the capped warp's escalation must NOT let the run go on
    to another iteration and another escalation; it halts with a terminal status."""
    store = ObjectiveStore(tmp_path / "objective.json")
    assert store.propose(_hold_objective(1)).accepted
    session = ObjectiveSession(store)
    io = _Approach(land_after=None, change_goal=False, session=session)
    events = MemoryEventLog("synthetic")
    sink = RecordingEscalationSink(EscalationAction.CONTINUE)
    runner = _runner(io, events, session=session, escalation=sink, max_steps=20,
                     hold_idle_frames=0, hold_poll_s=0)

    summary = runner.run()

    assert io.taps == ["up", "a", "up", "a"]  # cap hit, warp blocked, no further input
    cap_escalations = [
        r for r in sink.requests
        if r.kind.value == "no_progress" and r.details["reason"] == "warp_battle_retry_limit"
    ]
    cap_stuck = [
        e for e in events.of_type(EventType.PROGRESS_STUCK)
        if e.details["reason"] == "warp_battle_retry_limit"
    ]
    # Genuinely terminal: exactly one cap escalation from one cap stuck report, and a terminal
    # status -- not MAX_STEPS from a CONTINUE sink re-escalating the same warp every iteration.
    assert len(cap_escalations) == 1
    assert len(cap_stuck) == 1
    assert summary.status is RunStatus.SAFE_PAUSE
    assert summary.stop_reason == "no_progress"
    assert summary.stop_details["reason"] == "warp_battle_retry_limit"


def test_capped_warp_rearms_after_an_explicit_objective_revision(tmp_path):
    """The cap is terminal on the same objective revision; the one bounded re-arm is a new
    revision proposed through the real recovery interface (``ObjectiveStore.propose`` ->
    ``ObjectiveSession.refresh``), after which the same warp is attempted again. On the new
    revision the interruption cap holds once more, so there is no unbounded retry loop."""
    store = ObjectiveStore(tmp_path / "objective.json")
    assert store.propose(_hold_objective(1)).accepted
    session = ObjectiveSession(store)
    # The third and fourth battles (the re-armed attempts) are interrupted again by new wild
    # battles instead of landing; the cap must then hold on the new revision.
    io = _Approach(land_after=2, change_goal=False, session=session, rearm_battles={3, 4})
    events = MemoryEventLog("synthetic")
    sink = RecordingEscalationSink(EscalationAction.CONTINUE)
    runner = _runner(io, events, session=session, escalation=sink, max_steps=8,
                     hold_idle_frames=0, hold_poll_s=0)

    runner.run()

    # The cap fired on revision 1 and escalated; the CONTINUE sink let the run keep going, so
    # the final stop reason is the generic no-progress detector. The observable proof of the
    # cap is the bounded rejections, the stuck reports and the escalation requests on revision 1.
    assert io.taps == ["up", "a", "up", "a"]  # two warp attempts, then input stopped
    assert session.revisions_seen == [1]
    interrupted = events.of_type(EventType.ACTION_INTERRUPTED)
    assert len(interrupted) == 2
    rejected = events.of_type(EventType.OPTION_REJECTED)
    assert rejected
    assert all(e.details["reason"] == "warp_battle_retry_limit" for e in rejected)
    assert all(e.details["option_id"] == WARP_ID for e in rejected)
    cap_stuck = [
        e for e in events.of_type(EventType.PROGRESS_STUCK)
        if e.details["reason"] == "warp_battle_retry_limit"
    ]
    assert cap_stuck
    assert all(e.details["option_id"] == WARP_ID and e.details["revision"] == 1
               for e in cap_stuck)
    cap_escalations = [
        r for r in sink.requests
        if r.kind.value == "no_progress"
        and r.details["reason"] == "warp_battle_retry_limit"
    ]
    assert cap_escalations
    assert all(r.details["option_id"] == WARP_ID and r.details["revision"] == 1
               for r in cap_escalations)

    # The verified mitigation: an explicit new objective revision through the real store.
    assert store.propose(_hold_objective(2), expected_revision=1).accepted

    # The runner adopts the new revision: the interrupt counter is re-keyed, so the same warp
    # is attempted again, is interrupted twice more, and then the cap holds on revision 2
    # (nothing retries in an unbounded loop; a rejected warp input never presses a button).
    io.taps.clear()
    summary = runner.run()

    assert io.taps == ["up", "a", "up", "a"]
    assert session.revisions_seen == [1, 2]
    # The run ends at the revision-2 terminal gate (each cap fires once, then halts -- no
    # CONTINUE-sink re-escalation loop); the re-arm on the explicit new revision is proven by
    # the revision-2 stuck reports and the revision-2 escalation request.
    assert summary.stop_reason == "no_progress"
    interrupted = [
        e for e in events.of_type(EventType.ACTION_INTERRUPTED)
        if e.details["option_id"] == WARP_ID
    ]
    assert len(interrupted) == 4  # two on revision 1, two re-armed on revision 2, never more
    rejected = [
        e for e in events.of_type(EventType.OPTION_REJECTED)
        if e.details["reason"] == "warp_battle_retry_limit"
    ]
    assert all(e.details["option_id"] == WARP_ID for e in rejected)
    cap_stuck = [
        e for e in events.of_type(EventType.PROGRESS_STUCK)
        if e.details["reason"] == "warp_battle_retry_limit"
    ]
    assert [e.details["revision"] for e in cap_stuck] == [1, 2]
    cap_escalations = [
        r for r in sink.requests
        if r.kind.value == "no_progress"
        and r.details["reason"] == "warp_battle_retry_limit"
    ]
    assert [r.details["revision"] for r in cap_escalations] == [1, 2]
