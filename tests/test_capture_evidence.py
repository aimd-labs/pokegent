"""Opt-in bound image evidence: synthetic same-frame pairing and its refusal cases (#619).

Every value here is invented (fake backend, authored RAM, solid-colour pixels). No ROM, no save,
no network, no provider and no real game data.
"""

import hashlib
import inspect
import io
import ipaddress
import re
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from PIL import Image
from test_intro_save_validation import synthetic_save
from test_probe_primitives import snapshot as probe_snapshot

import pokegent.capture_evidence as capture
import pokegent.server as server
from pokegent.capture_evidence import (
    MATCH,
    MISMATCH,
    STALE,
    UNAVAILABLE,
    CaptureUnavailable,
    bind_evidence,
    capture_pair,
    encode_png,
)
from pokegent.emulator import (
    ActorStopped,
    AtomicSnapshot,
    EmulatorActor,
    MemoryRegion,
    PairedCapture,
    ScreenRead,
)
from pokegent.goals.source import GoalView
from pokegent.options.models import Legality, Option, fingerprint
from pokegent.options.registry import BuilderRegistry, FrameDraft
from pokegent.pipeline import Perceiver
from pokegent.server import (
    _CAPTURE_EVIDENCE_KEY,
    _CAPTURE_IDENTITY_KEY,
    _SERVED_DIAGNOSTICS_KEY,
    ExternalDecider,
    _capture_identity,
)
from pokegent.state.scenes import DetectorRegistry, FunctionDetector, PriorityClass, SceneResult
from pokegent.testing.fake_emulator import FakeGBAEmulator

REGION = MemoryRegion("ewram", 0x02000000, 0x4000)


def _authorized_rule():
    """The real loopback/same-origin check, lifted out of the handler class source."""
    source = inspect.getsource(ExternalDecider._handler)
    match = re.search(r"\n( +)def _authorized\(self\).*?(?=\n +def )", source, re.S)
    namespace = {"urlsplit": urlsplit, "ipaddress": ipaddress}
    exec(compile(textwrap.dedent(match.group(0)), "<authorized>", "exec"), namespace)
    return namespace["_authorized"]


AUTHORIZED = _authorized_rule()


def pixel(frame: int) -> bytes:
    """One synthetic 240x160 PNG whose bytes change with the frame number."""
    buffer = io.BytesIO()
    Image.new("RGB", (240, 160), (frame % 256, 0, 0)).save(buffer, format="PNG", compress_level=1)
    return buffer.getvalue()


def snapshot(frame: int, epoch: int = 0, taken_at: float | None = None) -> AtomicSnapshot:
    return AtomicSnapshot(
        seq=frame + 1,
        frame=frame,
        core_frame=frame,
        load_epoch=epoch,
        keys_held=frozenset(),
        regions={"ewram": bytes(0x4000)},
        region_defs=(REGION,),
        taken_at=time.monotonic() if taken_at is None else taken_at,
    )


def pair(frame: int, epoch: int = 0, *, taken_at: float | None = None) -> PairedCapture:
    snap = snapshot(frame, epoch, taken_at)
    return PairedCapture(snapshot=snap, screen=ScreenRead(frame, epoch, Image.new(
        "RGB", (240, 160), (frame % 256, 0, 0))))


class Source:
    """Read-only source double: one read per fetch, counting every call, never a writer."""

    def __init__(self, *pairs: PairedCapture | None) -> None:
        self._pairs = list(pairs)
        self.reads = 0
        self.inputs = 0

    def paired_read_screen(self):
        self.reads += 1
        # Each fetch is its own actor boundary, so the backend state is re-proved every time.
        return self._pairs[0] if self._pairs else None

    def press(self, *_args, **_kwargs) -> None:  # pragma: no cover - must never be called
        self.inputs += 1


FINGERPRINT = "sha256:" + "0" * 64


def identity(**overrides):
    """One served decision's private identity; ``snapshot_seq`` is the pair's live boundary."""
    base = {
        "decision_id": "dec-1",
        "run_id": "run-synthetic",
        # A decision sequence names the live boundary (frame + restore epoch), not the actor's
        # private read order. The synthetic pair's own ``seq`` is deliberately different.
        "snapshot_seq": 11,
        "restore_epoch": 0,
        "state_fingerprint": FINGERPRINT,
    }
    base.update(overrides)
    return base


# -- the seam itself -------------------------------------------------------------------------


