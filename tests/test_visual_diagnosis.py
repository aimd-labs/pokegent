"""Synthetic regression control for the optional visual diagnosis slice (#620).

No ROM, save, network, provider or real game data: a plain ``ExternalDecider`` bridge and
in-memory PNG bytes only.
"""

from __future__ import annotations

import io
import threading
from types import SimpleNamespace

import pytest
from PIL import Image

import pokegent.server as server
from addons.system_one.hybrid import HybridDecider
from pokegent.capture_evidence import bind_evidence, encode_png
from pokegent.events import EventType
from pokegent.options.models import (
    AgentHandoffTimeout,
    ChoiceResult,
    DecisionFrame,
    Legality,
    Option,
)
from pokegent.server import (
    _CAPTURE_EVIDENCE_KEY,
    _CAPTURE_IDENTITY_KEY,
    ExternalDecider,
)
from pokegent.user_config import load_user_config
from pokegent.visual_diagnosis import (
    SCHEMA_ADVISORY,
    SCHEMA_REQUEST,
    DiagnosisRejected,
    assess_advisory,
    build_diagnosis_request,
    diagnosis_record,
    diagnosis_triggers,
    validate_advisory,
)


def _png_bytes() -> bytes:
    image = Image.new("RGB", (240, 160), (10, 200, 30))
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def _frame() -> DecisionFrame:
    return DecisionFrame(
        decision_id="dec-diag-1",
        run_id="run-diag",
        snapshot_seq=7,
        scene_id="scene.unknown",
        scene_confidence=0.0,
        state_fingerprint="sha256:" + "a" * 64,
    )


def _identity(frame: DecisionFrame) -> dict:
    return {
        "decision_id": frame.decision_id,
        "run_id": frame.run_id,
        "snapshot_seq": frame.snapshot_seq,
        "restore_epoch": 0,
        "state_fingerprint": frame.state_fingerprint,
    }


def _bound(frame: DecisionFrame):
    import time

    png = encode_png(_png_bytes())
    assert png is not None
    now = time.monotonic()
    pair = SimpleNamespace(
        screen=SimpleNamespace(image=png, frame=7, load_epoch=0),
        snapshot=SimpleNamespace(frame=7, load_epoch=0, taken_at=now),
    )
    return bind_evidence(pair, **_identity(frame))


def _bridge(**overrides):
    decider = ExternalDecider.__new__(ExternalDecider)
    decider._condition = threading.Condition()
    decider._frame = None
    decider._status = "running"
    decider._stop_reason = None
    decider._autoplay = False
    decider._stop_requested = threading.Event()
    decider._sequence = 0
    decider._capture_identity = None
    decider._capture_source = None
    decider._choice = None
    decider._stale_decision = False
    decider._interrupt_requested = threading.Event()
    decider._macro_running = False
    decider._interruptible_wait = False
    decider._decision_valid = None
    decider._pending_frame_refresh = None
    decider._objective_store = None
    decider._objective_status = None
    decider._objective_status_cache = {}
    decider._objective_status_refreshing = False
    decider._agent_request_observer = None
    decider._diagnosis_observer = None
    decider._diagnosis_request = None
    decider._diagnosis_advisory = None
    decider._feedback = None
    decider._actions_since_decision = []
    decider._agent_choice_pending = False
    decider._has_external_decision = False
    decider._outcome = None
    decider._decided_frame = None
    decider._planning_lock = threading.RLock()
    decider.frame_wait_timeout = 0.0
    decider.timeout = 300.0
    for key, value in overrides.items():
        setattr(decider, key, value)
    return decider


def _advisory(frame: DecisionFrame, request, **fields):
    return {
        "schema": SCHEMA_ADVISORY,
        "decision_id": frame.decision_id,
        "frame_id": request["frame_id"],
        "claims": [],
        "follow_ups": [],
        "abstained": False,
        **fields,
    }


