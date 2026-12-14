"""A walk the map refuses is judged at once instead of being waited out.

A ``ctl:walk:*`` that runs into a wall used to end with ``field.core_moved not met
(frame_limit); blocked`` after **127-138** elapsed frames -- 120 of them inside the verifier,
waiting for a step no input could produce.

A refused walk is still a failure -- the avatar did not go where the agent asked -- but it is a
*decided* one: report it now, name the block, and do not spend the emulator window on it.

What counts as proof is the point of this file.  A still avatar is not proof on its own: a step
can be queued behind a turn, or behind a loaded runner's input latency, and it will still arrive
inside the verifier's original window.  The proof is the map itself -- the tile the avatar pressed
into is statically impassable (``MapState.collision``), which no amount of waiting can change.
Anything else -- an NPC in the way, an elevation mismatch -- keeps the full bounded window.

Synthetic RAM only: the double blocks one tile, exactly like the live maps did.
"""

import pytest
from test_core_field_controls import FREE, _Field, _frame_options, _planner_blind, _start
from test_field_start_menu_entry import _ScriptedPerceiver

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus
from pokegent.actions._exec.registry import (
    ExecutorRegistry,
    StepContext,
    VerifierRegistry,
    VerifyContext,
)
from pokegent.actions.field import macros, verify
from pokegent.actions.field.controls import walk_refused
from pokegent.errors import ErrorCode
from pokegent.games.gen3.firered.maps import map_constants as MK
from pokegent.options.models import DecisionFrame

WALL = (20, 31)  # the tile straight south of the start position

#: The button that faces each way, as the field reports ``player.facing``.
_FACING = {"N": "up", "S": "down", "W": "left", "E": "right"}
_DELTA = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}


def _with_wall(snap, *tiles):
    """Paint the game's own collision grid: the map, not the test double, refuses these tiles."""
    state = snap.map
    grid = state.grid
    blocks = list(grid.blocks)
    for x, y in tiles:
        index = (y + MK.MAP_OFFSET) * grid.columns + x + MK.MAP_OFFSET
        blocks[index] = (blocks[index] & ~MK.MAPGRID_COLLISION_MASK) | (
            1 << MK.MAPGRID_COLLISION_SHIFT
        )
    grid = grid.model_copy(update={"blocks": tuple(blocks)})
    return snap.model_copy(update={"map": state.model_copy(update={"grid": grid})})


def _seeded(blocked: frozenset = frozenset(), *, walled: bool = True):
    """A field game whose snapshot carries a frame identity, as every live snapshot does."""
    snap = _start().model_copy(update={"emulator_frame": 5_000})
    if walled and blocked:
        snap = _with_wall(snap, *blocked)
    return _Field(snap, blocked=blocked)


def _facing(snap, facing):
    player = snap.map.player.model_copy(update={"facing": facing})
    return snap.model_copy(update={"map": snap.map.model_copy(update={"player": player})})


def _frame(snap):
    options = _frame_options(snap)
    frame = DecisionFrame.from_options(
        options,
        decision_id="d1",
        run_id="r",
        snapshot_seq=1,
        scene_id="field.free",
        scene_confidence=1.0,
        state_fingerprint="sha256:" + "0" * 64,
    )  # fmt: skip
    return next(o for o in options if o.id.startswith("ctl:walk")), frame


def _refusal_ctx(
    game,
    *,
    moving=False,
    forced=False,
    transition=0,
    moved=False,
    unreadable=False,
):  # fmt: skip
    """A verifier context over the game's own snapshot, with the evidence under test."""
    before = game.snap
    player = before.map.player
    player = player.model_copy(
        update={"moving": moving, "forced": forced, "tile_transition_state": transition}
    )
    if moved:
        dx, dy = _DELTA[_FACING[player.facing]]
        x, y = player.x + dx, player.y + dy
        player = player.model_copy(
            update={"x": x, "y": y, "avatar_x": x, "avatar_y": y}
        )  # fmt: skip
    after = before.model_copy(
        update={
            "map": before.map.model_copy(update={"player": player}),
            "emulator_frame": (before.emulator_frame or 0) + 1,
        }
    )
    option, frame = _frame(before)
    if unreadable:
        after = after.model_copy(update={"map": after.map.model_copy(update={"player": None})})
    return VerifyContext(
        before=before, after=after, scene=FREE, option=option, frame=frame, args={}
    )


