"""Optional visual diagnosis is advisory, identity-bound and never chooses."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from addons.system_one.hybrid import HybridDecider
from addons.system_one.provider import ProviderUnavailable
from pokegent import server
from pokegent.events import EventType, MemoryEventLog
from pokegent.options.models import (
    ChoiceResult,
    DecisionFrame,
    Legality,
    Option,
    to_system_one_payload,
)
from pokegent.server import ExternalDecider
from pokegent.user_config import load_user_config
from pokegent.visual_diagnosis import (
    DiagnosisRejected,
    DiagnosisTrigger,
    ImageEvidence,
    assess_advisory,
    build_diagnosis_request,
    diagnosis_triggers,
    validate_advisory,
    with_frame_id,
)

FIXTURES = Path(__file__).parent / "fixtures" / "visual_diagnosis" / "labeled_cases.json"


def _fingerprint(digit="0"):
    return "sha256:" + digit * 64


def frame(*, scene="field.free", decision_id="dec-1", fingerprint="0"):
    return DecisionFrame(
        decision_id=decision_id,
        run_id="synthetic",
        snapshot_seq=1,
        scene_id=scene,
        scene_confidence=1,
        state_fingerprint=_fingerprint(fingerprint),
        options=tuple(
            Option(id=key, label=key, legality=Legality.LEGAL, executor_ref="test.action")
            for key in ("sign", "walk")
        ),
    )


class Bridge:
    port = 19760

    def __init__(self, *, choice="walk", fail=None):
        self.choice = choice
        self.fail = fail
        self.offers = []
        self.diagnosis_observer = None

    def bind_agent_request(self, callback):
        self.callback = callback

    def bind_diagnosis_observer(self, callback):
        self.diagnosis_observer = callback

    def offer(self, offered, **kwargs):
        self.offers.append((offered, kwargs))
        if self.fail is not None:
            raise self.fail
        return ChoiceResult(option_id=self.choice, provider_id="agent")


def _hybrid(monkeypatch, *, system1, bridge=None, events=None, **settings):
    bridge = bridge or Bridge()
    monkeypatch.setattr("addons.system_one.hybrid.ExternalDecider", lambda *a, **k: bridge)
    return HybridDecider(
        system1,
        port=19760,
        external_timeout=1,
        events=events,
        **settings,
    ), bridge


def _failing_system1():
    def decide(_frame):
        raise ProviderUnavailable("synthetic outage")

    return SimpleNamespace(decide=decide)


def _fixture_case(name):
    data = json.loads(FIXTURES.read_text(encoding="utf-8"))
    return next(case for case in data["cases"] if case["name"] == name)


def _image(case, offered):
    digest = case["image_sha256"]
    # Prove the local fixture is just invented bytes, not a game capture.
    raw = (
        b"synthetic-dialog-waiting-pixels"
        if case["name"] == "missing_dialog_context"
        else b"synthetic-menu-pixels"
    )
    assert digest == "sha256:" + hashlib.sha256(raw).hexdigest()
    return ImageEvidence(
        sha256=digest,
        width=8,
        height=8,
        emulator_frame=1,
        decision_id=offered.decision_id,
        snapshot_seq=offered.snapshot_seq,
        state_fingerprint=offered.state_fingerprint,
    )


def test_visual_diagnosis_is_default_off_and_strictly_configured(tmp_path):
    empty = tmp_path / "absent.yaml"
    assert load_user_config(empty, environ={})["hybrid"]["visual_diagnosis"] is False
    good = load_user_config(
        empty, environ={}, cli={"hybrid": {"visual_diagnosis": True}}
    )
    assert good["hybrid"]["visual_diagnosis"] is True
    for bad in (1, "true"):
        with pytest.raises(ValueError, match="hybrid.visual_diagnosis"):
            load_user_config(
                empty, environ={}, cli={"hybrid": {"visual_diagnosis": bad}}
            )
    with pytest.raises(ValueError, match="requires decider hybrid"):
        load_user_config(
            empty,
            environ={},
            cli={"decider": "agent", "hybrid": {"visual_diagnosis": True}},
        )


def test_request_is_absent_by_default_and_only_follows_bounded_triggers(monkeypatch):
    events = MemoryEventLog("synthetic")
    off, off_bridge = _hybrid(
        monkeypatch, system1=_failing_system1(), events=events, shadow=True
    )
    assert off.decide(frame()).option_id == "walk"
    assert "diagnosis" not in off_bridge.offers[0][1]
    assert not events.of_type(EventType.DIAGNOSIS_REQUESTED)

    on, on_bridge = _hybrid(
        monkeypatch,
        system1=_failing_system1(),
        events=events,
        shadow=True,
        visual_diagnosis=True,
    )
    assert on.decide(frame()).option_id == "walk"
    request = on_bridge.offers[0][1]["diagnosis"]
    assert request.triggers == (DiagnosisTrigger.SURPRISING_OUTCOME,)
    assert request.decision_id == "dec-1"
    assert request.snapshot_seq == 1
    assert request.state_fingerprint == _fingerprint("0")
    assert request.response.authority == "advisory_only"
    assert request.image is None
    requested = events.of_type(EventType.DIAGNOSIS_REQUESTED)
    assert len(requested) == 1 and requested[0].details["authority"] == "advisory_only"

    ordinary = frame()
    assert diagnosis_triggers("low_confidence", ordinary) == ()
    assert diagnosis_triggers("unknown_scene", ordinary) == (
        DiagnosisTrigger.UNKNOWN_SCENE,
    )


def test_unknown_scene_handoff_requests_visual_diagnosis(monkeypatch):
    decider, bridge = _hybrid(
        monkeypatch,
        system1=_failing_system1(),
        visual_diagnosis=True,
    )
    assert decider.decide(frame(scene="scene.unknown")).option_id == "walk"
    request = bridge.offers[0][1]["diagnosis"]
    assert request.triggers == (DiagnosisTrigger.UNKNOWN_SCENE,)
    assert request.chooseable_count == 2


def test_text_only_payload_and_legality_are_unchanged():
    offered = frame()
    before = to_system_one_payload(offered)
    ids_before = offered.chooseable_ids()
    request = build_diagnosis_request(offered, [DiagnosisTrigger.BOUNDED_NO_PROGRESS])
    after = to_system_one_payload(offered)
    assert request.chooseable_count == len(ids_before)
    assert offered.chooseable_ids() == ids_before
    assert "diagnosis" not in after and after == before


def test_labeled_missing_dialog_case_is_advisory_and_unverifiable():
    case = _fixture_case("missing_dialog_context")
    offered = frame()
    image = _image(case, offered)
    request = with_frame_id(
        build_diagnosis_request(
            offered, [DiagnosisTrigger.UNKNOWN_SCENE], image=image
        ),
        "external-1",
    )
    advisory = validate_advisory(
        {
            "frame_id": "external-1",
            "evidence": {
                "decision_id": offered.decision_id,
                "snapshot_seq": offered.snapshot_seq,
                "state_fingerprint": offered.state_fingerprint,
                "image_sha256": image.sha256,
            },
            **case["advisory"],
        },
        request,
    )
    assessment = assess_advisory(advisory, offered)
    assert advisory.follow_up.kind == "diagnose_missing_action"
    assert assessment == {
        "status": "unverifiable",
        "usefulness": "advisory_unverified",
        "useful": None,
    }
    assert offered.chooseable_ids() == ("sign", "walk")


def test_unsupported_and_stale_advisory_evidence_is_rejected():
    offered = frame()
    request = with_frame_id(
        build_diagnosis_request(offered, [DiagnosisTrigger.DISAGREEMENT]),
        "external-1",
    )
    evidence = {
        "decision_id": offered.decision_id,
        "snapshot_seq": offered.snapshot_seq,
        "state_fingerprint": offered.state_fingerprint,
    }
    with pytest.raises(DiagnosisRejected) as stale:
        validate_advisory(
            {"frame_id": "external-2", "evidence": evidence, "abstain": True},
            request,
        )
    assert stale.value.reason == "stale_frame"
    with pytest.raises(DiagnosisRejected) as unsupported:
        validate_advisory(
            {
                "frame_id": "external-1",
                "evidence": {**evidence, "image_sha256": "sha256:" + "c" * 64},
                "abstain": True,
            },
            request,
        )
    assert unsupported.value.reason == "unsupported_image"


def test_misleading_pixels_conflict_with_fresh_ram_but_cannot_change_choice():
    case = _fixture_case("misleading_pixels")
    offered = frame()
    image = _image(case, offered)
    request = with_frame_id(
        build_diagnosis_request(
            offered, [DiagnosisTrigger.DISAGREEMENT], image=image
        ),
        "external-1",
    )
    advisory = validate_advisory(
        {
            "frame_id": "external-1",
            "evidence": {
                "decision_id": offered.decision_id,
                "snapshot_seq": offered.snapshot_seq,
                "state_fingerprint": offered.state_fingerprint,
                "image_sha256": image.sha256,
            },
            **case["advisory"],
        },
        request,
    )
    assessment = assess_advisory(advisory, offered)
    # A pixel-only baseline would trust "menu.open"; comparison with the fresh scene says no.
    assert assessment == {
        "status": "conflict",
        "usefulness": "conflicts_with_ram",
        "useful": False,
    }
    assert offered.scene_id == "field.free"
    assert offered.chooseable_ids() == ("sign", "walk")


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


def _served_bridge(no_sockets, offered, request):
    bridge = ExternalDecider(port=19760, timeout=1)
    result = {}
    thread = threading.Thread(
        target=lambda: result.setdefault(
            "choice",
            bridge.offer(
                offered,
                diagnosis=request,
                wait_timeout=2,
                interruptible_wait=True,
            ),
        ),
        daemon=True,
    )
    thread.start()
    deadline = time.monotonic() + 1
    while bridge._frame is None and time.monotonic() < deadline:
        time.sleep(0.005)
    assert bridge._frame is not None
    return bridge, thread, result


def test_served_diagnose_records_latency_and_never_sets_a_choice(no_sockets):
    offered = frame()
    request = build_diagnosis_request(offered, [DiagnosisTrigger.UNKNOWN_SCENE])
    bridge, thread, result = _served_bridge(no_sockets, offered, request)
    records = []
    bridge.bind_diagnosis_observer(records.append)
    served = bridge.frame_response()[1]
    assert served["diagnosis"]["response"]["authority"] == "advisory_only"
    body = {
        "frame_id": served["frame_id"],
        "evidence": {
            "decision_id": offered.decision_id,
            "snapshot_seq": offered.snapshot_seq,
            "state_fingerprint": offered.state_fingerprint,
        },
        "abstain": True,
    }
    accepted = bridge.diagnose(body)
    assert accepted["accepted"] is True
    assert accepted["authority"] == "advisory_only"
    assert bridge._choice is None
    assert len(records) == 1
    assert records[0]["latency_ms"] >= 0
    assert records[0]["status"] == "abstained"
    assert bridge.choose({"frame_id": served["frame_id"], "option_id": "walk"})
    thread.join(timeout=1)
    assert result["choice"].option_id == "walk"


def test_stale_and_mismatched_evidence_are_rejected_before_choice(no_sockets):
    case = _fixture_case("misleading_pixels")
    offered = frame()
    image = _image(case, offered)
    request = build_diagnosis_request(
        offered, [DiagnosisTrigger.DISAGREEMENT], image=image
    )
    bridge, thread, result = _served_bridge(no_sockets, offered, request)
    served = bridge.frame_response()[1]
    evidence = {
        "decision_id": offered.decision_id,
        "snapshot_seq": offered.snapshot_seq,
        "state_fingerprint": offered.state_fingerprint,
        "image_sha256": image.sha256,
    }
    with pytest.raises(ValueError, match="image_mismatch"):
        bridge.diagnose(
            {
                "frame_id": served["frame_id"],
                "evidence": {**evidence, "image_sha256": "sha256:" + "b" * 64},
                "abstain": True,
            }
        )
    with pytest.raises(ValueError, match="evidence_mismatch"):
        bridge.diagnose(
            {
                "frame_id": served["frame_id"],
                "evidence": {**evidence, "snapshot_seq": 999},
                "abstain": True,
            }
        )
    with pytest.raises(ValueError, match="invalid_advisory"):
        bridge.diagnose(
            {
                "frame_id": served["frame_id"],
                "evidence": evidence,
                "abstain": "true",
            }
        )
    with pytest.raises(LookupError, match="stale frame"):
        bridge.diagnose({"frame_id": "external-stale", "abstain": True})
    assert bridge._choice is None
    assert bridge.diagnose(
        {
            "frame_id": served["frame_id"],
            "evidence": evidence,
            "abstain": True,
        }
    )["accepted"]
    assert bridge._choice is None
    assert bridge.choose({"frame_id": served["frame_id"], "option_id": "sign"})
    thread.join(timeout=1)
    assert result["choice"].option_id == "sign"
