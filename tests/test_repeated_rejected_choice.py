"""Synthetic frames only: a repeated out-of-frame option id must not block the runner forever.

Issue #664 half two: the agent retried one option id that was never in the served frame, every
submission was rejected without applying input, and the runner waited forever on an unchanged id.
After a bounded number of identical rejections the externally served decision must fail with a
typed reason instead of hanging.

The shipped bound is pinned here on purpose: the point of the test is that the wait is *bounded*,
so it must not be derived from the constant under test.
"""

import threading
import time
from types import SimpleNamespace

import pytest

from pokegent import server
from pokegent.options.models import (
    DecisionFrame,
    Legality,
    Option,
    RejectedChoiceLimit,
    fingerprint,
)
from pokegent.server import REPEATED_REJECTED_CHOICE_LIMIT, ExternalDecider

SHIPPED_BOUND = 3


@pytest.fixture
def no_sockets(monkeypatch):
    """Never bind the live port: these tests drive the decider object directly."""
    monkeypatch.setattr(
        server,
        "ThreadingHTTPServer",
        lambda *args: SimpleNamespace(
            server_address=("127.0.0.1", 19760),
            serve_forever=lambda: None,
            shutdown=lambda: None,
            server_close=lambda: None,
        ),
    )


def _option(key):
    return Option(id=key, label=key, legality=Legality.LEGAL, executor_ref="test.action")


def _frame(options=("sign", "walk")):
    return DecisionFrame(
        decision_id="dec-rejected",
        run_id="synthetic",
        snapshot_seq=7,
        scene_id="field.free",
        scene_confidence=1.0,
        state_fingerprint=fingerprint("field.free"),
        goal_id="objective-1",
        options=tuple(_option(key) for key in options),
    )


def _wait_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition was not reached")


def _start_offer(decider, frame):
    outcome = {}

    def run():
        try:
            outcome["result"] = decider.offer(frame, wait_timeout=None)
        except BaseException as exc:  # surfaced by the assertions, never swallowed here
            outcome["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    _wait_until(lambda: decider._frame is not None and decider._status == "waiting_for_choice")
    return thread, outcome


def _choose(decider, option_id):
    frame_id = decider._frame["frame_id"]
    return decider.choose({"frame_id": frame_id, "option_id": option_id})


def test_the_shipped_bound_is_small():
    assert REPEATED_REJECTED_CHOICE_LIMIT == SHIPPED_BOUND


def test_repeated_rejections_raise_a_typed_limit_instead_of_waiting_forever(no_sockets):
    decider = ExternalDecider(port=19760, timeout=30.0, frame_wait_timeout=5.0)
    thread, outcome = _start_offer(decider, _frame())

    # Every submission is still refused at the HTTP boundary: no input is ever applied.
    for _ in range(SHIPPED_BOUND - 1):
        with pytest.raises(ValueError, match="not in the current frame"):
            _choose(decider, "fly:VermilionCity")
        assert "result" not in outcome and "error" not in outcome

    # The last identical rejection wakes the waiting decision with the typed reason.
    with pytest.raises(ValueError, match="not in the current frame"):
        _choose(decider, "fly:VermilionCity")
    thread.join(timeout=3.0)
    assert not thread.is_alive()
    error = outcome.get("error")
    assert isinstance(error, RejectedChoiceLimit)
    assert error.option_id == "fly:VermilionCity"
    assert error.repeats == SHIPPED_BOUND
    assert "E_CHOICE_NOT_IN_FRAME" in str(error)


def test_a_different_rejected_id_restarts_the_bound_and_a_legal_choice_still_wins(no_sockets):
    decider = ExternalDecider(port=19760, timeout=30.0, frame_wait_timeout=5.0)
    thread, outcome = _start_offer(decider, _frame())

    with pytest.raises(ValueError, match="not in the current frame"):
        _choose(decider, "fly:VermilionCity")
    with pytest.raises(ValueError, match="not in the current frame"):
        _choose(decider, "fly:CeladonCity")
    assert decider._rejected_choice_option == "fly:CeladonCity"
    assert decider._rejected_choice_repeats == 1

    # A legal option in the same frame is still accepted and clears the counter.
    assert _choose(decider, "sign")["accepted"] is True
    thread.join(timeout=3.0)
    assert not thread.is_alive()
    assert outcome["result"].option_id == "sign"
    assert decider._rejected_choice_option is None
    assert decider._rejected_choice_repeats == 0