@pytest.fixture
def run(monkeypatch):
    """Execute one offered field option through the real executors and verifiers."""

    _planner_blind(monkeypatch)
    executors, verifiers = ExecutorRegistry(), VerifierRegistry()
    for spec in macros.executor_specs():
        executors.register(spec)
    for spec in verify.verifier_specs():
        verifiers.register(spec)

    def choose(game, option_id):
        options = {o.id: o for o in _frame_options(game.snap) if o.chooseable}
        assert option_id in options, sorted(options)  # offered on the fresh frame
        option = options[option_id]
        executor = Executor(
            game, executors, verifiers, _ScriptedPerceiver(game.observe),
            clock=lambda: 0.0, interrupt_requested=lambda: False,
        )  # fmt: skip
        ctx = StepContext(option, option.executor_args, None, game.snap, FREE)
        return executor._run(
            executors.get(option.executor_ref), verifiers.get(option.postcondition_ref), ctx, {}
        )

    return choose


def test_a_refused_walk_does_not_wait_out_the_window(run):
    game = _seeded(blocked=frozenset({WALL}))
    result = run(game, "ctl:walk:S:8")

    assert result.status is ActionStatus.UNCERTAIN
    assert result.error_code is ErrorCode.E_POSTCONDITION_NOT_MET, result.reason
    assert "frame_limit" not in result.reason
    assert "refused" in result.reason, result.reason
    # The verifier window is 120 frames; the macro's own settle is a handful.
    assert game.frames <= 4, f"waited {game.frames} frames after the refusal"


def test_a_refused_walk_still_names_the_block(run):
    game = _seeded(blocked=frozenset({WALL}))
    result = run(game, "ctl:walk:S:8")

    assert result.failure_reason == "blocked", result.reason
    assert result.reason.count("blocked") == 1, result.reason


def test_a_refused_walk_sends_no_extra_input(run):
    """Deciding early must not become retrying: the refused step is the only input sent."""
    game = _seeded(blocked=frozenset({WALL}))
    run(game, "ctl:walk:S:8")

    assert game.taps == ["down"], game.taps


def test_a_walk_that_moves_is_still_verified(run):
    game = _Field(_start())
    result = run(game, "ctl:walk:S:1")

    assert result.status is ActionStatus.APPLIED, result.reason
    assert result.verified_outcome is True
    assert game.snap.map.player.y == 31
    assert game.frames == 0, "a satisfied postcondition is tested before any frame runs"


class _LateStepField(_Field):
    """The step the press asked for starts later, as it does on a loaded live runner.

    Nothing about the avatar says a step is coming: it is still, unforced and its tile transition
    is settled while the input sits in the queue.  Only the map can say whether the step is
    possible at all.
    """

    DELAY = 30

    def __init__(self, snap, blocked=frozenset()):
        super().__init__(snap, blocked)
        self.pending = None

    def _facing_button(self):
        return _FACING[self.snap.map.player.facing]

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        if buttons in _DELTA and buttons == self._facing_button():
            self.pending = [self.DELAY, buttons]
            self.taps.append(buttons)
            self._tick(hold_frames + wait_frames)
            return hold_frames
        return super().tap(buttons, hold_frames, wait_frames)

    def advance_frames(self, frames):
        super().advance_frames(frames)
        self._tick(frames)  # the emulator's frame identity advances with it
        if self.pending is None:
            return
        self.pending[0] -= frames
        if self.pending[0] > 0:
            return
        button = self.pending[1]
        self.pending = None
        player = self.snap.map.player
        dx, dy = _DELTA[button]
        if (player.x + dx, player.y + dy) not in self.blocked:
            self._place(player.x + dx, player.y + dy, player.facing)


