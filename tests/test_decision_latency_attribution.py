"""The agent's decision must carry its own wall time and model name.

Synthetic frames over the real loopback bridge only: nothing here is native evidence.

Every ``decision.agent.completed`` record in the live runs had ``latency_ms: 0.0``
and ``model_id: ""``, so no latency regime could be attributed to a model.  The
decider knows when it served the frame and when the answer arrived; it has to
report both, plus whatever model the agent says it used.
"""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from pokegent.options.models import DecisionFrame, Legality, Option
from pokegent.server import ExternalDecider


def decision(n=0):
    return DecisionFrame(
        decision_id=f"choice-{n}",
        run_id="synthetic",
        snapshot_seq=n,
        scene_id="field.free",
        scene_confidence=1,
        state_fingerprint="sha256:" + "0" * 64,
        options=(
            Option(
                id="confirm",
                label="Confirm",
                legality=Legality.LEGAL,
                executor_ref="test.confirm",
                postcondition_ref="test.pressed",
            ),
        ),
    )


def _decider(monkeypatch, **kwargs):
    from http.server import ThreadingHTTPServer

    monkeypatch.setattr(
        "pokegent.server.ThreadingHTTPServer",
        lambda address, handler: ThreadingHTTPServer((address[0], 0), handler),
    )
    return ExternalDecider(**kwargs)


def _post(decider, body):
    payload = json.dumps(body).encode()
    request = Request(
        f"http://127.0.0.1:{decider.port}/choose",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=2) as response:
        return response.status, json.loads(response.read())


def test_served_frame_records_the_agent_wall_time(monkeypatch):
    decider = _decider(monkeypatch)
    published = threading.Event()
    decider.bind_agent_request(lambda *args: published.set())
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(decider.decide, decision())
            assert published.wait(2)
            threading.Event().wait(0.05)
            status, _ = _post(
                decider, {"frame_id": decider._frame["frame_id"], "option_id": "confirm"}
            )
            assert status in (200, 202)
            result = pending.result(timeout=2)
    finally:
        decider.close()

    assert result.provider_id == "agent"
    assert result.latency_ms >= 40.0
    assert result.latency_ms < 5000.0


def test_served_frame_echoes_the_model_the_agent_reports(monkeypatch):
    decider = _decider(monkeypatch)
    published = threading.Event()
    decider.bind_agent_request(lambda *args: published.set())
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(decider.decide, decision())
            assert published.wait(2)
            _post(
                decider,
                {
                    "frame_id": decider._frame["frame_id"],
                    "option_id": "confirm",
                    "model_id": "synthetic/model-x",
                },
            )
            result = pending.result(timeout=2)
    finally:
        decider.close()

    assert result.model_id == "synthetic/model-x"


def test_an_agent_that_reports_no_model_leaves_it_empty(monkeypatch):
    decider = _decider(monkeypatch)
    published = threading.Event()
    decider.bind_agent_request(lambda *args: published.set())
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(decider.decide, decision())
            assert published.wait(2)
            _post(decider, {"frame_id": decider._frame["frame_id"], "option_id": "confirm"})
            result = pending.result(timeout=2)
    finally:
        decider.close()

    assert result.model_id == ""


def test_a_non_string_model_id_is_rejected(monkeypatch):
    decider = _decider(monkeypatch)
    published = threading.Event()
    decider.bind_agent_request(lambda *args: published.set())
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(decider.decide, decision())
            assert published.wait(2)
            frame_id = decider._frame["frame_id"]
            with pytest.raises(HTTPError) as rejected:
                _post(decider, {"frame_id": frame_id, "option_id": "confirm", "model_id": 7})
            assert rejected.value.code == 400
            _post(decider, {"frame_id": frame_id, "option_id": "confirm"})
            pending.result(timeout=2)
    finally:
        decider.close()
