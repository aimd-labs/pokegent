"""Provider-neutral System One validation probe tests (Part of #134; the issue stays open).

CI-safe (no network): the probe runs against an in-process synthetic server. These tests
assert the probe's contract -- decider-shaped answer, exact-match verified identity,
reported-but-unverified identity as observation only, latency budget and protocol-specific
endpoint use -- without assuming any private provider or model name.
"""

from __future__ import annotations

import contextlib
import io
import json

from tools.systemone_validation_probe import (
    CHAT_PATH,
    LATENCY_BUDGET_S,
    SCENE_TAXONOMY,
    SYNTHETIC_RESPONSE_MODEL,
    SYSTEMONE_PATH,
    _CaptureServer,
    _probe,
    build_frame,
    main,
    report,
    run_probe,
)


def test_synthetic_probe_reports_observation_only_when_no_identity_is_expected():
    """No expected identity means the reported id is observation, never verification."""
    outcome = run_probe()
    assert outcome.live is False
    assert outcome.protocol == "systemone"
    assert outcome.expected_path == SYSTEMONE_PATH
    assert len(outcome.results) == len(SCENE_TAXONOMY)
    assert outcome.expected_model is None
    assert all(r.status == "OBSERVED" for r in outcome.results)
    assert all(r.identity == "observed" for r in outcome.results)
    assert all(r.response_model == SYNTHETIC_RESPONSE_MODEL for r in outcome.results)
    assert outcome.verified == 0
    assert outcome.observed == len(SCENE_TAXONOMY)
    assert outcome.exit_code == 0


def test_synthetic_probe_uses_only_the_selected_protocol_endpoint():
    outcome = run_probe()
    assert outcome.request_paths
    assert all(p == SYSTEMONE_PATH for p in outcome.request_paths)


def test_synthetic_probe_identity_and_latency():
    outcome = run_probe()
    for r in outcome.results:
        assert r.response_model
        assert r.latency_ms is not None
        assert r.latency_ms <= LATENCY_BUDGET_S * 1000.0, f"{r.scene}: {r.latency_ms} ms"
        assert r.choice is not None


def test_explicit_non_family_response_identity_is_verified_pass():
    """An exact expected id is compared literally; no provider/model family prefix is assumed."""
    outcome = run_probe(expected_model="provider-model-v1")
    assert outcome.exit_code == 0
    assert outcome.verified == len(SCENE_TAXONOMY)
    assert outcome.observed == 0
    assert all(r.status == "PASS" for r in outcome.results)
    assert all(r.identity == "verified" for r in outcome.results)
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


def test_missing_identity_without_an_expected_id_still_fails():
    """Observation only still requires a nonempty reported identity; it fails closed."""
    server = _CaptureServer(protocol="systemone", model=None)
    try:
        outcome = _probe(server.url, protocol="systemone", request_model=None,
                         expected_model=None, api_key=None, capture=server.requests)
    finally:
        server.stop()
    assert outcome.exit_code == 1
    assert all(r.status == "FAIL" for r in outcome.results)
    assert all("model identity" in (r.error or "") for r in outcome.results)


def test_openai_chat_protocol_uses_its_endpoint_and_parses_the_answer():
    outcome = run_probe(protocol="openai-chat", request_model="request-model-v1")

    assert outcome.exit_code == 0
    assert outcome.expected_path == CHAT_PATH
    assert outcome.request_paths
    assert all(p == CHAT_PATH for p in outcome.request_paths)
    assert all(r.status == "OBSERVED" for r in outcome.results)

    verified = run_probe(protocol="openai-chat", request_model="request-model-v1",
                         expected_model="provider-model-v1")
    assert verified.exit_code == 0
    assert all(r.status == "PASS" for r in verified.results)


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


def test_report_separates_observation_from_verified_identity():
    observed = report(run_probe())
    assert SYSTEMONE_PATH in observed
    assert "no fallback" in observed
    assert "REGRESSION" not in observed
    assert "observation only" in observed
    assert "0 observation only" not in observed
    assert "Part of #134" in observed
    assert "scene eligibility: not_evaluated" in observed
    assert "authority: none" in observed

    verified = report(run_probe(expected_model="provider-model-v1"))
    assert "6/6 scenes PASS (exact identity match), 0 observation only" in verified
    assert "not a verified provider identity" not in verified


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
    assert data["expected_model"] is None
    assert data["identity_verified_scenes"] == 0
    assert data["identity_observed_scenes"] == len(SCENE_TAXONOMY)
    # fail-closed eligibility: no result of the probe can mark a scene eligible
    assert data["scene_eligibility"] == "not_evaluated"
    assert data["authority_granted"] is False
    assert data["native_calibration"] == "not_run"
    assert all(r["status"] == "OBSERVED" for r in data["results"])
    assert all(r["identity"] == "observed" for r in data["results"])


def test_main_expected_model_json_verifies_identity():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main(["--expected-model", "provider-model-v1", "--json"])
    assert code == 0
    data = json.loads(buf.getvalue())
    assert data["identity_verified_scenes"] == len(SCENE_TAXONOMY)
    assert data["identity_observed_scenes"] == 0
    assert all(r["status"] == "PASS" for r in data["results"])
    assert all(r["identity"] == "verified" for r in data["results"])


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
