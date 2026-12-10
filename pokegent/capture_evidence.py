"""Opt-in, read-only image evidence bound to one immutable decision identity (#619, slice B).

An external agent used to see two independent identities: ``GET /frame`` describes the legal
choices for one snapshot, while ``GET /screenshot`` serves whatever the last completed framebuffer
copy happened to be, and the demand-driven capture path can idle in between. That pair could show
pixels from a different state than the choices offered.

This module closes the gap without changing any default behavior. It is a *read-only identity and
capture seam*:

* :func:`capture_pair` takes one RAM snapshot and one framebuffer copy at the same actor read
  boundary (a single queued read on the emulator thread: no input, no frame advance, no second
  writer). A backend that cannot supply both is reported as unavailable, never given invented
  identity.
* :func:`bind_evidence` binds that pair, a decision identity and an opt-in typed RAM context into a
  :class:`CaptureEvidence` value: the image is bound to the decision only when the backend proves
  they come from the same frame and the same restore epoch.
* Nothing is written to disk, uploaded or persisted in run output. The PNG bytes stay in memory and
  are handed to the caller; ``CaptureEvidence.public()`` carries identity only.
"""

from __future__ import annotations

import hashlib
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Optional

from pokegent.emulator import PairedCapture

SCHEMA_VERSION = "capture-evidence/1"

#: Associations. Only ``match`` may be read as evidence for the bound decision.
MATCH = "match"
STALE = "stale"
MISMATCH = "mismatch"
UNAVAILABLE = "unavailable"

#: Freshness bound: an evidence record whose capture is older than this is not bound.
MAX_AGE_S = 2.0
#: Bounds on the served typed-RAM context (known/unknown facts, never raw RAM).
MAX_CONTEXT_FIELDS = 8
MAX_CONTEXT_VALUE = 96


@dataclass(frozen=True)
class Evidence:
    """One optional game-only image bound to one immutable decision identity.

    ``png`` is the bounded image (or ``None`` when the pair is not bound). ``public()`` is the
    JSON-safe form served to a local client: identity, freshness and a digest, never pixels.
    """

    association: str
    decision_id: str
    run_id: str
    snapshot_seq: int
    restore_epoch: Optional[int] = None
    state_fingerprint: str = ""
    reason: Optional[str] = None
    emulator_frame: Optional[int] = None
    #: The decision's objective as ``{"id", "revision"}``, or ``None`` when it has none.
    objective: Optional[dict[str, Any]] = None
    #: The objective the capture was proven to belong to, or ``None`` when the backend cannot state
    #: one. A capture proves no typed game fact, so an unknown is never filled in from the decision.
    proven_objective: Optional[dict[str, Any]] = None
    fresh: Optional[bool] = None
    max_age_s: float = MAX_AGE_S
    age_s: Optional[float] = None
    captured_at: Optional[float] = field(default=None, repr=False)
    _clock: Optional[Callable[[], float]] = field(default=None, repr=False, compare=False)
    context: Mapping[str, Any] = field(default_factory=dict)
    png: Optional[bytes] = field(default=None, repr=False)

    @property
    def schema(self) -> str:
        return SCHEMA_VERSION

    def usable(self) -> bool:
        """True while the bound pixels are still fresh."""
        if self.association != MATCH or not self.png:
            return False
        age = self._age()
        return age is not None and 0.0 <= age <= self.max_age_s

    def _age(self) -> Optional[float]:
        if self.captured_at is None:
            return None
        tick = time.monotonic if self._clock is None else self._clock
        try:
            age = float(tick()) - float(self.captured_at)
        except Exception:
            return None
        return age if math.isfinite(age) else None

    def png_sha256(self) -> Optional[str]:
        return hashlib.sha256(self.png).hexdigest() if self.usable() and self.png else None

    def public(self) -> dict[str, Any]:
        """JSON-safe identity: no pixels, no raw RAM, bounded size."""
        evidence = self.at_serving_time()
        return {
            "schema": SCHEMA_VERSION,
            "association": evidence.association,
            "reason": evidence.reason,
            "decision_id": self.decision_id,
            "run_id": self.run_id,
            "snapshot_seq": self.snapshot_seq,
            "restore_epoch": self.restore_epoch,
            "state_fingerprint": self.state_fingerprint,
            "objective": self.objective,
            "proven_objective": self.proven_objective,
            "emulator_frame": self.emulator_frame,
            "fresh": evidence.fresh,
            "max_age_s": self.max_age_s,
            "age_s": evidence.age_s,
            "context": dict(self.context),
            "png": _image_summary(evidence.png) if evidence.association == MATCH else None,
        }

    def at_serving_time(self) -> "Evidence":
        """Update age and drop expired pixels using the original capture timestamp."""
        if self.association != MATCH:
            return self
        age = self._age()
        if age is None or not 0.0 <= age <= self.max_age_s:
            return replace(
                self, association=STALE, reason="capture_too_old", fresh=False,
                age_s=None if age is None else round(age, 3), png=None,
            )
        if not self.png:
            return replace(self, association=UNAVAILABLE, reason="encode_failed",
                           fresh=False, png=None)
        return replace(self, fresh=True, age_s=round(age, 3))

    def png_at(self, scale: int = 1) -> Optional[bytes]:
        """The bound image enlarged by nearest neighbour, or ``None`` when it is not bound.

        Only a bound record (``usable()``) ever produces pixels; the bytes stay in memory and no
        disk write, upload or default payload is involved.
        """
        evidence = self.scaled(scale)
        return evidence.png if evidence.association == MATCH else None

    def scaled(self, scale: int) -> "Evidence":
        """Enlarge a current image, or return a refusal without pixels."""
        evidence = self.at_serving_time()
        if evidence.association != MATCH or scale == 1:
            return evidence
        image = encode_png(evidence.png, scale)
        evidence = evidence.at_serving_time()
        if evidence.association != MATCH:
            return evidence
        if image is None:
            return replace(evidence, association=UNAVAILABLE, reason="encode_failed",
                           fresh=False, png=None)
        return replace(evidence, png=image)


