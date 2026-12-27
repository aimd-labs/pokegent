"""#PC_BALL: the ball is thrown only once the bag has closed behind it (live-1112, main-6b79919).

The bag count drops on USE while the bag window is still up and closing.  ``item_used`` accepted
that moment, so the runner built the next decision on the closing bag: scene ``battle.bag``
(ready, confidence 0.94) with the single option ``back``; the systemone's answer then arrived
after the storage went unreadable, the ball count changed and the fade started, and was rejected
stale twice per throw (4 throws, 8 rejected battle.bag decisions in live-1112: 02:44:55,
02:45:41, 02:46:05, 02:46:24Z).
"""

from test_catch_macro_throw_ball import BALL, ME, _drive, _obs, _throw

from pokegent.actions._exec.models import ActionStatus
from pokegent.actions.battle import refs as R


def _closing(qty=2):
    """Ball already gone from the bag count, the bag window still on screen."""
    return _obs([ME], qty, "battle.bag", phase="list", pocket=2, bag_open=True)


def _thrown(qty=2):
    return _obs([ME], qty, "battle.message", used=BALL, bag_open=False)


def test_a_consumed_ball_on_the_closing_bag_is_not_the_end_of_the_throw(monkeypatch):
    before = _obs([ME], 3, "battle.action")
    closing = _closing()
    result = _drive(monkeypatch, before, {"item_id": BALL}, _throw(before) + [closing],
                    closing, R.THROW_BALL, R.PC_BALL)
    assert result.status is not ActionStatus.APPLIED or result.verified_outcome is not True


def test_the_throw_completes_when_the_bag_closes(monkeypatch):
    before = _obs([ME], 3, "battle.action")
    staged = _throw(before) + [_closing(), _thrown()]
    result = _drive(
        monkeypatch, before, {"item_id": BALL}, staged, _thrown(), R.THROW_BALL, R.PC_BALL
    )
    assert result.status is ActionStatus.APPLIED and result.verified_outcome is True
