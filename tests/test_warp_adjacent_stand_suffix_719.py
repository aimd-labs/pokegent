"""The adjacent-stand step-warp door suffix must wait out an unreadable transition, not
interrupt (issue #719, post-merge QA gap).

``_run``'s final action handles an IMPASSABLE step-warp door (Lorelei cave door, Ruin Valley
cave door: the warp tile has no search node) by standing on the adjacent tile facing the door
and pressing once INTO the door.  That final press is itself the planned crossing: it can start
``field.map_transition`` before the destination map block is readable.  The transition-wait in
``_adopt`` is gated on ``crossing=True``, but this suffix originally called
``_adopt(..., final_step=True)`` WITHOUT the ``crossing`` argument, so an unreadable
``field.map_transition`` at this boundary fell through to the foreign-scene interrupt even
though the option has a planned destination -- exactly the gap named in the post-merge QA of
the #719/#750 backport (#877).

A door press is only claimed as a crossing when the option was built with a planned destination
(``expect_map is not None``); an ordinary final step that runs into a transition keeps the
fail-closed foreign-scene interrupt.

Invented map data only: no ROM tables, names or captured snapshots.
"""

import pytest

from test_field_warp_trigger_seam import DEST, SOURCE, _player, _state, _warp
from test_lorelei_cave_door_walk_reach import _execution_snapshot

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.registry import ExecutorRegistry, VerifierRegistry
from pokegent.actions.field.builder import FieldBuilder
from pokegent.actions.field.macros import executor_specs
from pokegent.actions.field.verify import verifier_specs
from pokegent.events import EventType, MemoryEventLog
from pokegent.games.gen3.firered.maps.map_behaviors import MB
from pokegent.loop import Runner, RunnerConfig
from pokegent.options.models import ChoiceResult, DecisionFrame
from pokegent.options.registry import BuildContext
from pokegent.pipeline import Observation, Perception, PerceptionKind
from pokegent.state.scenes import SceneResult

WARP_ID = f"warp:{SOURCE[0]}:{SOURCE[1]}:1"
TRANSITION = "field.map_transition"
#: A door press holds up to this many frames waiting for a readable map change.
ARROW_MAX_HOLD = 70


def _door_state(*, transition_obs=20):
    """Player stands SOUTH of an impassable cave-door step warp at (2,0).

    The door tile has collision set (``0x0C00 | 4``), so there is no search node AT the door:
    the plan target ends on the adjacent stand (2,1) facing north, and the final action presses
    INTO the door.  Grid-mid metatile 4 = MB_CAVE_DOOR.
    """
    door = _warp(1, 2, 0, 0, behavior=MB["MB_CAVE_DOOR"], kind="cave_door", trigger="step")
    state = _state(
        (door,),
        (((2, 1), 1), ((2, 0), 0x0C00 | 4)),  # stand tile normal, door tile impassable
    )
    return state.model_copy(update={"player": _player(2, 1).model_copy(update={"facing": "N"})})