def test_diagnosis_trigger_vocabulary_is_bounded():
    assert diagnosis_triggers(scene_id="scene.unknown") == "unknown_scene"
    assert diagnosis_triggers(escalation_reason="no_progress") == "bounded_no_progress"
    assert diagnosis_triggers(escalation_reason="repeated_option") == (
        "absent_expected_options"
    )
    assert diagnosis_triggers(escalation_reason="low_confidence") is None
    with pytest.raises(ValueError):
        build_diagnosis_request(frame=_frame(), trigger="not_a_trigger")


def test_request_is_advisory_only_and_carries_no_pixels():
    frame = _frame()
    request = build_diagnosis_request(frame=frame, trigger="unknown_scene")
    assert request["schema"] == SCHEMA_REQUEST
    assert request["decision_id"] == "dec-diag-1"
    assert request["image_evidence"] is None
    # The request references the existing screenshot endpoint; it never embeds image bytes.
    assert request["screenshot_endpoint"] == "/screenshot"


def test_claims_without_bound_evidence_are_refused():
    frame = _frame()
    request = build_diagnosis_request(frame=frame, trigger="unknown_scene")
    advisory = _advisory(
        frame,
        request,
        claims=[{"kind": "scene", "label": "menu.main"}],
        image_sha256="0" * 64,
    )
    with pytest.raises(DiagnosisRejected) as refused:
        assess_advisory(advisory, request=request, evidence=None)
    assert refused.value.status == 409


def test_fresh_bound_evidence_associates_but_does_not_corroborate_a_claim():
    frame = _frame()
    evidence = _bound(frame)
    request = build_diagnosis_request(
        frame=frame, trigger="unknown_scene", evidence_summary=evidence.public()
    )
    advisory = _advisory(
        frame,
        request,
        claims=[{"kind": "scene", "label": "menu.main", "confidence": 0.9}],
        follow_ups=[{"kind": "reobserve"}],
        image_sha256=evidence.png_sha256(),
    )
    record = assess_advisory(advisory, request=request, evidence=evidence)
    assert record["advisory_only"] is True
    # A matching image proves only that the answer named the image the server also bound.
    assert record["verification"] == "unverified"
    assert record["evidence_association"] == "match"
    assert record["claims"][0]["verification"] == "unverified"
    assert record["evidence_digest"] == evidence.png_sha256()
    # The record never carries an executable choice or an action id.
    assert "choice" not in record and "option_id" not in record


def test_expired_evidence_is_refused_even_when_the_request_advertised_it():
    frame = _frame()
    evidence = _bound(frame)
    request = build_diagnosis_request(
        frame=frame, trigger="unknown_scene", evidence_summary=evidence.public()
    )
    advisory = _advisory(
        frame,
        request,
        claims=[{"kind": "scene", "label": "menu.main"}],
        image_sha256=evidence.png_sha256(),
    )
    # A record whose pixels are gone is no longer usable; the answer must be refused with 409,
    # never accepted on the strength of the request's frozen summary.
    expired = type(evidence)(**{**evidence.__dict__, "png": None})
    assert expired.usable() is False
    with pytest.raises(DiagnosisRejected) as refused:
        assess_advisory(advisory, request=request, evidence=expired)
    assert refused.value.status == 409


def test_validate_advisory_rejects_unknown_kinds_and_contradictions():
    base = {
        "schema": SCHEMA_ADVISORY,
        "decision_id": "dec-diag-1",
        "frame_id": "external-1",
    }
    with pytest.raises(DiagnosisRejected):
        validate_advisory({**base, "claims": [{"kind": "teleport", "label": "x"}]})
    with pytest.raises(DiagnosisRejected):
        validate_advisory({**base, "claims": [{"kind": "scene", "label": "menu." + "a" * 80}]})
    with pytest.raises(DiagnosisRejected):
        validate_advisory(
            {**base, "claims": [{"kind": "scene", "label": "x"}], "abstained": True}
        )
    with pytest.raises(DiagnosisRejected) as malformed_digest:
        validate_advisory({**base, "abstained": True, "image_sha256": "not-a-digest"})
    assert malformed_digest.value.status == 400
    # A plain abstention is valid and needs no evidence.
    abstain = validate_advisory({**base, "abstained": True})
    assert abstain["abstained"] is True