class CaptureUnavailable(ValueError):
    """The requested capture or binding cannot be served (invalid argument)."""


def _as_objective(objective: Optional[tuple[str, int]]) -> Optional[dict[str, Any]]:
    return None if objective is None else {"id": objective[0], "revision": objective[1]}


def _image_summary(png: Optional[bytes]) -> Optional[dict[str, Any]]:
    """A bounded description of the bound image: hash, length and header size, never the bytes."""
    if not png:
        return None
    summary: dict[str, Any] = {"sha256": hashlib.sha256(png).hexdigest(), "bytes": len(png)}
    size = _png_size(png)
    summary.update(size or {})
    return summary


def _png_size(png: Optional[bytes]) -> Optional[dict[str, int]]:
    """``{"width", "height"}`` read from a PNG header without decoding; ``None`` on doubt."""
    header = b"\x89PNG\r\n\x1a\n"
    if not png or not png.startswith(header) or len(png) < len(header) + 25:
        return None
    import struct

    # The first chunk is IHDR: 4 bytes of big-endian length (always 13), the type at 12..15,
    # then width and height as two big-endian uint32s at 16..23. Bytes 8..11 are the chunk
    # length, not the type.
    length, kind = struct.unpack(">I4s", png[len(header) : len(header) + 8])
    if length != 13 or kind != b"IHDR":
        return None
    width, height = struct.unpack(">II", png[16:24])
    if not 0 < width <= 4096 or not 0 < height <= 4096:
        return None
    return {"width": width, "height": height}


def _bounded_context(snapshot: Any) -> dict[str, Any]:
    """Known/unknown typed RAM facts for one snapshot: proven values or ``"unknown"``, never a
    guess and never raw RAM."""
    state_hash = getattr(snapshot, "state_hash", None)
    known = bool(getattr(getattr(snapshot, "health", None), "valid", False))
    frame = getattr(snapshot, "emulator_frame", None)
    context: dict[str, Any] = {
        "ram": "known" if known else "unknown",
        "state_hash": state_hash if isinstance(state_hash, str) and state_hash else "unknown",
        "emulator_frame": frame if type(frame) is int else "unknown",
    }
    for key, value in list(context.items())[:MAX_CONTEXT_FIELDS]:
        if isinstance(value, str) and len(value) > MAX_CONTEXT_VALUE:
            context[key] = value[:MAX_CONTEXT_VALUE]
    return context


def capture_pair(source: Any) -> Optional[PairedCapture]:
    """One coherent snapshot/framebuffer pair from the existing read-only source, or ``None``.

    ``source`` is a read-only actor view (``reader()``); only its ``paired_read_screen`` seam is
    called, so this never touches a backend, another thread's data or a writer. A source without
    that seam is an unsupported backend and yields ``None``, as does a backend whose two halves did
    not come from one instant. Freshness is decided by :func:`bind_evidence`, not here.
    """
    read = getattr(source, "paired_read_screen", None)
    if not callable(read):
        return None
    try:
        pair = read()
    except Exception:
        return None  # an interrupted, failing or unsupported capture: unavailable, never invented
    if not isinstance(pair, PairedCapture):
        return None
    if (
        pair.screen.frame != pair.snapshot.frame
        or pair.screen.load_epoch != pair.snapshot.load_epoch
    ):
        return None  # torn pair: two instants, so no identity
    return pair


def encode_png(image: Any, scale: int = 1) -> Optional[bytes]:
    """One bounded nearest-neighbour PNG of an in-memory image, or ``None`` when it cannot be.

    ``scale`` is a nearest-neighbour factor for 1..4 (nothing is smoothed or resampled into new
    pixels) and is applied to a PIL image or to already-encoded PNG bytes.
    """
    if image is None:
        return None
    if type(scale) is not int or not 1 <= scale <= 4:
        raise CaptureUnavailable("scale must be an integer from 1 to 4")
    try:
        import io

        from PIL import Image
    except Exception:  # pragma: no cover - Pillow is a declared dependency
        return None
    try:
        if isinstance(image, (bytes, bytearray)):
            with Image.open(io.BytesIO(bytes(image))) as opened:
                image = opened.convert("RGB")
        width, height = image.size
        if not width or not height:
            return None
        if scale > 1:
            image = image.resize((width * scale, height * scale), Image.NEAREST)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", compress_level=1)
        return buffer.getvalue()
    except Exception:
        return None


