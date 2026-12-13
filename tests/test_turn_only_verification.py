"""A turn-only action must prove the avatar stayed put: a facing read alone is not a turn.

Review on #723 (rework 10/16) held this control set open: ``field.facing`` confirmed a turn from
the facing byte alone, so a press the game read as a step -- the avatar walked one tile and faces
the way it went -- still reported ``ctl:face:*`` as applied, and so did a door warp that landed
under the press with the asked facing.  A turn is a turn only on the same map, on the same tile,
with the asked facing.  A lagging facing read is not the turn that was asked either: the frame
still offers it, and the next press walks a tile.

Synthetic RAM only: nothing here is native evidence.
"""

import pytest
from test_core_field_controls import FREE, _Field, _frame_options, _planner_blind, _start
from test_face_after_a_step_is_retried import _LockedAfterStepField
from test_field_start_menu_entry import _ScriptedPerceiver

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus
from pokegent.actions._exec.registry import ExecutorRegistry, StepContext, VerifierRegistry
from pokegent.actions.field import macros, verify
from pokegent.pipeline import Observation

FACING = {"up": "N", "down": "S", "left": "W", "right": "E"}
STEP = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
DOOR_MAP = (3, 67)


@pytest.fixture
def run(monkeypatch):
    """Execute one offered field option through the real executors and verifiers."""

    def party_cut(_self, _ctx):
        yield macros.Tap("cut")  # stands in for START -> party -> Cut

    monkeypatch.setattr(macros.FieldMacros, "_use_party_field_move", party_cut)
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


class _SteppingPressField(_Field):
    """The press is read as a step: the avatar advances one tile and faces the way it went."""

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        self.taps.append(buttons)
        player = self.snap.map.player
        if buttons in STEP:
            dx, dy = STEP[buttons]
            self._place(player.x + dx, player.y + dy, FACING[buttons])
        self._tick(hold_frames + wait_frames)
        return hold_frames


class _WarpingPressField(_Field):
    """A door under the press: the map changes and the avatar keeps the asked facing."""

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        self.taps.append(buttons)
        player = self.snap.map.player
        if buttons in FACING:
            self._place(player.x, player.y, FACING[buttons], map_key=DOOR_MAP)
        self._tick(hold_frames + wait_frames)
        return hold_frames


class _LaggingFacingField(_Field):
    """The turn landed but the facing byte lags it for a few reads."""

    LAG = 4

    def __init__(self, snap, blocked=frozenset()):
        super().__init__(snap, blocked)
        self._pending = None
        self._lag_left = 0

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        held = self.snap.map.player
        super().tap(buttons, hold_frames, wait_frames)
        turned = self.snap.map.player
        if buttons in FACING and turned.facing != held.facing:
            self._pending = held.facing
            self._lag_left = self.LAG

    def observe(self):
        if self._pending is not None and self._lag_left > 0:
            self._lag_left -= 1
            player = self.snap.map.player.model_copy(update={"facing": self._pending})
            state = self.snap.map.model_copy(update={"player": player})
            return Observation(self.snap.model_copy(update={"map": state}), FREE)
        self._pending = None
        return Observation(self.snap, FREE)


def test_a_press_that_steps_instead_of_turning_is_not_a_turn(run):
    game = _SteppingPressField(_start())
    stood_at = (game.snap.map.player.avatar_x, game.snap.map.player.avatar_y)

    turned = run(game, "ctl:face:W")

    walked_to = (game.snap.map.player.avatar_x, game.snap.map.player.avatar_y)
    assert walked_to != stood_at, "the double must walk a tile under the press"
    assert game.snap.map.player.facing == "W", "and face the way it went"
    assert turned.verified_outcome is not True, "a step is not a turn, whatever the facing says"
    assert turned.status is not ActionStatus.APPLIED, turned.reason
    assert "left its tile" in turned.reason, turned.reason


def test_a_press_that_warps_instead_of_turning_is_not_a_turn(run):
    game = _WarpingPressField(_start())

    turned = run(game, "ctl:face:W")

    assert game.snap.map.identity.number == DOOR_MAP[1], "the double must change the map"
    assert game.snap.map.player.facing == "W"
    assert turned.verified_outcome is not True, "a warp is not a turn, whatever the facing says"
    assert turned.status is not ActionStatus.APPLIED, turned.reason
    assert "map changed" in turned.reason, turned.reason


def test_a_displaced_turn_is_never_pressed_twice(run):
    game = _SteppingPressField(_start())

    run(game, "ctl:face:W")

    assert game.taps == ["left"], f"no input after the press is refused: {game.taps}"


def test_a_turn_from_a_standstill_still_verifies(run):
    game = _Field(_start())
    stood_at = (game.snap.map.player.avatar_x, game.snap.map.player.avatar_y)

    turned = run(game, "ctl:face:W")

    assert turned.status is ActionStatus.APPLIED, turned.reason
    assert turned.verified_outcome is True
    assert game.snap.map.player.facing == "W"
    assert (game.snap.map.player.avatar_x, game.snap.map.player.avatar_y) == stood_at


def test_a_turn_right_after_a_step_still_verifies(run):
    game = _LockedAfterStepField(_start())
    walked = run(game, "ctl:walk:S:1")
    assert walked.status is ActionStatus.APPLIED, walked.reason
    player = game.snap.map.player
    stood_at = (player.avatar_x, player.avatar_y)

    turned = run(game, "ctl:face:W")

    assert turned.status is ActionStatus.APPLIED, turned.reason
    assert turned.verified_outcome is True
    assert game.snap.map.player.facing == "W"
    assert (game.snap.map.player.avatar_x, game.snap.map.player.avatar_y) == stood_at


def test_a_lagging_facing_read_does_not_verify_a_turn(run):
    """The read lags the press, the frame still offers the same turn, and the retry walks."""
    game = _LaggingFacingField(_start())

    turned = run(game, "ctl:face:W")

    assert len(game.taps) > 1, "the double must keep the frame offering the turn"
    assert turned.verified_outcome is not True, "a re-press that walked is not the turn asked"
    assert turned.status is not ActionStatus.APPLIED, turned.reason
    assert "left its tile" in turned.reason, turned.reason
