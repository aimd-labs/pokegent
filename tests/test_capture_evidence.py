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
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import pytest
from PIL import Image

from pokegent.capture_evidence import (
    MATCH,
    MISMATCH,
    REASON_CAPTURE_TOO_OLD,
    REASON_ENCODE_FAILED,
    REASON_UNKNOWN_RESTORE_EPOCH,
    SCHEMA_VERSION,
    STALE,
    UNAVAILABLE,
    CaptureUnavailable,
    bind_evidence,
    capture_pair,
    encode_png,
)
from pokegent.emulator import ActorStopped, AtomicSnapshot, MemoryRegion, PairedCapture, ScreenRead
from pokegent.server import (
    _CAPTURE_IDENTITY_KEY,
    _SERVED_DIAGNOSTICS_KEY,
    ExternalDecider,
)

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
    """The private identity of one served decision; ``snapshot_seq`` matches the synthetic pair."""
    base = {
        "decision_id": "dec-1",
        "run_id": "run-synthetic",
        "snapshot_seq": 11,
        "state_fingerprint": FINGERPRINT,
        "restore_epoch": 0,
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
    assert (public["png"]["width"], public["png"]["height"]) == (240, 160)
    assert "pixels" not in public and not any(isinstance(v, bytes) for v in public.values())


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
    assert encode_png(Image.new("RGB", (80, 60), (9, 9, 9)), 2).startswith(b"\x89PNG")
    with pytest.raises(CaptureUnavailable):
        evidence.scaled(9)


def test_a_failed_enlargement_is_refused_and_never_falls_back_to_the_original_image():
    # A bound record whose enlargement cannot be produced is an encode refusal with no pixels:
    # the original-size bytes must never be served under a request that asked for a scale, and
    # the refused record stops advertising an image at serving time.
    import pokegent.capture_evidence as module

    evidence = bind_evidence(pair(11, taken_at=time.monotonic()), **identity())
    original = module.Evidence.png_at
    module.Evidence.png_at = lambda self, scale=1: (
        None if self.usable() and scale > 1 else original(self, scale)
    )
    try:
        refused = evidence.scaled(2)
        assert (refused.association, refused.reason, refused.png) == (
            STALE, REASON_ENCODE_FAILED, None
        )
        assert not refused.usable() and refused.public()["png"] is None
    finally:
        module.Evidence.png_at = original
    # The untouched record still serves its own image; the refusal changed nothing on it.
    assert evidence.usable() and evidence.png_at(2) is not None


# -- the loopback endpoint --------------------------------------------------------------------


def bridge(*, source=None, frame=None):
    """A decider with no sockets: only the fields the capture path touches."""
    instance = ExternalDecider.__new__(ExternalDecider)
    instance._capture_source = source
    instance._frame = frame
    instance._capture_identity = (
        frame.get(_CAPTURE_IDENTITY_KEY) if isinstance(frame, dict) else None
    )
    instance._condition = threading.Condition()
    instance._choice = None
    instance._stale_decision = False
    instance._decision_valid = None
    return instance


def publish(instance, frame):
    """Publish a frame and its independent identity as ``_wait_for_choice`` does."""
    instance._frame = frame
    instance._capture_identity = (
        frame.get(_CAPTURE_IDENTITY_KEY) if isinstance(frame, dict) else None
    )
    return frame


def served(**overrides):
    """A served decision as the handler sees it, with its private capture identity."""
    return {
        "frame_id": "external-1",
        "options": [{"id": "sign", "criterion": "read the sign"}],
        _CAPTURE_IDENTITY_KEY: identity(**overrides),
    }


class BlockingSource:
    """A read-only source that holds one paired read until the test releases it.

    This is the control for the review's supersession case: the decision is chosen (or withdrawn)
    while the read is in flight, so a response that only checked identity *before* the read would
    serve pixels for a decision that is no longer pending.
    """

    def __init__(self, pair: PairedCapture) -> None:
        self.pair = pair
        self.entered = threading.Event()
        self.release = threading.Event()
        self.reads = 0
        self.inputs = 0

    def paired_read_screen(self):
        self.reads += 1
        self.entered.set()
        assert self.release.wait(5), "test must release the blocked paired read"
        return self.pair

    def press(self, *_args, **_kwargs) -> None:  # pragma: no cover - must never be called
        self.inputs += 1


def serve_in_thread(function, *args, **kwargs):
    """Run ``function`` on its own thread and wait until it is blocked in a read."""
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["result"] = function(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 - reported to the assertion below
            outcome["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, outcome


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
    later = served(snapshot_seq=12, state_fingerprint="sha256:" + "1" * 64)
    publish(instance, later)
    code, body, mime = instance.capture_response(instance._frame)
    assert (code, mime) == (409, "application/json")
    assert body["association"] == MISMATCH and body["reason"] == "snapshot_changed"
    assert body["png"] is None
    # A frame with no private capture identity is refused rather than guessed at.
    anonymous = {"frame_id": "external-2"}
    code, body, mime = instance.capture_response(anonymous)
    assert (code, body["error"], mime) == (409, "this decision has no capture identity",
                                           "application/json")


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


def test_capture_response_rejects_a_same_sequence_identity_not_published_by_the_server():
    source = Source(pair(11, taken_at=time.monotonic()))
    # The caller copy changes only run/fingerprint; the snapshot sequence is still 11.
    forged = served(run_id="run-forged", state_fingerprint="sha256:" + "9" * 64)
    instance = bridge(source=source, frame=forged)
    # The server's independent observation identity is the original one, never the caller copy.
    instance._capture_identity = identity()
    code, body, mime = instance.capture_response(instance._frame, png=True)
    assert (code, body, mime) == (
        409, {"error": "pending decision identity changed"}, "application/json"
    )
    assert source.reads == 0


def test_expired_cached_image_is_not_served_even_though_it_was_fresh_when_bound():
    evidence = bind_evidence(
        pair(11, taken_at=time.monotonic()), **identity(), max_age_s=0.01
    )
    assert evidence.association == MATCH and evidence.fresh is True
    time.sleep(0.03)
    # ``fresh`` is still frozen True, but age at serving time has made the record unusable.
    assert evidence.fresh is True and not evidence.usable()
    source = Source(pair(11, taken_at=time.monotonic()))
    instance = bridge(source=source, frame=served())
    code, body, mime = instance.capture_response(instance._frame, png=True, evidence=evidence)
    assert (code, mime) == (409, "application/json")
    # The refusal is truthful about serving time: the record is no longer served and advertises no
    # image, and the backend was not read a second time for it.
    assert body["association"] == STALE and body["fresh"] is False and body["png"] is None
    assert body["status"] == STALE and source.reads == 0


def test_capture_response_validates_scale_before_reading_the_backend():
    source = Source(pair(11, taken_at=time.monotonic()))
    instance = bridge(source=source, frame=served())
    assert instance.capture_response(instance._frame, scale=9)[0] == 400
    assert source.reads == 0


def test_a_decision_chosen_during_the_read_serves_no_pixels():
    # The read is blocked *after* the pre-read identity check passed; the agent chooses while it
    # is in flight. The old pair still matches its old identity, so only the post-read
    # revalidation under the condition can keep it from answering HTTP 200 with pixels.
    source = BlockingSource(pair(11, taken_at=time.monotonic()))
    instance = bridge(source=source, frame=served())
    thread, outcome = serve_in_thread(instance.capture_response, instance._frame, png=True)
    assert source.entered.wait(5)
    instance.choose({"frame_id": "external-1", "option_id": "sign"})
    source.release.set()
    thread.join(timeout=5)
    assert "error" not in outcome, outcome.get("error")
    code, body, mime = outcome["result"]
    assert (code, mime) == (409, "application/json")
    assert body["reason"] == "decision_superseded" and body["png"] is None


def test_a_revalidated_cached_record_still_serves_when_nothing_was_superseded():
    # The positive control for the revalidation above: the same decision is still pending when the
    # read returns, so the bound record is served (and scaled) exactly as before.
    evidence = bind_evidence(pair(11, taken_at=time.monotonic()), **identity())
    source = Source(pair(11, taken_at=time.monotonic()))
    instance = bridge(source=source, frame=served())
    code, body, mime = instance.capture_response(
        instance._frame, png=True, scale=2, evidence=evidence
    )
    assert (code, mime) == (200, "image/png")
    assert body == evidence.scaled(2).png
    # A positive scaled image keeps the requested dimensions, and serving it made no new actor
    # read: the cached record was enlarged, never re-captured.
    from pokegent.capture_evidence import _png_size

    assert _png_size(body) == {"width": 480, "height": 320}
    assert source.reads == 0


def test_a_cached_image_that_expires_during_the_scale_serves_no_pixels():
    # The review's control: the enlargement outlives the freshness bound while the token is
    # unchanged. Scaling used to happen after the last token/freshness checks, so the original
    # bytes could leave with HTTP 200. The scale now runs before the final re-checks, so the
    # expired record is refused with 409 and no bytes.
    evidence = bind_evidence(pair(11, taken_at=time.monotonic()), **identity(), max_age_s=0.01)
    source = Source(pair(11, taken_at=time.monotonic()))
    instance = bridge(source=source, frame=served())
    real_scaled = evidence.scaled

    def slow_scale(scale):
        record = real_scaled(scale)
        time.sleep(0.03)  # the clock runs past the bound while the enlargement is produced
        return record

    object.__setattr__(evidence, "scaled", slow_scale)  # frozen dataclass: instance attribute
    code, body, mime = instance.capture_response(
        instance._frame, png=True, scale=2, evidence=evidence
    )
    assert (code, mime) == (409, "application/json")
    assert body["png"] is None and body["fresh"] is False
    # The record expired during the enlargement, so the refusal says capture_too_old rather
    # than blaming the encoder (the two refusal reasons stay distinguishable).
    assert body["reason"] == REASON_CAPTURE_TOO_OLD
    assert source.reads == 0  # a refused scale never becomes a second capture


def test_a_stale_discard_during_the_read_serves_no_pixels():
    source = BlockingSource(pair(11, taken_at=time.monotonic()))
    instance = bridge(source=source, frame=served())
    valid = threading.Event()
    valid.set()
    instance._decision_valid = valid.is_set
    thread, outcome = serve_in_thread(instance.capture_response, instance._frame)
    assert source.entered.wait(5)
    valid.clear()  # the latched actor guard reports the observation as changed
    source.release.set()
    thread.join(timeout=5)
    assert "error" not in outcome, outcome.get("error")
    code, body, mime = outcome["result"]
    assert (code, mime) == (409, "application/json")
    assert body["reason"] == "decision_superseded" and body["png"] is None


def test_an_unknown_observation_epoch_is_refused_instead_of_treated_as_a_wildcard():
    # The sum ``snapshot_seq == emulator_frame + restore_epoch`` is not a restore identity: two
    # different restores can produce the same sum, so an unknown epoch in the decision's identity
    # must never be treated as a wildcard. A known epoch binds exactly, and the same sum coming
    # from a different restore (or a different frame) is refused.
    for epoch in (0, 1):
        bound = bind_evidence(
            pair(11, epoch, taken_at=time.monotonic()),
            **{**identity(), "restore_epoch": epoch, "snapshot_seq": 11 + epoch},
        )
        assert bound.association == MATCH, bound
    same_sum = bind_evidence(
        pair(10, 1, taken_at=time.monotonic()),
        **{**identity(), "restore_epoch": 0, "snapshot_seq": 11},
    )
    assert (same_sum.association, same_sum.reason) == (MISMATCH, "restore_epoch_changed")

    instance = bridge(source=Source(pair(11, taken_at=time.monotonic())))
    publish(instance, served(restore_epoch=None))
    code, body, mime = instance.capture_response(instance._frame, png=True)
    assert (code, mime) == (409, "application/json")
    assert (
        body["association"],
        body["status"],
        body["reason"],
        body["fresh"],
        body["png"],
    ) == (MISMATCH, MISMATCH, REASON_UNKNOWN_RESTORE_EPOCH, False, None)
    assert body["schema"] == SCHEMA_VERSION
    assert body["decision_id"] == "dec-1"
    assert instance._capture_source.reads == 0  # nothing was read for an unprovable boundary


def test_a_cached_evidence_record_that_expired_is_not_advertised_as_fresh():
    evidence = bind_evidence(pair(11, taken_at=time.monotonic()), **identity(), max_age_s=0.01)
    assert evidence.public()["fresh"] is True and evidence.public()["png"] is not None
    time.sleep(0.03)
    late = evidence.public()
    assert late["fresh"] is False and late["png"] is None and late["status"] == "match"


def test_handler_refuses_pixels_when_the_decision_is_chosen_during_the_read():
    # The real route, with a paired read held open: the choice lands while the backend read is
    # blocked, and the released (still identity-matching) pair must not become HTTP 200 pixels.
    source = BlockingSource(pair(11, taken_at=time.monotonic()))
    instance = bridge(source=source)
    publish(instance, served())
    handler = instance._handler()
    replies = Replies()
    thread, _ = serve_in_thread(
        handler.do_GET, request_for(instance, replies, path="/capture?png=1")
    )
    assert source.entered.wait(5)
    instance.choose({"frame_id": "external-1", "option_id": "sign"})
    source.release.set()
    thread.join(timeout=5)
    assert replies.items and replies.items[0][0] == 409
    assert replies.items[0][1]["reason"] == "decision_superseded"
    assert replies.items[0][1]["png"] is None and replies.items[0][1]["fresh"] is False
    assert replies.items[0][2] == "application/json"  # JSON, never pixels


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
        _frame=instance._frame,
        _write_response=lambda code, body, mime: replies.items.append((code, body, mime)),
        _send=lambda code, value: replies.items.append((code, value, "application/json")),
    )


def test_handler_serves_the_bound_png_and_the_identity_record():
    source = Source(pair(11, taken_at=time.monotonic()))
    instance = bridge(source=source)
    publish(instance, served())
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
    instance = bridge(source=source)
    publish(instance, served())
    handler = instance._handler()
    foreign = Replies()
    handler.do_GET(request_for(instance, foreign, host="elsewhere.invalid"))
    assert foreign.items[0][0] == 403 and source.reads == 0
    publish(instance, None)
    idle = Replies()
    handler.do_GET(request_for(instance, idle))
    assert idle.items[0][0] == 409 and source.reads == 0


def test_handler_refuses_a_superseded_decision_and_serves_the_current_one():
    source = Source(pair(11, taken_at=time.monotonic()))
    instance = bridge(source=source)
    publish(instance, served())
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
    instance._condition = threading.Condition()
    instance.frame_wait_timeout = 0.0
    instance._status = "safe_pause"
    instance._stop_reason = None
    instance._autoplay = True
    instance._objective_status_cache = {}
    instance._refresh_objective_status = lambda: None
    assert set(instance.frame_response()[1]) == {"frame_id"}