@pytest.mark.parametrize("bad_kind", [[], {}])
def test_validate_advisory_rejects_non_string_kinds(bad_kind):
    base = {
        "schema": SCHEMA_ADVISORY,
        "decision_id": "dec-diag-1",
        "frame_id": "external-1",
    }
    with pytest.raises(DiagnosisRejected) as claim:
        validate_advisory({**base, "claims": [{"kind": bad_kind, "label": "x"}]})
    assert claim.value.status == 400
    with pytest.raises(DiagnosisRejected) as follow_up:
        validate_advisory({**base, "follow_ups": [{"kind": bad_kind}]})
    assert follow_up.value.status == 400


def test_diagnosis_record_refuses_a_claim_without_the_exact_verified_digest():
    # Even the record builder alone cannot carry a claim-bearing record without the exact
    # verified digest: a lost or absent verdict is refused, never recorded as unassociated.
    frame = _frame()
    evidence = _bound(frame)
    request = build_diagnosis_request(frame=frame, trigger="unknown_scene")
    advisory = _advisory(
        frame,
        request,
        claims=[{"kind": "scene", "label": "menu.main"}],
        image_sha256=evidence.png_sha256(),
    )
    with pytest.raises(DiagnosisRejected) as refused:
        diagnosis_record(advisory, request, evidence, verified_digest=None)
    assert refused.value.status == 409


def _pending_decider(frame=None, evidence=None, *, observer=None):
    import time

    frame = frame if frame is not None else _frame()
    request = {
        "schema": SCHEMA_REQUEST,
        "decision_id": frame.decision_id,
        "frame_id": "external-1",
        "scene_id": frame.scene_id,
        "trigger": "unknown_scene",
        "image_evidence": evidence.public() if evidence is not None else None,
    }
    identity = _identity(frame)
    # A controllable clock so tests can expire the bound evidence at an exact point of the
    # second assessment; real freshness (age bound) stays untouched.
    clock = {"now": time.monotonic()}
    if evidence is not None:
        evidence = type(evidence)(
            **{**evidence.__dict__, "_clock": lambda: clock["now"]}
        ).at_serving_time()
        request["image_evidence"] = evidence.public()
    decider = _bridge(
        _capture_identity=identity,
        _frame={
            "frame_id": "external-1",
            _CAPTURE_IDENTITY_KEY: identity,
            _CAPTURE_EVIDENCE_KEY: evidence,
            "options": [{"id": "walk", "criterion": "walk"}],
        },
        _diagnosis_request=request,
        _diagnosis_observer=observer,
    )
    return decider, frame, request, clock


def _diagnosis_body(frame, request, *, claims=None, image_sha256=None):
    body = {
        "schema": SCHEMA_ADVISORY,
        "decision_id": frame.decision_id,
        "frame_id": request["frame_id"],
        "claims": list(claims or []),
        "follow_ups": [],
        "abstained": not claims,
    }
    if image_sha256 is not None:
        body["image_sha256"] = image_sha256
    return body


def test_diagnose_accepts_an_abstention_and_never_sets_a_choice():
    seen: list[dict] = []
    decider, frame, request, _clock = _pending_decider(observer=seen.append)
    code, result = decider.diagnose(_diagnosis_body(frame, request))
    assert code == 200
    assert result["accepted"] is True and result["advisory_only"] is True
    # An advisory answer never sets a choice: the bridge still has no choice queued.
    with decider._condition:
        assert decider._choice is None
    assert decider._diagnosis_advisory == result["diagnosis"]
    assert seen == [result["diagnosis"]]


@pytest.mark.parametrize("digest", [None, "0" * 64])
def test_diagnose_refuses_a_correct_frame_with_a_missing_or_wrong_digest(digest):
    frame = _frame()
    evidence = _bound(frame)
    decider, frame, request, _clock = _pending_decider(frame, evidence)
    body = _diagnosis_body(
        frame,
        request,
        claims=[{"kind": "scene", "label": "menu.main"}],
        image_sha256=digest,
    )
    code, result = decider.diagnose(body)
    assert code == 409
    assert result["accepted"] is False
    assert decider._diagnosis_advisory is None


