# System One validation probe (Part of #134)

Status: documentation for `tools/systemone_validation_probe.py`. Synthetic evidence tooling for
one bounded slice of #134. It is not a benchmark result, grants nothing, and does not complete
[#134](https://github.com/aimd-labs/pokegent/issues/134), which stays open.

## Scope

The probe sends ONE representative decision frame per Decider scene through the configured
provider adapter and reports, per scene, the decider-shaped answer, the reported response
identity and the round-trip latency. It selects the wire protocol explicitly
(`systemone` or `openai-chat`), sends an optional request selector, and requires every request
to use the endpoint of the selected protocol. With no `--live-url` it runs against an
in-process synthetic server on loopback, so the checks are CI-safe: no network, no ROM, no
save, no credentials.

```sh
python -m tools.systemone_validation_probe --json
python -m tools.systemone_validation_probe --expected-model <expected-id> --json
```

## Identity: verified, observed, unverified

Identity is a property of the evidence that arrived for that scene, not of how the call was
configured. The identity partition covers every row, including a row that failed another
assertion, and is reported separately from the passing-scene counts.

With `--expected-model`, a scene that reports exactly that nonempty id and otherwise passes is
`PASS` with `identity: "verified"`. A mismatch or a missing id is `FAIL` with
`identity: "unverified"`. An exact comparison is all the probe makes: it compares the string the
endpoint reported with the string the operator expects, and it assumes no provider family, model
family or weights revision.

Without `--expected-model`, a nonempty reported id is `OBSERVED` with
`identity: "observed"`. That is observation only, not verified provider identity: a self-reported
model string cannot confirm which provider or weights answered, so it is reported separately from
exact-match `PASS` and counted as `identity_observed_scenes`, never as
`identity_verified_scenes`. A missing reported id still fails, and it is `unverified`, not
`observed`: there was nothing to observe.

`identity_verified_scenes`, `identity_observed_scenes` and `identity_unverified_scenes` are
evidence totals over every row and always sum to the number of scenes. A matched-but-slow row is
counted as `verified` (and as a latency failure); an observed-but-slow row is counted as
`observed` (and as a latency failure); a missing or mismatched id is `unverified` whatever else
failed. The report also prints the separate passing-scene counts, so identity evidence never
turns a failed scene into a PASS or grants eligibility.

## Latency is its own figure

A scene whose identity matched but whose round trip exceeded the 1.0 s budget is a latency
failure, never a false identity mismatch: the row keeps its identity evidence, its `error` names
the budget, and `latency_over_budget_scenes` counts it separately. A reply abandoned by the
transport before it arrives is an error row with no identity evidence at all.

Exit codes: 0 when every scene passed its assertions (identity may still be observation only),
1 when an assertion failed, 2 for configuration or an unreachable endpoint.

## What it does not measure

The probe measures neither scene reliability nor anything else on the #134 acceptance list. It
produces no labeled accuracy, no measured scene reliability, no disagreement count, no verified
progress and no native calibration, and it grants no Shadow, Guarded or Expanded authority. Every
result carries `scene_eligibility: "not_evaluated"`, `authority_granted: false` and
`native_calibration: "not_run"`, so eligibility stays fail closed: no scene and no run is ever
marked eligible by a probe result, and the acceptance evidence for #134 comes from the
[evaluation protocol](evaluation-protocol.md) and the
[calibration scene eligibility](calibration-scene-eligibility.md) report, not from this tool.

## Synthetic example

Invented identity strings only, against the in-process synthetic server.

```python
from tools.systemone_validation_probe import SYNTHETIC_RESPONSE_MODEL, run_probe

observed = run_probe()
assert observed.expected_model is None
assert observed.exit_code == 0
assert all(r.status == "OBSERVED" and r.identity == "observed" for r in observed.results)
assert (observed.verified, observed.observed) == (0, len(observed.results))

verified = run_probe(expected_model="synthetic-expected-v1")
assert verified.exit_code == 0
assert all(r.status == "PASS" and r.identity == "verified" for r in verified.results)
assert (verified.verified, verified.observed) == (len(verified.results), 0)

print(f"probe separates observation from verification; synthetic id "
      f"{SYNTHETIC_RESPONSE_MODEL!r} was never assumed to be a live provider")
```
