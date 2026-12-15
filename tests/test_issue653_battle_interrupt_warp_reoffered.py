"""Regression guard for issue #653.

A goal-serving approach warp (the Dotted Hole step-warp ``warp:3:61:0``) is admitted and
chooseable in the frame before a wild battle interrupts the field approach.  After the battle
ends, the rebuilt ``field.free`` options must RE-OFFER the same goal-serving approach warp so
the planner can simply retake it instead of drifting to unrelated ``strength:*`` boulders
(original #653 trace: chooseable dropped ``warp:3:61:0`` after every battle interupt;
player drifted to Ruin Valley boulders).

This models the failure through the same typed-warp runner seam as
``test_warp_battle_interrupt.py``, but with a stricter decider: it never force-picks the warp;
it only picks the warp when it is genuinely in the ``chooseable`` set, and asserts that set still
contains the goal warp after each battle ends.  When 64c8ef4 (boulder-gate demote) is the only
fix in play this must still fail if the approach warp is dropped post-battle.
"""
from test_warp_battle_interrupt import (
    BATTLE_ID,
    WARP_ID,
    _Approach,
    _runner,
)


class _StrictReoffer(_Approach):
    """Model of #653: the decider only retakes the warp if it is re-offered after a battle.

    The injected assert encodes the acceptance criterion — after the battle the goal warp must
    be present in the rebuilt chooseable set (never silently dropped so the player drifts to
    unrelated boulders).  A RED here means the warp is still dropped post-battle.
    """

    def decide(self, frame):
        if self.in_battle:
            return _mk(BATTLE_ID)
        # After a battle the goal warp must be re-offered.  Assert it, then take it.
        assert WARP_ID in frame.chooseable_ids(), (
            f"post-battle rebuilt options dropped the goal approach warp {WARP_ID!r}: "
            f"chooseable={sorted(frame.chooseable_ids())}"
        )
        return _mk(WARP_ID)


def _mk(option_id):
    from pokegent.options.models import ChoiceResult

    return ChoiceResult(option_id=option_id)


def test_goal_serving_warp_reoffered_after_battle_interrupt():
    """The accepted Dotted Hole approach warp must remain in the post-battle chooseable set."""
    io = _StrictReoffer(land_after=1, change_goal=False)
    events = __import__("pokegent.events").events.MemoryEventLog("synthetic")

    summary = _runner(io, events).run()

    interrupts = events.of_type(__import__("pokegent.events").events.EventType.ACTION_INTERRUPTED)
    assert interrupts, "expected at least one battle interrupt of the approach"
    assert any(e.details["option_id"] == WARP_ID for e in interrupts)
    assert summary is not None
