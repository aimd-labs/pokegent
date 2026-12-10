"""The real bridge route binds a #619 capture to a #620 diagnosis request.

Everything here is synthetic: invented RAM, solid-colour pixels, an in-process transport and a
short-lived decision. No ROM, save, emulator backend, network or provider is involved.
"""

from __future__ import annotations

import hashlib
import io
import json
import threading
import time
from contextlib import closing
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request

import pytest
from PIL import Image

from pokegent import server
from pokegent.capture_evidence import MATCH, STALE, bind_evidence, encode_png
from pokegent.emulator import (
    AtomicSnapshot,
    EmulatorActor,
    MemoryRegion,
    PairedCapture,
    ScreenRead,
)
from pokegent.options.models import DecisionFrame, Legality, Option
from pokegent.testing.fake_emulator import FakeGBAEmulator
from pokegent.visual_diagnosis import (
    DiagnosisRejected,
    DiagnosisTrigger,
    build_diagnosis_request,
    prepare_request,
    validate_advisory,
    with_frame_id,
    with_image_evidence,
)

PORT = 19760
REGION = MemoryRegion("ewram", 0x02000000, 0x4000)
FINGERPRINT = "sha256:" + "0" * 64


def offered_frame(
    *,
    snapshot_seq=11,
    restore_epoch=0,
    goal_id=None,
    goal_revision=None,
):
    return DecisionFrame(
        decision_id="dec-route",
        run_id="run-synthetic",
        snapshot_seq=snapshot_seq,
        scene_id="field.free",
        scene_confidence=1,
        state_fingerprint=FINGERPRINT,
        goal_id=goal_id,
        goal_revision=goal_revision,
        restore_epoch=restore_epoch,
        options=(
            Option(id="sign", label="sign", legality=Legality.LEGAL, executor_ref="test.action"),
            Option(id="walk", label="walk", legality=Legality.LEGAL, executor_ref="test.action"),
        ),
    )


def paired(snapshot_seq=11, *, frame=11, epoch=0, taken_at=None):
    snap = AtomicSnapshot(
        seq=snapshot_seq,
        frame=frame,
        core_frame=frame,
        load_epoch=epoch,
        keys_held=frozenset(),
        regions={"ewram": bytes(0x4000)},
        region_defs=(REGION,),
        taken_at=time.monotonic() if taken_at is None else taken_at,
    )
    image = Image.new("RGB", (240, 160), (frame % 256, 0, 0))
    return PairedCapture(snapshot=snap, screen=ScreenRead(frame, epoch, image))


class Source:
    frames_run = 0

    def __init__(self, pair=None):
        self.pair = pair
        self.reads = 0
        self.inputs = 0

    def paired_read_screen(self):
        self.reads += 1
        return self.pair

    def read_screen(self):
        return (
            self.pair.screen
            if self.pair is not None
            else ScreenRead(0, 0, Image.new("RGB", (240, 160)))
        )

    def press(self, *_args, **_kwargs):  # pragma: no cover - must never be called
        self.inputs += 1


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.setattr(
        server,
        "ThreadingHTTPServer",
        lambda *args: SimpleNamespace(
            server_address=("127.0.0.1", PORT),
            serve_forever=lambda: None,
            shutdown=lambda: None,
            server_close=lambda: None,
        ),
    )
    external = server.ExternalDecider(port=PORT, timeout=1)

    def urlopen(req, timeout):
        if isinstance(req, str):
            req = Request(req)
        parsed = urlsplit(req.full_url)
        handler = object.__new__(external._handler())
        handler.path = parsed.path + ("?" + parsed.query if parsed.query else "")
        handler.headers = {
            "Host": req.host,
            "Content-Length": str(len(req.data or b"")),
            "Content-Type": req.get_header("Content-type", ""),
        }
        handler.rfile = io.BytesIO(req.data or b"")
        responses = []

        def send(code, value):
            responses.append((code, server._json_bytes(value), "application/json"))

        def write(code, body, content_type):
            responses.append((code, body, content_type))

        handler._send = send
        handler._write_response = write
        getattr(handler, "do_" + req.get_method())()
        code, wire, content_type = responses.pop()
        body = json.loads(wire) if content_type == "application/json" else wire
        if code >= 400:
            raise HTTPError(req.full_url, code, str(body), {}, io.BytesIO(wire))
        return closing(io.BytesIO(wire))

    monkeypatch.setattr(server, "urlopen", urlopen)
    try:
        yield external
    finally:
        external.cancel()
        external.close()