def test_follow_up_only_answer_needs_no_image_digest():
    decider, frame, request, _clock = _pending_decider()
    body = {
        **_diagnosis_body(frame, request),
        "abstained": False,
        "follow_ups": [{"kind": "replan"}],
    }
    code, result = decider.diagnose(body)
    assert code == 200
    assert result["diagnosis"]["evidence_association"] is None
    assert result["diagnosis"]["evidence_digest"] is None


def test_false_claim_with_correct_digest_is_never_corroborated():
    frame = _frame()
    evidence = _bound(frame)
    decider, frame, request, _clock = _pending_decider(frame, evidence)
    body = _diagnosis_body(
        frame,
        request,
        claims=[{
            "kind": "scene",
            "label": "menu.bag",
            "text": "Deliberately false synthetic claim",
        }],
        image_sha256=evidence.png_sha256(),
    )
    code, result = decider.diagnose(body)
    assert code == 200
    record = result["diagnosis"]
    assert record["verification"] == "unverified"
    assert record["evidence_association"] == "match"
    assert record["claims"][0]["verification"] == "unverified"
    assert record["evidence_digest"] == evidence.png_sha256()


def test_diagnose_accepts_only_one_answer_per_pending_request():
    decider, frame, request, _clock = _pending_decider()
    body = _diagnosis_body(frame, request)
    first = decider.diagnose(body)
    assert first[0] == 200
    replay = decider.diagnose(body)
    assert replay[0] == 409
    assert replay[1]["error"] == "diagnosis request was already answered"
    assert decider._diagnosis_advisory == first[1]["diagnosis"]


def test_diagnose_rejects_a_choice_that_arrives_during_assessment(monkeypatch):
    decider, frame, request, _clock = _pending_decider()
    real_assess = server.assess_advisory
    calls = []

    def assess(advisory, *, request, evidence):
        record = real_assess(advisory, request=request, evidence=evidence)
        if not calls:
            calls.append(True)
            with decider._condition:
                decider._choice = "walk"
        return record

    monkeypatch.setattr(server, "assess_advisory", assess)
    code, result = decider.diagnose(_diagnosis_body(frame, request))
    assert code == 409
    assert result["error"] == "diagnosis request was superseded"
    assert decider._diagnosis_advisory is None


def test_diagnose_rejects_evidence_that_expires_during_assessment(monkeypatch):
    frame = _frame()
    evidence = _bound(frame)
    decider, frame, request, _clock = _pending_decider(frame, evidence)
    real_assess = server.assess_advisory
    calls = []

    def assess(advisory, *, request, evidence):
        record = real_assess(advisory, request=request, evidence=evidence)
        if not calls:
            calls.append(True)
            with decider._condition:
                decider._frame[_CAPTURE_EVIDENCE_KEY] = type(evidence)(
                    **{**evidence.__dict__, "png": None}
                )
        return record

    monkeypatch.setattr(server, "assess_advisory", assess)
    body = _diagnosis_body(
        frame,
        request,
        claims=[{"kind": "scene", "label": "menu.main"}],
        image_sha256=evidence.png_sha256(),
    )
    code, result = decider.diagnose(body)
    assert code == 409
    assert result["error"] == "bound image evidence is stale or unavailable"
    assert decider._diagnosis_advisory is None