def bind_evidence(
    pair: Optional[PairedCapture],
    *,
    decision_id: str,
    run_id: str = "",
    snapshot_seq: int,
    restore_epoch: Optional[int] = None,
    state_fingerprint: str = "",
    objective: Optional[tuple[str, int]] = None,
    proven_objective: Optional[tuple[str, int]] = None,
    clock: Optional[Callable[[], float]] = None,
    max_age_s: float = MAX_AGE_S,
) -> Evidence:
    """Bind one captured pair to one decision identity, or explain why it is not bound.

    The image is bound only when the backend proves it belongs to this decision: the capture's
    proven live boundary (emulator frame plus restore epoch, which is what a decision's snapshot
    sequence names) is the decision's, a capture no older than ``max_age_s``, and an encodable
    image. The actor's private read counter is deliberately not part of that comparison: every
    read, including a second read of the same paused frame, allocates a new one.
    Otherwise the record says which fact is missing (``mismatch``/``stale``/``unavailable``) and
    carries no pixels. A decision whose own identity is unknown is refused rather than guessed.

    ``objective`` names the decision's objective and ``proven_objective`` the one the capture was
    proven to belong to. When both are known they must agree, so a decision re-scoped after the
    capture cannot inherit its image; when the proven one is unknown the record says so.
    """
    if not (isinstance(decision_id, str) and decision_id.strip()):
        raise CaptureUnavailable("decision_id must be a non-empty string")
    if type(snapshot_seq) is not int:
        raise CaptureUnavailable("snapshot_seq must be a plain int")
    if type(max_age_s) is not float or max_age_s < 0:
        raise CaptureUnavailable("max_age_s must be a non-negative float")
    for name, value in (("objective", objective), ("proven_objective", proven_objective)):
        if value is None:
            continue
        goal, revision = value
        if not (isinstance(goal, str) and goal.strip()) or type(revision) is not int:
            raise CaptureUnavailable(f"{name} must be a (non-empty id, int revision) pair")
    base: dict[str, Any] = {
        "decision_id": decision_id,
        "run_id": run_id if isinstance(run_id, str) else "",
        "snapshot_seq": snapshot_seq,
        "state_fingerprint": state_fingerprint if isinstance(state_fingerprint, str) else "",
        "objective": _as_objective(objective),
        "proven_objective": _as_objective(proven_objective),
        "max_age_s": max_age_s,
        "_clock": clock,
    }
    if type(restore_epoch) is not int or restore_epoch < 0:
        return Evidence(association=MISMATCH, reason="unknown_restore_epoch", fresh=False, **base)
    if pair is None:
        return Evidence(association=UNAVAILABLE, reason="no_coherent_pair", **base)
    epoch = pair.screen.load_epoch
    if restore_epoch != epoch:
        return Evidence(
            association=MISMATCH, reason="restore_epoch_changed", restore_epoch=epoch, **base
        )
    # A decision's snapshot sequence is its live boundary: emulator frame plus restore epoch.
    # ``pair.snapshot.seq`` is the actor's private allocation order and changes on every read,
    # even when a paused actor is read twice at the same boundary. Comparing it would reject a
    # real same-frame pairing and force callers to relabel a new read with an old sequence.
    if (
        pair.snapshot.frame != pair.screen.frame
        or pair.snapshot.load_epoch != epoch
        or pair.snapshot.frame + pair.snapshot.load_epoch != snapshot_seq
    ):
        return Evidence(
            association=MISMATCH, reason="snapshot_changed", restore_epoch=epoch, **base
        )
    if objective is not None and proven_objective != objective:
        return Evidence(
            association=MISMATCH,
            reason="objective_changed",
            restore_epoch=epoch,
            **base,
        )
    png = encode_png(pair.screen.image)
    if png is None:
        return Evidence(
            association=UNAVAILABLE,
            reason="encode_failed",
            restore_epoch=epoch,
            emulator_frame=pair.screen.frame,
            **base,
        )
    return Evidence(
        association=MATCH,
        restore_epoch=epoch,
        emulator_frame=pair.screen.frame,
        context=_bounded_context(pair.snapshot),
        captured_at=pair.snapshot.taken_at,
        png=png,
        **base,
    ).at_serving_time()


__all__ = [
    "MATCH",
    "MISMATCH",
    "STALE",
    "UNAVAILABLE",
    "CaptureUnavailable",
    "Evidence",
    "SCHEMA_VERSION",
    "bind_evidence",
    "capture_pair",
    "encode_png",
]