def serve(external, request, frame=None):
    result = {}
    frame = offered_frame() if frame is None else frame

    def run():
        try:
            result["choice"] = external.offer(
                frame,
                diagnosis=request,
                wait_timeout=2,
                interruptible_wait=True,
            )
        except Exception as exc:  # the fixture cancels an un-chosen offer at teardown
            result["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 1
    while external._frame is None and time.monotonic() < deadline:
        time.sleep(0.005)
    assert external._frame is not None
    return thread, result


def test_real_bridge_serves_one_bound_image_and_advisory_never_chooses(bridge):
    pair = paired()
    bridge.attach_screen_source(Source(pair))
    offered = offered_frame()
    request = build_diagnosis_request(offered, [DiagnosisTrigger.UNKNOWN_SCENE])
    thread, result = serve(bridge, request)

    served = server.request(PORT, "/frame?wait=0")
    assert "_diagnosis_evidence" not in served and "_capture_identity" not in served
    image = served["diagnosis"]["image"]
    assert image["binding"] == "decision_bound"
    assert image["decision_id"] == offered.decision_id
    assert image["snapshot_seq"] == offered.snapshot_seq
    assert image["run_id"] == offered.run_id
    assert image["restore_epoch"] == pair.snapshot.load_epoch
    expected = encode_png(pair.screen.image)
    assert image["sha256"] == "sha256:" + hashlib.sha256(expected).hexdigest()

    # The image endpoint serves the bytes bound into the request, not a second instant.
    png = server.request_bytes(PORT, "/capture?png=1")
    assert hashlib.sha256(png).hexdigest() == image["sha256"].removeprefix("sha256:")

    advisory = {
        "frame_id": served["frame_id"],
        "evidence": {
            "decision_id": offered.decision_id,
            "snapshot_seq": offered.snapshot_seq,
            "state_fingerprint": offered.state_fingerprint,
            "image_sha256": image["sha256"],
        },
        "abstain": True,
    }
    assert server.request(PORT, "/diagnose", body=advisory)["authority"] == "advisory_only"
    assert bridge._choice is None
    assert server.request(
        PORT, "/choose", body={"frame_id": served["frame_id"], "option_id": "sign"}
    )["accepted"]
    thread.join(timeout=1)
    assert result["choice"].option_id == "sign"


def test_stale_or_restored_capture_never_becomes_image_evidence():
    request = with_frame_id(
        build_diagnosis_request(offered_frame(), [DiagnosisTrigger.UNKNOWN_SCENE]),
        "external-1",
    )
    identity = {
        "decision_id": request.decision_id,
        "run_id": request.run_id,
        "snapshot_seq": request.snapshot_seq,
        "state_fingerprint": request.state_fingerprint,
        "restore_epoch": 0,
    }
    stale = bind_evidence(paired(taken_at=time.monotonic() - 60.0), **identity)
    assert stale.association == STALE
    assert with_image_evidence(request, stale).image is None

    moved = bind_evidence(paired(epoch=1), **identity)
    assert moved.reason == "restore_epoch_changed"
    assert with_image_evidence(request, moved).image is None

    usable = bind_evidence(paired(), **identity)
    assert with_image_evidence(request, usable).image is not None


def test_real_actor_binds_a_non_null_objective_without_a_patched_binder(bridge):
    backend = FakeGBAEmulator()
    actor = EmulatorActor(backend, call_timeout_s=3)
    try:
        snap = actor.read_atomic_snapshot()
        sequence = snap.frame + snap.load_epoch
        offered = offered_frame(
            snapshot_seq=sequence,
            restore_epoch=snap.load_epoch,
            goal_id="goal-route",
            goal_revision=4,
        )
        bridge.attach_screen_source(actor.reader())
        request = build_diagnosis_request(offered, [DiagnosisTrigger.UNKNOWN_SCENE])
        thread, result = serve(bridge, request, frame=offered)

        served = server.request(PORT, "/frame?wait=0")
        image = served["diagnosis"]["image"]
        assert image["binding"] == "decision_bound"
        assert image["snapshot_seq"] == sequence
        assert image["restore_epoch"] == snap.load_epoch
        evidence = bridge._diagnosis_evidence
        assert evidence.association == MATCH
        assert evidence.objective == {"id": "goal-route", "revision": 4}
        assert evidence.proven_objective == evidence.objective

        assert server.request(
            PORT, "/choose", body={"frame_id": served["frame_id"], "option_id": "walk"}
        )["accepted"]
        thread.join(timeout=1)
        assert result["choice"].option_id == "walk"
    finally:
        assert actor.close(timeout=3)


def test_a_late_frame_reports_no_available_image_after_the_bound_record_expires(bridge):
    # The review's control for the served diagnosis metadata: the bound image is advertised when
    # the request is published, but once its age passes the freshness bound `/frame` must report
    # a truthful text-only request instead of an image `/capture` now refuses. The advisory-only
    # identity semantics (decision id, frame id, triggers, response contract) are preserved.
    source = Source(paired(taken_at=time.monotonic()))
    bridge.attach_screen_source(source)
    real_bind = server.bind_evidence

    def short_lived(*args, **kwargs):
        return real_bind(*args, **kwargs, max_age_s=0.05)

    server.bind_evidence = short_lived
    try:
        offered = offered_frame()
        request = build_diagnosis_request(offered, [DiagnosisTrigger.UNKNOWN_SCENE])
        thread, result = serve(bridge, request)
        served = server.request(PORT, "/frame?wait=0")
        assert served["diagnosis"]["image"] is not None  # usable while fresh at serve time
        time.sleep(0.12)  # the clock runs past the bound while the same token is still pending
        late = server.request(PORT, "/frame?wait=0")
        assert late["diagnosis"]["image"] is None
        assert late["frame_id"] == served["frame_id"]
        assert late["diagnosis"]["decision_id"] == offered.decision_id
        assert late["diagnosis"]["triggers"] == ["unknown_scene"]
        assert late["diagnosis"]["response"]["authority"] == "advisory_only"
        with pytest.raises(HTTPError) as refused:
            server.request_bytes(PORT, "/capture?png=1")
        assert refused.value.code == 409  # the endpoint stays truthful: no image to serve
        server.request(
            PORT, "/choose", body={"frame_id": served["frame_id"], "option_id": "sign"}
        )
        thread.join(timeout=1)
        assert result["choice"].option_id == "sign"
    finally:
        server.bind_evidence = real_bind


def test_a_goal_revision_change_cannot_inherit_a_cached_image():
    frame = offered_frame(goal_id="goal-route", goal_revision=1)
    request = with_frame_id(
        build_diagnosis_request(frame, [DiagnosisTrigger.UNKNOWN_SCENE]), "external-1"
    )
    evidence = bind_evidence(
        paired(),
        decision_id=request.decision_id,
        run_id=request.run_id,
        snapshot_seq=request.snapshot_seq,
        state_fingerprint=request.state_fingerprint,
        restore_epoch=request.image.restore_epoch if request.image else 0,
        objective=("goal-route", 1),
        proven_objective=("goal-route", 1),
    )
    assert with_image_evidence(request, evidence).image is not None
    rescoped = request.model_copy(update={"goal_revision": 2})
    assert with_image_evidence(rescoped, evidence).image is None
    prepared, served_at = prepare_request(rescoped, frame, "external-1")
    assert prepared is None and served_at == 0.0


def test_restored_capture_does_not_bind_to_the_published_restore_epoch(bridge):
    bridge.attach_screen_source(Source(paired(epoch=1)))
    offered = offered_frame(restore_epoch=0)
    request = build_diagnosis_request(offered, [DiagnosisTrigger.UNKNOWN_SCENE])
    thread, result = serve(bridge, request, frame=offered)
    served = server.request(PORT, "/frame?wait=0")
    assert served["diagnosis"]["image"] is None
    assert server.request(
        PORT, "/choose", body={"frame_id": served["frame_id"], "option_id": "walk"}
    )["accepted"]
    thread.join(timeout=1)
    assert result["choice"].option_id == "walk"


def test_route_without_a_coherent_pair_keeps_the_text_only_control(bridge):
    bridge.attach_screen_source(Source(None))
    offered = offered_frame()
    request = build_diagnosis_request(offered, [DiagnosisTrigger.UNKNOWN_SCENE])
    thread, result = serve(bridge, request)

    served = server.request(PORT, "/frame?wait=0")
    assert served["diagnosis"]["image"] is None
    accepted = server.request(
        PORT,
        "/diagnose",
        body={
            "frame_id": served["frame_id"],
            "evidence": {
                "decision_id": offered.decision_id,
                "snapshot_seq": offered.snapshot_seq,
                "state_fingerprint": offered.state_fingerprint,
            },
            "abstain": True,
        },
    )
    assert accepted["accepted"] is True and bridge._choice is None
    assert server.request(
        PORT, "/choose", body={"frame_id": served["frame_id"], "option_id": "walk"}
    )["accepted"]
    thread.join(timeout=1)
    assert result["choice"].option_id == "walk"


@pytest.mark.parametrize("path", ["/diagnose", "/choose"])
def test_oversized_request_body_is_refused_before_the_socket_read(bridge, path):
    handler = object.__new__(bridge._handler())
    handler.path = path
    handler.headers = {
        "Host": f"127.0.0.1:{PORT}",
        "Content-Type": "application/json",
        "Content-Length": str(server.MAX_REQUEST_BODY + 1),
    }

    class NoRead:
        def read(self, _length):  # pragma: no cover - must never be reached
            pytest.fail("oversized body must be refused before reading")

    handler.rfile = NoRead()
    responses = []
    handler._send = lambda code, body: responses.append((code, body))
    handler.do_POST()
    assert responses == [(413, {"error": "request body is too large"})]


def test_invalid_advisory_never_echoes_submitted_values():
    request = with_frame_id(
        build_diagnosis_request(offered_frame(), [DiagnosisTrigger.UNKNOWN_SCENE]),
        "external-1",
    )
    marker = "private-synthetic-value"
    with pytest.raises(DiagnosisRejected) as rejected:
        validate_advisory(
            {
                "frame_id": "external-1",
                "evidence": {
                    "decision_id": request.decision_id,
                    "snapshot_seq": request.snapshot_seq,
                    "state_fingerprint": request.state_fingerprint,
                },
                "abstain": True,
                "confidence": marker,
            },
            request,
        )
    assert rejected.value.reason == "invalid_advisory"
    assert marker not in str(rejected.value)
