# Incident evidence and recovery knowledge

Status: additive local seam from [#622](https://github.com/aimd-labs/pokegent/issues/622), part of
the capability-resilience work tracked by [#617](https://github.com/aimd-labs/pokegent/issues/617).
It extends the existing [run ledger](run-ledger.md); it is not a second telemetry service, a
knowledge server, or a walkthrough route store. Related existing lanes remain
[#137](https://github.com/aimd-labs/pokegent/issues/137) (regression evidence),
[#133](https://github.com/aimd-labs/pokegent/issues/133) (recovery) and
[#180](https://github.com/aimd-labs/pokegent/issues/180) (navigation incidents). Do not open a
duplicate incident ticket for a re-diagnosed symptom. Issue #622 remains open for integrating
this seam with an actual deterministic regression/lesson suite and independently verified lineage;
this module records caller attestations only.

This module is offline and read-only with respect to gameplay. It does not read RAM, open a
save/ROM/screenshot, press an input, call a provider, edit source, or write a ledger row. The
caller supplies diagnosed facts and remains the only executor writer. Current RAM verification and
executor legality always win over a note.

## Bounded incident record

`pokegent.incident_evidence.IncidentEvidence` is the minimal shared record:

| Field | Meaning |
|---|---|
| `incident_id` | Stable local incident identity. |
| `capability` | Capability lane, for example `navigation`. |
| `failure_class` | One failure taxonomy layer from `pokegent.failure_layers`. |
| `observed` / `unknown` | Bounded facts that were observed, and facts that remain unknown. |
| `action` / `outcome` | The attempted action and the observed result. |
| `recovery_attempt` | What was tried after diagnosis, when anything was tried. |
| `recovery_verified` / `resolved` | Caller-attested result; the module records but does not independently verify it. Attested recovery requires a resolved incident. |
| `provenance` | Inert source/event/save/segment labels, or an invented synthetic source. |
| `related_issues` | Existing defect links; these are metadata, not evidence. |
| `shareable` | Owner permission for the optional public projection. |

Missing facts stay in `unknown`; they are never inferred from a note. Text is normalized, checked
for control characters and bounded. Secret-looking token values are masked with the same redactor
as the event log before the record is accepted.

`record_from_ledger(db, incident_id, ...)` joins the existing `incidents` and `runs` rows only to
copy `source_ref`, `source_event_id`, save identity and segment identity. It does not open a
referenced path. A missing ledger incident raises `KeyError`; invalid or oversized evidence raises
`EvidenceError`. The caller-supplied `recovery_verified` and `resolved` booleans are attestations,
not verification performed by this module. The record's `digest()` is a stable SHA-256 of the
evidence facts, action, outcome, recovery result and provenance, excluding owner-sharing permission
and issue metadata.

## Regression fixtures and replay

A resolved incident with at least one observed fact converts to one deterministic
`incident-fixture/1` object. The fixture contains only invented/local facts, the attempted action,
the expected failure class/outcome and the evidence digest. Unresolved incidents cannot become
fixtures.

`replay_fixture(fixture, adapter)` passes the bounded action and observed/unknown facts to a
caller-supplied deterministic adapter. The adapter may read its own current state, but this seam
never executes input and never treats a stale result as success. A replay passes only when both
the outcome and the asserted failure class match. A differing outcome, a missing failure class or a
differing failure class returns `passed=False` with the expected and actual result; a missing class
is reported as unverified rather than a pass. The test in `tests/test_incident_evidence.py`
exercises one synthetic replayable regression and controls for drifted, missing and mismatched
fields.

## Recovery notes

`RecoveryNote` is a versioned, advisory strategy plus prerequisites and evidence references.
`build_recovery_note` refuses any incident that is not resolved and caller-attested as verified, so
an optimistic completion message cannot become reusable knowledge. Notes are separate from current
RAM state and never contain an action list.

`eligible_recovery_notes(...)` returns a note only when it is active, matches the requested
capability/failure class, and every evidence reference still exists with the same resolved,
attested digest. A stale, retracted, missing or changed-evidence note is ignored. In particular a
note whose underlying resolution changed after capture is ineligible. `recovery_lessons(...)`
returns only bounded advisory text with `authority: "advisory"`; it does not mutate options,
bypass a pause, or cause an executor call. An unverified or absent note therefore produces an empty
lesson list and no behavior change.

## Retention, sharing and provenance

`KnowledgeBundle` is an owner-controlled local artifact with bounded record/note counts.
`save_bundle` writes an explicit regular file atomically with mode `0600`; `load_bundle` opens one
no-follow descriptor, verifies it is a bounded regular file and reads at most `max_bytes + 1` bytes
from that same descriptor. It refuses symlinks and never creates or follows a reference.
`retain_bundle(bundle, max_records=..., max_notes=...)` keeps the newest owner-supplied entries and
drops notes whose evidence records were removed. Retention never deletes files; the owner decides
when to save or remove a local artifact.

`public_export(bundle, consent=True)` requires explicit owner consent. It includes only records and
active, still-eligible notes marked `shareable`, strips local source/event/save/segment references,
and keeps evidence digests. The default refusal is intentional. Keep private saves, screenshots,
logs, ROM-derived tables and generated game data outside the repository; a clean public export does
not by itself establish that owner-supplied fact text is safe or non-copyrighted.
