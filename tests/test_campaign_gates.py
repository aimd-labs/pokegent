"""RED-first separate campaign gates (#135/R09): synthetic caller labels only.

Main story, postgame, general exploration and supported-action coverage stay
separate gates: each row carries one gate, per-gate tallies are reported
without pooling, and repeated labels for one attempt in one gate are refused.
No ROM, saves or network are involved.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pokegent.evaluation_campaign import (
    GATES,
    CampaignAttempt,
    CampaignAttemptRejected,
    summarize_attempts,
)
from pokegent.evaluation_manifest import project_attempt
from tools.campaign_report import ReportError, build_report

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = json.loads(
    (ROOT / "docs/benchmarks/scenario-manifest.example.json").read_text(encoding="utf-8")
)


def attempt(campaign_id="campaign-a", attempt_id="attempt-1", cohort_id="cohort-1",
            status="completed", gate="main_story", interventions=0):
    return CampaignAttempt(
        campaign_id=campaign_id, attempt_id=attempt_id, cohort_id=cohort_id,
        status=status, gate=gate, operator_interventions=interventions,
    )


def test_gates_are_the_four_declared_separate_gates():
    assert GATES == ("main_story", "postgame", "general_exploration",
                     "supported_action_coverage")


def test_missing_gate_is_rejected_not_defaulted():
    with pytest.raises(TypeError):
        CampaignAttempt(campaign_id="campaign-a", attempt_id="attempt-1",
                        cohort_id="cohort-1", status="completed",
                        operator_interventions=0)


@pytest.mark.parametrize("gate", [None, 7, True, "Main_Story", "credits", ""])
def test_invalid_gate_is_rejected_without_echoing(gate):
    with pytest.raises(CampaignAttemptRejected) as caught:
        attempt(gate=gate)
    assert "post-credits" not in str(caught.value)


def test_gates_are_tallied_separately_and_never_pooled():
    report = summarize_attempts([
        attempt(attempt_id="story-done", gate="main_story", status="completed"),
        attempt(attempt_id="story-assisted", gate="main_story", status="completed",
                interventions=3),
        attempt(attempt_id="story-failed", gate="main_story", status="failed"),
        attempt(attempt_id="post-done", gate="postgame", status="completed"),
        attempt(attempt_id="explore-censored", gate="general_exploration",
                status="censored"),
        attempt(attempt_id="coverage-planned", gate="supported_action_coverage",
                status="planned"),
    ], enabled=True)
    gates = report["gates"]
    assert gates["main_story"]["started"] == 3
    assert gates["main_story"]["reported_unassisted_completed"] == 1
    assert gates["main_story"]["assisted"] == 1
    assert gates["postgame"]["started"] == 1
    assert gates["postgame"]["reported_unassisted_completed"] == 1
    assert gates["general_exploration"]["started"] == 1
    assert gates["general_exploration"]["completed"] == 0
    assert gates["supported_action_coverage"]["started"] == 0
    assert gates["supported_action_coverage"]["planned"] == 1
    # Global counts stay the whole-batch view; gate rows are never summed into
    # a single completion gate.
    assert report["counts"]["started"] == 5
    assert sum(row["started"] for row in gates.values()) == report["counts"]["started"]


def test_repeated_attempt_labels_for_a_new_gate_are_not_duplicates():
    report = summarize_attempts([
        attempt(attempt_id="shared", gate="main_story", status="completed"),
        attempt(attempt_id="shared", gate="postgame", status="failed"),
    ], enabled=True)
    assert report["counts"]["supplied"] == 2
    assert report["cohorts"][0]["gates"]["main_story"]["completed"] == 1
    assert report["cohorts"][0]["gates"]["postgame"]["failed"] == 1


def test_repeated_attempt_in_the_same_gate_is_refused():
    with pytest.raises(CampaignAttemptRejected, match="duplicate"):
        summarize_attempts([
            attempt(attempt_id="shared", gate="main_story", status="completed"),
            attempt(attempt_id="shared", gate="main_story", status="failed"),
        ], enabled=True)


def test_disabled_summary_stays_inert_with_gates_present():
    def poison():
        raise AssertionError("disabled summarizer consumed its input")
        yield

    report = summarize_attempts(poison())
    assert report == {"kind": "campaign_attempt_summary/1", "enabled": False,
                      "evaluated": False, "eligibility": "not_evaluated"}


def test_manifest_projection_carries_the_gate_field():
    projected = project_attempt(EXAMPLE, cohort_id="cohort-1", enabled=True)
    assert projected.gate == "main_story"


def test_report_rejects_a_manifest_without_a_gate(tmp_path):
    bad = dict(EXAMPLE)
    bad.pop("gate")
    path = tmp_path / "nogate.json"
    path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(CampaignAttemptRejected, match="gate"):
        build_report([str(path)], cohort_id="cohort-1", enabled=True)


def test_report_rejects_an_unknown_gate_without_echo(tmp_path):
    path = tmp_path / "badgate.json"
    path.write_text(json.dumps(dict(EXAMPLE, gate="credits-tour")), encoding="utf-8")
    with pytest.raises((ReportError, CampaignAttemptRejected)) as caught:
        build_report([str(path)], cohort_id="cohort-1", enabled=True,
                     validate_manifests=True)
    assert "credits-tour" not in str(caught.value)


def test_validated_report_exposes_per_gate_cohort_tallies(tmp_path):
    receipt = "ab" * 32
    path = tmp_path / "postgame.json"
    path.write_text(json.dumps(dict(EXAMPLE, gate="postgame", status="completed",
                                    result_receipt_sha256=receipt)), encoding="utf-8")
    report = build_report([str(path)], cohort_id="cohort-1", enabled=True,
                          validate_manifests=True)
    cohort = report["cohorts"][0]
    assert cohort["gates"]["postgame"]["reported_unassisted_completed"] == 1
    assert cohort["gates"]["main_story"]["started"] == 0
    assert report["gates"]["postgame"]["started"] == 1
