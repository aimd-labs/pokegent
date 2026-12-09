"""Optional, read-only visual diagnosis evidence for an external agent.

This module is the data and validation layer for slice C of #617. It never presses a button,
writes RAM, changes an option's legality or chooses an option. A diagnosis is an advisory
hypothesis tied to one decision/frame identity; the only thing it can request is that the agent
reobserve, replan, or name a missing *semantic* action for the next normal decision.

The request deliberately stays provider-neutral: image evidence is an identity record supplied by
the already-bound screenshot path (slice B), not a provider-specific payload. The current server
integration serves the request only while an agent handoff is already pending, so ordinary System
One decisions never carry pixels or diagnosis traffic.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pokegent.options.diagnostics import served_diagnostics
from pokegent.options.models import (
    FINGERPRINT_RE,
    SCENE_ID_RE,
    DecisionFrame,
    sanitize_internal_text,
)

REQUEST_SCHEMA = "visual_diagnosis_request/1"
ADVISORY_SCHEMA = "visual_diagnosis/1"
IMAGE_SCHEMA = "image_evidence/1"
MAX_CLAIMS = 8
MAX_RECENT_ACTIONS = 6
MAX_UNAVAILABLE = 8
MAX_KNOWN_FACTS = 8
MAX_TEXT = 320
MAX_FACT_TEXT = 240


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class DiagnosisTrigger(str, Enum):
    UNKNOWN_SCENE = "unknown_scene"
    ABSENT_EXPECTED_OPTIONS = "absent_expected_options"
    BOUNDED_NO_PROGRESS = "bounded_no_progress"
    SURPRISING_OUTCOME = "surprising_outcome"
    DISAGREEMENT = "disagreement"
    EXPLICIT_REQUEST = "explicit_request"


class ImageEvidence(_Frozen):
    """Identity of the one image a diagnosis may inspect.

    ``binding == "decision_bound"`` means the image was captured for this exact decision and
    snapshot, as slice B's evidence path defines. A request without this record makes no image
    claim; the current ``/screenshot`` endpoint is only a request-time observation.
    """

    schema_version: Literal["image_evidence/1"] = IMAGE_SCHEMA
    sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    width: int = Field(ge=1, le=4096)
    height: int = Field(ge=1, le=4096)
    emulator_frame: int = Field(ge=0)
    decision_id: str = Field(min_length=1, max_length=64)
    run_id: str | None = Field(default=None, max_length=64)
    snapshot_seq: int = Field(ge=0)
    state_fingerprint: str = Field(pattern=FINGERPRINT_RE.pattern)
    restore_epoch: int | None = Field(default=None, ge=0)
    binding: Literal["decision_bound"] = "decision_bound"


class ScreenshotReference(_Frozen):
    endpoint: Literal["/screenshot"] = "/screenshot"
    scale: int = Field(default=1, ge=1, le=4)
    binding: Literal["request_time"] = "request_time"


class UnavailableReason(_Frozen):
    legality: Literal["UNAVAILABLE", "UNKNOWN", "UNSUPPORTED"]
    reason: str | None = Field(default=None, max_length=240)


class RecentAction(_Frozen):
    option_id: str | None = Field(default=None, max_length=80)
    status: str | None = Field(default=None, max_length=32)
    outcome: str | None = Field(default=None, max_length=32)
    applied: bool | None = None
    verified: bool | None = None
    reason: str | None = Field(default=None, max_length=240)


class ResponseContract(_Frozen):
    endpoint: Literal["/diagnose"] = "/diagnose"
    method: Literal["POST"] = "POST"
    schema_version: Literal["visual_diagnosis/1"] = ADVISORY_SCHEMA
    authority: Literal["advisory_only"] = "advisory_only"


class DiagnosisRequest(_Frozen):
    schema_version: Literal["visual_diagnosis_request/1"] = REQUEST_SCHEMA
    decision_id: str = Field(min_length=1, max_length=64)
    frame_id: str | None = Field(default=None, max_length=64)
    run_id: str | None = Field(default=None, max_length=64)
    snapshot_seq: int = Field(ge=0)
    state_fingerprint: str = Field(pattern=FINGERPRINT_RE.pattern)
    scene_id: str = Field(min_length=1, max_length=80)
    goal_id: str | None = Field(default=None, max_length=80)
    goal_revision: int | None = Field(default=None, ge=0)
    triggers: tuple[DiagnosisTrigger, ...] = Field(min_length=1, max_length=6)
    chooseable_count: int = Field(ge=0)
    image: ImageEvidence | None = None
    screenshot: ScreenshotReference = Field(default_factory=ScreenshotReference)
    unavailable: tuple[UnavailableReason, ...] = Field(
        default=(), max_length=MAX_UNAVAILABLE
    )
    recent_actions: tuple[RecentAction, ...] = Field(
        default=(), max_length=MAX_RECENT_ACTIONS
    )
    known_facts: tuple[str, ...] = Field(default=(), max_length=MAX_KNOWN_FACTS)
    response: ResponseContract = Field(default_factory=ResponseContract)

    @model_validator(mode="after")
    def _consistent(self) -> DiagnosisRequest:
        if not SCENE_ID_RE.match(self.scene_id) and self.scene_id != "scene.unknown":
            raise ValueError(f"malformed diagnosis scene id {self.scene_id!r}")
        if self.image is not None:
            if (
                self.image.decision_id != self.decision_id
                or self.image.snapshot_seq != self.snapshot_seq
                or self.image.state_fingerprint != self.state_fingerprint
                or (
                    self.run_id is not None
                    and self.image.run_id is not None
                    and self.image.run_id != self.run_id
                )
            ):
                raise ValueError("image evidence identity does not match the decision")
        if len(set(self.triggers)) != len(self.triggers):
            raise ValueError("diagnosis triggers must be unique")
        return self


class DiagnosisClaim(_Frozen):
    kind: Literal["scene", "object", "dialog", "menu"]
    statement: str = Field(min_length=1, max_length=MAX_TEXT)
    scene_id: str | None = Field(default=None, max_length=80)

    @model_validator(mode="after")
    def _consistent(self) -> DiagnosisClaim:
        if self.kind == "scene":
            if self.scene_id is None:
                raise ValueError("a scene claim needs scene_id")
            if not SCENE_ID_RE.match(self.scene_id) and self.scene_id != "scene.unknown":
                raise ValueError(f"malformed claimed scene id {self.scene_id!r}")
        elif self.scene_id is not None:
            raise ValueError("only a scene claim may carry scene_id")
        return self


class DiagnosisFollowUp(_Frozen):
    kind: Literal["reobserve", "replan", "diagnose_missing_action"]
    target: str | None = Field(default=None, max_length=160)

    @model_validator(mode="after")
    def _consistent(self) -> DiagnosisFollowUp:
        if self.kind == "diagnose_missing_action" and not self.target:
            raise ValueError("diagnose_missing_action needs a semantic target")
        if self.kind != "diagnose_missing_action" and self.target is not None:
            raise ValueError("only diagnose_missing_action may carry a target")
        return self


class DiagnosisEvidence(_Frozen):
    decision_id: str = Field(min_length=1, max_length=64)
    snapshot_seq: int = Field(ge=0)
    state_fingerprint: str = Field(pattern=FINGERPRINT_RE.pattern)
    image_sha256: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")


class DiagnosisAdvisory(_Frozen):
    schema_version: Literal["visual_diagnosis/1"] = ADVISORY_SCHEMA
    frame_id: str = Field(min_length=1, max_length=64)
    evidence: DiagnosisEvidence
    abstain: bool
    confidence: Literal["low", "medium", "high"] = "low"
    claims: list[DiagnosisClaim] = Field(default_factory=list, max_length=MAX_CLAIMS)
    follow_up: DiagnosisFollowUp | None = None

    @model_validator(mode="after")
    def _consistent(self) -> DiagnosisAdvisory:
        if self.abstain and self.claims:
            raise ValueError("an abstention must not carry claims")
        if not self.abstain and not self.claims:
            raise ValueError("a non-abstaining diagnosis needs at least one claim")
        return self


class DiagnosisRejected(ValueError):
    """Typed refusal for stale, unsupported or malformed advisory evidence."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _bounded_text(value: Any, frame: DecisionFrame) -> str | None:
    if not isinstance(value, str):
        return None
    text = sanitize_internal_text(value.strip(), frame)
    if not text:
        return None
    return text if len(text) <= MAX_FACT_TEXT else text[: MAX_FACT_TEXT - 3].rstrip() + "..."


