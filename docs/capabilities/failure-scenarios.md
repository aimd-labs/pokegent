# Capability failure baseline

This directory records the #618 assessment of gameplay failures. The additive surface is a
small, ROM-free layer between existing producer facts and the capability inventory; it does not
change player behavior or add a second tracker.

## Failure layers

`pokegent.failure_layers` classifies an episode by the first producer-written condition that
invalidated or preceded the attempted action:

| layer | meaning |
| --- | --- |
| `observation_missing_or_invalid` | No trustworthy current observation; downstream use is blocked. |
| `scene_recognition` | The observation is usable but no supported scene/owner claims it. |
| `option_missing_or_filtered` | A proven-legal expected action was not offered by the frame. |
| `prerequisite_unavailable` | A producer-proven badge, carrier, item or story prerequisite is absent. |
| `model_choice_wrong` | A fresh valid frame admitted the selected option and an independent producer fact (`objective_relation`, `route_relation` or `serves_objective`, or a `selection_reason` naming one of those recognized relations) proves that option serves no objective. |
| `executor_or_transition` | The action/transition did not execute, complete or reach the expected state. |
| `outcome_verification` | The expected state was observed (or the action applied) but verification failed. |
| `timing_stale` | A stale frame, scene change, busy scene or old decision invalidated the attempt. |
| `unknown_or_ambiguous` | The recorded signals do not establish a layer. |
| `none` | A successful control episode. |

The classifier reuses `ErrorCode`, option `Legality` and producer facts. It never reads RAM,
saves, model responses or logs. A missing boolean means **unknown**, never absence. Option
filtering requires `expected_legal: true`; model blame requires a positive `observation_valid: true`,
`scene_recognized: true` and `stale: false`, an offered frame that contains both the expected and
the selected option, `selected_option_admitted: true`, and one independent fact that the selected
option does not serve the objective. A differing option id alone is not model blame: two equally
legal routes stay `unknown_or_ambiguous` and record the `wrong_choice_evidence` gap. A neutral
selection note, a positive reason, or positive and negative route facts that disagree do not
support model blame either. Explicit ambiguity, and any contradictory producer signal, force
`unknown_or_ambiguous`; a contradiction is reported by the keys that assert it and never resolved
by group order. Equal values decoded independently are a restatement, while differing values or a
`bool`/`int` type mismatch remain contradictions. When several facts are present, the lower layer
in the table wins and the others remain secondary candidates.

## Scenario inventory

`failure-scenarios.yaml` is schema version 1. Required top-level fields are `schema_version`,
`baseline_commit` and `scenarios`. Each scenario records:

- `id`, `title`, optional `issue`, `outcome` (`failure`, `success` or `prevented`);
- `capability_ids` from `taxonomy.yaml`;
- `expected` context and `signals` consumed by `classify_incident`;
- the reviewed `primary_layer`, optional `secondary_layers`, and `evidence`;
- optional `notes` describing the concrete reproduction and its limits.

`outcome: success` must classify as `none`; every other outcome must classify as a failure
layer. The baseline report rejects a reviewed primary that the recorded signals do not support.

Each evidence entry has a `kind`:

- `report`: a tracked issue/PR report or the commit carrying the reproduction note;
- `static_inspection`: a source or contract inspected at the named `commit`;
- `synthetic`: a ROM-free test or invented fixture exercising the recorded signals;
- `native`: a live emulator/game observation with its own receipt.

`available_in_baseline: false` marks evidence that is cited but absent from this baseline (for
example a fix still on another branch). Such evidence remains visible but is never counted as
available or promoted into a capability claim. Native evidence is never inferred from a
synthetic test.

## Capability rows

`compatibility.yaml` keeps implementation and native verification separate:

- `implementation: present | partial | gap | unknown | not_applicable`;
- `recognized: true` marks an explicitly recognized mechanic that is not implemented;
- `native_verified` is only `true` with a real native receipt.

The report maps `present` to supported, `gap` to unsupported and `unknown` to unknown, while
`partial` remains partial. It reports each count against an explicit denominator as well as
failure scenarios that touch implemented (`present`/`partial`) versus recognized-but-unimplemented
(`gap`) capabilities.

## Reproduce

```sh
python tools/capability_baseline.py docs/capabilities/failure-scenarios.yaml \
  --capabilities docs/capabilities/compatibility.yaml --check-references
python tools/capability_baseline.py docs/capabilities/failure-scenarios.yaml \
  --capabilities docs/capabilities/compatibility.yaml --format markdown
```

The JSON output is deterministic. `--check-references` additionally verifies that cited
sources and `file.py::test_name` references exist in a clean exported copy of the tracked HEAD
tree (`git archive`; symlinks are rejected before reading, and the test name must be an AST
`def`), and it makes no content, native or passing-test claim. A malformed document, mismatched
primary layer, duplicate id,
unsupported capability row or missing reference fails closed with a field-level error and no
echoed private value. The report is offline: it reads the two caller-named paths and, only with
`--check-references`, the cited tracked paths inside that export.
