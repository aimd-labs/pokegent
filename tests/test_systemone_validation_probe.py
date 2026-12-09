"""Provider-neutral System One validation probe tests (Part of #134; the issue stays open).

CI-safe (no network): the probe runs against an in-process synthetic server. These tests
assert the probe's contract -- decider-shaped answer, machine-readable identity derived from the
evidence it actually has, latency reported separately from an identity mismatch, and
protocol-specific endpoint use -- without assuming any private provider or model name.
"""

from __future__ import annotations

import contextlib
import io
import json
from unittest.mock import patch

import pytest

from tools.systemone_validation_probe import (
    CHAT_PATH,
    LATENCY_BUDGET_S,
    PROTOCOLS,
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


class _SlowEndpointServer(_CaptureServer):
    """The synthetic server holding EVERY reply a fixed time before answering it.

    A test double, not probe behaviour: it lets the latency assertion be exercised on a reply
    that still arrives with a reportable identity.
    """

    def __init__(self, *, protocol: str, model: str | None, hold_s: float) -> None:
        super().__init__(protocol=protocol, model=model)
        self.hold_seconds = hold_s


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


def _assert_no_identity_evidence(outcome):
    """Per row, not per run: a missing or mismatched id is no identity evidence at all."""
    assert outcome.verified == 0
    assert outcome.observed == 0
    assert outcome.unverified == len(outcome.results)
    for r in outcome.results:
        assert r.identity == "unverified", f"{r.scene}: {r.identity}"
        assert r.status == "FAIL", f"{r.scene}: {r.status}"


def test_response_identity_mismatch_and_missing_identity_fail():
    """Per row, not per run: mismatch and missing ids carry no identity evidence at all."""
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
        _assert_no_identity_evidence(outcome)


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
    _assert_no_identity_evidence(outcome)


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize("model", ("other-model-v1", None))
def test_missing_or_mismatched_identity_is_never_verified_or_observed(protocol, model):
    """Both protocols: identity comes from the evidence, so a failed row claims nothing."""
    request_model = "request-model-v1" if protocol == "openai-chat" else None
    expected = None if model is None else "provider-model-v1"
    server = _CaptureServer(protocol=protocol, model=model)
    try:
        outcome = _probe(server.url, protocol=protocol, request_model=request_model,
                         expected_model=expected, api_key=None, capture=server.requests)
    finally:
        server.stop()
    assert outcome.exit_code == 1
    assert outcome.protocol == protocol
    _assert_no_identity_evidence(outcome)


def test_exact_match_is_verified_on_every_row_of_both_protocols():
    """The control: an exact nonempty match is the only thing that earns `verified`."""
    for protocol, request_model in (("systemone", None), ("openai-chat", "request-model-v1")):
        server = _CaptureServer(protocol=protocol, model="provider-model-v1")
        try:
            outcome = _probe(server.url, protocol=protocol, request_model=request_model,
                             expected_model="provider-model-v1", api_key=None,
                             capture=server.requests)
        finally:
            server.stop()
        assert outcome.exit_code == 0
        assert all(r.status == "PASS" and r.identity == "verified" for r in outcome.results)
        assert all(r.response_model == "provider-model-v1" for r in outcome.results)
        assert outcome.verified == len(SCENE_TAXONOMY)
        assert outcome.observed == 0


def test_missing_identity_json_reports_zero_verified_scenes():
    """The JSON output tells the same story as the rows: nothing verified, nothing observed."""
    for protocol, request_model, expected in (
            ("systemone", None, "provider-model-v1"),
            ("openai-chat", "request-model-v1", "provider-model-v1"),
            ("openai-chat", "request-model-v1", None)):
        # The probe's own synthetic endpoint reports the model it was handed, so the JSON path
        # is exercised against a server that reports nothing: an identity it cannot report.
        server = _CaptureServer(protocol=protocol, model=None)
        argv = ["--protocol", protocol, "--json"]
        if request_model:
            argv += ["--request-model", request_model]
        if expected:
            argv += ["--expected-model", expected]
        try:
            buf = io.StringIO()
            with patch("tools.systemone_validation_probe._CaptureServer",
                       return_value=server), contextlib.redirect_stdout(buf):
                code = main(argv)
        finally:
            server.stop()
        assert code == 1
        data = json.loads(buf.getvalue())
        assert data["identity_verified_scenes"] == 0
        assert data["identity_observed_scenes"] == 0
        assert data["identity_unverified_scenes"] == len(SCENE_TAXONOMY)
        assert all(r["identity"] == "unverified" for r in data["results"])
        assert all(r["status"] == "FAIL" for r in data["results"])
        # fail-closed eligibility survives an identity failure
        assert data["scene_eligibility"] == "not_evaluated"
        assert data["authority_granted"] is False


def test_slow_reply_with_the_expected_identity_is_reported_as_latency_not_a_mismatch():
    """The reviewer's case: a matching reply over budget fails on latency, never on a false
    mismatch, and its identity evidence is reported separately."""
    expected = "provider-model-v1"
    # The synthetic endpoint holds every reply just past the budget and still answers, so the
    # decision completes over budget with its reported identity intact.
    slow = _SlowEndpointServer(protocol="systemone", model=expected, hold_s=1.2)
    try:
        outcome = _probe(slow.url, protocol="systemone", request_model=None,
                         expected_model=expected, api_key=None, capture=slow.requests)
    finally:
        slow.stop()
    assert outcome.exit_code == 1
    first = outcome.results[0]
    assert first.scene == SCENE_TAXONOMY[0]["scene"]
    assert first.status == "FAIL"
    assert first.response_model == expected
    assert first.latency_ms is not None and first.latency_ms > LATENCY_BUDGET_S * 1000.0
    assert first.latency_error and "budget" in first.latency_error
    # the reason is the round trip, not the identity: nothing here may claim a mismatch
    assert "does not match expected identity" not in (first.error or "")
    # the reported identity matched, so it is verification evidence of the reply ...
    assert first.identity == "verified"
    # ... and the identity-evidence partition covers every row, including this failed one,
    # while the passing-scene count stays separate and the probe stays not-eligible
    assert outcome.verified == len(SCENE_TAXONOMY)
    assert outcome.observed == 0
    assert outcome.unverified == 0
    assert "latency" in report(outcome)
    assert (f"identity evidence (all {len(SCENE_TAXONOMY)} scenes): "
            f"{len(SCENE_TAXONOMY)} verified, 0 observed, 0 unverified") in report(outcome)


def test_under_budget_reply_with_the_expected_identity_still_verifies():
    """The control for the latency case: the same reply, inside the budget, passes and verifies."""
    expected = "provider-model-v1"
    slow = _SlowEndpointServer(protocol="systemone", model=expected, hold_s=0.2)
    try:
        outcome = _probe(slow.url, protocol="systemone", request_model=None,
                         expected_model=expected, api_key=None, capture=slow.requests)
    finally:
        slow.stop()
    assert outcome.exit_code == 0
    assert all(r.status == "PASS" and r.identity == "verified" for r in outcome.results)
    assert all(r.latency_ms is not None and r.latency_ms <= LATENCY_BUDGET_S * 1000.0
               for r in outcome.results)
    assert all(r.latency_error is None for r in outcome.results)
    assert outcome.verified == len(SCENE_TAXONOMY)


def test_reply_the_transport_abandons_keeps_the_latency_and_claims_no_identity():
    """A reply held past the deadline never arrives: error rows, measured latency, no identity.

    The first attempts are abandoned and carry their own latency; once the circuit opens no
    request is made at all, so those rows report the connection problem and no latency.
    """
    for expected in ("provider-model-v1", None):
        server = _SlowEndpointServer(protocol="systemone", model=SYNTHETIC_RESPONSE_MODEL,
                                     hold_s=2.5)
        try:
            outcome = _probe(server.url, protocol="systemone", request_model=None,
                             expected_model=expected, api_key=None, capture=server.requests)
        finally:
            server.stop()
        assert outcome.exit_code == 1
        assert all(r.status == "ERROR" for r in outcome.results)
        assert all(r.response_model is None for r in outcome.results)
        assert all(r.identity == "unverified" for r in outcome.results)
        abandoned = [r for r in outcome.results if not (r.error or "").startswith("connection")]
        assert abandoned, "expected at least one attempt to be abandoned past the deadline"
        assert all(r.latency_ms is not None for r in abandoned)
        assert all(r.latency_error and "budget" in r.latency_error for r in abandoned)
        assert outcome.verified == 0
        assert outcome.observed == 0


def test_json_identity_partition_includes_matched_but_over_budget_rows():
    """The JSON totals cover the slow matched rows instead of dropping them from every count."""
    expected = "provider-model-v1"
    slow = _SlowEndpointServer(protocol="systemone", model=expected, hold_s=1.2)
    try:
        buf = io.StringIO()
        with patch("tools.systemone_validation_probe._CaptureServer",
                   return_value=slow), contextlib.redirect_stdout(buf):
            code = main(["--expected-model", expected, "--json"])
    finally:
        slow.stop()
    assert code == 1
    data = json.loads(buf.getvalue())
    assert data["identity_verified_scenes"] == len(SCENE_TAXONOMY)
    assert data["identity_observed_scenes"] == 0
    assert data["identity_unverified_scenes"] == 0
    assert data["latency_over_budget_scenes"] == len(SCENE_TAXONOMY)
    assert all(r["status"] == "FAIL" and r["identity"] == "verified"
               for r in data["results"])
    # fail-closed eligibility survives a failed latency assertion too
    assert data["scene_eligibility"] == "not_evaluated"
    assert data["authority_granted"] is False


def test_json_identity_partition_includes_observed_but_failed_rows():
    """Observation evidence on a failed row is counted as observed, never as verified."""
    slow = _SlowEndpointServer(protocol="systemone", model=SYNTHETIC_RESPONSE_MODEL,
                               hold_s=1.2)
    try:
        buf = io.StringIO()
        with patch("tools.systemone_validation_probe._CaptureServer",
                   return_value=slow), contextlib.redirect_stdout(buf):
            code = main(["--json"])
    finally:
        slow.stop()
    assert code == 1
    data = json.loads(buf.getvalue())
    assert data["identity_verified_scenes"] == 0
    assert data["identity_observed_scenes"] == len(SCENE_TAXONOMY)
    assert data["identity_unverified_scenes"] == 0
    assert all(r["status"] == "FAIL" and r["identity"] == "observed"
               for r in data["results"])
    assert data["authority_granted"] is False


def test_json_identity_totals_partition_a_mixed_outcome():
    """Mixed verified, missing and mismatched replies all land in exactly one identity total."""
    expected = "provider-model-v1"
    sequence = [expected, None, "other-model-v1"]
    models = [sequence[i % len(sequence)] for i in range(len(SCENE_TAXONOMY))]
    server = _CaptureServer(protocol="systemone", model=None, models=models)
    try:
        buf = io.StringIO()
        with patch("tools.systemone_validation_probe._CaptureServer",
                   return_value=server), contextlib.redirect_stdout(buf):
            code = main(["--expected-model", expected, "--json"])
    finally:
        server.stop()
    assert code == 1
    data = json.loads(buf.getvalue())
    assert data["identity_verified_scenes"] == models.count(expected)
    assert data["identity_observed_scenes"] == 0
    assert data["identity_unverified_scenes"] == len(models) - models.count(expected)
    assert (data["identity_verified_scenes"] + data["identity_observed_scenes"]
            + data["identity_unverified_scenes"]) == len(SCENE_TAXONOMY)
    assert data["exit_code"] == 1
    assert data["scene_eligibility"] == "not_evaluated"
    assert data["authority_granted"] is False


def test_missing_identity_is_named_before_the_latency_of_the_same_row():
    """A row with two problems names the identity one; latency stays a separate figure."""
    server = _SlowEndpointServer(protocol="systemone", model=None, hold_s=1.2)
    try:
        outcome = _probe(server.url, protocol="systemone", request_model=None,
                         expected_model="provider-model-v1", api_key=None,
                         capture=server.requests)
    finally:
        server.stop()
    first = outcome.results[0]
    assert outcome.exit_code == 1
    assert first.status == "FAIL"
    assert "does not match expected identity" in (first.error or "")
    assert first.latency_ms is not None and first.latency_ms > LATENCY_BUDGET_S * 1000.0
    assert first.latency_error and "budget" in first.latency_error
    assert first.identity == "unverified"
    _assert_no_identity_evidence(outcome)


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

    # a mismatched identity on a live endpoint is reported as unverified, never as observation
    server = _CaptureServer(protocol="openai-chat", model="other-model-v1")
    try:
        mismatched = report(_probe(server.url, protocol="openai-chat",
                                   request_model="request-model-v1",
                                   expected_model="provider-model-v1", api_key=None,
                                   capture=server.requests))
    finally:
        server.stop()
    assert "unverified" in mismatched
    assert "0 observation only" in mismatched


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
