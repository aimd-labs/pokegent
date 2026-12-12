"""Choose intent replay (#690 review): one admitted intent per served frame owns its ack.

The press handler hoists the replay lookup ahead of the frame-currency and staleness checks; the
``choose`` handler shares that admission record and changed in the same commit, so it needs the
same controls (review 2026-12-12 21:05Z: "add corresponding stale-decision choose/option replay
and changed-option controls, since both handlers changed"). Synthetic frames only: no ROM, no
save, no network.
"""

from types import SimpleNamespace

import pytest
from test_served_diagnostics import _frame, _start_offer

from pokegent import server


@pytest.fixture
def no_sockets(monkeypatch):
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


def _served(external):
    """Offer one synthetic frame and return the thread, the served body and the outcome sink."""
    thread, outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    return thread, external.frame_response(wait_timeout=0.0)[1], outcome


def _consumed(external, thread, outcome, *, expected):
    """Let the offered decision finish and pin the single choice the runner received.

    Both controls are about what happens AFTER the runner consumed the choice: the served
    decision stops matching RAM and the retry is the same intent. Joining here removes the race
    where validity flips before anything was consumed — the ack would still be replayed, but for
    the wrong reason, and the "already accepted" conflict would be tested against a live frame.
    """
    thread.join(5)
    assert not thread.is_alive(), "the offer never returned: the choice was not consumed"
    assert "error" not in outcome, outcome["error"]
    consumed = outcome["result"]
    assert consumed.option_id == expected
    # The decider stopped serving the frame the choice was admitted for: the retry that follows
    # is unambiguously a post-consumption retry, not a second attempt on a live decision.
    assert external._frame is None


def test_an_identical_choose_replays_after_the_decision_went_stale(no_sockets):
    """The queued choice is not re-decided by the next retry.

    The runner consumed the choice and the served decision stopped matching RAM.  The retry is
    the same intent, so it replays the ack: a client told its choice failed while the input sits
    in the queue is the failure mode the admission record exists to prevent.
    """
    external = server.ExternalDecider()
    state = {"valid": True}
    external.bind_decision_valid(lambda: state["valid"])
    thread, body, outcome = _served(external)
    request = {"frame_id": body["frame_id"], "option_id": "walk"}
    first = external.choose(request)
    assert first["status"] == "queued"
    assert external._choice == "walk"
    _consumed(external, thread, outcome, expected="walk")
    state["valid"] = False
    assert external.choose(request) == first
    assert external._choice == "walk"  # an ack is replayed, the queue is untouched


def test_a_changed_option_is_still_a_conflict_while_the_decision_is_stale(no_sockets):
    """Hoisting the replay lookup must not admit a second, different intent."""
    external = server.ExternalDecider()
    state = {"valid": True}
    external.bind_decision_valid(lambda: state["valid"])
    thread, body, outcome = _served(external)
    external.choose({"frame_id": body["frame_id"], "option_id": "walk"})
    _consumed(external, thread, outcome, expected="walk")
    state["valid"] = False
    with pytest.raises(server.IntentRefused, match="already accepted") as refused:
        external.choose({"frame_id": body["frame_id"], "option_id": "sign"})
    assert refused.value.intent["option_id"] == "walk"
    assert external._choice == "walk"