def test_diagnose_refuses_when_the_clock_crosses_expiry_inside_the_second_assessment(monkeypatch):
    # Deterministic clock control: the first (pre-lock) assessment validates the live digest,
    # then the clock crosses the freshness boundary before the final locked assessment rechecks
    # usable()/the digest. The claim-bearing answer must be refused, never stored.
    frame = _frame()
    evidence = _bound(frame)
    decider, frame, request, clock = _pending_decider(frame, evidence)
    real_assess = server.assess_advisory
    calls = []

    def assess(advisory, *, request, evidence):
        if calls:
            # Expire the bound record at the linearization point of the final assessment.
            clock["now"] += evidence.max_age_s + 1.0
        record = real_assess(advisory, request=request, evidence=evidence)
        calls.append(True)
        return record

    monkeypatch.setattr(server, "assess_advisory", assess)
    body = _diagnosis_body(
        frame,
        request,
        claims=[{"kind": "scene", "label": "menu.main"}],
        image_sha256=evidence.png_sha256(),
    )
    code, result = decider.diagnose(body)
    assert code == 409
    assert result["error"] == "bound image evidence is stale or unavailable"
    assert decider._diagnosis_advisory is None
    with decider._condition:
        assert decider._choice is None


def test_diagnose_keeps_the_validated_digest_when_the_clock_stays_inside_expiry(monkeypatch):
    # The same deterministic control without crossing the boundary: the second assessment still
    # passes, and the stored record carries exactly the digest validated at the first assessment.
    frame = _frame()
    evidence = _bound(frame)
    decider, frame, request, clock = _pending_decider(frame, evidence)
    real_assess = server.assess_advisory
    calls = []

    def assess(advisory, *, request, evidence):
        calls.append(True)
        return real_assess(advisory, request=request, evidence=evidence)

    monkeypatch.setattr(server, "assess_advisory", assess)
    body = _diagnosis_body(
        frame,
        request,
        claims=[{"kind": "scene", "label": "menu.main"}],
        image_sha256=evidence.png_sha256(),
    )
    code, result = decider.diagnose(body)
    assert code == 200
    assert len(calls) == 2
    record = result["diagnosis"]
    assert record["evidence_association"] == "match"
    assert record["evidence_digest"] == evidence.png_sha256() == body["image_sha256"]
    with decider._condition:
        assert decider._diagnosis_advisory == record


def test_diagnose_keeps_the_verified_digest_when_the_clock_crosses_inside_the_second_assessment(
    monkeypatch,
):
    # Deterministic clock control for expiry inside the SECOND assessment, between the validated
    # digest, the associated flag and the recorded digest. The final acceptance uses the one
    # immutable verdict from the locked assessment: the stored record must retain the exact
    # verified digest and association, and never re-read the evidence after that verdict.
    frame = _frame()
    evidence = _bound(frame)
    decider, frame, request, clock = _pending_decider(frame, evidence)
    ev = decider._frame[_CAPTURE_EVIDENCE_KEY]
    state = {"n": 0}

    def counting_tick():
        state["n"] += 1
        if state["n"] == 9:
            # Cross the freshness boundary exactly where the pre-fix record builder used to
            # recheck usability while building the stored record.
            clock["now"] += ev.max_age_s + 1.0
        return clock["now"]

    with decider._condition:
        decider._frame[_CAPTURE_EVIDENCE_KEY] = type(ev)(
            **{**ev.__dict__, "_clock": counting_tick}
        )
    body = _diagnosis_body(
        frame,
        request,
        claims=[{"kind": "scene", "label": "menu.main"}],
        image_sha256=evidence.png_sha256(),
    )
    code, result = decider.diagnose(body)
    assert code == 200
    record = result["diagnosis"]
    assert record["evidence_association"] == "match"
    assert record["evidence_digest"] == evidence.png_sha256() == body["image_sha256"]
    with decider._condition:
        assert decider._diagnosis_advisory == record


def test_diagnose_rejects_a_frame_that_changes_during_assessment(monkeypatch):
    decider, frame, request, _clock = _pending_decider()
    real_assess = server.assess_advisory
    calls = []

    def assess(advisory, *, request, evidence):
        record = real_assess(advisory, request=request, evidence=evidence)
        if not calls:
            calls.append(True)
            with decider._condition:
                decider._frame["frame_id"] = "external-2"
        return record

    monkeypatch.setattr(server, "assess_advisory", assess)
    code, result = decider.diagnose(_diagnosis_body(frame, request))
    assert code == 409
    assert result["error"] == "diagnosis request was superseded"
    assert decider._diagnosis_advisory is None