def _known_facts(frame: DecisionFrame) -> tuple[str, ...]:
    """Small, already-admitted title/story facts; never hidden ids, pointers or refs."""
    value = frame.context.get("story_facts")
    candidates: list[Any]
    if isinstance(value, Mapping):
        candidates = list(value.values())
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        candidates = list(value)
    elif value is None:
        candidates = []
    else:
        candidates = [value]
    facts: list[str] = []
    for candidate in candidates:
        text = _bounded_text(candidate, frame)
        if text is not None and text not in facts:
            facts.append(text)
        if len(facts) == MAX_KNOWN_FACTS:
            break
    return tuple(facts)


def _recent_actions(feedback: Sequence[Mapping[str, Any]] | None) -> tuple[RecentAction, ...]:
    rows: list[RecentAction] = []
    for item in list(feedback or ())[-MAX_RECENT_ACTIONS:]:
        if not isinstance(item, Mapping):
            continue
        option_id = item.get("option_id")
        status = item.get("status")
        outcome = item.get("outcome")
        reason = item.get("reason")
        rows.append(
            RecentAction(
                option_id=option_id if isinstance(option_id, str) else None,
                status=status if isinstance(status, str) else None,
                outcome=outcome if isinstance(outcome, str) else None,
                applied=item.get("applied") if isinstance(item.get("applied"), bool) else None,
                verified=(
                    item.get("verified") if isinstance(item.get("verified"), bool) else None
                ),
                reason=reason if isinstance(reason, str) else None,
            )
        )
    return tuple(rows)


