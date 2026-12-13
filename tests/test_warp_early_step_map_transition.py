"""A warp whose map load starts on an *earlier* step than the plan expected still lands.

A door or ladder warp becomes a two-move plan, and the fade it triggers does not always wait for
the plan's last move: the game starts loading as soon as the tile is stepped on.  ``_adopt`` used
to recognise ``field.map_transition`` only on the final step, so an early fade was read as a
foreign scene: the action ended ``interrupted`` with ``progressed: false`` and the decider spent
another turn on an option that had already done its job.

The claim is the *option's*, not the plan's shape: only an option built with a destination
(``expect_map``) may wait a transition out.  The negative controls below keep that honest -- an
unplanned destination, a fade back to the source map, a fade that never ends, an unrelated scene
taking over, an ordinary final step that runs into a transition, and a landing that is on the
destination map but not on its warp tile must all refuse the landing.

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
#: A walk with **no** destination attached: it promises nothing about the map.
TILE_OPTION_ID = "tile:0:2"
TRANSITION = "field.map_transition"
FOREIGN = "field.scripted_movement"
BATTLE = "battle.intro"
#: A fade long enough that the action has to give up rather than wait forever.
ENDLESS_FADE_FRAMES = 100_000
#: The macro's wait granularity and budget, mirrored here on purpose: the fixture must be able to
#: measure the wait without importing the fix it is meant to fail on.
TRANSITION_WAIT_FRAMES = 6
WAIT_BUDGET = 60 * TRANSITION_WAIT_FRAMES
_FACING = {"up": "N", "down": "S", "left": "W", "right": "E"}


class _Fade:
    """A walk whose map load starts on a step of our choosing.

    Fade length is counted in **frames** the game actually runs, never in observations: the
    wait is only bounded correctly if it is measured in the units the console advances.
    ``landing`` is the map the fade arrives on, ``result_scene`` the scene the detector names
    while it lasts, so the planned / unplanned / foreign split is driven from the same fake.
    ``option_id`` selects the option the decider picks: the warp (built with a destination) or an
    ordinary tile walk (built without one).  ``fade_on_step`` is which real step starts the load.
    """

    def __init__(
        self,
        *,
        landing=DEST,
        fade_frames=37,
        result_scene=TRANSITION,
        fade_on_step=1,
        option_id=WARP_ID,
        press="up",
        landing_warp=(2, 2),
        scene_after_landing="field.free",
    ):
        ladder = _warp(1, 2, 0, 0, behavior=MB["MB_LADDER"], kind="ladder", trigger="step")
        self.source = _state((ladder,), (((2, 0), 2),))
        self.state = self.source.model_copy(update={"player": _player(2, 2)})
        self.landing = landing
        self.result_scene = result_scene
        self.fade_frames = fade_frames
        self.fade_on_step = fade_on_step
        self.option_id = option_id
        self.press = press
        self.landing_warp = landing_warp
        self.scene_after_landing = scene_after_landing
        self.frames = 0
        #: Frame count at which the destination is in RAM; ``None`` until the fade starts.
        self.landed_at = None
        self.warped = False
        self.steps_taken = 0
        self.advances = 0
        self.taps = []
        #: Set once the transition wait has to advance frames for the first time.
        self.wait_started = False
        self.taps_during_wait = 0
        self.taps_after_landing = 0
        self.builder = FieldBuilder(field_menu=False)

    def bind_settle(self, _settle):
        pass  # pragma: no cover - executor hook, nothing to do

    def bind_goal(self, _goal):
        pass  # pragma: no cover - executor hook, nothing to do

    def fade_running(self):
        return self.landed_at is not None and self.frames < self.landed_at

    def landed(self):
        return self.landed_at is not None and not self.fade_running()

    def _landing_state(self):
        warps = ()
        if self.landing_warp is not None:
            # The destination map's own warp row, so the verifier's arrival-tile check runs.
            warps = (
                _warp(
                    0, self.landing_warp[0], self.landing_warp[1], 0,
                    behavior=MB["MB_LADDER"], kind="ladder", trigger="step", dest=SOURCE,
                ),
            )
        return _state(warps, identity=self.landing)

    def observe(self):
        snap = _execution_snapshot(self.state, sequence=self.frames + 1, frames=self.frames)
        if self.fade_running():
            # Mid-fade the map block is not readable; the scene detector names the transition.
            return Observation(
                snap.model_copy(update={"map": None}),
                SceneResult(scene_id=self.result_scene, confidence=1),
            )
        if self.landed():
            return Observation(snap, SceneResult(scene_id=self.scene_after_landing, confidence=1))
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
        if self.wait_started and self.fade_running():
            self.taps_during_wait += 1
        if self.landed():
            self.taps_after_landing += 1
        self.frames += hold + wait
        assert buttons == self.press
        player = self.state.player
        assert player is not None
        facing = _FACING[self.press]
        if player.facing != facing:
            # A turn, not a step: the game only walks on a facing that matches the press.
            self.state = self.state.model_copy(
                update={"player": player.model_copy(update={"facing": facing})}
            )
            return
        if self.warped:
            return
        self.steps_taken += 1
        if self.steps_taken < self.fade_on_step:
            # An ordinary step: the avatar moves, the map does not change.
            dx, dy = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}[self.press]
            self.state = self.state.model_copy(
                update={"player": player.model_copy(update={
                    "x": player.x + dx, "y": player.y + dy,
                    "avatar_x": player.avatar_x + dx, "avatar_y": player.avatar_y + dy,
                })}
            )
            return
        # The map load starts here -- on whichever step the fixture was told to start it.
        self.state = self._landing_state()
        self.warped = True
        self.landed_at = self.frames + self.fade_frames

    def advance_frames(self, frames):
        if frames == TRANSITION_WAIT_FRAMES and self.fade_running():
            self.wait_started = True
        self.advances += 1
        self.frames += frames

    def release_all(self):
        pass  # pragma: no cover - executor hook, nothing to do

    def decide(self, frame):
        if self.warped:
            return ChoiceResult(option_id="ctl:face:S")
        return ChoiceResult(option_id=self.option_id)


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


def _interruptions(events):
    return [e for e in events.of_type(EventType.ACTION_INTERRUPTED)]


def _failures(events):
    return [e for e in events.of_type(EventType.ACTION_FAILED) if e.details["option_id"] == WARP_ID]


def test_an_early_fade_to_the_planned_map_lands_the_warp():
    io = _Fade()
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=2).run()

    verified = _first_verified_warp(events)
    assert verified is not None, "the warp was never verified"
    assert _interruptions(events) == [], "the option's own transition was refused mid-walk"
    assert io.wait_started, "the fade was never waited out"
    assert io.taps_during_wait == 0, "the fade must be waited out without pressing anything"


@pytest.mark.parametrize("fade_frames", [3, 37, 350])
def test_the_fade_length_does_not_change_the_outcome(fade_frames):
    """Shorter than one wait, several waits, and long-but-bounded all land the same way."""
    io = _Fade(fade_frames=fade_frames)
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=2).run()

    assert _first_verified_warp(events) is not None
    assert io.taps_during_wait == 0


def test_an_early_fade_to_another_map_fails_instead_of_verifying():
    """Fail-closed: a map change the option did not plan is a failure, not a landing."""
    io = _Fade(landing=(99, 9))
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=2).run()

    assert _first_verified_warp(events) is None
    failures = _failures(events)
    assert failures, "an unplanned map change must end the action as failed"
    # The macro's ``unexpected_map`` reason reaches the verifier as a destination mismatch:
    # the waiter proves the landing, it never assumes it.
    assert failures[0].details["error_code"] == "E_POSTCONDITION_NOT_MET"
    assert "map_destination_mismatch" in failures[0].details["reason"]


def test_a_fade_back_to_the_source_map_is_not_a_landing():
    """The wait must not turn "no map change" into a verified warp."""
    io = _Fade(landing=SOURCE)
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=2).run()

    assert _first_verified_warp(events) is None, "a fade that came back is not an arrival"
    failures = _failures(events)
    assert failures, "an unchanged map must end the action as failed"
    assert "map_unchanged" in failures[0].details["reason"]
    assert io.taps_during_wait == 0


def test_a_landing_on_the_wrong_tile_of_the_destination_map_is_refused():
    """The destination map alone is not an arrival: the destination warp row decides."""
    io = _Fade(landing_warp=(0, 4))
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=2).run()

    assert _first_verified_warp(events) is None, "the arrival tile was never checked"
    failures = _failures(events)
    assert failures
    assert "arrival_tile_mismatch" in failures[0].details["reason"]


def test_a_fade_that_never_ends_is_bounded():
    """An endless fade must end as a typed failure, in bounded frames, without input."""
    io = _Fade(fade_frames=ENDLESS_FADE_FRAMES)
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=2).run()

    assert _first_verified_warp(events) is None
    failures = _failures(events)
    assert failures, "an endless fade must end the action as failed"
    assert failures[0].details["error_code"] == "E_POSTCONDITION_NOT_MET"
    assert io.taps_during_wait == 0
    # The macro's own wait budget is the floor; the executor's frame limit must not be exceeded
    # by more than the settle it does afterwards.
    assert io.frames < 4 * WAIT_BUDGET


@pytest.mark.parametrize("scene", [FOREIGN, BATTLE])
def test_an_unrelated_scene_still_interrupts(scene):
    """The wait is for the map transition only; another scene keeps the old behaviour."""
    io = _Fade(result_scene=scene)
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=2).run()

    interruptions = _interruptions(events)
    assert interruptions, "a foreign scene mid-walk must still interrupt the action"
    assert scene in interruptions[0].details["reason"]
    assert _first_verified_warp(events) is None


def test_an_ordinary_final_step_does_not_wait_out_a_transition():
    """A walk with no destination promises nothing: its last step must not claim the fade.

    This is the control the review asked for.  ``tile:0:2`` is an ordinary two-move walk, and the
    map load starts on its final step; because the option was built **without** ``expect_map``
    there is no landing to wait for, so the foreign transition still interrupts at once and no
    frame is spent waiting.
    """
    io = _Fade(fade_on_step=2, option_id=TILE_OPTION_ID, press="left")
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=1).run()

    interruptions = _interruptions(events)
    assert interruptions, "a transition an unplanned walk ran into must interrupt"
    assert TRANSITION in interruptions[0].details["reason"]
    assert io.wait_started is False, "an option without a destination must not wait out a fade"
    assert io.taps_during_wait == 0


def test_a_battle_that_takes_the_screen_after_the_destination_is_readable():
    """A takeover on the *destination* map is a landing, and it grants no input.

    The review's second control: the map block stays readable while a battle owns the screen.  The
    map read proves the warp landed, so the action ends ``left_map`` -> verified, and nothing is
    pressed afterwards; a battle that takes over *before* the map is readable (the cases above)
    still interrupts.
    """
    io = _Fade(scene_after_landing=BATTLE)
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=1).run()

    assert _first_verified_warp(events) is not None
    assert io.landed()
    assert io.taps_after_landing == 0, "a proved landing must not grant further input"


def test_a_crossing_that_lands_into_another_scene_is_still_its_landing():
    """The map read decides the landing, not the scene the detector names after the fade.

    A destination that arrives with its own scripted text on screen is still the map change the
    option planned; refusing it because the scene is not a field scene would make the claim
    depend on the destination's presentation rather than on the map in RAM.
    """
    io = _Fade(scene_after_landing=FOREIGN)
    events = MemoryEventLog("synthetic")

    _runner(io, events, max_steps=2).run()

    assert _interruptions(events) == [], "the option's own landing was refused as a foreign scene"
    assert _first_verified_warp(events) is not None
    assert io.taps_during_wait == 0
