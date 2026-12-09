"""Provider-neutral System One validation probe tests (issue #134).

CI-safe (no network): the probe runs against an in-process synthetic server. These tests
assert the probe's contract -- decider-shaped answer, exact optional response identity,
latency budget, and protocol-specific endpoint use -- without assuming any private provider
or model name.
"""

from __future__ import annotations

import contextlib
import io
import json

from tools.systemone_validation_probe import (
    CHAT_PATH,
    LATENCY_BUDGET_S,
    SCENE_TAXONOMY,
    SYSTEMONE_PATH,
    _CaptureServer,
    _probe,
    build_frame,
    main,
    report,
    run_probe,
)


def test_synthetic_probe_all_scenes_pass():
    outcome = run_probe()
    assert outcome.live is False
    assert outcome.protocol == "systemone"
    assert outcome.expected_path == SYSTEMONE_PATH
    assert len(outcome.results) == len(SCENE_TAXONOMY)
    assert all(r.status == "PASS" for r in outcome.results)
    assert outcome.exit_code == 0


def test_synthetic_probe_uses_only_the_selected_protocol_endpoint():
    outcome = run_probe()
    assert outcome.request_paths
    assert all(p == SYSTEMONE_PATH for p in outcome.request_paths)


def test_synthetic_probe_identity_and_latency():
    outcome = run_probe()
    assert outcome.expected_model
    for r in outcome.results:
        assert r.response_model == outcome.expected_model
        assert r.latency_ms is not None
        assert r.latency_ms <= LATENCY_BUDGET_S * 1000.0, f"{r.scene}: {r.latency_ms} ms"
        assert r.choice is not None


def test_explicit_non_family_response_identity_is_accepted():
    """No provider/model family prefix is assumed; an explicit id is compared exactly."""
    outcome = run_probe(expected_model="provider-model-v1")
    assert outcome.exit_code == 0
    assert all(r.response_model == "provider-model-v1" for r in outcome.results)


def test_response_identity_mismatch_and_missing_identity_fail():
    for model in ("other-model-v1", None):
        server = _CaptureServer(protocol="systemone", model=model)
        try:
            outcome = _probe(server.url, protocol="systemone", request_model=None,
                             expected_model="provider-model-v1", api_key=None,
                             capture=server.requests)
        finally:
            server.stop()
        assert outcome.exit_code == 1
        assert all(r.status == "FAIL" for r in outcome.results)
        assert all("response model" in (r.error or "")
                   or "model identity" in (r.error or "") for r in outcome.results)


def test_openai_chat_protocol_uses_its_endpoint_and_parses_the_answer():
    outcome = run_probe(protocol="openai-chat", request_model="request-model-v1")

    assert outcome.exit_code == 0
    assert outcome.expected_path == CHAT_PATH
    assert outcome.request_paths
    assert all(p == CHAT_PATH for p in outcome.request_paths)
    assert all(r.status == "PASS" for r in outcome.results)


def test_unknown_protocol_and_chat_without_request_model_are_configuration_errors():
    for kwargs in ({"protocol": "guess"}, {"protocol": "openai-chat"}):
        try:
            run_probe(**kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid configuration was accepted")


def test_build_frame_is_decider_shaped():
    scene = next(s for s in SCENE_TAXONOMY if s["scene"] == "battle")
    frame = build_frame(scene)
    assert frame.scene_id == "battle.action"
    assert frame.chooseable_ids() == ("attack", "run")
    assert len(frame.chooseable()) == 2


def test_report_mentions_selected_endpoint_and_no_fallback():
    outcome = run_probe()
    text = report(outcome)
    assert SYSTEMONE_PATH in text
    assert "no fallback" in text
    assert "REGRESSION" not in text


def test_main_synthetic_json_exit_zero():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main(["--json"])
    assert code == 0
    data = json.loads(buf.getvalue())
    assert data["exit_code"] == 0
    assert data["protocol"] == "systemone"
    assert data["endpoint"] == SYSTEMONE_PATH
    assert data["request_model"] is None
    assert all(r["status"] == "PASS" for r in data["results"])


def test_main_openai_chat_requires_request_model():
    buf = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
        code = main(["--protocol", "openai-chat"])
    assert code == 2
    assert buf.getvalue() == ""
    assert "request_model" in err.getvalue()


def test_live_unreachable_exits_2():
    """A live URL that cannot be reached must exit 2 (configuration/unreachable)."""
    outcome = run_probe(live_url="http://127.0.0.1:1")
    assert outcome.exit_code == 2
    assert all(r.status == "ERROR" for r in outcome.results)
