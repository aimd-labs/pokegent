"""A turn asked for in the tail of a step is dropped by the game; the face control must hold.

live-0753 and live-0756: eight ``ctl:face:*`` actions that followed ``ctl:walk:*`` reported
``field.facing not met (frame_limit)`` after a 4-frame press, and the very next frame still offered
the same ``ctl:face:*`` option — the avatar never turned.  The press had been read while the avatar
was still finishing the previous step, so the game discarded it.  A short tap is not enough proof of
a turn when the macro starts one step after movement ended.

Synthetic RAM only: the double drops exactly the presses the live runs lost.
"""

import pytest
from test_core_field_controls import FREE, _Field, _frame_options, _planner_blind, _start
from test_field_start_menu_entry import _ScriptedPerceiver

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus
from pokegent.actions._exec.registry import ExecutorRegistry, StepContext, VerifierRegistry
from pokegent.actions.field import macros, verify
from pokegent.errors import ErrorCode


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


BUTTON_FACING = {"up": "N", "down": "S", "left": "W", "right": "E"}


class _LockedAfterStepField(_Field):
    """Gen3 finishes a step before it starts a turn: a turn press inside that tail is dropped."""

    LOCK = 12

    def __init__(self, snap, blocked=frozenset()):
        super().__init__(snap, blocked)
        self.last_step_frame = -1000
        self.dropped = []

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        player = self.snap.map.player
        if buttons in BUTTON_FACING and BUTTON_FACING[buttons] != player.facing:
            since = (self.snap.emulator_frame or 0) - self.last_step_frame
            if 0 <= since <= self.LOCK:
                # Read and discarded: the avatar keeps its old facing, the frame still advances.
                self.dropped.append(buttons)
                self.taps.append(buttons)
                self._tick(hold_frames + wait_frames)
                return hold_frames
        result = super().tap(buttons, hold_frames, wait_frames)
        after = self.snap.map.player
        if (after.x, after.y) != (player.x, player.y):
            self.last_step_frame = self.snap.emulator_frame or 0
        return result


def test_a_turn_right_after_a_step_still_faces_the_target(run):
    game = _LockedAfterStepField(_start())
    walked = run(game, "ctl:walk:S:1")
    assert walked.status is ActionStatus.APPLIED, walked.reason
    player = game.snap.map.player
    assert player.facing == "S"
    stood_at = (player.x, player.y)

    turned = run(game, "ctl:face:W")
    assert game.dropped, "the double must reproduce at least one dropped press"
    assert set(game.dropped) == {"left"}, "only the turn is repeated, never another button"
    assert turned.status is ActionStatus.APPLIED, turned.reason
    assert turned.verified_outcome is True
    assert game.snap.map.player.facing == "W"
    # Turned in place: the prolonged press never became a step.
    assert (game.snap.map.player.x, game.snap.map.player.y) == stood_at


def test_a_dropped_turn_is_never_reported_as_a_failure(run):
    game = _LockedAfterStepField(_start())
    assert run(game, "ctl:walk:S:1").status is ActionStatus.APPLIED
    turned = run(game, "ctl:face:W")
    assert turned.error_code is not ErrorCode.E_POSTCONDITION_NOT_MET, turned.reason


def test_a_turn_from_a_standstill_is_pressed_once(run):
    game = _LockedAfterStepField(_start())
    turned = run(game, "ctl:face:W")
    assert turned.status is ActionStatus.APPLIED, turned.reason
    assert game.dropped == []
    assert game.taps == ["left"], "an ordinary turn is still one press"
