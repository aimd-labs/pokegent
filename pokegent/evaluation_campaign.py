"""Default-off campaign attempt denominators (#138/R09): caller labels only, no certification."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from typing import Any

MAX_ATTEMPTS, MAX_IDENTITY = 1000, 128
SUMMARY_KIND = "campaign_attempt_summary/2"
STATUSES = ("planned", "completed", "failed", "timed_out", "censored", "infrastructure_invalid")
#: One row per gate: main story, postgame, general exploration and
#: supported-action coverage stay separate and are never pooled into one gate.
GATES = ("main_story", "postgame", "general_exploration", "supported_action_coverage")
FIELDS = ("supplied", "planned", "started", "completed", "failed", "timed_out", "censored",
          "infrastructure_invalid", "assisted", "reported_unassisted_completed")
LIMITS = {
    "labels": "caller_supplied_not_certification",
    "receipts_and_native_completion": "not_verified",
    "independence_and_comparable_cohorts": "not_verified",
    "missing_or_invalid_rows": "rejected_not_omitted",
    "rate_denominator": "reported_unassisted_completed/started",
    "statistics_and_authority": "no confidence interval, reliability threshold or authority",
    "gates": "per-row caller labels; gates never pooled; target_not_certified",
}


class CampaignAttemptRejected(ValueError):
    """Malformed campaign-attempt request; row details are never echoed."""


def _gate(value: Any) -> str:
    if type(value) is not str or value not in GATES:
        raise CampaignAttemptRejected(f"gate must be one of {GATES}")
    return value


def _identity(value: Any, name: str) -> str:
    if type(value) is not str or not value.strip() or len(value) > MAX_IDENTITY:
        raise CampaignAttemptRejected(f"{name} must be nonblank and at most {MAX_IDENTITY} chars")
    return value


def _validate(attempt: CampaignAttempt) -> None:
    _identity(attempt.campaign_id, "campaign_id")
    _identity(attempt.attempt_id, "attempt_id")
    _identity(attempt.cohort_id, "cohort_id")
    if type(attempt.status) is not str or attempt.status not in STATUSES:
        raise CampaignAttemptRejected(f"status must be one of {STATUSES}")
    _gate(attempt.gate)
    interventions = attempt.operator_interventions
    if type(interventions) is not int or interventions < 0:
        raise CampaignAttemptRejected("operator_interventions must be an int >= 0")


@dataclass(frozen=True)
class CampaignAttempt:
    """One caller-labeled campaign attempt; not verified by this module."""

    campaign_id: str
    attempt_id: str
    cohort_id: str
    status: str
    gate: str
    operator_interventions: int

    def __post_init__(self) -> None:
        _validate(self)


def _collect(attempts: Iterable[CampaignAttempt]) -> list[CampaignAttempt]:
    if isinstance(attempts, (str, bytes, bytearray)):
        raise CampaignAttemptRejected("attempts must be an iterable of CampaignAttempt")
    try:
        materialized = list(islice(iter(attempts), MAX_ATTEMPTS + 1))
    except TypeError:
        raise CampaignAttemptRejected("attempts must be an iterable of attempts") from None
    if len(materialized) > MAX_ATTEMPTS:
        raise CampaignAttemptRejected(f"attempts exceeds {MAX_ATTEMPTS}")
    return materialized


def _tally(rows: Iterable[CampaignAttempt]) -> dict[str, int]:
    counts = dict.fromkeys(FIELDS, 0)
    for attempt in rows:
        counts["supplied"] += 1
        counts[attempt.status] += 1
        counts["started"] += int(attempt.status != "planned")
        assisted = attempt.status != "planned" and attempt.operator_interventions > 0
        counts["assisted"] += int(assisted)
        counts["reported_unassisted_completed"] += int(
            attempt.status == "completed" and attempt.operator_interventions == 0)
    return counts


def _rate(counts: dict[str, int]) -> float | None:
    if not counts["started"]:
        return None
    return counts["reported_unassisted_completed"] / counts["started"]


def _gate_summary(rows: Iterable[CampaignAttempt]) -> dict[str, Any]:
    """One gate's row tally plus its own rate over that gate's started rows."""
    counts = _tally(rows)
    return {**counts, "reported_unassisted_completion_rate": _rate(counts)}


def _physical_attempts(rows: Iterable[CampaignAttempt]) -> int:
    """Count distinct campaign attempts, not gate labels."""
    return len({(attempt.campaign_id, attempt.attempt_id) for attempt in rows})


def summarize_attempts(
    attempts: Iterable[CampaignAttempt], *, enabled: bool = False
) -> dict[str, Any]:
    """Count caller-labeled attempts only when ``enabled is True``; otherwise inert."""
    if type(enabled) is not bool:
        raise CampaignAttemptRejected("enabled must be a bool")
    if not enabled:
        return {"kind": SUMMARY_KIND, "enabled": False, "evaluated": False,
                "eligibility": "not_evaluated"}
    materialized = _collect(attempts)
    seen: set[tuple[str, str, str]] = set()
    physical_metadata: dict[tuple[str, str], tuple[str, str]] = {}
    grouped: dict[tuple[str, str], list[CampaignAttempt]] = {}
    for attempt in materialized:
        if not isinstance(attempt, CampaignAttempt):
            raise CampaignAttemptRejected("attempts must contain CampaignAttempt values")
        _validate(attempt)
        key = (attempt.campaign_id, attempt.attempt_id, attempt.gate)
        if key in seen:
            raise CampaignAttemptRejected(
                "duplicate (campaign_id, attempt_id, gate) attempt")
        seen.add(key)
        physical = (attempt.campaign_id, attempt.attempt_id)
        metadata = (attempt.cohort_id, attempt.status)
        previous = physical_metadata.get(physical)
        if previous is not None and previous != metadata:
            raise CampaignAttemptRejected(
                "attempt metadata conflicts across gates")
        physical_metadata[physical] = metadata
        grouped.setdefault((attempt.campaign_id, attempt.cohort_id), []).append(attempt)
    row_counts = _tally(materialized)
    cohorts = []
    for key in sorted(grouped):
        rows = grouped[key]
        cohorts.append({
            "campaign_id": key[0], "cohort_id": key[1],
            "row_counts": _tally(rows), "physical_attempts": _physical_attempts(rows),
            "gates": {gate: _gate_summary([item for item in rows if item.gate == gate])
                      for gate in GATES},
        })
    return {
        "kind": SUMMARY_KIND, "enabled": True, "evaluated": True,
        "eligibility": "not_evaluated", "native_verification": "not_evaluated",
        "row_counts": row_counts, "physical_attempts": _physical_attempts(materialized),
        "cohorts": cohorts, "gates": {gate: _gate_summary(
            [item for item in materialized if item.gate == gate]) for gate in GATES},
        "limits": dict(LIMITS), "attempt_cap": MAX_ATTEMPTS,
    }
