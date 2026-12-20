"""Opt-in ``when=steady``: a transition frame is served as an explicit legal wait.

The live player polls ``/frame?wait=N`` expecting a frame it can act on.  A map load is served
as ``field.map_transition`` with the controls withheld by design, so the poll returned a frame
the consumer could not answer and burned the plugin's poll budget (external-700).

``when=steady`` answers that by *naming* the wait, not by hiding the frame: the served body is
the runner's own frame plus ``wait = {kind: "transition", scene, controls: "withheld",
owner: "runner"}``.  A held poll was the first cut; it only let a consumer advance once a second
chooser retired the hidden frame, and holding a single executor's frame can run into the handoff
budget instead.  The contract is narrow on purpose - the scene filter says where the world is
not ours to act in, it is **not** a readiness guarantee - so the controls here are a persistent
transition, a stopped runner (never disguised as a legal wait), and an unknown scene the runner
published with no options (served untouched).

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


def _frame(scene_id="field.free", decision_id="dec-1", seq=7, options=None):
    return DecisionFrame(
        decision_id=decision_id,
        run_id="synthetic",
        snapshot_seq=seq,
        scene_id=scene_id,
        scene_confidence=1.0,
        state_fingerprint=fingerprint(scene_id),
        goal_id="objective-1",
        options=(_walk(),) if options is None else options,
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
    assert "wait" not in body

    _finish(external, body, thread, outcome)


def test_a_transition_frame_is_served_as_a_legal_wait_not_hidden(no_sockets):
    """Both callers get the same runner frame; only the opt-in gets told why not to act."""
    external = server.ExternalDecider()
    thread, outcome = _start_offer(external, _frame(TRANSITION))

    default_code, default_body = external.frame_response(wait_timeout=0.0)
    assert default_code == 200
    assert default_body["scene"] == TRANSITION
    assert "wait" not in default_body, "the default reply stays byte-identical"

    steady_code, steady_body = external.frame_response(when="steady", wait_timeout=0.2)
    assert steady_code == 200
    assert steady_body["frame_id"] == default_body["frame_id"], "nothing is hidden"
    assert steady_body["scene"] == TRANSITION
    assert steady_body["wait"] == {
        "kind": "transition",
        "scene": TRANSITION,
        "controls": "withheld",
        "owner": "runner",
    }

    _finish(external, default_body, thread, outcome)


def test_a_persistent_transition_is_served_on_every_poll_instead_of_held(no_sockets):
    """One consumer, no second chooser: a transition that lasts keeps being visible.

    Nothing here can exhaust a poll budget, because the poll does not block on a hold scene -
    and nothing can exhaust the runner's handoff budget either, because the frame is never
    withheld from the consumer that would retire it.
    """
    external = server.ExternalDecider()
    thread, outcome = _start_offer(external, _frame(TRANSITION))

    seen = []
    for _ in range(3):
        started = time.monotonic()
        code, body = external.frame_response(when="steady", wait_timeout=WAIT_TIMEOUT)
        elapsed = time.monotonic() - started
        assert code == 200
        assert elapsed < 1.0, f"a hold scene must not hold the poll (waited {elapsed:.2f}s)"
        assert body["wait"]["kind"] == "transition"
        assert body["wait"]["scene"] == TRANSITION
        seen.append(body["frame_id"])

    assert len(set(seen)) == 1, "the same runner frame is served, not a stream of retries"
    _finish(external, external.frame_response(wait_timeout=0.0)[1], thread, outcome)


def test_one_consumer_advances_without_a_second_chooser(no_sockets):
    """The frame stays the runner's frame: the very consumer that saw the wait can retire it."""
    external = server.ExternalDecider()
    thread, outcome = _start_offer(external, _frame(TRANSITION))

    code, wait_body = external.frame_response(when="steady", wait_timeout=WAIT_TIMEOUT)
    assert code == 200 and wait_body["wait"]["kind"] == "transition"

    # The same consumer, not a second one: it retires the frame it was shown.
    external.choose(
        {"frame_id": wait_body["frame_id"], "option_id": wait_body["options"][0]["id"]}
    )
    thread.join(2)
    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")

    settled_thread, settled_outcome = _start_offer(
        external, _frame("field.free", decision_id="dec-2", seq=8)
    )
    code, settled_body = external.frame_response(when="steady", wait_timeout=WAIT_TIMEOUT)
    assert code == 200
    assert settled_body["scene"] == "field.free"
    assert "wait" not in settled_body
    _finish(external, settled_body, settled_thread, settled_outcome)


def test_a_stopped_runner_never_serves_the_wait_as_if_it_were_legal(no_sockets):
    """A stop is a stop: no frame, no wait record, just the poller body with the reason."""
    external = server.ExternalDecider()
    with external._condition:
        external._status = "stopped"
        external._stop_reason = "player stopped the run"
        external._frame = None

    code, body = external.frame_response(when="steady", wait_timeout=0.0)

    assert code == 200
    assert "frame_id" not in body
    assert "wait" not in body, "a stopped runner must not look like a legal transition"
    assert body["status"] == "stopped"
    assert body["stop_reason"] == "player stopped the run"


def test_an_unknown_scene_with_no_options_is_served_untouched(no_sockets):
    """The scene filter is a scene list, not a readiness guarantee."""
    external = server.ExternalDecider()
    thread, outcome = _start_offer(external, _frame("scene.unknown", options=()))

    code, body = external.frame_response(when="steady", wait_timeout=0.2)

    assert code == 200
    assert body["frame_id"], "a frame with no legal option is still the runner's frame"
    assert body["scene"] == "scene.unknown"
    assert body["options"] == []
    assert "wait" not in body, "unknown is not a transition and must not be dressed as one"

    external.cancel()
    thread.join(2)
    assert not thread.is_alive()


def test_only_full_and_steady_are_accepted_for_when(no_sockets):
    external = server.ExternalDecider()
    thread, outcome = _start_offer(external, _frame(TRANSITION))

    code, body = _http_get(external, "/frame?wait=0&when=bogus")
    assert code == 400
    assert "when" in body["error"]

    code, body = _http_get(external, "/frame?wait=0")
    assert code == 200 and body["scene"] == TRANSITION and "wait" not in body

    code, body = _http_get(external, "/frame?wait=0&when=steady")
    assert code == 200 and body["wait"]["kind"] == "transition"

    _finish(external, external.frame_response(wait_timeout=0.0)[1], thread, outcome)