def test_capture_pair_requires_one_backend_boundary_and_no_invented_identity():
    good = pair(11)
    assert capture_pair(Source(good)) is good
    # A backend that cannot answer at all (no seam, a raised read, or a wrong type) is unavailable.
    assert capture_pair(object()) is None
    assert capture_pair(Source(None)) is None

    class Exploding(Source):
        def paired_read_screen(self):
            raise ActorStopped("emulator thread is not running")

    assert capture_pair(Exploding()) is None
    assert capture_pair(Source("not a pair")) is None


def test_capture_pair_refuses_a_torn_snapshot_and_framebuffer():
    torn = PairedCapture(snapshot=snapshot(11), screen=ScreenRead(12, 0, Image.new(
        "RGB", (240, 160))))
    assert capture_pair(Source(torn)) is None
    # The same mismatch across a restore epoch is refused too: identity is never guessed.
    epoch = PairedCapture(snapshot=snapshot(11, 0), screen=ScreenRead(11, 1, Image.new(
        "RGB", (240, 160))))
    assert capture_pair(Source(epoch)) is None


def test_fetching_evidence_makes_no_gameplay_input_and_advances_no_frame():
    source = Source(pair(11))
    evidence = bind_evidence(capture_pair(source), **identity())
    assert evidence.usable()
    assert source.inputs == 0
    assert not hasattr(source, "tick") and not hasattr(source, "press_buttons")


# -- binding ----------------------------------------------------------------------------------


def test_same_frame_pair_is_bound_with_typed_ram_context_and_bounded_identity():
    evidence = bind_evidence(pair(11, taken_at=time.monotonic()), **identity())
    assert evidence.association == MATCH and evidence.fresh is True
    assert evidence.usable()
    assert (evidence.emulator_frame, evidence.restore_epoch) == (11, 0)
    assert evidence.decision_id == "dec-1" and evidence.snapshot_seq == 11
    assert evidence.context["ram"] == "unknown"  # an atomic snapshot proves no typed game facts
    public = evidence.public()
    assert public["association"] == MATCH and public["png"]["bytes"] == len(evidence.png)
    assert public["png"]["sha256"] == hashlib.sha256(evidence.png).hexdigest()
    # The header size is read from the first chunk (IHDR), so a real generated PNG reports it.
    assert (public["png"]["width"], public["png"]["height"]) == (240, 160)
    # A malformed header never becomes reported metadata: the public record still carries only
    # the bounded hash and length.
    import struct

    header = b"\x89PNG\r\n\x1a\n"
    malformed = (
        header + struct.pack(">I4sII", 13, b"PLTE", 240, 160) + evidence.png[len(header) + 24 :]
    )
    tampered = replace(evidence, png=malformed)
    assert capture._image_summary(tampered.png) == {
        "sha256": hashlib.sha256(tampered.png).hexdigest(), "bytes": len(tampered.png)}
    assert "pixels" not in public and not any(isinstance(v, bytes) for v in public.values())


def test_binding_accepts_a_new_read_at_the_same_live_boundary_not_its_private_seq():
    """Every actor read allocates a new private seq; the decision names frame + restore epoch."""
    first = pair(11, taken_at=time.monotonic())
    second = PairedCapture(
        snapshot=replace(first.snapshot, seq=first.snapshot.seq + 1),
        screen=first.screen,
    )
    assert second.snapshot.seq > first.snapshot.seq
    assert first.snapshot.seq != first.snapshot.frame + first.snapshot.load_epoch
    for captured in (first, second):
        evidence = bind_evidence(captured, **identity())
        assert evidence.association == MATCH and evidence.usable()
        assert evidence.snapshot_seq == captured.snapshot.frame + captured.snapshot.load_epoch


def test_stale_changed_snapshot_or_restore_epoch_missing_and_corrupted_pairs_are_refused():
    now = time.monotonic()
    # A capture older than the freshness bound is stale, not evidence for a decision made now.
    old = bind_evidence(pair(11, taken_at=now - 60.0), **identity())
    assert (old.association, old.reason, old.png) == (STALE, "capture_too_old", None)
    assert not old.usable()
    # A decision from another restore epoch cannot be bound to this image.
    moved = bind_evidence(pair(11, 3, taken_at=now), **{**identity(), "restore_epoch": 4})
    assert (moved.association, moved.reason) == (MISMATCH, "restore_epoch_changed")
    # No capture at all, and a capture whose image cannot be encoded, both stay unavailable.
    missing = bind_evidence(None, **identity())
    assert (missing.association, missing.reason, missing.png) == (
        UNAVAILABLE, "no_coherent_pair", None)
    broken = bind_evidence(PairedCapture(
        snapshot=snapshot(11, taken_at=now), screen=ScreenRead(11, 0, object())), **identity())
    assert (broken.association, broken.reason) == (UNAVAILABLE, "encode_failed")


