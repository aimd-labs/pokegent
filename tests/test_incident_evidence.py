"""Synthetic incident evidence, replay and recovery-lesson contracts (issue #622)."""

from __future__ import annotations

import json
import stat
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from pokegent import incident_evidence as evidence
from pokegent import ledger


@pytest.fixture
def db(tmp_path):
    with closing(ledger.open_ledger(tmp_path / "ledger.sqlite3")) as connection:
        with connection:
            connection.execute(
                "INSERT INTO saves(id,source_ref) VALUES ('save-a','synthetic-save')"
            )
            connection.execute(
                "INSERT INTO runs(id,run_id,save_id,source_ref) "
                "VALUES ('segment-a','run-a','save-a','synthetic-run')"
            )
            connection.execute(
                "INSERT INTO incidents(id,segment_id,kind,source_ref,source_event_id) "
                "VALUES ('incident-a','segment-a','busy_stuck','synthetic-incident',"
                "'segment-a:1')"
            )
            connection.execute(
                "INSERT INTO incidents(id,segment_id,kind,source_ref,source_event_id) "
                "VALUES ('incident-b','segment-a','busy_stuck','synthetic-incident',"
                "'segment-a:2')"
            )
        yield connection


def _record(db, incident_id="incident-a", *, verified=True, resolved=True):
    return evidence.record_from_ledger(
        db,
        incident_id,
        capability="navigation",
        failure_class="prerequisite",
        action="move:up",
        outcome="blocked by unseen scripted obstacle",
        observed=("npc:scripted-blocker", "map:route-a"),
        unknown=("inventory:hm", "story:badge"),
        recovery_attempt="inspect party and talk to the blocker again",
        recovery_verified=verified,
        resolved=resolved,
        related_issues=(137, 133),
    )


def _note(record, note_id="note-a"):
    return evidence.build_recovery_note(
        record,
        note_id=note_id,
        strategy="check the prerequisite in party state before retrying the same action",
        prerequisites=("read current party state", "keep the action unchanged"),
        related_issues=(137,),
    )


def test_record_from_ledger_has_inert_lineage_and_stable_digest(db):
    record = _record(db)
    assert record.provenance.source_ref == "synthetic-incident"
    assert record.provenance.source_event_id == "segment-a:1"
    assert record.provenance.save_id == "save-a"
    assert record.provenance.segment_id == "segment-a"
    assert record.digest() == record.digest()
    assert record.digest() == evidence.IncidentEvidence.from_dict(record.as_dict()).digest()

    # Provider-looking values are redacted before they enter local evidence.
    unsafe = replace(
        record,
        observed=("token sk-abcdefghijklmnop",),
        unknown=(),
    )
    assert "sk-abcdefghijklmnop" not in json.dumps(unsafe.as_dict())
    assert "[REDACTED]" in unsafe.observed[0]


def test_resolved_incident_becomes_replayable_deterministic_regression(db):
    record = _record(db)
    fixture = evidence.regression_fixture(record)
    assert fixture == evidence.regression_fixture(record)
    assert fixture["evidence"]["evidence_sha256"] == record.digest()
    assert fixture["case"]["unknown"] == ["inventory:hm", "story:badge"]

    def reproduces(action, observed, unknown):
        assert action == "move:up"
        assert observed == ("npc:scripted-blocker", "map:route-a")
        assert unknown == ("inventory:hm", "story:badge")
        return {"outcome": "blocked by unseen scripted obstacle", "failure_class": "prerequisite"}

    result = evidence.replay_fixture(fixture, reproduces)
    assert result.passed is True
    assert result.actual_failure_class == "prerequisite"

    def drifted_adapter(action, observed, unknown):
        return {"outcome": "moved freely", "failure_class": "none"}

    counterexample = evidence.replay_fixture(fixture, drifted_adapter)
    assert counterexample.passed is False
    assert counterexample.actual_outcome == "moved freely"

    def missing_failure_adapter(action, observed, unknown):
        return {"outcome": "blocked by unseen scripted obstacle"}

    missing_failure = evidence.replay_fixture(fixture, missing_failure_adapter)
    assert missing_failure.passed is False
    assert missing_failure.actual_failure_class is None
    assert "unverified" in missing_failure.reason

    def mismatched_failure_adapter(action, observed, unknown):
        return {
            "outcome": "blocked by unseen scripted obstacle",
            "failure_class": "scene",
        }

    mismatched_failure = evidence.replay_fixture(fixture, mismatched_failure_adapter)
    assert mismatched_failure.passed is False
    assert mismatched_failure.actual_failure_class == "scene"
    assert "failure class differs" in mismatched_failure.reason

    with pytest.raises(evidence.FixtureError):
        evidence.regression_fixture(
            replace(record, recovery_attempt=None, recovery_verified=False, resolved=False)
        )
    with pytest.raises(evidence.FixtureError):
        evidence.regression_fixture(replace(record, observed=()))