def _unavailable(frame: DecisionFrame) -> tuple[UnavailableReason, ...]:
    rows = served_diagnostics(frame)["items"]
    return tuple(
        UnavailableReason(legality=item["legality"], reason=item["reason"])
        for item in rows[:MAX_UNAVAILABLE]
    )


def diagnosis_triggers(
    escalation_reason: str | None,
    frame: DecisionFrame,
    *,
    disagreement: bool = False,
    unexpected: bool = False,
    explicit: bool = False,
) -> tuple[DiagnosisTrigger, ...]:
    """Map already-observed routing signals to one bounded diagnosis request.

    These are observation triggers only. They do not add an action, and the absence of one of
    these signals (including every ordinary System One choice) means no request and no image.
    """
    triggers: list[DiagnosisTrigger] = []
    if explicit:
        triggers.append(DiagnosisTrigger.EXPLICIT_REQUEST)
    if escalation_reason == "unknown_scene":
        triggers.append(DiagnosisTrigger.UNKNOWN_SCENE)
    if escalation_reason == "no_progress":
        triggers.append(DiagnosisTrigger.BOUNDED_NO_PROGRESS)
    if escalation_reason == "repeated_option":
        triggers.append(DiagnosisTrigger.SURPRISING_OUTCOME)
        triggers.append(DiagnosisTrigger.BOUNDED_NO_PROGRESS)
    if disagreement:
        triggers.append(DiagnosisTrigger.DISAGREEMENT)
    if unexpected:
        triggers.append(DiagnosisTrigger.SURPRISING_OUTCOME)
    if not frame.chooseable():
        triggers.append(DiagnosisTrigger.ABSENT_EXPECTED_OPTIONS)
    unique: list[DiagnosisTrigger] = []
    for trigger in triggers:
        if trigger not in unique:
            unique.append(trigger)
    return tuple(unique[:6])


