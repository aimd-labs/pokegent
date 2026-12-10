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

#: Refusal reasons. ``REASONS`` is the set a record schema may ever carry.
REASON_SUPERSEDED = "decision_superseded"
REASON_UNKNOWN_RESTORE_EPOCH = "unknown_restore_epoch"
REASON_RESTORE_EPOCH_CHANGED = "restore_epoch_changed"
REASON_OBJECTIVE_CHANGED = "objective_changed"
REASON_SNAPSHOT_CHANGED = "snapshot_changed"
REASON_CAPTURE_TOO_OLD = "capture_too_old"
REASON_NO_COHERENT_PAIR = "no_coherent_pair"
REASON_ENCODE_FAILED = "encode_failed"
REASONS = frozenset(
    {
        REASON_SUPERSEDED,
        REASON_UNKNOWN_RESTORE_EPOCH,
        REASON_RESTORE_EPOCH_CHANGED,
        REASON_OBJECTIVE_CHANGED,
        REASON_SNAPSHOT_CHANGED,
        REASON_CAPTURE_TOO_OLD,
        REASON_NO_COHERENT_PAIR,
        REASON_ENCODE_FAILED,
    }
)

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
    #: The capture boundary's monotonic timestamp. ``usable()`` re-evaluates age against it at
    #: serving time; a frozen ``fresh`` flag alone must never keep an old image usable.
    captured_at: Optional[float] = field(default=None, repr=False)
    context: Mapping[str, Any] = field(default_factory=dict)
    png: Optional[bytes] = field(default=None, repr=False)

    @property
    def schema(self) -> str:
        return SCHEMA_VERSION

    def usable(self) -> bool:
        """True only when this record may be used as evidence *now*.

        Freshness is an age property, not a fact frozen at bind time: a cached record can become
        stale while it waits to be served. Unknown or negative age fails closed.
        """
        if self.association != MATCH or self.fresh is not True or not self.png:
            return False
        if self.captured_at is None:
            return False
        try:
            age = time.monotonic() - float(self.captured_at)
        except Exception:
            return False
        return 0.0 <= age <= self.max_age_s

    def png_sha256(self) -> Optional[str]:
        return None if not self.png else hashlib.sha256(self.png).hexdigest()

    @property
    def served(self) -> bool:
        """True only while this record is still servable: a ``match`` that is ``usable()`` now.

        A refusal never advertises availability, and a record whose age has passed ``max_age_s``
        stops being advertised the moment it expires, even though ``fresh`` was frozen ``True``
        when it was bound.
        """
        return self.association == MATCH and self.usable()

    def status(self) -> str:
        """The serving-time verdict: ``"served"`` or the association of the refusal.

        Status is recomputed from the capture boundary on every call, so a response can never
        report a state that is not true at the instant it is written.
        """
        return "served" if self.served else self.association

    def refusal(self, reason: Optional[str] = None) -> "Evidence":
        """The same record demoted to a no-pixels refusal that states why it is not served now.

        ``association``/``reason`` become the serving-time verdict and the image summary is
        dropped, so no later reader can infer a bound image from a refused record.
        """
        if reason is not None and reason not in REASONS:
            raise CaptureUnavailable(f"unknown evidence refusal reason: {reason!r}")
        if self.association != MATCH:
            # A refusal keeps the association it was bound with; only its reason is restated.
            return replace(self, reason=reason if reason is not None else self.reason)
        return replace(
            self,
            association=STALE,
            reason=reason if reason is not None else self.reason,
            fresh=False,
            png=None,
        )

    def public(self) -> dict[str, Any]:
        """JSON-safe identity: no pixels, no raw RAM, bounded size.

        The image summary is advertised only for a record that is ``usable()`` at this instant, so
        a refused or expired record never claims an available image. Identity, ``fresh`` and the
        age numbers describe the capture boundary; ``association``/``reason`` keep saying which
        fact made the record unusable, and ``status`` is the serving-time verdict.
        """
        usable = self.usable()
        bound = self.association == MATCH
        # A record that was a match but has expired is reported as no longer fresh: the frozen
        # bind-time flag must never outlive the age bound.
        fresh = True if usable else (False if self.fresh is None or bound else self.fresh)
        return {
            "schema": SCHEMA_VERSION,
            "association": self.association,
            "reason": self.reason,
            "decision_id": self.decision_id,
            "run_id": self.run_id,
            "snapshot_seq": self.snapshot_seq,
            "restore_epoch": self.restore_epoch,
            "state_fingerprint": self.state_fingerprint,
            "objective": self.objective,
            "proven_objective": self.proven_objective,
            "emulator_frame": self.emulator_frame,
            "status": "served" if usable else self.association,
            "fresh": fresh,
            "max_age_s": self.max_age_s,
            "age_s": self.age_s,
            "context": dict(self.context),
            "png": _image_summary(self.png) if usable else None,
        }

    def png_at(self, scale: int = 1) -> Optional[bytes]:
        """The bound image enlarged by nearest neighbour, or ``None`` when it is not bound.

        Only a bound record (``usable()``) ever produces pixels; the bytes stay in memory and no
        disk write, upload or default payload is involved.
        """
        if not self.usable():
            return None
        return self.png if scale == 1 else encode_png(self.png, scale)

    def scaled(self, scale: int) -> "Evidence":
        """A copy of this record with its image enlarged by nearest neighbour.

        Only a usable record produces pixels, and a bound record whose enlargement fails is a
        refusal (``encode_failed``, no pixels) -- never the original-size image under a request
        that asked for a scale. Unbound records are returned unchanged.
        """
        image = self.png_at(scale)
        if image is None:
            if self.usable():
                # The record was usable and the enlargement could not be produced: the refusal
                # states ``encode_failed`` even when the bind-time reason was empty.
                return self.refusal(REASON_ENCODE_FAILED)
            return self
        return replace(self, png=image)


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
    if not png or not png.startswith(header) or len(png) < len(header) + 16:
        return None
    # PNG: signature (8), IHDR chunk length (4), chunk type "IHDR" (4), width (4), height (4).
    chunk = len(header)
    if png[chunk + 4 : chunk + 8] != b"IHDR":
        return None
    try:
        import struct

        width, height = struct.unpack(">II", png[chunk + 8 : chunk + 16])
    except Exception:
        return None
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

    The image is bound only when the backend proves it belongs to this decision: the same frame and
    restore epoch as the decision, a capture no older than ``max_age_s``, and an encodable image.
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
    tick = time.monotonic if clock is None else clock
    base: dict[str, Any] = {
        "decision_id": decision_id,
        "run_id": run_id if isinstance(run_id, str) else "",
        "snapshot_seq": snapshot_seq,
        "state_fingerprint": state_fingerprint if isinstance(state_fingerprint, str) else "",
        "objective": _as_objective(objective),
        "proven_objective": _as_objective(proven_objective),
        "max_age_s": max_age_s,
    }
    if pair is None:
        return Evidence(
            association=UNAVAILABLE, reason=REASON_NO_COHERENT_PAIR, **base
        )
    epoch = pair.screen.load_epoch
    if restore_epoch is None:
        # The bound observation never stated which savestate restore its snapshot belongs to.
        # ``frame + epoch`` sums collide across restores in that case, so no image may be bound.
        return Evidence(
            association=MISMATCH,
            reason=REASON_UNKNOWN_RESTORE_EPOCH,
            restore_epoch=epoch,
            **base,
        )
    if restore_epoch != epoch:
        return Evidence(
            association=MISMATCH,
            reason=REASON_RESTORE_EPOCH_CHANGED,
            restore_epoch=epoch,
            **base,
        )
    if objective is not None and proven_objective != objective:
        return Evidence(
            association=MISMATCH,
            reason=REASON_OBJECTIVE_CHANGED,
            restore_epoch=epoch,
            **base,
        )
    # The decision's own snapshot sequence must be the one the capture proves. The canonical
    # gen3 sequence is ``emulator frame + restore epoch`` (not the snapshot's own ``seq`` field,
    # which is a reader convention); both halves of the pair must state the same boundary.
    if (
        pair.snapshot.frame != pair.screen.frame
        or pair.snapshot.load_epoch != pair.screen.load_epoch
        or pair.snapshot.frame + pair.snapshot.load_epoch != snapshot_seq
    ):
        return Evidence(
            association=MISMATCH, reason=REASON_SNAPSHOT_CHANGED, restore_epoch=epoch, **base
        )
    png = encode_png(pair.screen.image)
    if png is None:
        return Evidence(
            association=UNAVAILABLE,
            reason=REASON_ENCODE_FAILED,
            restore_epoch=epoch,
            emulator_frame=pair.screen.frame,
            **base,
        )
    try:
        age = float(tick()) - float(pair.snapshot.taken_at)
    except Exception:
        age = None
    fresh = None if age is None else 0.0 <= age <= max_age_s
    if fresh is False:
        return Evidence(
            association=STALE,
            reason=REASON_CAPTURE_TOO_OLD,
            restore_epoch=epoch,
            emulator_frame=pair.screen.frame,
            fresh=fresh,
            **base,
        )
    return Evidence(
        association=MATCH,
        restore_epoch=epoch,
        emulator_frame=pair.screen.frame,
        fresh=fresh,
        context=_bounded_context(pair.snapshot),
        age_s=None if age is None else round(age, 3),
        captured_at=pair.snapshot.taken_at,
        png=png,
        **base,
    )


__all__ = [
    "MATCH",
    "MISMATCH",
    "REASONS",
    "REASON_CAPTURE_TOO_OLD",
    "REASON_ENCODE_FAILED",
    "REASON_NO_COHERENT_PAIR",
    "REASON_OBJECTIVE_CHANGED",
    "REASON_RESTORE_EPOCH_CHANGED",
    "REASON_SNAPSHOT_CHANGED",
    "REASON_SUPERSEDED",
    "REASON_UNKNOWN_RESTORE_EPOCH",
    "STALE",
    "UNAVAILABLE",
    "CaptureUnavailable",
    "Evidence",
    "SCHEMA_VERSION",
    "bind_evidence",
    "capture_pair",
    "encode_png",
]