def test_verified_recovery_builds_advisory_lesson_with_evidence_lineage(db):
    record = _record(db)
    note = _note(record)
    active = evidence.eligible_recovery_notes(
        [record],
        [note],
        capability="navigation",
        failure_class="prerequisite",
    )
    assert active == (note,)
    lessons = evidence.recovery_lessons(
        [record],
        [note],
        capability="navigation",
        failure_class="prerequisite",
    )
    assert len(lessons) == 1
    assert lessons[0]["authority"] == "advisory"
    assert lessons[0]["evidence"] == [
        {"incident_id": "incident-a", "evidence_sha256": record.digest()}
    ]
    assert "Prerequisites:" in lessons[0]["text"]

    unverified = _record(db, "incident-b", verified=False, resolved=False)
    with pytest.raises(evidence.EvidenceError):
        _note(unverified, "note-b")
    assert evidence.eligible_recovery_notes(
        [unverified],
        [note],
        capability="navigation",
        failure_class="prerequisite",
    ) == ()
    assert evidence.recovery_lessons(
        [unverified],
        [note],
        capability="navigation",
        failure_class="prerequisite",
    ) == ()


def test_stale_or_incorrect_lesson_is_ignored_not_applied(db):
    record = _record(db)
    note = _note(record)

    # The underlying resolution changed after the note was captured.
    changed = replace(record, outcome="different current resolution")
    assert evidence.eligible_recovery_notes(
        [changed], [note], capability="navigation", failure_class="prerequisite"
    ) == ()
    assert evidence.recovery_lessons(
        [changed], [note], capability="navigation", failure_class="prerequisite"
    ) == ()

    # An explicitly retracted note and a note whose evidence is absent are inert.
    retracted = replace(note, status="retracted", status_reason="failed independent replay")
    missing = replace(
        note,
        note_id="note-missing",
        evidence=(evidence.EvidenceRef("absent-incident", "0" * 64),),
    )
    assert evidence.eligible_recovery_notes(
        [record], [retracted, missing], capability="navigation", failure_class="prerequisite"
    ) == ()
    assert evidence.recovery_lessons(
        [record], [retracted, missing], capability="navigation", failure_class="prerequisite"
    ) == ()
    assert evidence.eligible_recovery_notes(
        [record], [note], capability="navigation", failure_class="scene"
    ) == ()


def test_absent_or_invalid_evidence_stays_bounded(db):
    with pytest.raises(KeyError):
        _record(db, "absent-incident")
    with pytest.raises(evidence.EvidenceError):
        evidence.IncidentEvidence.from_dict({})
    record = _record(db)
    with pytest.raises(evidence.EvidenceError):
        replace(record, observed=tuple(f"fact-{index}" for index in range(evidence.MAX_FACTS + 1)))
    with pytest.raises(evidence.EvidenceError):
        replace(record, outcome="x" * (evidence.MAX_TEXT + 1))
    with pytest.raises(evidence.EvidenceError):
        replace(record, observed=("same",), unknown=("same",))
    with pytest.raises(evidence.EvidenceError):
        replace(record, recovery_verified=True, resolved=False)
    with pytest.raises(evidence.EvidenceError):
        evidence.RecoveryNote(
            note_id="note-empty",
            version=1,
            capability="navigation",
            failure_class="prerequisite",
            strategy="inspect state",
            prerequisites=(),
            evidence=(),
        )
    with pytest.raises(evidence.EvidenceError):
        evidence.replay_fixture({"kind": evidence.FIXTURE_KIND}, lambda *_: {})
    with pytest.raises(evidence.EvidenceError):
        evidence.KnowledgeBundle(records=(record, record))