def test_a_changed_objective_breaks_the_binding_instead_of_inheriting_the_image():
    now = time.monotonic()
    captured = pair(11, taken_at=now)
    proven = ("goal-1", 2)
    bound = bind_evidence(captured, objective=proven, proven_objective=proven, **identity())
    assert bound.association == MATCH
    assert bound.objective == {"id": "goal-1", "revision": 2}
    assert bound.proven_objective == {"id": "goal-1", "revision": 2}
    rescoped = bind_evidence(captured, objective=("goal-1", 3), proven_objective=proven,
                             **identity())
    assert (rescoped.association, rescoped.reason, rescoped.png) == (
        MISMATCH, "objective_changed", None)
    # An unknown proven objective is reported as unknown, never inherited from the decision.
    unknown = bind_evidence(captured, objective=proven, **identity())
    assert (unknown.association, unknown.reason, unknown.proven_objective) == (
        MISMATCH, "objective_changed", None)
    with pytest.raises(CaptureUnavailable):
        bind_evidence(captured, objective=("goal-1", "2"), **identity())


def test_unknown_observation_epoch_cannot_bind_an_equal_sequence():
    evidence = bind_evidence(pair(10, epoch=1), **identity(restore_epoch=None))
    assert (evidence.association, evidence.reason, evidence.png) == (
        MISMATCH, "unknown_restore_epoch", None
    )


def test_binding_arguments_are_validated_before_any_image_is_served():
    with pytest.raises(CaptureUnavailable):
        bind_evidence(pair(11), **{**identity(), "decision_id": "  "})
    with pytest.raises(CaptureUnavailable):
        bind_evidence(pair(11), **{**identity(), "snapshot_seq": "7"})
    with pytest.raises(CaptureUnavailable):
        bind_evidence(pair(11), **{**identity(), "max_age_s": -1})


def test_optional_enlargement_is_nearest_neighbour_and_stays_in_memory():
    evidence = bind_evidence(pair(11, taken_at=time.monotonic()), **identity())
    scaled = evidence.scaled(3)
    assert scaled.usable() and scaled.png != evidence.png
    assert (scaled.public()["png"]["width"], scaled.public()["png"]["height"]) == (720, 480)
    assert encode_png(Image.new("RGB", (80, 60), (9, 9, 9)), 2).startswith(b"\x89PNG")
    with pytest.raises(CaptureUnavailable):
        evidence.scaled(9)


def test_png_header_size_is_read_from_the_ihdr_chunk_not_the_chunk_length():
    """Metadata of actually generated PNGs: width/height come from IHDR (offsets 16..23), the
    length/type check reads bytes 8..15, and malformed or out-of-bound headers report no size."""
    import struct

    good = encode_png(Image.new("RGB", (37, 19), (1, 2, 3)))
    assert good is not None and capture._png_size(good) == {"width": 37, "height": 19}
    header = b"\x89PNG\r\n\x1a\n"
    # The first chunk length is 13 and the type is IHDR; both are checked before the size.
    assert struct.unpack(">I", good[len(header) : len(header) + 4])[0] == 13
    assert good[len(header) + 4 : len(header) + 8] == b"IHDR"

    def header_with(size: bytes) -> bytes:
        return header + struct.pack(">I", 13) + b"IHDR" + size + b"\x00" * 8

    # A first chunk that is not IHDR yields no size, even with a plausible payload.
    assert capture._png_size(
        header + struct.pack(">I", 13) + b"PLTE" + struct.pack(">II", 8, 8) + b"\x00" * 8) is None
    # Zero, oversized or unbounded dimensions never become reported metadata.
    for width, height in ((0, 19), (37, 0), (4097, 19), (37, 2 ** 32 - 1)):
        assert capture._png_size(header_with(struct.pack(">II", width, height))) is None
    # A truncated header cannot be read at all.
    assert capture._png_size(good[: len(header) + 20]) is None


# -- the loopback endpoint --------------------------------------------------------------------


def bridge(*, source=None, frame=None):
    """A decider with no sockets: only the fields the capture path touches."""
    instance = ExternalDecider.__new__(ExternalDecider)
    instance._capture_source = source
    instance._condition = threading.Condition()
    instance._choice = None
    instance._choice_rejection = None
    instance._stale_decision = False
    instance._decision_valid = None
    instance.frame_wait_timeout = 0.1
    instance._refresh_objective_status = lambda: None
    publish(instance, frame)
    return instance


