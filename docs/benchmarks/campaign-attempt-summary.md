# Campaign attempt summary (R09/#138)

Status: documentation for the default-off `pokegent.evaluation_campaign` helper. It consumes
caller-supplied labels only; this is not a benchmark result and grants nothing.

See [parsed manifest batch summary](manifest-batch-summary.md) for the dictionary-batch wrapper.

## Scope

`summarize_attempts(attempts, *, enabled=False)` turns `CampaignAttempt` records into counts and
per-gate rates. It emits `campaign_attempt_summary/2`; the required gate changed the report shape,
so the old `/1` shape is not produced. It is not a schema validator beyond its own frozen records,
not a manifest loader, and not a runtime or persistence store. It does not validate receipts,
native outcomes, independence or cohort comparability.

## Attempt fields

- `campaign_id`, `attempt_id`, `cohort_id`: nonblank strings of at most 128 characters.
- `status`: the row's gate outcome, one of `planned`, `completed`, `failed`, `timed_out`,
  `censored`, `infrastructure_invalid`. The same physical attempt may have different gate
  outcomes; `status` is not required to be a single physical-run status.
- `gate`: one of `main_story`, `postgame`, `general_exploration`,
  `supported_action_coverage`; the gates stay separate and are never pooled into one
  gate. There is no default: a missing `gate` is a rejected row.
- `operator_interventions`: integer >= 0; booleans and other numeric types are rejected.

Records are frozen. Invalid rows raise `CampaignAttemptRejected`; row details are not echoed.

## Default-off and bounded input

`enabled` must be a real `bool` and defaults to `False`. A disabled call returns an inert report
(`enabled: false`, `evaluated: false`, `eligibility: not_evaluated`) without touching the input
iterable. Enabled calls materialize at most `MAX_ATTEMPTS + 1` rows (1000 + 1); a 1001st row is
refused instead of silently truncated. Duplicate `(campaign_id, attempt_id, gate)` rows are
refused even when the rows claim different cohorts. The same attempt id labeled for two different
gates is not a duplicate: it is one physical attempt with separate gate labels, and it is counted
once in `physical_attempts`. Rows for one physical attempt must agree on `cohort_id` across
gates; conflicting cohort metadata is refused instead of splitting one attempt across cohorts.
Gate outcomes may differ: a run that completes main story and fails or times out in postgame is
one physical attempt with independent gate outcomes, not conflicting metadata.

## Denominator rules

Every non-`planned` status counts as started, including `failed`, `timed_out`, `censored` and
`infrastructure_invalid`. `planned` rows stay visible in `supplied`/`planned` but not in the
denominator. `assisted` counts started attempts with `operator_interventions > 0` and is reported
separately. `reported_unassisted_completed` counts only `completed` rows with zero interventions.
Every rate is `reported_unassisted_completed / started` within its own gate. The `gates` mapping
holds one independent tally and rate per gate, both globally and inside each cohort row; each
gate entry carries its own `started` denominator. A gate rate is never pooled into a global or
per-cohort completion rate, and the >=90% main-story target stays a proposal the helper does not
certify. `row_counts` counts gate-labeled rows, while `physical_attempts` counts distinct
`(campaign_id, attempt_id)` pairs; the two differ when one attempt carries several gate labels.
Cohorts are sorted and kept separate. A zero-start value, including an enabled call with no rows
or a gate whose rows are all `planned`, yields `None`, never 0 or an exception.

## What the numbers do not mean

The counts are caller labels: `limits` records `caller_supplied_not_certification`, and
`native_verification` stays `not_evaluated`. The helper does not verify receipts or native
completion, prove independence or pooling suitability, or decide success, release or eligibility.
It does not change the research proposal's acceptance gates and must not be cited as a benchmark
result.

## Synthetic example

This invented example uses one cohort with an unassisted completion, an `infrastructure_invalid`
start and a `planned` postgame row. Enabled row counts show `started=2` and `planned=1` across
three physical attempts; the main-story gate reports `0.5` over its two started rows, while the
zero-start postgame gate reports `None`. Disabled is inert and empty starts report `None` per gate.

```python
from pokegent.evaluation_campaign import CampaignAttempt, summarize_attempts

rows = [
    CampaignAttempt(campaign_id="c", attempt_id="done", cohort_id="cohort", status="completed", gate="main_story", operator_interventions=0),
    CampaignAttempt(campaign_id="c", attempt_id="infra", cohort_id="cohort", status="infrastructure_invalid", gate="main_story", operator_interventions=0),
    CampaignAttempt(campaign_id="c", attempt_id="planned", cohort_id="cohort", status="planned", gate="postgame", operator_interventions=0),
]

enabled = summarize_attempts(rows, enabled=True)
disabled = summarize_attempts(rows)
empty = summarize_attempts([], enabled=True)

print("enabled row counts:", enabled["row_counts"])
print("main-story rate:", enabled["gates"]["main_story"]["reported_unassisted_completion_rate"])
print("disabled evaluated:", disabled["evaluated"])
print("empty postgame rate:", empty["gates"]["postgame"]["reported_unassisted_completion_rate"])

assert enabled["row_counts"]["started"] == 2
assert enabled["row_counts"]["planned"] == 1
assert enabled["physical_attempts"] == 3
assert enabled["gates"]["main_story"]["started"] == 2
assert enabled["gates"]["main_story"]["reported_unassisted_completion_rate"] == 0.5
assert enabled["gates"]["postgame"]["planned"] == 1
assert enabled["gates"]["postgame"]["reported_unassisted_completion_rate"] is None
assert enabled["cohorts"][0]["gates"]["main_story"][
    "reported_unassisted_completion_rate"] == 0.5
assert "reported_unassisted_completion_rate" not in enabled
assert disabled == {"kind": "campaign_attempt_summary/2", "enabled": False,
                    "evaluated": False, "eligibility": "not_evaluated"}
assert empty["physical_attempts"] == 0
assert empty["gates"]["main_story"]["reported_unassisted_completion_rate"] is None
print("synthetic labels only: no native completion, independence or eligibility claim")
```