def test_retention_is_owner_bounded_and_drops_orphan_lessons(db):
    first = _record(db, "incident-a")
    second = _record(db, "incident-b")
    bundle = evidence.KnowledgeBundle(
        records=(first, second),
        notes=(_note(first, "note-a"), _note(second, "note-b")),
    )
    retained = evidence.retain_bundle(bundle, max_records=1, max_notes=2)
    assert [item.incident_id for item in retained.bundle.records] == ["incident-b"]
    assert [item.note_id for item in retained.bundle.notes] == ["note-b"]
    assert retained.dropped_records == ("incident-a",)
    assert retained.dropped_notes == ("note-a",)

    empty = evidence.retain_bundle(bundle, max_records=0, max_notes=0)
    assert empty.bundle.records == ()
    assert empty.bundle.notes == ()
    with pytest.raises(evidence.EvidenceError):
        evidence.retain_bundle(bundle, max_records=-1)


def test_private_roundtrip_and_consented_public_export_strip_local_refs(db, tmp_path):
    record = _record(db)
    note = _note(record)
    private_only = _record(db, "incident-b")
    bundle = evidence.KnowledgeBundle(
        records=(record, private_only),
        notes=(note, _note(private_only, "note-b")),
    )
    path = tmp_path / "knowledge.json"
    evidence.save_bundle(path, bundle)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert evidence.load_bundle(path) == bundle

    with pytest.raises(evidence.ShareError):
        evidence.public_export(bundle)
    exported = evidence.public_export(bundle, consent=True)
    assert exported["records"] == []
    assert exported["notes"] == []
    assert exported["fixtures"] == []

    shareable_record = replace(record, shareable=True)
    shareable_note = replace(note, shareable=True)
    shared = evidence.public_export(
        evidence.KnowledgeBundle(records=(shareable_record,), notes=(shareable_note,)),
        consent=True,
    )
    assert len(shared["records"]) == 1
    assert shared["records"][0]["provenance"] == {"origin": "synthetic", "redacted": True}
    assert "source_ref" not in shared["records"][0]["provenance"]
    assert shared["fixtures"][0]["evidence"] == {
        "evidence_sha256": shareable_record.digest(),
        "incident_id": "incident-a",
    }
    assert shared["notes"][0]["evidence"] == [
        {"incident_id": "incident-a", "evidence_sha256": shareable_record.digest()}
    ]

    link = tmp_path / "link.json"
    link.symlink_to(path)
    with pytest.raises(evidence.EvidenceError):
        evidence.load_bundle(link)
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(evidence.EvidenceError):
        evidence.load_bundle(bad)
    with pytest.raises(evidence.EvidenceError):
        evidence.load_bundle(path, max_bytes=8)


def test_load_bundle_open_does_not_follow_a_substituted_symlink(db, tmp_path, monkeypatch):
    bundle = evidence.KnowledgeBundle(records=(_record(db),))
    target = tmp_path / "knowledge.json"
    evidence.save_bundle(target, bundle)
    link = tmp_path / "knowledge-link.json"
    link.symlink_to(target)

    # Even if a pre-check is fooled, the single open/read descriptor must not follow.
    monkeypatch.setattr(Path, "is_symlink", lambda self: False)
    with pytest.raises(evidence.EvidenceError):
        evidence.load_bundle(link)
