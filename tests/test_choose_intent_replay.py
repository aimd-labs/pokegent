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
    """Offer one synthetic frame and return the thread plus the served body."""
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    return thread, external.frame_response(wait_timeout=0.0)[1]


def test_an_identical_choose_replays_after_the_decision_went_stale(no_sockets):
    """The queued choice is not re-decided by the next retry.

    The runner consumed the choice and the served decision stopped matching RAM.  The retry is
    the same intent, so it replays the ack: a client told its choice failed while the input sits
    in the queue is the failure mode the admission record exists to prevent.
    """
    external = server.ExternalDecider()
    state = {"valid": True}
    external.bind_decision_valid(lambda: state["valid"])
    thread, body = _served(external)
    request = {"frame_id": body["frame_id"], "option_id": "walk"}
    first = external.choose(request)
    assert first["status"] == "queued"
    assert external._choice == "walk"
    state["valid"] = False
    assert external.choose(request) == first
    assert external._choice == "walk"  # an ack is replayed, the queue is untouched
    thread.join(2)


def test_a_changed_option_is_still_a_conflict_while_the_decision_is_stale(no_sockets):
    """Hoisting the replay lookup must not admit a second, different intent."""
    external = server.ExternalDecider()
    state = {"valid": True}
    external.bind_decision_valid(lambda: state["valid"])
    thread, body = _served(external)
    external.choose({"frame_id": body["frame_id"], "option_id": "walk"})
    state["valid"] = False
    with pytest.raises(server.IntentRefused, match="already accepted") as refused:
        external.choose({"frame_id": body["frame_id"], "option_id": "sign"})
    assert refused.value.intent["option_id"] == "walk"
    assert external._choice == "walk"
    thread.join(2)