class _DoorSuffixIO:
    """The adjacent-stand suffix: one north press steps into the cave door and fades."""

    def __init__(self, *, transition_obs=20, start_facing="N"):
        self.state = _door_state()
        self.transition_obs = transition_obs
        self.transition_left = 0
        self.frames = 0
        self.taps = []
        self.advances = 0
        self.warped = False
        self.builder = FieldBuilder(field_menu=False)

    def bind_settle(self, _settle):
        pass

    def bind_goal(self, _goal):
        pass

    def observe(self):
        snap = _execution_snapshot(self.state, sequence=self.frames + 1, frames=self.frames)
        if self.transition_left > 0:
            self.transition_left -= 1
            # Mid-fade the map block is not readable; the scene detector names the transition.
            return Observation(
                snap.model_copy(update={"map": None}),
                SceneResult(scene_id=TRANSITION, confidence=1),
            )
        return Observation(snap, SceneResult(scene_id="field.free", confidence=1))

    def perceive(self, decision_id, previous=None, recent_failed=(), *, confirm=True):
        obs = self.observe()
        frame_state = (
            obs.snapshot
            if obs.snapshot.map is not None
            else _execution_snapshot(
                self.state, sequence=obs.snapshot.snapshot_seq, frames=self.frames
            )
        )
        draft = self.builder.build(BuildContext(snapshot=frame_state, scene=obs.scene))
        frame = DecisionFrame.from_options(
            draft.options,
            decision_id=decision_id,
            run_id="synthetic",
            snapshot_seq=frame_state.snapshot_seq,
            goal_id="reach",
            goal_revision=1,
            scene_id=obs.scene.scene_id,
            scene_confidence=1,
            state_fingerprint=draft.state_fingerprint,
        )
        return Perception(PerceptionKind.READY, obs.snapshot, obs.scene, frame)

    def tap(self, buttons, hold, wait):
        self.taps.append(buttons)
        self.frames += hold + wait
        assert buttons == "up", buttons
        if self.warped:
            # The door already took; extra held frames go nowhere.
            return
        # The north press steps from the adjacent stand ONTO the door tile: the warp fires and
        # the destination map starts loading.
        self.state = _state((), identity=DEST)
        self.warped = True
        self.transition_left = self.transition_obs

    def advance_frames(self, frames):
        self.advances += 1
        self.frames += frames

    def release_all(self):
        pass

    def decide(self, frame):
        if self.warped:
            # Nothing left to reach: face about so the run has a legal, inert choice to stop on.
            return ChoiceResult(option_id="ctl:face:S")
        return ChoiceResult(option_id=WARP_ID)


def _runner(io, events, **config):
    executors, verifiers = ExecutorRegistry(), VerifierRegistry()
    for spec in executor_specs():
        executors.register(spec)
    for spec in verifier_specs():
        verifiers.register(spec)
    return Runner(
        decider=io,
        executor=Executor(io, executors, verifiers, perceiver=io),
        events=events,
        perceiver=io,
        config=RunnerConfig(no_progress_limit=2, **config),
    )


def _first_verified_warp(events):
    for event in events.of_type(EventType.ACTION_VERIFIED):
        if event.details["option_id"] == WARP_ID and event.details["verified"] is True:
            return event
    return None


def _interruptions_before(events, seq):
    return [e for e in events.of_type(EventType.ACTION_INTERRUPTED) if e.seq < seq]


def test_the_adjacent_stand_door_press_lands_the_warp_instead_of_interrupting_it():
    """RED before the #719 crossing claim: an unreadable fade at the door suffix interrupted."""
    io = _DoorSuffixIO(transition_obs=20)
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=2).run()

    verified = _first_verified_warp(events)
    assert verified is not None, "the door step-warp was never verified"
    assert _interruptions_before(events, verified.seq) == []


@pytest.mark.parametrize("transition_obs", [8, 20, 40])
def test_short_or_long_fade_does_not_change_the_outcome(transition_obs):
    io = _DoorSuffixIO(transition_obs=transition_obs)
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=2).run()

    verified = _first_verified_warp(events)
    assert verified is not None, "the door step-warp was never verified"
    assert _interruptions_before(events, verified.seq) == []


def test_a_fade_longer_than_the_tap_hold_still_lands_bounded():
    """The tap holds up to ARROW_MAX_HOLD for a readable map; a longer fade is then waited out in
    ``_adopt``'s crossing wait, not interrupted (this is the post-merge #719 gap)."""
    io = _DoorSuffixIO(transition_obs=ARROW_MAX_HOLD + 10)
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=2).run()

    verified = _first_verified_warp(events)
    assert verified is not None, "the door step-warp was never verified"
    assert _interruptions_before(events, verified.seq) == []


def test_a_fade_that_never_ends_fails_the_action_instead_of_hanging():
    """The wait is bounded: an unreadable map forever is an uncertain action, not a stall."""
    io = _DoorSuffixIO(transition_obs=10_000)
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=2).run()

    assert _first_verified_warp(events) is None
    failed = [
        e for e in events.of_type(EventType.ACTION_FAILED) if e.details["option_id"] == WARP_ID
    ]
    assert failed, "a never-ending fade must fail the action, not hold the loop"
    # Bounded per attempt (``TRANSITION_WAITS`` waits) and bounded overall by the runner's own
    # retry budget -- it must never sit in the fade forever.
    assert io.advances <= 8 * 61
