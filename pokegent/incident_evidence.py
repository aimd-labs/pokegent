"""Bounded incident evidence, regression fixtures and recovery knowledge (issue #622).

This module extends the existing local ledger/evidence seam.  It is deliberately offline:
it never reads RAM, opens a save/ROM, presses an input, edits source, calls a provider or
writes to source control.  Callers supply already-observed facts and an explicit ledger
lineage; unknown facts stay explicit instead of being inferred.

A recovery note is advisory text only.  It cannot add, remove or reorder options, and it
cannot override executor legality or current RAM verification.  A note becomes eligible
only while every referenced incident still has a caller-attested resolved recovery and the
same evidence digest.  This module records caller attestations; it does not independently
verify a recovery or integrate a deterministic regression suite (issue #622 remains open
for that work).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .events import default_redact

SCHEMA_VERSION = 1
RECORD_KIND = "incident-evidence/1"
FIXTURE_KIND = "incident-fixture/1"
NOTE_KIND = "recovery-note/1"
BUNDLE_KIND = "incident-knowledge/1"
PUBLIC_KIND = "incident-knowledge-public/1"

MAX_RECORDS = 256
MAX_NOTES = 256
MAX_FACTS = 32
MAX_TEXT = 320
MAX_SOURCE = 1024
MAX_RELATED_ISSUES = 16
MAX_BUNDLE_BYTES = 2 * 1024 * 1024

_TOKEN_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,79}$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_ORIGINS = frozenset({"synthetic", "native"})
_NOTE_STATUSES = frozenset({"active", "stale", "retracted"})


class EvidenceError(ValueError):
    """Invalid, incomplete or over-bounded incident evidence."""


class FixtureError(EvidenceError):
    """A regression fixture cannot be created or replayed."""


class ShareError(EvidenceError):
    """Explicit owner consent is required before any public export."""


def _canonical(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )


def _text(value: Any, field: str, *, limit: int = MAX_TEXT) -> str:
    if not isinstance(value, str):
        raise EvidenceError(f"{field} must be text")
    value = default_redact(value)
    value = " ".join(value.split())
    if not value:
        raise EvidenceError(f"{field} must not be empty")
    if len(value) > limit:
        raise EvidenceError(f"{field} exceeds {limit} characters")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise EvidenceError(f"{field} contains control characters")
    return value


def _optional_text(value: Any, field: str, *, limit: int = MAX_TEXT) -> str | None:
    if value is None:
        return None
    return _text(value, field, limit=limit)


def _token(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _TOKEN_RE.fullmatch(value):
        raise EvidenceError(f"invalid {field}")
    return value


def _identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise EvidenceError(f"invalid {field}")
    return value


def _boolean(value: Any, field: str) -> bool:
    if type(value) is not bool:
        raise EvidenceError(f"{field} must be a boolean")
    return value


def _integer(value: Any, field: str, *, minimum: int = 0, maximum: int = 2**31 - 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise EvidenceError(f"invalid {field}")
    return value


def _sha256(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _SHA_RE.fullmatch(value):
        raise EvidenceError(f"invalid {field}")
    return value


def _facts(value: Any, field: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise EvidenceError(f"{field} must be a list of facts")
    if len(value) > MAX_FACTS:
        raise EvidenceError(f"{field} exceeds {MAX_FACTS} facts")
    out = tuple(_text(item, field) for item in value)
    if len(set(out)) != len(out):
        raise EvidenceError(f"{field} contains duplicates")
    return out


def _issues(value: Any) -> tuple[int, ...]:
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise EvidenceError("related_issues must be a list")
    if len(value) > MAX_RELATED_ISSUES:
        raise EvidenceError(f"related_issues exceeds {MAX_RELATED_ISSUES} entries")
    out = tuple(_integer(item, "related issue", minimum=1) for item in value)
    if len(set(out)) != len(out):
        raise EvidenceError("related_issues contains duplicates")
    return out


def _mapping(value: Any, field: str, allowed: set[str]) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise EvidenceError(f"{field} must be an object")
    unknown = set(value) - allowed
    if unknown:
        raise EvidenceError(f"{field} contains unsupported fields")
    return value


def _no_extra(data: Mapping[str, Any], allowed: set[str], field: str) -> None:
    if set(data) - allowed:
        raise EvidenceError(f"{field} contains unsupported fields")


@dataclass(frozen=True)
class Provenance:
    """Inert local lineage.  References are labels, never opened as paths."""

    source_ref: str
    origin: str = "synthetic"
    source_event_id: str | None = None
    save_id: str | None = None
    segment_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "source_ref", _text(self.source_ref, "source_ref", limit=MAX_SOURCE)
        )
        if not isinstance(self.origin, str) or self.origin not in _ORIGINS:
            raise EvidenceError("origin must be synthetic or native")
        if self.source_event_id is not None:
            object.__setattr__(
                self, "source_event_id", _identifier(self.source_event_id, "source_event_id")
            )
        if self.save_id is not None:
            object.__setattr__(self, "save_id", _identifier(self.save_id, "save_id"))
        if self.segment_id is not None:
            object.__setattr__(
                self, "segment_id", _identifier(self.segment_id, "segment_id")
            )

    def as_dict(self) -> dict[str, Any]:
        return {
            "origin": self.origin,
            "save_id": self.save_id,
            "segment_id": self.segment_id,
            "source_event_id": self.source_event_id,
            "source_ref": self.source_ref,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Provenance:
        _mapping(
            data,
            "provenance",
            {"source_ref", "origin", "source_event_id", "save_id", "segment_id"},
        )
        try:
            return cls(
                source_ref=data["source_ref"],
                origin=data.get("origin", "synthetic"),
                source_event_id=data.get("source_event_id"),
                save_id=data.get("save_id"),
                segment_id=data.get("segment_id"),
            )
        except KeyError as exc:
            raise EvidenceError("provenance is missing source_ref") from exc


@dataclass(frozen=True)
class IncidentEvidence:
    """One bounded diagnosed incident and its caller-attested recovery result.

    ``recovery_verified`` and ``resolved`` are caller attestations copied into the record.
    This module does not independently verify them.
    """

    incident_id: str
    capability: str
    failure_class: str
    action: str
    outcome: str
    provenance: Provenance
    observed: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()
    recovery_attempt: str | None = None
    recovery_verified: bool = False
    resolved: bool = False
    related_issues: tuple[int, ...] = ()
    shareable: bool = False
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise EvidenceError("unsupported incident evidence schema")
        object.__setattr__(self, "incident_id", _identifier(self.incident_id, "incident_id"))
        object.__setattr__(self, "capability", _token(self.capability, "capability"))
        object.__setattr__(
            self, "failure_class", _token(self.failure_class, "failure_class")
        )
        object.__setattr__(self, "action", _text(self.action, "action"))
        object.__setattr__(self, "outcome", _text(self.outcome, "outcome"))
        if not isinstance(self.provenance, Provenance):
            raise EvidenceError("provenance must be a Provenance record")
        observed = _facts(self.observed, "observed")
        unknown = _facts(self.unknown, "unknown")
        if set(observed) & set(unknown):
            raise EvidenceError("a fact cannot be both observed and unknown")
        object.__setattr__(self, "observed", observed)
        object.__setattr__(self, "unknown", unknown)
        object.__setattr__(
            self,
            "recovery_attempt",
            _optional_text(self.recovery_attempt, "recovery_attempt"),
        )
        object.__setattr__(
            self, "recovery_verified", _boolean(self.recovery_verified, "recovery_verified")
        )
        object.__setattr__(self, "resolved", _boolean(self.resolved, "resolved"))
        object.__setattr__(self, "related_issues", _issues(self.related_issues))
        object.__setattr__(self, "shareable", _boolean(self.shareable, "shareable"))
        if self.recovery_verified and not self.resolved:
            raise EvidenceError("attested recovery must belong to a resolved incident")
        if self.recovery_verified and self.recovery_attempt is None:
            raise EvidenceError("attested recovery requires a recorded recovery attempt")

    def as_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "capability": self.capability,
            "failure_class": self.failure_class,
            "incident_id": self.incident_id,
            "kind": RECORD_KIND,
            "observed": list(self.observed),
            "outcome": self.outcome,
            "provenance": self.provenance.as_dict(),
            "recovery": {
                "attempt": self.recovery_attempt,
                "verified": self.recovery_verified,
            },
            "related_issues": list(self.related_issues),
            "resolved": self.resolved,
            "schema_version": self.schema_version,
            "shareable": self.shareable,
            "unknown": list(self.unknown),
        }

    def digest(self) -> str:
        """Stable evidence identity used by notes and fixtures.

        Local sharing permission and issue cross-references are metadata, so changing
        them must not invalidate an otherwise still-valid recovery lesson.
        """
        payload = self.as_dict()
        payload.pop("shareable", None)
        payload.pop("related_issues", None)
        return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> IncidentEvidence:
        _mapping(
            data,
            "incident evidence",
            {
                "action",
                "capability",
                "failure_class",
                "incident_id",
                "kind",
                "observed",
                "outcome",
                "provenance",
                "recovery",
                "related_issues",
                "resolved",
                "schema_version",
                "shareable",
                "unknown",
            },
        )
        if data.get("kind") != RECORD_KIND:
            raise EvidenceError("unsupported incident evidence kind")
        recovery = data.get("recovery", {})
        if not isinstance(recovery, Mapping):
            raise EvidenceError("recovery must be an object")
        _no_extra(recovery, {"attempt", "verified"}, "recovery")
        try:
            return cls(
                incident_id=data["incident_id"],
                capability=data["capability"],
                failure_class=data["failure_class"],
                action=data["action"],
                outcome=data["outcome"],
                provenance=Provenance.from_dict(data["provenance"]),
                observed=data.get("observed", ()),
                unknown=data.get("unknown", ()),
                recovery_attempt=recovery.get("attempt"),
                recovery_verified=recovery.get("verified", False),
                resolved=data.get("resolved", False),
                related_issues=data.get("related_issues", ()),
                shareable=data.get("shareable", False),
                schema_version=data.get("schema_version", SCHEMA_VERSION),
            )
        except KeyError as exc:
            raise EvidenceError("incident evidence is missing a required field") from exc


def record_from_ledger(
    db: Any,
    incident_id: str,
    *,
    capability: str,
    failure_class: str,
    action: str,
    outcome: str,
    observed: Sequence[str] = (),
    unknown: Sequence[str] = (),
    recovery_attempt: str | None = None,
    recovery_verified: bool = False,
    resolved: bool = False,
    related_issues: Sequence[int] = (),
    shareable: bool = False,
    origin: str = "synthetic",
) -> IncidentEvidence:
    """Build a record from an existing ledger incident, preserving its inert lineage.

    The caller still supplies the diagnosed facts and result; the ledger supplies only
    the existing incident/save/run identity and source references.  ``recovery_verified``
    and ``resolved`` are caller attestations, not verification performed by this module.
    """
    row = db.execute(
        "SELECT i.id,i.segment_id,i.source_ref,i.source_event_id,r.save_id "
        "FROM incidents i JOIN runs r ON r.id=i.segment_id WHERE i.id=?",
        (incident_id,),
    ).fetchone()
    if row is None:
        raise KeyError(incident_id)
    if row[0] != incident_id:
        raise EvidenceError("ledger incident identity does not match")
    return IncidentEvidence(
        incident_id=incident_id,
        capability=capability,
        failure_class=failure_class,
        action=action,
        outcome=outcome,
        observed=tuple(observed),
        unknown=tuple(unknown),
        recovery_attempt=recovery_attempt,
        recovery_verified=recovery_verified,
        resolved=resolved,
        provenance=Provenance(
            source_ref=row[2],
            origin=origin,
            source_event_id=row[3],
            save_id=row[4],
            segment_id=row[1],
        ),
        related_issues=tuple(related_issues),
        shareable=shareable,
    )


def regression_fixture(record: IncidentEvidence) -> dict[str, Any]:
    """Convert a resolved incident into one minimal, deterministic replay fixture."""
    if not isinstance(record, IncidentEvidence):
        raise FixtureError("fixture requires an IncidentEvidence record")
    if not record.resolved:
        raise FixtureError("unresolved incidents do not become regression fixtures")
    if not record.observed:
        raise FixtureError("a regression fixture requires at least one observed fact")
    fixture = {
        "case": {
            "action": record.action,
            "observed": list(record.observed),
            "unknown": list(record.unknown),
        },
        "capability": record.capability,
        "evidence": {
            "evidence_sha256": record.digest(),
            "incident_id": record.incident_id,
            "source_event_id": record.provenance.source_event_id,
            "source_ref": record.provenance.source_ref,
        },
        "expected": {
            "failure_class": record.failure_class,
            "outcome": record.outcome,
            "recovery_verified": record.recovery_verified,
            "resolved": True,
        },
        "fixture_id": f"incident:{record.incident_id}",
        "kind": FIXTURE_KIND,
        "origin": record.provenance.origin,
        "recovery": {
            "attempt": record.recovery_attempt,
            "verified": record.recovery_verified,
        },
        "related_issues": list(record.related_issues),
        "schema_version": SCHEMA_VERSION,
    }
    return fixture


@dataclass(frozen=True)
class ReplayResult:
    fixture_id: str
    passed: bool
    expected_outcome: str
    expected_failure_class: str
    actual_outcome: str | None
    actual_failure_class: str | None
    reason: str | None = None


def _fixture_case(fixture: Mapping[str, Any]) -> dict[str, Any]:
    _mapping(
        fixture,
        "fixture",
        {
            "case",
            "capability",
            "evidence",
            "expected",
            "fixture_id",
            "kind",
            "origin",
            "recovery",
            "related_issues",
            "schema_version",
        },
    )
    if (
        fixture.get("kind") != FIXTURE_KIND
        or type(fixture.get("schema_version")) is not int
        or fixture.get("schema_version") != SCHEMA_VERSION
    ):
        raise FixtureError("unsupported regression fixture")
    fixture_id = fixture.get("fixture_id")
    if not isinstance(fixture_id, str) or not fixture_id.startswith("incident:"):
        raise FixtureError("invalid fixture identity")
    _identifier(fixture_id.removeprefix("incident:"), "fixture incident_id")
    case = fixture.get("case")
    if not isinstance(case, Mapping):
        raise FixtureError("fixture case must be an object")
    _no_extra(case, {"action", "observed", "unknown"}, "fixture case")
    expected = fixture.get("expected")
    if not isinstance(expected, Mapping):
        raise FixtureError("fixture expected result must be an object")
    _no_extra(
        expected,
        {"failure_class", "outcome", "recovery_verified", "resolved"},
        "fixture expected result",
    )
    return {
        "action": _text(case.get("action"), "fixture action"),
        "observed": _facts(case.get("observed", ()), "fixture observed"),
        "unknown": _facts(case.get("unknown", ()), "fixture unknown"),
        "expected_failure_class": _token(
            expected.get("failure_class"), "fixture failure_class"
        ),
        "expected_outcome": _text(expected.get("outcome"), "fixture outcome"),
        "fixture_id": fixture_id,
    }


def replay_fixture(
    fixture: Mapping[str, Any],
    adapter: Callable[[str, tuple[str, ...], tuple[str, ...]], Mapping[str, Any]],
) -> ReplayResult:
    """Replay one fixture through a caller-supplied deterministic adapter.

    The adapter receives only the bounded action and observed/unknown facts.  It can read
    current state itself, but this seam never executes game input; the caller remains the
    single writer and must verify the result from current RAM.
    """
    case = _fixture_case(fixture)
    try:
        actual = adapter(case["action"], case["observed"], case["unknown"])
    except Exception as exc:  # adapter failures are replay evidence, not a crash
        return ReplayResult(
            fixture_id=case["fixture_id"],
            passed=False,
            expected_outcome=case["expected_outcome"],
            expected_failure_class=case["expected_failure_class"],
            actual_outcome=None,
            actual_failure_class=None,
            reason=f"adapter failed: {type(exc).__name__}",
        )
    if not isinstance(actual, Mapping):
        raise FixtureError("replay adapter must return an object")
    raw_outcome = actual.get("outcome")
    actual_outcome = None if raw_outcome is None else _text(raw_outcome, "replay outcome")
    raw_failure = actual.get("failure_class")
    actual_failure = None if raw_failure is None else _token(raw_failure, "replay failure_class")
    expected_outcome = case["expected_outcome"]
    expected_failure = case["expected_failure_class"]
    # A fixture asserts both an outcome and a failure class.  An adapter that omits or
    # changes the failure class is a partial or drifted replay, never a pass.
    if actual_outcome != expected_outcome:
        passed = False
        reason = "observed outcome differs from the fixture"
    elif actual_failure is None:
        passed = False
        reason = "adapter did not report a failure class; replay is unverified"
    elif actual_failure != expected_failure:
        passed = False
        reason = "observed failure class differs from the fixture"
    else:
        passed = True
        reason = None
    return ReplayResult(
        fixture_id=case["fixture_id"],
        passed=passed,
        expected_outcome=expected_outcome,
        expected_failure_class=expected_failure,
        actual_outcome=actual_outcome,
        actual_failure_class=actual_failure,
        reason=reason,
    )


@dataclass(frozen=True)
class EvidenceRef:
    incident_id: str
    evidence_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "incident_id", _identifier(self.incident_id, "incident_id"))
        object.__setattr__(
            self, "evidence_sha256", _sha256(self.evidence_sha256, "evidence_sha256")
        )

    def as_dict(self) -> dict[str, str]:
        return {
            "evidence_sha256": self.evidence_sha256,
            "incident_id": self.incident_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> EvidenceRef:
        _mapping(data, "evidence reference", {"incident_id", "evidence_sha256"})
        try:
            return cls(data["incident_id"], data["evidence_sha256"])
        except KeyError as exc:
            raise EvidenceError("evidence reference is incomplete") from exc


@dataclass(frozen=True)
class RecoveryNote:
    """Versioned, advisory recovery strategy with explicit evidence lineage."""

    note_id: str
    version: int
    capability: str
    failure_class: str
    strategy: str
    prerequisites: tuple[str, ...]
    evidence: tuple[EvidenceRef, ...]
    status: str = "active"
    status_reason: str | None = None
    related_issues: tuple[int, ...] = ()
    shareable: bool = False
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise EvidenceError("unsupported recovery note schema")
        object.__setattr__(self, "note_id", _identifier(self.note_id, "note_id"))
        object.__setattr__(
            self, "version", _integer(self.version, "note version", minimum=1)
        )
        object.__setattr__(self, "capability", _token(self.capability, "capability"))
        object.__setattr__(
            self, "failure_class", _token(self.failure_class, "failure_class")
        )
        object.__setattr__(self, "strategy", _text(self.strategy, "strategy"))
        prerequisites = _facts(self.prerequisites, "prerequisites")
        object.__setattr__(self, "prerequisites", prerequisites)
        if not isinstance(self.evidence, (list, tuple)) or not self.evidence:
            raise EvidenceError("a recovery note requires evidence")
        if len(self.evidence) > MAX_RECORDS:
            raise EvidenceError("a recovery note has too many evidence references")
        evidence = tuple(self.evidence)
        if not all(isinstance(ref, EvidenceRef) for ref in evidence):
            raise EvidenceError("invalid evidence reference")
        if len({ref.incident_id for ref in evidence}) != len(evidence):
            raise EvidenceError("duplicate evidence incident")
        object.__setattr__(self, "evidence", evidence)
        if not isinstance(self.status, str) or self.status not in _NOTE_STATUSES:
            raise EvidenceError("invalid recovery note status")
        object.__setattr__(
            self, "status_reason", _optional_text(self.status_reason, "status_reason")
        )
        object.__setattr__(self, "related_issues", _issues(self.related_issues))
        object.__setattr__(self, "shareable", _boolean(self.shareable, "shareable"))

    def as_dict(self) -> dict[str, Any]:
        return {
            "capability": self.capability,
            "evidence": [ref.as_dict() for ref in self.evidence],
            "failure_class": self.failure_class,
            "kind": NOTE_KIND,
            "note_id": self.note_id,
            "prerequisites": list(self.prerequisites),
            "related_issues": list(self.related_issues),
            "schema_version": self.schema_version,
            "shareable": self.shareable,
            "status": self.status,
            "status_reason": self.status_reason,
            "strategy": self.strategy,
            "version": self.version,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RecoveryNote:
        _mapping(
            data,
            "recovery note",
            {
                "capability",
                "evidence",
                "failure_class",
                "kind",
                "note_id",
                "prerequisites",
                "related_issues",
                "schema_version",
                "shareable",
                "status",
                "status_reason",
                "strategy",
                "version",
            },
        )
        if data.get("kind") != NOTE_KIND:
            raise EvidenceError("unsupported recovery note kind")
        evidence = data.get("evidence")
        if not isinstance(evidence, (list, tuple)):
            raise EvidenceError("recovery note evidence must be a list")
        try:
            return cls(
                note_id=data["note_id"],
                version=data["version"],
                capability=data["capability"],
                failure_class=data["failure_class"],
                strategy=data["strategy"],
                prerequisites=data.get("prerequisites", ()),
                evidence=tuple(EvidenceRef.from_dict(item) for item in evidence),
                status=data.get("status", "active"),
                status_reason=data.get("status_reason"),
                related_issues=data.get("related_issues", ()),
                shareable=data.get("shareable", False),
                schema_version=data.get("schema_version", SCHEMA_VERSION),
            )
        except KeyError as exc:
            raise EvidenceError("recovery note is missing a required field") from exc


def build_recovery_note(
    record: IncidentEvidence,
    *,
    note_id: str,
    strategy: str,
    prerequisites: Sequence[str] = (),
    version: int = 1,
    related_issues: Sequence[int] = (),
    shareable: bool = False,
) -> RecoveryNote:
    """Create an active note only from a resolved incident the caller attested as recovered."""
    if not isinstance(record, IncidentEvidence):
        raise EvidenceError("a recovery note requires an IncidentEvidence record")
    if not record.resolved or not record.recovery_verified:
        raise EvidenceError(
            "a recovery note requires a caller-attested resolved recovery"
        )
    return RecoveryNote(
        note_id=note_id,
        version=version,
        capability=record.capability,
        failure_class=record.failure_class,
        strategy=strategy,
        prerequisites=tuple(prerequisites),
        evidence=(EvidenceRef(record.incident_id, record.digest()),),
        related_issues=tuple(related_issues),
        shareable=shareable,
    )


def eligible_recovery_notes(
    records: Iterable[IncidentEvidence],
    notes: Iterable[RecoveryNote],
    *,
    capability: str,
    failure_class: str,
) -> tuple[RecoveryNote, ...]:
    """Notes whose active evidence still matches the current-resolution records.

    A stale/retracted note, a missing record, an unverified recovery or a changed
    evidence digest makes the note ineligible.  Nothing here returns an action.
    """
    capability = _token(capability, "capability")
    failure_class = _token(failure_class, "failure_class")
    by_id = {record.incident_id: record for record in records}
    eligible = []
    for note in notes:
        if not isinstance(note, RecoveryNote):
            raise EvidenceError("invalid recovery note")
        if note.status != "active":
            continue
        if note.capability != capability or note.failure_class != failure_class:
            continue
        if not note.evidence:
            continue
        valid = True
        for ref in note.evidence:
            record = by_id.get(ref.incident_id)
            if (
                record is None
                or not record.resolved
                or not record.recovery_verified
                or record.capability != note.capability
                or record.failure_class != note.failure_class
                or record.digest() != ref.evidence_sha256
            ):
                valid = False
                break
        if valid:
            eligible.append(note)
    return tuple(sorted(eligible, key=lambda note: (note.note_id, note.version)))


def recovery_lessons(
    records: Iterable[IncidentEvidence],
    notes: Iterable[RecoveryNote],
    *,
    capability: str,
    failure_class: str,
    max_chars: int = 480,
) -> tuple[dict[str, Any], ...]:
    """Bounded advisory context for a decider or adapter; never an action list."""
    max_chars = _integer(max_chars, "max_chars", minimum=80, maximum=4096)
    lessons = []
    for note in eligible_recovery_notes(
        records, notes, capability=capability, failure_class=failure_class
    ):
        text = note.strategy
        if note.prerequisites:
            text += " Prerequisites: " + "; ".join(note.prerequisites) + "."
        if len(text) > max_chars:
            text = text[: max_chars - 3].rstrip() + "..."
        lessons.append(
            {
                "authority": "advisory",
                "capability": note.capability,
                "evidence": [ref.as_dict() for ref in note.evidence],
                "failure_class": note.failure_class,
                "note_id": note.note_id,
                "prerequisites": list(note.prerequisites),
                "strategy": note.strategy,
                "text": text,
                "version": note.version,
            }
        )
    return tuple(lessons)


@dataclass(frozen=True)
class KnowledgeBundle:
    """One local, owner-controlled incident/knowledge artifact."""

    records: tuple[IncidentEvidence, ...] = ()
    notes: tuple[RecoveryNote, ...] = ()
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise EvidenceError("unsupported knowledge bundle schema")
        records = tuple(self.records)
        notes = tuple(self.notes)
        if len(records) > MAX_RECORDS or len(notes) > MAX_NOTES:
            raise EvidenceError("knowledge bundle exceeds local record bounds")
        if not all(isinstance(record, IncidentEvidence) for record in records):
            raise EvidenceError("invalid incident evidence record")
        if not all(isinstance(note, RecoveryNote) for note in notes):
            raise EvidenceError("invalid recovery note")
        if len({record.incident_id for record in records}) != len(records):
            raise EvidenceError("duplicate incident identity in knowledge bundle")
        if len({note.note_id for note in notes}) != len(notes):
            raise EvidenceError("duplicate note identity in knowledge bundle")
        object.__setattr__(self, "records", records)
        object.__setattr__(self, "notes", notes)

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": BUNDLE_KIND,
            "notes": [note.as_dict() for note in self.notes],
            "records": [record.as_dict() for record in self.records],
            "schema_version": self.schema_version,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> KnowledgeBundle:
        _mapping(
            data,
            "knowledge bundle",
            {"kind", "notes", "records", "schema_version"},
        )
        if data.get("kind") != BUNDLE_KIND:
            raise EvidenceError("unsupported knowledge bundle kind")
        if data.get("schema_version") != SCHEMA_VERSION:
            raise EvidenceError("unsupported knowledge bundle schema")
        records = data.get("records")
        notes = data.get("notes")
        if not isinstance(records, (list, tuple)) or not isinstance(notes, (list, tuple)):
            raise EvidenceError("knowledge bundle records and notes must be lists")
        return cls(
            records=tuple(IncidentEvidence.from_dict(item) for item in records),
            notes=tuple(RecoveryNote.from_dict(item) for item in notes),
        )


def load_bundle(
    path: str | os.PathLike[str], *, max_bytes: int = MAX_BUNDLE_BYTES
) -> KnowledgeBundle:
    """Read a bounded regular local file through one no-follow descriptor.

    The open, regular-file check and bounded read all use the same descriptor, so a
    substituted symlink or a file that grows after the check cannot be followed or read
    without bound.
    """
    max_bytes = _integer(max_bytes, "max_bytes", minimum=1, maximum=MAX_BUNDLE_BYTES)
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(os.fspath(path), flags)
    except OSError as exc:
        raise EvidenceError("knowledge bundle cannot be opened safely") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise EvidenceError("knowledge bundle must be a regular file")
        if info.st_size > max_bytes:
            raise EvidenceError("knowledge bundle exceeds its byte bound")
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining > 0:
            chunk = os.read(fd, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if len(data) > max_bytes:
            raise EvidenceError("knowledge bundle exceeds its byte bound")
    except OSError as exc:
        raise EvidenceError("knowledge bundle read failed") from exc
    finally:
        os.close(fd)
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceError("knowledge bundle is not valid UTF-8 JSON") from exc
    if not isinstance(parsed, Mapping):
        raise EvidenceError("knowledge bundle must be an object")
    return KnowledgeBundle.from_dict(parsed)


def save_bundle(path: str | os.PathLike[str], bundle: KnowledgeBundle) -> None:
    """Atomically write one private local file (mode 0600), replacing no directory."""
    if not isinstance(bundle, KnowledgeBundle):
        raise EvidenceError("save_bundle requires a KnowledgeBundle")
    raw = os.fspath(path)
    if not raw.strip() or raw == ":memory:" or raw.startswith("file:") or "\x00" in raw:
        raise EvidenceError("knowledge bundle requires an explicit filesystem path")
    target = Path(os.path.abspath(raw))
    if target.is_symlink():
        raise EvidenceError("knowledge bundle cannot be a symlink")
    if target.exists() and not target.is_file():
        raise EvidenceError("knowledge bundle target is not a regular file")
    parent = target.parent
    if not parent.is_dir() or parent.is_symlink():
        raise EvidenceError("knowledge bundle parent is not a regular directory")
    data = (_canonical(bundle.as_dict()) + "\n").encode("utf-8")
    if len(data) > MAX_BUNDLE_BYTES:
        raise EvidenceError("knowledge bundle exceeds its byte bound")
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


@dataclass(frozen=True)
class RetentionResult:
    bundle: KnowledgeBundle
    dropped_records: tuple[str, ...]
    dropped_notes: tuple[str, ...]


def retain_bundle(
    bundle: KnowledgeBundle,
    *,
    max_records: int = MAX_RECORDS,
    max_notes: int = MAX_NOTES,
) -> RetentionResult:
    """Keep the newest N supplied records/notes and drop notes left without evidence.

    Order is the owner's append order; this function never sorts by a wall clock and
    never deletes anything on disk.  The caller decides when to save the result.
    """
    if not isinstance(bundle, KnowledgeBundle):
        raise EvidenceError("retain_bundle requires a KnowledgeBundle")
    max_records = _integer(max_records, "max_records", maximum=MAX_RECORDS)
    max_notes = _integer(max_notes, "max_notes", maximum=MAX_NOTES)
    kept_records = bundle.records[-max_records:] if max_records else ()
    record_ids = {record.incident_id for record in kept_records}
    candidates = bundle.notes[-max_notes:] if max_notes else ()
    kept_notes = tuple(
        note for note in candidates if all(ref.incident_id in record_ids for ref in note.evidence)
    )
    kept_record_ids = {record.incident_id for record in kept_records}
    kept_note_ids = {note.note_id for note in kept_notes}
    return RetentionResult(
        bundle=KnowledgeBundle(records=kept_records, notes=kept_notes),
        dropped_records=tuple(
            record.incident_id
            for record in bundle.records
            if record.incident_id not in kept_record_ids
        ),
        dropped_notes=tuple(
            note.note_id for note in bundle.notes if note.note_id not in kept_note_ids
        ),
    )


def public_export(bundle: KnowledgeBundle, *, consent: bool = False) -> dict[str, Any]:
    """Return an explicitly consented public-safe projection, or refuse.

    Only records/notes marked ``shareable`` are included.  Local source references,
    save/run identities and unshareable records are removed.  Fact text is still
    owner-supplied and must be reviewed before publication.
    """
    if consent is not True:
        raise ShareError("explicit owner consent is required for sharing")
    if not isinstance(bundle, KnowledgeBundle):
        raise EvidenceError("public_export requires a KnowledgeBundle")
    shared_records = tuple(record for record in bundle.records if record.shareable)
    shared_by_id = {record.incident_id: record for record in shared_records}
    shared_notes = tuple(
        note
        for note in bundle.notes
        if note.shareable
        and note.status == "active"
        and note.evidence
        and all(
            (record := shared_by_id.get(ref.incident_id)) is not None
            and record.resolved
            and record.recovery_verified
            and record.capability == note.capability
            and record.failure_class == note.failure_class
            and record.digest() == ref.evidence_sha256
            for ref in note.evidence
        )
    )
    records = []
    fixtures = []
    for record in shared_records:
        exported = record.as_dict()
        exported["provenance"] = {"origin": record.provenance.origin, "redacted": True}
        records.append(exported)
        if record.resolved:
            try:
                fixture = regression_fixture(record)
            except FixtureError:
                continue
            fixture["evidence"] = {
                key: value
                for key, value in fixture["evidence"].items()
                if key in {"evidence_sha256", "incident_id"}
            }
            fixtures.append(fixture)
    return {
        "consent": True,
        "fixtures": fixtures,
        "kind": PUBLIC_KIND,
        "notes": [note.as_dict() for note in shared_notes],
        "records": records,
        "schema_version": SCHEMA_VERSION,
    }