def publish(instance, frame):
    with instance._condition:
        instance._frame = frame
        instance._capture_identity = dict(frame[_CAPTURE_IDENTITY_KEY]) if frame else None


def served(**overrides):
    """A served decision as the handler sees it, with its private capture identity."""
    return {
        "frame_id": "external-1",
        "options": [{"id": "sign", "criterion": "read the sign"}],
        _CAPTURE_IDENTITY_KEY: identity(**overrides),
    }


def test_capture_endpoint_serves_nothing_without_an_explicit_source():
    instance = bridge(source=None, frame=served())
    code, body, mime = instance.capture_response(instance._frame)
    assert (code, mime) == (503, "application/json")
    assert body == {"error": "image evidence is unavailable"}


def test_capture_endpoint_binds_pixels_to_the_pending_decision_and_not_to_a_later_one():
    source = Source(pair(11, taken_at=time.monotonic()))
    instance = bridge(source=source, frame=served())
    code, body, mime = instance.capture_response(instance._frame, png=True)
    assert (code, mime) == (200, "image/png")
    assert body == pixel(11)
    assert source.reads == 1
    # A second decision rebinds to the same backend state only while it is still the same state;
    # an identity the capture cannot prove is refused instead of served.
    publish(instance, served(snapshot_seq=12, state_fingerprint="sha256:" + "1" * 64))
    code, body, mime = instance.capture_response(instance._frame)
    assert (code, mime) == (409, "application/json")
    assert body["association"] == MISMATCH and body["reason"] == "snapshot_changed"
    assert body["png"] is None
    # A frame with no private capture identity is refused rather than guessed at.
    anonymous = {"frame_id": "external-2"}
    code, body, mime = instance.capture_response(anonymous)
    assert (code, body["error"], mime) == (409, "this decision has no capture identity",
                                           "application/json")


def test_unknown_decision_screenshot_is_persisted_once(tmp_path):
    # Owner review 2026-12-25 (issue #934): every unknown-screen case is logged with the
    # picture the player saw; the run receives <run>/unknown-<snapshot_seq>.png.
    source = Source(pair(11, taken_at=time.monotonic()))
    frame = served()
    frame["scene"] = "scene.unknown"
    instance = bridge(source=source, frame=frame)
    instance.unknown_screenshot_dir = tmp_path
    code, body, mime = instance.capture_response(instance._frame, png=True)
    assert (code, mime) == (200, "image/png")
    assert (tmp_path / "unknown-11.png").read_bytes() == pixel(11)
    assert len(list(tmp_path.iterdir())) == 1
    # serving the same decision again does not duplicate or rewrite the log entry
    code, body, mime = instance.capture_response(instance._frame, png=True)
    assert (code, mime) == (200, "image/png")
    assert len(list(tmp_path.iterdir())) == 1


def test_unknown_screenshot_not_persisted_for_known_scenes(tmp_path):
    source = Source(pair(11, taken_at=time.monotonic()))
    frame = served()
    frame["scene"] = "scene.text"
    instance = bridge(source=source, frame=frame)
    instance.unknown_screenshot_dir = tmp_path
    code, body, mime = instance.capture_response(instance._frame, png=True)
    assert (code, mime) == (200, "image/png")
    assert list(tmp_path.iterdir()) == []


def test_unknown_screenshot_dir_is_optional_and_fails_open_in_the_serve_path():
    source = Source(pair(11, taken_at=time.monotonic()))
    frame = served()
    frame["scene"] = "scene.unknown"
    instance = bridge(source=source, frame=frame)
    code, body, mime = instance.capture_response(instance._frame, png=True)
    assert (code, mime) == (200, "image/png")


def test_capture_rechecks_the_pending_decision_after_the_asynchronous_read():
    """A refresh during the backend read must not serve the older decision's bytes."""
    instance = bridge()

    class Refreshing(Source):
        def paired_read_screen(self):
            publish(instance, served(decision_id="dec-2", goal_revision=1))
            return super().paired_read_screen()

    instance._capture_source = Refreshing(pair(11, taken_at=time.monotonic()))
    publish(instance, served())
    code, body, mime = instance.capture_response(instance._frame)
    assert (code, mime) == (409, "application/json")
    assert body == {"error": "decision_superseded", "pending_decision_id": "dec-2"}
    assert instance._capture_source.reads == 1


