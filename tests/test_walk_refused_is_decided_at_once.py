"""A walk the map refuses is judged at once instead of being waited out.

live-0758/0759/0761: five ``ctl:walk:*`` into a wall ended with
``field.core_moved not met (frame_limit); blocked`` after **127-138** elapsed frames -- 120 of
them inside the verifier, waiting for a step no input could produce.  The walk macro had already
proved the refusal: it stops after the first step that changes no tile (``controls.walk``).

A refused walk is still a failure -- the avatar did not go where the agent asked -- but it is a
*decided* one: report it now, name the block, and do not spend the emulator window on it.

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
from pokegent.options.models import DecisionFrame

WALL = (20, 31)  # the tile straight south of the start position

#: The frames a movement press holds the button and then waits out before a step can be judged
#: (``macros.STEP_HOLD + macros.STEP_WAIT``).  Absence of movement before this is not evidence.
PRESS_FRAMES = macros.STEP_HOLD + macros.STEP_WAIT


def _seeded(blocked: frozenset = frozenset()):
    """A field game whose snapshot carries a frame identity, as every live snapshot does."""
    return _Field(_start().model_copy(update={"emulator_frame": 5_000}), blocked=blocked)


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
    elapsed=PRESS_FRAMES,
    moving=False,
    forced=False,
    transition=0,
    before_frame=True,
    after_frame=True,
):
    """A verifier context over the game's own snapshot, with the evidence under test."""
    before = game.snap
    player = before.map.player.model_copy(
        update={"moving": moving, "forced": forced, "tile_transition_state": transition}
    )
    after = before.model_copy(
        update={
            "map": before.map.model_copy(update={"player": player}),
            "emulator_frame": (before.emulator_frame or 0) + elapsed if after_frame else None,
        }
    )  # fmt: skip
    if not before_frame:
        before = before.model_copy(update={"emulator_frame": None})
    option, frame = _frame(before)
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


def test_a_walk_that_moves_is_still_verified(run):
    game = _Field(_start())
    result = run(game, "ctl:walk:S:1")

    assert result.status is ActionStatus.APPLIED, result.reason
    assert result.verified_outcome is True
    assert game.snap.map.player.y == 31
    assert game.frames == 0, "a satisfied postcondition is tested before any frame runs"


class _LateStepField(_Field):
    """The avatar starts the step a few frames late, as it does on a loaded live runner."""

    DELAY = 30

    def __init__(self, snap, blocked=frozenset()):
        super().__init__(snap, blocked)
        self.pending = None

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        if buttons in {"up", "down", "left", "right"} and buttons == self._facing_button():
            self.pending = (self.DELAY, buttons)
            self._set_moving(True)
            self.taps.append(buttons)
            self._tick(hold_frames + wait_frames)
            return hold_frames
        return super().tap(buttons, hold_frames, wait_frames)

    def _facing_button(self):
        return {"N": "up", "S": "down", "W": "left", "E": "right"}[self.snap.map.player.facing]

    def _set_moving(self, moving):
        player = self.snap.map.player.model_copy(update={"moving": moving})
        self.snap = self.snap.model_copy(
            update={"map": self.snap.map.model_copy(update={"player": player})}
        )

    def advance_frames(self, frames):
        super().advance_frames(frames)
        if self.pending is None:
            return
        left, button = self.pending
        left -= frames
        if left > 0:
            self.pending = (left, button)
            return
        self.pending = None
        self._set_moving(False)
        player = self.snap.map.player
        delta = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}[button]
        self._place(player.x + delta[0], player.y + delta[1], player.facing)


def test_a_step_that_arrives_late_is_never_called_refused(run):
    game = _LateStepField(_start())
    result = run(game, "ctl:walk:S:1")

    assert result.status is ActionStatus.APPLIED, result.reason
    assert result.verified_outcome is True
    assert game.frames >= _LateStepField.DELAY, "the verifier must still wait for a pending step"


# -- the evidence a refusal needs --------------------------------------------------------------
#
# One still observation is not proof that the press ran and the map declined it: the frame
# identities can be missing, a tile transition can be in flight, or the step may not have had its
# press frames yet.  Each control below removes one piece of that evidence.


def test_a_refusal_needs_both_frame_identities():
    game = _seeded()
    assert walk_refused(_refusal_ctx(game)) is True
    assert walk_refused(_refusal_ctx(game, before_frame=False)) is False
    assert walk_refused(_refusal_ctx(game, after_frame=False)) is False


def test_a_tile_transition_in_flight_is_not_a_refusal():
    assert walk_refused(_refusal_ctx(_seeded(), transition=1)) is False


def test_a_step_without_its_press_frames_is_not_a_refusal():
    """Delayed onset: still, settled and unmoved one frame after the press proves nothing."""
    assert walk_refused(_refusal_ctx(_seeded(), elapsed=PRESS_FRAMES - 1)) is False


def test_a_still_forced_avatar_is_not_a_refusal():
    assert walk_refused(_refusal_ctx(_seeded(), forced=True)) is False


def test_a_blocked_step_after_the_press_window_is_refused():
    assert walk_refused(_refusal_ctx(_seeded())) is True


class _TransitionField(_LateStepField):
    """The step is in flight: the tile transition runs while ``moving`` still reads false."""

    def _set_moving(self, moving):
        player = self.snap.map.player.model_copy(
            update={"moving": False, "tile_transition_state": 1 if moving else 0}
        )
        self.snap = self.snap.model_copy(
            update={"map": self.snap.map.model_copy(update={"player": player})}
        )


def test_a_step_in_flight_is_never_called_refused(run):
    game = _TransitionField(_start().model_copy(update={"emulator_frame": 5_000}))
    result = run(game, "ctl:walk:S:1")

    assert result.status is ActionStatus.APPLIED, result.reason
    assert result.verified_outcome is True
    assert game.frames >= _TransitionField.DELAY, "the verifier must still wait for the transition"
