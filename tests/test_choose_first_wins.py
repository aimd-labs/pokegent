"""First-wins on the served frame, under the conditioning lock (#664).

Issue #664 acceptance gap: `choose` accepted one legal option and then a second
submission for the same frame could overwrite `_choice` before the waiter
consumed it — and a legal choice could even supersede an already-armed
repeated-rejection failure.  The served frame is single-submission: once a
choice (or the rejected-choice bound) is armed, later submissions must not
change it.

These tests drive the decider object directly and hold the condition lock to
make the interleaving deterministic.  The default lock is an RLock, so the
test thread can acquire it and still call `choose`; the waiter thread is then
parked inside `condition.wait` until the test releases.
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
        decision_id="dec-first-wins",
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


def test_an_accepted_choice_cannot_be_overwritten_before_consumption(no_sockets):
    decider = ExternalDecider(port=19760, timeout=30.0, frame_wait_timeout=5.0)
    thread, outcome = _start_offer(decider, _frame())

    with decider._condition:
        # First legal choice is queued.
        assert _choose(decider, "sign")["accepted"] is True
        # A second, different submission for the same frame must not overwrite it.
        with pytest.raises(LookupError, match="already queued"):
            _choose(decider, "walk")

    thread.join(timeout=3.0)
    assert not thread.is_alive()
    assert outcome["result"].option_id == "sign"
    assert decider._choice == "sign"


def test_repeating_the_queued_choice_is_idempotent(no_sockets):
    decider = ExternalDecider(port=19760, timeout=30.0, frame_wait_timeout=5.0)
    thread, outcome = _start_offer(decider, _frame())

    with decider._condition:
        assert _choose(decider, "sign")["accepted"] is True
        again = _choose(decider, "sign")
        assert again["accepted"] is True
        assert again["option_id"] == "sign"

    thread.join(timeout=3.0)
    assert outcome["result"].option_id == "sign"


def test_armed_rejection_is_not_superseded_by_a_legal_choice(no_sockets):
    decider = ExternalDecider(port=19760, timeout=30.0, frame_wait_timeout=5.0)
    thread, outcome = _start_offer(decider, _frame())

    with decider._condition:
        for _ in range(REPEATED_REJECTED_CHOICE_LIMIT):
            with pytest.raises(ValueError, match="not in the current frame"):
                _choose(decider, "fly:VermilionCity")
        assert decider._choice_rejection is not None
        # The armed rejection owns the frame: a legal choice must not un-arm it.
        with pytest.raises(LookupError, match="already rejected"):
            _choose(decider, "sign")

    thread.join(timeout=3.0)
    assert not thread.is_alive()
    error = outcome.get("error")
    assert isinstance(error, RejectedChoiceLimit)
    assert error.option_id == "fly:VermilionCity"
    assert error.repeats == REPEATED_REJECTED_CHOICE_LIMIT


def test_legal_choice_below_the_limit_still_wins(no_sockets):
    """Two identical rejections do not arm the bound; a legal choice then lands."""
    decider = ExternalDecider(port=19760, timeout=30.0, frame_wait_timeout=5.0)
    thread, outcome = _start_offer(decider, _frame())

    with decider._condition:
        for _ in range(REPEATED_REJECTED_CHOICE_LIMIT - 1):
            with pytest.raises(ValueError, match="not in the current frame"):
                _choose(decider, "fly:VermilionCity")
        assert decider._choice_rejection is None
        assert _choose(decider, "sign")["accepted"] is True

    thread.join(timeout=3.0)
    assert not thread.is_alive()
    assert outcome["result"].option_id == "sign"


def test_the_shipped_bound_is_small():
    assert REPEATED_REJECTED_CHOICE_LIMIT == SHIPPED_BOUND


def test_armed_rejection_is_not_overwritten_by_other_rejections(no_sockets):
    """#664 QA control: three rejects of X arm the bound; X/Y after that changes nothing."""
    decider = ExternalDecider(port=19760, timeout=30.0, frame_wait_timeout=5.0)
    thread, outcome = _start_offer(decider, _frame())

    with decider._condition:
        for _ in range(REPEATED_REJECTED_CHOICE_LIMIT):
            with pytest.raises(ValueError, match="not in the current frame"):
                _choose(decider, "fly:VermilionCity")
        armed = decider._choice_rejection
        assert armed is not None and armed.option_id == "fly:VermilionCity"
        # A different unknown id after the terminal state must not overwrite the armed bound.
        with pytest.raises(LookupError, match="already rejected"):
            _choose(decider, "fly:CeladonCity")
        assert decider._choice_rejection is armed
        assert decider._rejected_choice_option == "fly:VermilionCity"
        assert decider._rejected_choice_repeats == REPEATED_REJECTED_CHOICE_LIMIT
        # Nor does another X change the stored count.
        with pytest.raises(LookupError, match="already rejected"):
            _choose(decider, "fly:VermilionCity")
        assert decider._choice_rejection is armed
        assert decider._rejected_choice_repeats == REPEATED_REJECTED_CHOICE_LIMIT

    thread.join(timeout=3.0)
    assert not thread.is_alive()
    error = outcome.get("error")
    assert isinstance(error, RejectedChoiceLimit)
    assert error.option_id == "fly:VermilionCity"
    assert error.repeats == REPEATED_REJECTED_CHOICE_LIMIT


def test_unknown_ids_after_a_legal_choice_do_not_arm_a_rejection(no_sockets):
    """#664 QA control: a queued legal choice owns the frame; unknown ids stay fail-closed."""
    decider = ExternalDecider(port=19760, timeout=30.0, frame_wait_timeout=5.0)
    thread, outcome = _start_offer(decider, _frame())

    with decider._condition:
        assert _choose(decider, "sign")["accepted"] is True
        for _ in range(REPEATED_REJECTED_CHOICE_LIMIT):
            with pytest.raises(LookupError, match="already queued"):
                _choose(decider, "fly:VermilionCity")
        assert decider._choice_rejection is None
        assert decider._rejected_choice_repeats == 0
        assert decider._choice == "sign"

    thread.join(timeout=3.0)
    assert not thread.is_alive()
    assert outcome["result"].option_id == "sign"
    assert "error" not in outcome
