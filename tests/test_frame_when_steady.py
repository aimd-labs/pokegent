"""Opt-in ``when=steady``: /frame holds instead of handing out a mid-transition frame.

The live player polls ``/frame?wait=N`` expecting a frame it can act on. A map load is
served as ``field.map_transition`` with controls withheld by design, so the poll returned
instantly with an unusable frame and burned the plugin's poll budget (external-700).
``when=steady`` holds through those transient scenes; the default stays byte-identical.

Synthetic frames only: nothing here is native evidence.
"""

import threading
import time
from types import SimpleNamespace

import pytest

from pokegent import server
from pokegent.options.models import DecisionFrame, Legality, Option, fingerprint

WAIT_TIMEOUT = 5.0
TRANSITION = "field.map_transition"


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


def _walk(direction="N", steps=4):
    return Option(
        id=f"ctl:walk:{direction}:{steps}",
        label=f"Walk {direction} up to {steps} steps",
        legality=Legality.LEGAL,
        executor_ref="field.walk",
        facts={"target": {"kind": "tile"}, "steps": steps},
    )


def _frame(scene_id="field.free", decision_id="dec-1", seq=7):
    return DecisionFrame(
        decision_id=decision_id,
        run_id="synthetic",
        snapshot_seq=seq,
        scene_id=scene_id,
        scene_confidence=1.0,
        state_fingerprint=fingerprint(scene_id),
        goal_id="objective-1",
        options=(_walk(),),
    )


def _wait_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition was not reached")


def _start_offer(external, frame):
    outcome = {}

    def run():
        try:
            outcome["result"] = external.offer(frame, wait_timeout=WAIT_TIMEOUT)
        except BaseException as exc:  # surfaced by the test, never swallowed
            outcome["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    _wait_until(lambda: external._frame is not None and external._status == "waiting_for_choice")
    return thread, outcome


def _finish(external, body, thread, outcome):
    external.choose({"frame_id": body["frame_id"], "option_id": body["options"][0]["id"]})
    thread.join(2)
    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")


def _http_get(external, path):
    replies = []
    request = SimpleNamespace(path=path, _send=lambda code, body: replies.append((code, body)))
    external._handler().do_GET(request)
    assert len(replies) == 1
    return replies[0]


def test_when_steady_hands_out_a_field_frame_unchanged(no_sockets):
    external = server.ExternalDecider()
    thread, outcome = _start_offer(external, _frame("field.free"))

    code, body = external.frame_response(when="steady", wait_timeout=0.0)
    assert code == 200
    assert body["frame_id"]
    assert body["scene"] == "field.free"
    assert [row["id"] for row in body["options"]] == ["ctl:walk:N:4"]

    _finish(external, body, thread, outcome)


def test_a_transition_frame_is_held_back_but_the_default_still_serves_it(no_sockets):
    """The opt-in never changes what an ordinary caller already gets."""
    external = server.ExternalDecider()
    thread, outcome = _start_offer(external, _frame(TRANSITION))

    default_code, default_body = external.frame_response(wait_timeout=0.0)
    assert default_code == 200
    assert default_body["scene"] == TRANSITION
    assert default_body["frame_id"]

    steady_code, steady_body = external.frame_response(when="steady", wait_timeout=0.2)
    assert steady_code == 200
    assert "frame_id" not in steady_body, steady_body
    assert steady_body["status"] == "waiting_for_choice"

    _finish(external, default_body, thread, outcome)


def test_steady_ends_the_moment_the_world_settles(no_sockets):
    external = server.ExternalDecider()
    thread, outcome = _start_offer(external, _frame(TRANSITION))
    holder = {}

    def poll():
        holder["got"] = external.frame_response(when="steady", wait_timeout=WAIT_TIMEOUT)

    poller = threading.Thread(target=poll, daemon=True)
    poller.start()
    time.sleep(0.05)
    assert poller.is_alive(), "a transition frame must not satisfy when=steady"

    _finish(external, external.frame_response(wait_timeout=0.0)[1], thread, outcome)

    settled_thread, settled_outcome = _start_offer(
        external, _frame("field.free", decision_id="dec-2", seq=8)
    )
    poller.join(2)
    assert not poller.is_alive(), "the poll must wake when a settled frame arrives"
    assert holder["got"][1]["scene"] == "field.free"
    _finish(external, holder["got"][1], settled_thread, settled_outcome)


def test_only_full_and_steady_are_accepted_for_when(no_sockets):
    external = server.ExternalDecider()
    thread, outcome = _start_offer(external, _frame(TRANSITION))

    code, body = _http_get(external, "/frame?wait=0&when=bogus")
    assert code == 400
    assert "when" in body["error"]

    code, body = _http_get(external, "/frame?wait=0")
    assert code == 200 and body["scene"] == TRANSITION

    code, body = _http_get(external, "/frame?wait=0&when=steady")
    assert code == 200 and "frame_id" not in body

    _finish(external, external.frame_response(wait_timeout=0.0)[1], thread, outcome)