def test_diagnose_refuses_without_a_pending_request():
    decider = _bridge()
    code, result = decider.diagnose(
        {
            "schema": SCHEMA_ADVISORY,
            "decision_id": "dec-diag-1",
            "frame_id": "external-1",
            "abstained": True,
        }
    )
    assert code == 409
    assert result == {"accepted": False, "error": "no diagnosis request is pending"}

# -- hybrid decider integration (synthetic bridge; no provider, no sockets, no game) --------------


class _OfferBridge:
    """Stand in for the external transport; records what each offer carries."""

    port = 19760

    def __init__(self, *, expire=False):
        self.expire = expire
        self.offers = []
        self.observers = []

    def bind_agent_request(self, callback):
        self.callback = callback

    def bind_diagnosis_observer(self, callback):
        self.observers.append(callback)

    def bind_pending_frame(self, refresh):
        pass

    def bind_decision_valid(self, valid):
        pass

    def discard_stale_decision(self):
        pass

    def offer(self, offered, **kwargs):
        self.offers.append((offered, kwargs))
        if self.expire:
            raise AgentHandoffTimeout("external choice timed out")
        return ChoiceResult(
            option_id="walk", provider_id="agent", decision_id=offered.decision_id
        )


def _options_frame():
    return DecisionFrame(
        decision_id="dec-h-1",
        run_id="run-h",
        snapshot_seq=3,
        scene_id="field.free",
        scene_confidence=1.0,
        state_fingerprint="sha256:" + "b" * 64,
        options=(
            Option(id="walk", label="walk", legality=Legality.LEGAL, executor_ref="test.walk"),
        ),
    )


def _hybrid(monkeypatch, *, bridge=None, events=None, **settings):
    bridge = bridge if bridge is not None else _OfferBridge()
    monkeypatch.setattr("addons.system_one.hybrid.ExternalDecider", lambda *a, **k: bridge)
    system1 = SimpleNamespace(
        decide=lambda _frame: ChoiceResult(
            option_id="sign", confidence=0.1, provider_id="system1", model_id="model-x"
        )
    )
    decider = HybridDecider(
        system1, port=19760, external_timeout=1, events=events, **settings
    )
    return decider, bridge


