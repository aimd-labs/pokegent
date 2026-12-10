"""Bounded, optional visual diagnosis for escalated agent handoffs (#620).

A :class:`~pokegent.server.ExternalDecider` may attach one diagnosis request to an escalated
handoff frame. The connected agent may answer it through ``POST /diagnose`` with bounded
``scene``/``object``/``dialog``/``menu`` claims, an abstention, or a follow-up request
(reobserve / replan / name a missing semantic action).

The diagnosis is **advisory only**. It never authorizes a choice, never changes option legality,
never writes RAM or game state, and never creates an action id. The agent still chooses from the
frame through the normal handoff path. Every claim is recorded with its evidence association and
an unverified semantic status; a matching image proves which image was inspected, never that a
claim about it is true. An answer whose client-observed image digest is absent, stale,
mismatched, or wrong is refused.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from typing import Any, Optional

from pokegent.capture_evidence import MATCH
from pokegent.options.models import DecisionFrame

logger = logging.getLogger(__name__)

#: Schema versions for the request, answer, and image-evidence sub-object.
SCHEMA_REQUEST = "visual_diagnosis_request/1"
SCHEMA_ADVISORY = "visual_diagnosis/1"
SCHEMA_IMAGE_EVIDENCE = "image_evidence/1"

#: Decision-trigger vocabulary. Only these bounded conditions may request a diagnosis.
TRIGGERS = frozenset({
    "unknown_scene",
    "absent_expected_options",
    "bounded_no_progress",
    "surprising_outcome",
    "disagreement",
    "explicit_request",
})

#: Advisory claim kinds. Each is a bounded label, never an executable action.
CLAIM_KINDS = frozenset({"scene", "object", "dialog", "menu"})

#: Follow-up kinds the agent may request. None of these changes the offered action set.
FOLLOW_UPS = frozenset({"reobserve", "replan", "missing_action"})

#: Claim verification vocabulary. A bound image proves only evidence association, so this slice
#: never marks a semantic claim as corroborated.
STATUSES = frozenset({"unverified"})

#: The maximum number of advisory claims and follow-ups in one answer.
MAX_CLAIMS = 4
MAX_FOLLOW_UPS = 2

#: Maximum byte size of an answer payload accepted by the server route.
MAX_ANSWER_BYTES = 16 * 1024

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_LABEL_RE = re.compile(r"^[a-z][a-z0-9_.\-]{0,63}$")
_FOLLOWS = {"reobserve": 0, "replan": 1, "missing_action": 2}


class DiagnosisRejected(Exception):
    """Raised when an answer cannot be accepted (malformed, stale evidence, etc.)."""

    def __init__(self, status: int, reason: str):
        self.status = status
        self.reason = reason
        super().__init__(reason)


# -- request building -----------------------------------------------------------------------------


def build_diagnosis_request(
    *,
    frame: DecisionFrame,
    trigger: str,
    evidence_summary: Optional[Mapping[str, Any]] = None,
    unavailable_options: Optional[tuple[str, ...]] = None,
    recent_feedback: Optional[tuple[str, ...]] = None,
    screenshot_endpoint: str = "/screenshot",
) -> dict[str, Any]:
    """Assemble a diagnosis request for one escalated handoff frame.

    The request carries identity, the bounded trigger, and a reference to the existing screenshot
    endpoint. Pixels are **not** embedded; the caller supplies the decision-bound evidence summary
    (the JSON-safe :meth:`~pokegent.capture_evidence.Evidence.public` mapping) when one exists.
    """
    if trigger not in TRIGGERS:
        raise ValueError(f"unknown diagnosis trigger: {trigger!r}")
    return {
        "schema": SCHEMA_REQUEST,
        "decision_id": frame.decision_id,
        "frame_id": f"external-{frame.decision_id}",
        "scene_id": frame.scene_id,
        "trigger": trigger,
        "unavailable_options": tuple(unavailable_options or ()),
        "recent_feedback": tuple(recent_feedback or ()),
        "image_evidence": dict(evidence_summary) if evidence_summary is not None else None,
        "screenshot_endpoint": screenshot_endpoint,
    }


def with_frame_id(request: dict[str, Any], frame_id: str) -> dict[str, Any]:
    """Return a copy of *request* with the server-published *frame_id* bound in.

    The decider does not know the server-assigned ``frame_id``; the server fills it in at the
    moment the request is attached to the served frame, keeping identity binding exact.
    """
    return {**request, "frame_id": frame_id}


# -- server-side evidence binding ------------------------------------------------------------------


def with_image_evidence(
    request: Mapping[str, Any],
    evidence_summary: Optional[Mapping[str, Any]],
) -> dict[str, Any]:
    """Return a copy of *request* whose ``image_evidence`` reflects the current bound record.

    Called by the server at request-build time; the summary is recomputed at serving time so a
    late request never advertises an expired image.
    """
    summary = dict(evidence_summary) if evidence_summary is not None else None
    return {**request, "image_evidence": summary}


# -- advisory validation --------------------------------------------------------------------------


def validate_advisory(body: Any) -> dict[str, Any]:
    """Validate the shape of a ``POST /diagnose`` answer without checking evidence freshness.

    Returns the normalised advisory dict on success. Raises :class:`DiagnosisRejected` on any
    structural or vocabulary error.
    """
    if not isinstance(body, Mapping):
        raise DiagnosisRejected(400, "body must be a JSON object")
    try:
        schema = body["schema"]
        decision_id = body["decision_id"]
        frame_id = body["frame_id"]
    except (KeyError, TypeError) as exc:
        raise DiagnosisRejected(400, f"missing or malformed field: {exc}") from exc
    if schema != SCHEMA_ADVISORY:
        raise DiagnosisRejected(400, f"unsupported schema: {schema!r}")
    if not isinstance(decision_id, str) or not decision_id:
        raise DiagnosisRejected(400, "decision_id must be a non-empty string")
    if not isinstance(frame_id, str) or not frame_id:
        raise DiagnosisRejected(400, "frame_id must be a non-empty string")

    claims_raw = body.get("claims", [])
    if not isinstance(claims_raw, (list, tuple)):
        raise DiagnosisRejected(400, "claims must be a list")
    if len(claims_raw) > MAX_CLAIMS:
        raise DiagnosisRejected(400, f"too many claims (max {MAX_CLAIMS})")
    claims: list[dict[str, Any]] = []
    for i, raw in enumerate(claims_raw):
        claims.append(_validate_claim(raw, i))

    follows_raw = body.get("follow_ups", [])
    if not isinstance(follows_raw, (list, tuple)):
        raise DiagnosisRejected(400, "follow_ups must be a list")
    if len(follows_raw) > MAX_FOLLOW_UPS:
        raise DiagnosisRejected(400, f"too many follow_ups (max {MAX_FOLLOW_UPS})")
    follows: list[dict[str, Any]] = []
    for i, raw in enumerate(follows_raw):
        follows.append(_validate_follow_up(raw, i))

    abstained = body.get("abstained", False)
    if not isinstance(abstained, bool):
        raise DiagnosisRejected(400, "abstained must be a boolean")
    if abstained and (claims or follows):
        raise DiagnosisRejected(400, "an abstention cannot carry claims or follow_ups")

    image_sha256 = body.get("image_sha256")
    if image_sha256 is not None and (
        not isinstance(image_sha256, str) or not _SHA256_RE.fullmatch(image_sha256)
    ):
        raise DiagnosisRejected(400, "image_sha256 must be a lowercase sha256 hex digest")

    return {
        "schema": SCHEMA_ADVISORY,
        "decision_id": decision_id,
        "frame_id": frame_id,
        "image_sha256": image_sha256,
        "claims": claims,
        "follow_ups": follows,
        "abstained": abstained,
    }


def _validate_claim(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise DiagnosisRejected(400, f"claim[{index}] must be an object")
    try:
        kind = raw["kind"]
        label = raw["label"]
    except (KeyError, TypeError) as exc:
        raise DiagnosisRejected(400, f"claim[{index}]: missing field {exc}") from exc
    if not isinstance(kind, str) or kind not in CLAIM_KINDS:
        raise DiagnosisRejected(400, f"claim[{index}]: unknown kind {kind!r}")
    if not isinstance(label, str) or not _LABEL_RE.match(label):
        raise DiagnosisRejected(400, f"claim[{index}]: invalid label {label!r}")
    confidence = raw.get("confidence")
    if confidence is not None:
        if not isinstance(confidence, (int, float)) or not 0.0 <= float(confidence) <= 1.0:
            raise DiagnosisRejected(400, f"claim[{index}]: confidence out of range")
    text = raw.get("text")
    if text is not None and (not isinstance(text, str) or len(text) > 512):
        raise DiagnosisRejected(400, f"claim[{index}]: text must be a string <= 512 chars")
    return {
        "kind": kind,
        "label": label,
        "confidence": float(confidence) if confidence is not None else None,
        "text": text,
    }


def _validate_follow_up(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise DiagnosisRejected(400, f"follow_up[{index}] must be an object")
    try:
        kind = raw["kind"]
    except (KeyError, TypeError) as exc:
        raise DiagnosisRejected(400, f"follow_up[{index}]: missing field {exc}") from exc
    if not isinstance(kind, str) or kind not in FOLLOW_UPS:
        raise DiagnosisRejected(400, f"follow_up[{index}]: unknown kind {kind!r}")
    detail = raw.get("detail")
    if kind == "missing_action":
        if not isinstance(detail, str) or not _LABEL_RE.match(detail):
            raise DiagnosisRejected(400, f"follow_up[{index}]: missing_action needs a valid detail")
    elif detail is not None and not isinstance(detail, str):
        raise DiagnosisRejected(400, f"follow_up[{index}]: detail must be a string or null")
    return {"kind": kind, "detail": detail}


# -- evidence-gated assessment --------------------------------------------------------------------


def assess_advisory(
    advisory: Mapping[str, Any],
    *,
    request: Mapping[str, Any],
    evidence: Optional[Any],
) -> dict[str, Any]:
    """Check the advisory's identity and evidence binding against the served request.

    Returns a diagnosis record dict on success. Raises :class:`DiagnosisRejected` when the
    identity does not match or the evidence is stale, mismatched, or absent.
    """
    if advisory.get("decision_id") != request.get("decision_id"):
        raise DiagnosisRejected(409, "decision_id does not match the pending request")
    if advisory.get("frame_id") != request.get("frame_id"):
        raise DiagnosisRejected(409, "frame_id does not match the pending request")

    image_evidence = dict(request.get("image_evidence") or {})
    claims = list(advisory.get("claims", []))
    # An abstention or follow-up-only answer makes no image claim and needs no image evidence.
    if not claims:
        return diagnosis_record(advisory, request, evidence, verified_digest=None)

    if evidence is None or not evidence.usable():
        raise DiagnosisRejected(409, "bound image evidence is stale or unavailable")
    if evidence.association != MATCH:
        raise DiagnosisRejected(409, f"evidence association is {evidence.association!r}, not match")

    live_digest = evidence.png_sha256()
    if not isinstance(live_digest, str) or not _SHA256_RE.fullmatch(live_digest):
        raise DiagnosisRejected(409, "bound image evidence has no live digest")
    client_digest = advisory.get("image_sha256")
    if client_digest is None:
        raise DiagnosisRejected(409, "claims require the client-observed image digest")
    if not isinstance(client_digest, str) or not _SHA256_RE.fullmatch(client_digest):
        raise DiagnosisRejected(400, "malformed client image digest")
    if client_digest != live_digest:
        raise DiagnosisRejected(409, "client image digest does not match the live record")

    # The request summary is optional, but never accept a summary that disagrees with the image
    # the client says it actually inspected.
    png_summary = image_evidence.get("png")
    request_digest = png_summary.get("sha256") if isinstance(png_summary, Mapping) else None
    if request_digest is None:
        request_digest = image_evidence.get("digest")
    if request_digest is not None:
        if not isinstance(request_digest, str) or not _SHA256_RE.fullmatch(request_digest):
            raise DiagnosisRejected(400, "malformed evidence digest")
        if request_digest != live_digest:
            raise DiagnosisRejected(409, "evidence digest does not match the live record")

    # Carry the one immutable validated digest into the record: the final acceptance must reuse
    # exactly this verdict, never re-read the evidence a second time.
    return diagnosis_record(advisory, request, evidence, verified_digest=live_digest)


def diagnosis_record(
    advisory: Mapping[str, Any],
    request: Mapping[str, Any],
    evidence: Optional[Any],
    *,
    verified_digest: Optional[str],
) -> dict[str, Any]:
    """Build the JSON-safe diagnosis record stored on the server for observability.

    ``verified_digest`` is the one immutable digest validated at assessment time. The record
    reuses exactly that value; it never recomputes the evidence, so a later clock tick or pixel
    replacement between assessment and record construction cannot change the accepted verdict.
    ``evidence_association`` records only that the answer named the image the server also bound.
    ``verification`` describes the semantic claims, which this slice never certifies.
    """
    claims = list(advisory.get("claims", []))
    status = "unverified" if claims else "unverifiable"
    if claims and not (
        isinstance(verified_digest, str) and _SHA256_RE.fullmatch(verified_digest)
    ):
        # Fail closed: a claim-bearing answer is only ever recorded against the exact verified
        # digest; refuse to build a record whose evidence gate cannot be retained.
        raise DiagnosisRejected(409, "claim accepted without the exact verified image digest")
    record: dict[str, Any] = {
        "schema": SCHEMA_ADVISORY,
        "decision_id": advisory["decision_id"],
        "frame_id": advisory["frame_id"],
        "trigger": request.get("trigger"),
        "claims": [{**claim, "verification": "unverified"} for claim in claims],
        "follow_ups": list(advisory.get("follow_ups", [])),
        "abstained": advisory.get("abstained", False),
        "advisory_only": True,
        "verification": status,
        "evidence_association": MATCH if verified_digest is not None else None,
        "evidence_digest": verified_digest,
    }
    return record


# -- trigger derivation for the hybrid decider ----------------------------------------------------


def diagnosis_triggers(
    *,
    escalation_reason: Optional[str] = None,
    force_agent: bool = False,
    scene_id: Optional[str] = None,
) -> Optional[str]:
    """Map a hybrid escalation reason to a bounded diagnosis trigger.

    Returns ``None`` when no trigger applies (the diagnosis is not requested for this decision).
    """
    if force_agent:
        return "disagreement"
    if escalation_reason == "unknown_scene" or scene_id == "scene.unknown":
        return "unknown_scene"
    if escalation_reason in ("no_progress", "stuck"):
        return "bounded_no_progress"
    if escalation_reason == "repeated_option":
        return "absent_expected_options"
    if escalation_reason in ("system1_error", "system1_unavailable", "circuit_open"):
        return "bounded_no_progress"
    return None