def build_diagnosis_request(
    frame: DecisionFrame,
    triggers: Sequence[DiagnosisTrigger],
    *,
    image: ImageEvidence | None = None,
    feedback: Sequence[Mapping[str, Any]] | None = None,
    frame_id: str | None = None,
) -> DiagnosisRequest:
    """Build one inert request from admitted frame facts; no emulator or provider call."""
    unique: list[DiagnosisTrigger] = []
    for trigger in triggers:
        value = DiagnosisTrigger(trigger)
        if value not in unique:
            unique.append(value)
    if not unique:
        raise ValueError("a diagnosis request needs at least one trigger")
    return DiagnosisRequest(
        decision_id=frame.decision_id,
        frame_id=frame_id,
        run_id=frame.run_id or None,
        snapshot_seq=frame.snapshot_seq,
        state_fingerprint=frame.state_fingerprint,
        scene_id=frame.scene_id,
        goal_id=frame.goal_id,
        goal_revision=frame.goal_revision,
        triggers=tuple(unique),
        chooseable_count=len(frame.chooseable()),
        image=image,
        unavailable=_unavailable(frame),
        recent_actions=_recent_actions(feedback),
        known_facts=_known_facts(frame),
    )


def with_frame_id(
    request: DiagnosisRequest,
    frame_id: str,
    *,
    feedback: Sequence[Mapping[str, Any]] | None = None,
) -> DiagnosisRequest:
    """Bind the request to the served HTTP frame token without changing its evidence identity."""
    recent = _recent_actions(feedback)
    return request.model_copy(
        update={"frame_id": frame_id, "recent_actions": recent or request.recent_actions}
    )


def with_image_evidence(request: DiagnosisRequest, evidence: Any) -> DiagnosisRequest:
    """Attach one already-bound capture to a request, or leave the request text-only.

    ``evidence`` is an opt-in ``capture-evidence/1`` value from the same read-only seam as
    ``GET /capture``. Only a usable record whose decision identity matches this request can become
    image evidence; a stale, mismatched or unavailable capture adds no image and never raises.
    """
    try:
        if not evidence.usable():
            return request
        objective = evidence.objective or {}
        if (
            evidence.decision_id != request.decision_id
            or evidence.snapshot_seq != request.snapshot_seq
            or evidence.state_fingerprint != request.state_fingerprint
            or (
                request.run_id is not None and evidence.run_id and evidence.run_id != request.run_id
            )
            or objective.get("id") != request.goal_id
            or objective.get("revision") != request.goal_revision
        ):
            return request
        public = evidence.public()
        summary = public.get("png")
        if not isinstance(summary, Mapping):
            return request
        image = ImageEvidence(
            sha256=f"sha256:{summary['sha256']}",
            width=int(summary["width"]),
            height=int(summary["height"]),
            emulator_frame=int(public["emulator_frame"]),
            decision_id=request.decision_id,
            run_id=request.run_id,
            snapshot_seq=request.snapshot_seq,
            state_fingerprint=request.state_fingerprint,
            restore_epoch=public.get("restore_epoch"),
        )
    except Exception:
        return request
    return request.model_copy(update={"image": image})