def test_visual_diagnosis_is_default_off_and_strictly_configured(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("decider: hybrid\n")
    loaded = load_user_config(str(config))
    assert loaded["hybrid"]["visual_diagnosis"] is False
    config.write_text("decider: agent\nhybrid:\n  visual_diagnosis: true\n")
    with pytest.raises(ValueError, match="hybrid.visual_diagnosis requires decider hybrid"):
        load_user_config(str(config))
    config.write_text("decider: hybrid\nhybrid:\n  visual_diagnosis: maybe\n")
    with pytest.raises(ValueError, match="hybrid.visual_diagnosis must be a boolean"):
        load_user_config(str(config))


def test_off_by_default_the_offer_carries_no_diagnosis(monkeypatch):
    decider, bridge = _hybrid(monkeypatch)
    result = decider.decide(_options_frame())
    assert result.option_id == "walk"
    assert len(bridge.offers) == 1
    assert "diagnosis" not in bridge.offers[0][1]


def test_unknown_scene_handoff_requests_a_bounded_diagnosis(monkeypatch):
    decider, bridge = _hybrid(monkeypatch, visual_diagnosis=True)
    frame = _options_frame()
    frame = frame.model_copy(update={"scene_id": "scene.unknown"})
    result = decider.decide(frame)
    assert result.option_id == "walk"
    offered, kwargs = bridge.offers[0]
    request = kwargs["diagnosis"]
    assert request["schema"] == SCHEMA_REQUEST
    assert request["trigger"] == "unknown_scene"
    # The request is advisory: no pixels, no choice, no legality change.
    assert request["image_evidence"] is None
    assert "option_id" not in request and "choice" not in request
    assert offered.scene_id == "scene.unknown"


def test_no_progress_recovery_requests_a_diagnosis_only_when_enabled(monkeypatch):
    decider, bridge = _hybrid(monkeypatch, visual_diagnosis=True)
    assert decider.request_no_progress_recovery() is True
    decider.decide(_options_frame())
    assert bridge.offers[0][1]["diagnosis"]["trigger"] == "bounded_no_progress"

    decider2, bridge2 = _hybrid(monkeypatch)
    decider2.request_no_progress_recovery()
    decider2.decide(_options_frame())
    assert "diagnosis" not in bridge2.offers[0][1]


def test_diagnosis_trigger_vocabulary_maps_hybrid_escalation_reasons():
    assert diagnosis_triggers(escalation_reason="stuck") == "bounded_no_progress"
    assert diagnosis_triggers(escalation_reason="repeated_option") == (
        "absent_expected_options"
    )
    assert diagnosis_triggers(force_agent=True) == "disagreement"
    assert diagnosis_triggers(escalation_reason="low_confidence") is None


def test_diagnosis_events_are_emitted_only_when_observed(monkeypatch):
    from pokegent.events import MemoryEventLog

    events = MemoryEventLog(run_id="run-h")
    decider, bridge = _hybrid(monkeypatch, events=events, visual_diagnosis=True)
    frame = _options_frame().model_copy(update={"scene_id": "scene.unknown"})
    decider.decide(frame)
    # The observer is bound; simulate the server publishing the request through it.
    assert bridge.observers, "the hybrid must bind a diagnosis observer when enabled"
    bridge.observers[0](
        {
            "schema": SCHEMA_REQUEST,
            "decision_id": "dec-h-1",
            "frame_id": "external-1",
            "scene_id": "scene.unknown",
            "trigger": "unknown_scene",
        }
    )
    types = [event.type for event in events.events]
    assert EventType.DIAGNOSIS_REQUESTED in types


# -- the loopback /diagnose endpoint (handler driven in-process; no sockets) ---------------------


def _post_request(instance, replies, body, *, path="/diagnose", host="127.0.0.1:19770"):
    import json

    payload = json.dumps(body).encode("utf-8")

    class Request(SimpleNamespace):
        def _authorized(self) -> bool:
            return host == "127.0.0.1:19770"

        def _read_json_body(self, max_bytes=None):
            if max_bytes is not None and len(payload) > max_bytes:
                raise OverflowError("request body is too large")
            return json.loads(payload)

    request = Request(
        path=path,
        headers={"Host": host, "Content-Type": "application/json"},
        _send=lambda code, value: replies.append((code, value)),
    )
    instance._handler().do_POST(request)
    return replies


def test_diagnose_route_accepts_an_abstention_and_refuses_a_stale_identity():
    decider, frame, request, _clock = _pending_decider()
    replies: list = []
    _post_request(decider, replies, _diagnosis_body(frame, request))
    assert replies[0][0] == 200
    assert replies[0][1]["accepted"] is True
    # A stale identity is refused without ever setting a choice.
    stale: list = []
    _post_request(decider, stale, {
        "schema": SCHEMA_ADVISORY,
        "decision_id": "dec-diag-1",
        "frame_id": "external-999",
        "claims": [],
        "follow_ups": [],
        "abstained": True,
    })
    assert stale[0][0] == 409
    with decider._condition:
        assert decider._choice is None


@pytest.mark.parametrize(
    "body",
    [
        {
            "schema": SCHEMA_ADVISORY,
            "decision_id": "dec-diag-1",
            "frame_id": "external-1",
            "claims": [{"kind": [], "label": "menu.main"}],
        },
        {
            "schema": SCHEMA_ADVISORY,
            "decision_id": "dec-diag-1",
            "frame_id": "external-1",
            "follow_ups": [{"kind": {}}],
        },
    ],
)
def test_diagnose_route_returns_400_for_non_string_kinds(body):
    decider, _frame_value, _request, _clock = _pending_decider()
    replies: list = []
    _post_request(decider, replies, body)
    assert replies[0][0] == 400
    assert replies[0][1]["accepted"] is False
    assert decider._diagnosis_advisory is None