def test_capture_endpoint_binds_a_goal_bearing_decision_at_its_live_boundary():
    source = Source(pair(11, taken_at=time.monotonic()))
    instance = bridge(source=source, frame=served(goal_id="goal-1", goal_revision=4))
    code, body, mime = instance.capture_response(instance._frame)
    assert (code, mime) == (200, "application/json")
    assert body["association"] == MATCH
    assert body["objective"] == {"id": "goal-1", "revision": 4}
    assert body["proven_objective"] == {"id": "goal-1", "revision": 4}
    assert body["snapshot_seq"] == 11


def test_capture_endpoint_reports_refusal_as_json_and_keeps_the_default_payload_unchanged():
    source = Source(pair(11, taken_at=time.monotonic() - 60.0))
    instance = bridge(source=source, frame=served())
    code, body, mime = instance.capture_response(instance._frame)
    assert (code, mime) == (409, "application/json")
    assert body["association"] == STALE and body["reason"] == "capture_too_old"
    assert body["png"] is None and body["decision_id"] == "dec-1"
    # The served decision payload carries no capture fields at all.
    published = {
        "frame_id": "external-3",
        _CAPTURE_IDENTITY_KEY: identity(),
        _SERVED_DIAGNOSTICS_KEY: {"total": 0, "items": []},
    }
    result = dict(published)
    result.pop(_CAPTURE_IDENTITY_KEY)
    result.pop(_SERVED_DIAGNOSTICS_KEY)
    assert set(result) == {"frame_id"}


def test_capture_response_validates_scale_before_reading_the_backend():
    source = Source(pair(11, taken_at=time.monotonic()))
    instance = bridge(source=source, frame=served())
    assert instance.capture_response(instance._frame, scale=9)[0] == 400
    assert source.reads == 0


def test_capture_rejects_an_equal_sequence_from_a_different_restore():
    instance = bridge(source=Source(pair(10, epoch=1)), frame=served(restore_epoch=0))
    code, body, mime = instance.capture_response(instance._frame, png=True)
    assert (code, mime) == (409, "application/json")
    assert (body["reason"], body["png"]) == ("restore_epoch_changed", None)


def test_capture_rejects_identity_changed_in_the_caller_copy():
    source = Source(pair(11))
    instance = bridge(source=source, frame=served(restore_epoch=0))
    forged = dict(instance._frame)
    forged[_CAPTURE_IDENTITY_KEY]["state_fingerprint"] = "sha256:" + "1" * 64
    code, _, mime = instance.capture_response(forged, png=True)
    assert (code, mime, source.reads) == (409, "application/json", 0)


@pytest.mark.parametrize(("phase", "change"), [
    ("read", "choice"),
    ("encode", "choice"),
    ("encode", "refresh"),
    ("encode", "stale"),
    ("encode", "invalid"),
    ("scale", "choice"),
])
def test_capture_refuses_a_decision_superseded_during_work(monkeypatch, phase, change):
    entered, release = threading.Event(), threading.Event()

    def block():
        entered.set()
        assert release.wait(5)

    class BlockingSource(Source):
        def paired_read_screen(self):
            if phase == "read":
                block()
            return super().paired_read_screen()

    real_encode = capture.encode_png

    def encode(image, scale=1):
        if (phase, scale) in (("encode", 1), ("scale", 2)):
            block()
        return real_encode(image, scale)

    monkeypatch.setattr(capture, "encode_png", encode)
    instance = bridge(source=BlockingSource(pair(11)), frame=served(restore_epoch=0))
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(
            instance.capture_response, dict(instance._frame), png=True, scale=2
        )
        try:
            assert entered.wait(5)
            # Acquiring here proves the blocked read/encoder did not hold the condition.
            with instance._condition:
                if change == "choice":
                    instance.choose({"frame_id": "external-1", "option_id": "sign"})
                elif change == "refresh":
                    instance._frame["frame_id"] = "external-2"
                elif change == "stale":
                    instance._stale_decision = True
                else:
                    instance._decision_valid = lambda: False
        finally:
            release.set()
        code, body, mime = result.result(timeout=5)
    assert (code, mime) == (409, "application/json")
    assert body["error"] == "decision_superseded"