def validate_advisory(body: Mapping[str, Any], request: DiagnosisRequest) -> DiagnosisAdvisory:
    """Validate one advisory against exactly the served request; raise on any mismatch."""
    try:
        advisory = DiagnosisAdvisory.model_validate(dict(body))
    except Exception:
        # Never include Pydantic's exception: its input_value text can echo submitted values.
        raise DiagnosisRejected("invalid_advisory", "invalid diagnosis body") from None
    if request.frame_id is None:
        raise DiagnosisRejected("stale_request", "diagnosis request has no served frame")
    if advisory.frame_id != request.frame_id:
        raise DiagnosisRejected("stale_frame", "diagnosis frame_id does not match the request")
    evidence = advisory.evidence
    if (
        evidence.decision_id != request.decision_id
        or evidence.snapshot_seq != request.snapshot_seq
        or evidence.state_fingerprint != request.state_fingerprint
    ):
        raise DiagnosisRejected(
            "evidence_mismatch", "diagnosis evidence does not match the served decision"
        )
    expected_image = request.image.sha256 if request.image is not None else None
    if evidence.image_sha256 != expected_image:
        if expected_image is None:
            raise DiagnosisRejected(
                "unsupported_image",
                "the served request has no decision-bound image evidence",
            )
        raise DiagnosisRejected("image_mismatch", "image digest does not match the request")
    return advisory


def assess_advisory(
    advisory: DiagnosisAdvisory, frame: DecisionFrame
) -> dict[str, Any]:
    """Compare the small RAM-checkable part of an advisory; everything else stays unverified.

    Only a claimed scene id can be compared with the freshly perceived scene. An image claim
    about an object, dialog page or menu is not RAM proof and remains advisory; a scene
    conflict is recorded but can never alter legality.
    """
    if advisory.abstain:
        return {"status": "abstained", "usefulness": "abstained", "useful": None}
    scene_claims = {
        claim.scene_id for claim in advisory.claims if claim.kind == "scene" and claim.scene_id
    }
    if scene_claims:
        if scene_claims == {frame.scene_id}:
            return {"status": "agree", "usefulness": "agrees_with_ram", "useful": True}
        return {"status": "conflict", "usefulness": "conflicts_with_ram", "useful": False}
    return {"status": "unverifiable", "usefulness": "advisory_unverified", "useful": None}


def diagnosis_record(
    request: DiagnosisRequest,
    advisory: DiagnosisAdvisory,
    assessment: Mapping[str, Any],
    *,
    received_at: float | None = None,
    served_at: float | None = None,
) -> dict[str, Any]:
    """Small event-ready record: identity, latency, abstention and bounded usefulness."""
    latency = None
    if received_at is not None and served_at is not None:
        latency = round(max(0.0, received_at - served_at) * 1000.0, 3)
    return {
        "decision_id": request.decision_id,
        "frame_id": request.frame_id,
        "scene_id": request.scene_id,
        "triggers": [trigger.value for trigger in request.triggers],
        "abstained": advisory.abstain,
        "confidence": advisory.confidence,
        "claim_kinds": [claim.kind for claim in advisory.claims],
        "follow_up": advisory.follow_up.kind if advisory.follow_up is not None else None,
        "latency_ms": latency,
        **dict(assessment),
    }


def prepare_request(
    value: Any,
    frame: DecisionFrame,
    frame_id: str,
    *,
    feedback: Sequence[Mapping[str, Any]] | None = None,
    now: float | None = None,
) -> tuple[DiagnosisRequest | None, float]:
    """Fail-open delivery helper: a malformed optional request is dropped, never raised."""
    if value is None:
        return None, 0.0
    try:
        request = (
            value
            if isinstance(value, DiagnosisRequest)
            else DiagnosisRequest.model_validate(value)
        )
        if (
            request.decision_id != frame.decision_id
            or request.snapshot_seq != frame.snapshot_seq
            or request.state_fingerprint != frame.state_fingerprint
            or request.goal_id != frame.goal_id
            or request.goal_revision != frame.goal_revision
            or (
                request.run_id is not None
                and frame.run_id
                and request.run_id != frame.run_id
            )
        ):
            return None, 0.0
        return with_frame_id(request, frame_id, feedback=feedback), (
            time.monotonic() if now is None else now
        )
    except Exception:
        return None, 0.0
