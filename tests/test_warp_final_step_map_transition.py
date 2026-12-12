"""A door/stair warp whose screen goes into ``field.map_transition`` while the final input's
map read is unavailable is still the warp landing, not a foreign scene.

Live evidence (run ``live-0754``: five ``action.interrupted`` events whose reason is
``"field approach interrupted by 'field.map_transition'"`` -- ``warp:3:7:7`` three times,
``warp:3:7:1`` and ``warp:3:30:0`` once each, ``progressed: false`` in four of them; the first
burned 1251 frames / 65 inputs on an approach that had in fact arrived.  ``live-0752`` and
``live-0753`` logged none, so this is what a run that reaches the stairs looks like.  During the
fade the map block is unreadable, so
``_adopt`` saw ``snapshot.map is None`` and fell through to ``Interrupt`` even though the option's
whole purpose is that transition.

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
#: Upper bound on the waits a single final-step fade may consume before the action gives up.
FADE_WAITS_BOUND = 60


class _Approach:
    """Two-step ladder approach; the map block is unreadable for a moment after a chosen step."""

    def __init__(self, *, transition_obs=20, start_y=1):
        ladder = _warp(1, 2, 0, 0, behavior=MB["MB_LADDER"], kind="ladder", trigger="step")
        self.source = _state((ladder,), (((2, 0), 2),))
        self.state = self.source.model_copy(update={"player": _player(2, start_y)})
        self.transition_obs = transition_obs
        self.transition_left = 0
        self.steps = 0
        self.warped = False
        self.advances = 0
        self.frames = 0
        self.taps = []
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
                self.source, sequence=obs.snapshot.snapshot_seq, frames=self.frames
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
        assert buttons == "up"
        player = self.state.player
        if player.facing != "N":
            # A turn, not a step: the game only walks on a facing that matches the press.
            self.state = self.state.model_copy(
                update={"player": player.model_copy(update={"facing": "N"})}
            )
            return
        if self.warped:
            # Arrived: the destination tile is not another ladder, so extra presses go nowhere.
            return
        self.steps += 1
        y = player.y
        if y == 2:
            self.state = self.state.model_copy(
                update={"player": _player(2, 1).model_copy(update={"facing": "N"})}
            )
        elif y == 1:
            # The ladder took: the destination map is loading.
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


def test_the_final_step_fade_lands_the_warp_instead_of_interrupting_it():
    io = _Approach()
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=2).run()

    verified = _first_verified_warp(events)
    assert verified is not None, "the warp was never verified"
    assert _interruptions_before(events, verified.seq) == []


@pytest.mark.parametrize("transition_obs", [8, 20, 40])
def test_a_short_or_long_fade_does_not_change_the_outcome(transition_obs):
    io = _Approach(transition_obs=transition_obs)
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=2).run()

    verified = _first_verified_warp(events)
    assert verified is not None, "the warp was never verified"
    assert _interruptions_before(events, verified.seq) == []


def test_a_fade_that_never_ends_fails_the_action_instead_of_hanging():
    """The wait is bounded: an unreadable map forever is an uncertain action, not a stall."""
    io = _Approach(transition_obs=10_000)
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=2).run()

    assert _first_verified_warp(events) is None
    failed = [
        e for e in events.of_type(EventType.ACTION_FAILED) if e.details["option_id"] == WARP_ID
    ]
    assert failed, "a never-ending fade must fail the action, not hold the loop"
    # Bounded per attempt (``TRANSITION_WAITS`` waits) and bounded overall by the runner's own
    # retry budget -- it must never sit in the fade forever.
    assert io.advances <= 8 * (FADE_WAITS_BOUND + 1)