class _TransitionField(_LateStepField):
    """The step is in flight: the tile transition runs while ``moving`` still reads false."""

    def advance_frames(self, frames):
        if self.pending is not None:
            player = self.snap.map.player.model_copy(update={"tile_transition_state": 1})
            self.snap = self.snap.model_copy(
                update={"map": self.snap.map.model_copy(update={"player": player})}
            )
        super().advance_frames(frames)
        if self.pending is None:
            player = self.snap.map.player.model_copy(update={"tile_transition_state": 0})
            self.snap = self.snap.model_copy(
                update={"map": self.snap.map.model_copy(update={"player": player})}
            )


def test_a_step_that_arrives_late_is_never_called_refused(run):
    """A queued step past the press window, over open ground, still verifies.

    This is the case elapsed time cannot see: the avatar is still, settled and unmoved at 30
    frames, well past ``STEP_HOLD + STEP_WAIT``, and the step lands anyway.
    """
    game = _LateStepField(_start().model_copy(update={"emulator_frame": 5_000}))
    result = run(game, "ctl:walk:S:1")

    assert result.status is ActionStatus.APPLIED, result.reason
    assert result.verified_outcome is True
    assert game.frames >= _LateStepField.DELAY, "the verifier must still wait for a queued step"


def test_a_step_queued_behind_a_turn_is_never_called_refused(run):
    """Turning first spends the press window before the step starts; still not a refusal."""
    game = _LateStepField(_facing(_start().model_copy(update={"emulator_frame": 5_000}), "N"))
    result = run(game, "ctl:walk:S:1")

    assert result.status is ActionStatus.APPLIED, result.reason
    assert result.verified_outcome is True
    assert game.taps == ["down", "down"], game.taps  # the turn, then the step
    assert game.frames >= _LateStepField.DELAY, "the turn must not shorten the step's window"


def test_a_step_in_flight_is_never_called_refused(run):
    game = _TransitionField(_facing(_start().model_copy(update={"emulator_frame": 5_000}), "S"))
    result = run(game, "ctl:walk:S:1")

    assert result.status is ActionStatus.APPLIED, result.reason
    assert result.verified_outcome is True
    assert game.frames >= _TransitionField.DELAY, "the verifier must still wait for the transition"


# -- the evidence a refusal needs --------------------------------------------------------------
#
# One still observation is not proof that the map declined the step.  The proof is the collision
# of the tile the avatar pressed into: static, per-step, and independent of how long the input
# takes to arrive.


def test_a_still_avatar_facing_a_wall_is_refused():
    assert walk_refused(_refusal_ctx(_seeded(blocked=frozenset({WALL})))) is True


def test_a_still_avatar_facing_open_ground_is_not_refused():
    """The control the elapsed-time predicate failed: still and settled proves nothing."""
    assert walk_refused(_refusal_ctx(_seeded())) is False


def test_a_refusal_does_not_wait_for_a_press_window():
    """Wall evidence needs no press frames at all -- the tile cannot be entered either way."""
    assert walk_refused(_refusal_ctx(_seeded(blocked=frozenset({WALL})))) is True


def test_a_tile_transition_in_flight_is_not_a_refusal():
    assert walk_refused(_refusal_ctx(_seeded(blocked=frozenset({WALL})), transition=1)) is False


def test_a_still_forced_avatar_is_not_a_refusal():
    assert walk_refused(_refusal_ctx(_seeded(blocked=frozenset({WALL})), forced=True)) is False


def test_a_tile_that_already_changed_is_not_a_refusal():
    assert walk_refused(_refusal_ctx(_seeded(blocked=frozenset({WALL})), moved=True)) is False


def test_an_unreadable_player_is_not_a_refusal():
    ctx = _refusal_ctx(_seeded(blocked=frozenset({WALL})), unreadable=True)
    assert walk_refused(ctx) is False