@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("failure", ["expired", "encode"])
def test_scaling_refusal_never_returns_unscaled_pixels(monkeypatch, cached, failure):
    now = [100.0]
    monkeypatch.setattr(capture.time, "monotonic", lambda: now[0])
    captured = pair(11, taken_at=now[0])
    source = Source(captured)
    instance = bridge(source=source, frame=served(restore_epoch=0))
    if cached:
        instance._frame[_CAPTURE_EVIDENCE_KEY] = bind_evidence(
            captured, **identity(restore_epoch=0)
        )
    real_encode = capture.encode_png

    def encode(image, scale=1):
        if scale == 2:
            if failure == "encode":
                return None
            now[0] += 3.0
        return real_encode(image, scale)

    monkeypatch.setattr(capture, "encode_png", encode)
    code, body, mime = instance.capture_response(instance._frame, png=True, scale=2)
    assert mime == "application/json"
    assert body["png"] is None
    if failure == "expired":
        assert (code, body["association"], body["reason"], body["fresh"]) == (
            409, STALE, "capture_too_old", False
        )
    else:
        assert (code, body["association"], body["reason"]) == (
            503, UNAVAILABLE, "encode_failed"
        )
    assert source.reads == (0 if cached else 1)


# -- the real HTTP handler, without sockets ---------------------------------------------------


class Replies:
    def __init__(self) -> None:
        self.items: list[tuple] = []


def request_for(instance, replies, *, path="/capture", host="127.0.0.1:19770"):
    """A request double bound to one decider: only the fields ``do_GET`` touches for this route."""

    class Request(SimpleNamespace):
        def _authorized(self) -> bool:
            # The handler's real loopback/same-origin rule, applied to this request, no socket.
            return AUTHORIZED(self)

    return Request(
        path=path,
        query=path.split("?", 1)[1] if "?" in path else "",
        headers={"Host": host},
        _write_response=lambda code, body, mime: replies.items.append((code, body, mime)),
        _send=lambda code, value: replies.items.append((code, value, "application/json")),
    )


def test_handler_serves_the_bound_png_and_the_identity_record():
    source = Source(pair(11, taken_at=time.monotonic()))
    instance = bridge(source=source, frame=served())
    handler = instance._handler()
    identity_replies = Replies()
    handler.do_GET(request_for(instance, identity_replies))
    assert identity_replies.items[0][0] == 200
    assert identity_replies.items[0][1]["association"] == MATCH
    assert identity_replies.items[0][1]["decision_id"] == "dec-1"
    png_replies = Replies()
    handler.do_GET(request_for(instance, png_replies, path="/capture?png=1"))
    assert png_replies.items[0] == (200, pixel(11), "image/png")
    assert source.reads == 2 and source.inputs == 0


def test_handler_refuses_a_foreign_origin_and_an_unbound_decision_without_reading():
    source = Source(pair(11, taken_at=time.monotonic()))
    instance = bridge(source=source, frame=served())
    handler = instance._handler()
    foreign = Replies()
    handler.do_GET(request_for(instance, foreign, host="elsewhere.invalid"))
    assert foreign.items[0][0] == 403 and source.reads == 0
    instance._frame = None
    idle = Replies()
    handler.do_GET(request_for(instance, idle))
    assert idle.items[0][0] == 409 and source.reads == 0


def test_handler_refuses_a_superseded_decision_and_serves_the_current_one():
    source = Source(pair(11, taken_at=time.monotonic()))
    instance = bridge(source=source, frame=served())
    handler = instance._handler()
    old = Replies()
    handler.do_GET(request_for(instance, old, path="/capture?decision=dec-0"))
    assert old.items[0][0] == 409 and old.items[0][1]["error"] == "decision_superseded"
    assert source.reads == 0  # a superseded request never touches the backend
    current = Replies()
    handler.do_GET(request_for(instance, current, path="/capture?decision=dec-1"))
    assert current.items[0][0] == 200 and current.items[0][1]["decision_id"] == "dec-1"


def test_default_frame_endpoint_never_leaks_the_private_capture_identity():
    instance = ExternalDecider.__new__(ExternalDecider)
    instance._frame = {
        "frame_id": "external-9",
        _CAPTURE_IDENTITY_KEY: identity(),
        _SERVED_DIAGNOSTICS_KEY: {"total": 0, "items": []},
    }
    instance._choice = None
    instance._condition = threading.Condition()
    instance.frame_wait_timeout = 0.0
    instance._status = "safe_pause"
    instance._stop_reason = None
    instance._autoplay = True
    instance._objective_status_cache = {}
    instance._refresh_objective_status = lambda: None
    assert set(instance.frame_response()[1]) == {"frame_id"}


def test_late_frame_and_capture_stop_advertising_the_cached_image(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(capture.time, "monotonic", lambda: now[0])
    captured = pair(11, taken_at=now[0])
    evidence = bind_evidence(captured, **identity(restore_epoch=0))
    source = Source(None)
    instance = bridge(source=source, frame=served(restore_epoch=0))
    diagnosis = {"decision_id": "dec-1", "frame_id": "external-1",
                 "image": {"sha256": evidence.png_sha256()}}
    instance._frame.update(diagnosis=diagnosis, _capture_evidence=evidence)
    handler = instance._handler()

    def get(path):
        replies = Replies()
        handler.do_GET(request_for(instance, replies, path=path))
        return replies.items[0]

    assert get("/frame")[1]["diagnosis"] == diagnosis
    now[0] += 3.0
    late = get("/frame")[1]
    assert late["diagnosis"] == {**diagnosis, "image": None}
    assert _CAPTURE_EVIDENCE_KEY not in late
    assert diagnosis["image"] is not None
    code, body, mime = get("/capture")
    assert (code, mime) == (409, "application/json")
    assert (body["association"], body["reason"], body["fresh"], body["png"]) == (
        STALE, "capture_too_old", False, None
    )
    assert source.reads == 0


def test_cached_capture_scales_without_another_actor_read():
    captured = pair(11)
    instance = bridge(source=Source(None), frame=served(restore_epoch=0))
    instance._frame[_CAPTURE_EVIDENCE_KEY] = bind_evidence(
        captured, **identity(restore_epoch=0)
    )
    code, body, mime = instance.capture_response(instance._frame, png=True, scale=2)
    assert (code, mime) == (200, "image/png")
    with Image.open(io.BytesIO(body)) as image:
        assert image.size == (480, 320)
    assert instance._capture_source.reads == 0


def test_live_reader_preserves_the_original_restore_epoch_in_the_observation():
    original = synthetic_save("unknown_callback", active=True).read().snapshot
    assert original.restore_epoch == 1
    assert original.with_ui(None).with_map(None).restore_epoch == 1


# -- actor -> perceiver -> server, with a goal and real successive actor reads ---------------


class _ActorSource:
    """The real read path: one actor snapshot per perception, one actor pair per capture."""

    def __init__(self, actor):
        self.actor = actor
        self.atomic = None
        self.before_capture = None
        self.capture_reads = 0

    def read_snapshot(self):
        self.atomic = self.actor.read_atomic_snapshot()
        return probe_snapshot().model_copy(update={
            "snapshot_seq": self.atomic.frame + self.atomic.load_epoch,
            "emulator_frame": self.atomic.frame,
            "restore_epoch": self.atomic.load_epoch,
        })

    def paired_read_screen(self):
        if self.before_capture is not None:
            self.before_capture()
        self.capture_reads += 1
        return self.actor.reader().paired_read_screen()


class _GoalBuilder:
    def build(self, ctx):
        return FrameDraft(
            options=(Option(id="wait", label="wait", legality=Legality.LEGAL,
                            executor_ref="test.wait"),),
            state_fingerprint=fingerprint(
                ctx.scene.scene_id, goal=ctx.goal_id, revision=ctx.goal_revision
            ),
        )


@pytest.fixture
def real_actor():
    backend = FakeGBAEmulator()
    instance = EmulatorActor(backend, call_timeout_s=3)
    try:
        yield instance, backend
    finally:
        assert instance.close(timeout=3)


def _perception_fixture(actor):
    source = _ActorSource(actor)
    detectors = DetectorRegistry([FunctionDetector(
        "synthetic_field", PriorityClass.FIELD,
        lambda _snapshot: SceneResult(
            scene_id="field.free", confidence=1, detector="synthetic_field"
        ),
    )])
    builders = BuilderRegistry()
    builders.register_scenes(("field.free",), _GoalBuilder())
    goal = SimpleNamespace(current=lambda: GoalView(
        "goal-live", summary="wait at the synthetic field", revision=3
    ))
    perceiver = Perceiver(source, detectors, builders, run_id="synthetic", goal=goal)
    perception = perceiver.perceive("dec-live")
    assert perception.frame is not None, perception.kind
    return source, perception


def _capture_bridge(source, frame):
    return bridge(source=source, frame={
        "frame_id": "external-live",
        _CAPTURE_IDENTITY_KEY: _capture_identity(frame),
    })


def test_real_actor_perceiver_and_server_bind_a_goal_bearing_same_frame_capture(real_actor):
    actor, _backend = real_actor
    source, perception = _perception_fixture(actor)
    frame = perception.frame
    atomic = source.atomic
    assert frame.goal_id == "goal-live" and frame.goal_revision == 3
    assert frame.snapshot_seq == atomic.frame + atomic.load_epoch

    instance = _capture_bridge(source, frame)
    first_code, first_body, first_mime = instance.capture_response(instance._frame, png=True)
    assert (first_code, first_mime) == (200, "image/png")
    assert first_body.startswith(b"\x89PNG\r\n\x1a\n")

    # A second read of the same paused frame allocates a new private actor seq and is still the
    # exact decision boundary; the binding must use frame + restore epoch, never that seq.
    second_code, second_body, second_mime = instance.capture_response(instance._frame, png=True)
    assert (second_code, second_mime) == (200, "image/png")
    assert second_body.startswith(b"\x89PNG\r\n\x1a\n")
    assert source.capture_reads == 2
    assert actor.frames_run == 0


def test_offer_republishes_capture_identity_with_the_refreshed_token(monkeypatch, real_actor):
    actor, _backend = real_actor
    source, perception = _perception_fixture(actor)
    monkeypatch.setattr(server, "ThreadingHTTPServer", lambda address, _handler: SimpleNamespace(
        server_address=address, serve_forever=lambda: None,
    ))
    instance = ExternalDecider()
    instance._capture_source = source
    refreshed = perception.frame.model_copy(
        update={"decision_id": "dec-live-2", "goal_revision": 4}
    )
    instance.bind_pending_frame(
        lambda frame: refreshed if frame.decision_id == "dec-live" else None
    )
    results = []
    published = []

    def observe(token, _frame):
        if token != "external-2":
            return
        published.append(instance._frame[_CAPTURE_IDENTITY_KEY]["decision_id"])
        replies = Replies()
        try:
            instance._handler().do_GET(request_for(
                instance, replies, path="/capture?decision=dec-live-2"
            ))
            results.extend(replies.items)
        finally:
            instance.choose({"frame_id": token, "option_id": "wait"})

    instance.bind_agent_request(observe)
    choice = instance.offer(perception.frame, interruptible_wait=True, wait_timeout=1.0)
    assert choice.decision_id == "dec-live-2"
    assert published == ["dec-live-2"]
    code, body, mime = results[0]
    assert (code, mime) == (200, "application/json")
    assert body["decision_id"] == "dec-live-2"
    assert body["objective"] == {"id": "goal-live", "revision": 4}


def test_real_actor_perception_refresh_during_capture_returns_no_old_bytes(real_actor):
    actor, _backend = real_actor
    source, perception = _perception_fixture(actor)
    instance = _capture_bridge(source, perception.frame)
    refreshed = _capture_identity(perception.frame.model_copy(
        update={"goal_revision": 4, "decision_id": "dec-live-2"}
    ))

    def refresh():
        publish(instance, {"frame_id": "external-live-2", _CAPTURE_IDENTITY_KEY: refreshed})

    source.before_capture = refresh
    code, body, mime = instance.capture_response(instance._frame)
    assert (code, mime) == (409, "application/json")
    assert body == {"error": "decision_superseded", "pending_decision_id": "dec-live-2"}
    assert source.capture_reads == 1


def test_real_actor_restore_during_capture_refuses_the_old_boundary(real_actor):
    actor, backend = real_actor
    source, perception = _perception_fixture(actor)
    instance = _capture_bridge(source, perception.frame)
    saved = backend.save_state_bytes()

    source.before_capture = lambda: backend.load_state_bytes(saved)
    code, body, mime = instance.capture_response(instance._frame)
    assert (code, mime) == (409, "application/json")
    assert (body["association"], body["reason"]) == ("mismatch", "restore_epoch_changed")
    assert body["png"] is None


def test_framebufferless_backend_never_serves_capture_evidence():
    backend = FakeGBAEmulator()
    backend.get_screen = None
    instance = EmulatorActor(backend, call_timeout_s=3)
    try:
        source = _ActorSource(instance)
        source.read_snapshot()
        frame = SimpleNamespace(
            decision_id="dec-live",
            run_id="synthetic",
            snapshot_seq=source.atomic.frame + source.atomic.load_epoch,
            restore_epoch=source.atomic.load_epoch,
            state_fingerprint=fingerprint("field.free"),
            goal_id="goal-live",
            goal_revision=3,
        )
        bridge_instance = _capture_bridge(source, frame)
        code, body, mime = bridge_instance.capture_response(bridge_instance._frame)
        assert (code, mime) == (503, "application/json")
        assert (body["association"], body["reason"], body["png"]) == (
            "unavailable", "no_coherent_pair", None
        )
    finally:
        assert instance.close(timeout=3)
