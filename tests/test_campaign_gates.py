"""RED-first separate campaign gates (#135/R09): synthetic caller labels only.

Main story, postgame, general exploration and supported-action coverage stay
separate gates: each row carries one gate, per-gate tallies and rates are
reported without pooling, and one physical attempt is never counted as
several attempts. No ROM, saves or network are involved.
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
from pokegent.evaluation_manifest import SCHEMA_VERSION, project_attempt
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


def test_gates_are_tallied_and_rated_separately_and_never_pooled():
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
    assert gates["main_story"]["reported_unassisted_completion_rate"] == 1 / 3
    assert gates["postgame"]["started"] == 1
    assert gates["postgame"]["reported_unassisted_completed"] == 1
    assert gates["postgame"]["reported_unassisted_completion_rate"] == 1.0
    assert gates["general_exploration"]["started"] == 1
    assert gates["general_exploration"]["completed"] == 0
    assert gates["general_exploration"]["reported_unassisted_completion_rate"] == 0.0
    assert gates["supported_action_coverage"]["started"] == 0
    assert gates["supported_action_coverage"]["planned"] == 1
    assert gates["supported_action_coverage"]["reported_unassisted_completion_rate"] is None
    # Row counts stay the whole-batch view; the ambiguous pooled completion
    # rate is gone, and physical attempts are counted separately.
    assert report["row_counts"]["started"] == 5
    assert report["physical_attempts"] == 6
    assert "counts" not in report
    assert "reported_unassisted_completion_rate" not in report
    assert sum(row["started"] for row in gates.values()) == report["row_counts"]["started"]


def test_one_physical_attempt_across_gates_counts_rows_not_attempts():
    report = summarize_attempts([
        attempt(attempt_id="shared", gate=gate, status="completed")
        for gate in GATES
    ], enabled=True)
    assert report["row_counts"]["supplied"] == 4
    assert report["row_counts"]["started"] == 4
    assert report["physical_attempts"] == 1
    assert report["cohorts"][0]["row_counts"]["supplied"] == 4
    assert report["cohorts"][0]["physical_attempts"] == 1
    for gate in GATES:
        assert report["gates"][gate]["started"] == 1
        assert report["gates"][gate]["reported_unassisted_completion_rate"] == 1.0


def test_same_attempt_allows_distinct_gate_outcomes_without_double_counting():
    report = summarize_attempts([
        attempt(attempt_id="shared", gate="main_story", status="completed"),
        attempt(attempt_id="shared", gate="postgame", status="failed"),
    ], enabled=True)
    assert report["physical_attempts"] == 1
    assert report["cohorts"][0]["physical_attempts"] == 1
    assert report["row_counts"]["completed"] == 1
    assert report["row_counts"]["failed"] == 1
    assert report["gates"]["main_story"]["completed"] == 1
    assert report["gates"]["main_story"][
        "reported_unassisted_completion_rate"] == 1.0
    assert report["gates"]["postgame"]["failed"] == 1
    assert report["gates"]["postgame"][
        "reported_unassisted_completion_rate"] == 0.0


def test_one_attempt_with_conflicting_cohort_across_gates_is_refused():
    with pytest.raises(CampaignAttemptRejected, match="conflict"):
        summarize_attempts([
            attempt(attempt_id="shared", gate="main_story", cohort_id="cohort-1",
                    status="completed"),
            attempt(attempt_id="shared", gate="postgame", cohort_id="cohort-2",
                    status="completed"),
        ], enabled=True)


def test_repeated_attempt_in_the_same_gate_is_refused():
    with pytest.raises(CampaignAttemptRejected, match="duplicate"):
        summarize_attempts([
            attempt(attempt_id="shared", gate="main_story", status="completed"),
            attempt(attempt_id="shared", gate="main_story", status="failed"),
        ], enabled=True)


def test_zero_start_per_gate_reports_null_rate_not_zero():
    report = summarize_attempts([
        attempt(attempt_id="planned", gate="main_story", status="planned"),
    ], enabled=True)
    assert report["row_counts"]["started"] == 0
    assert report["physical_attempts"] == 1
    assert report["gates"]["main_story"]["planned"] == 1
    assert report["gates"]["main_story"]["started"] == 0
    assert report["gates"]["main_story"]["reported_unassisted_completion_rate"] is None
    assert report["gates"]["postgame"]["reported_unassisted_completion_rate"] is None
    assert report["cohorts"][0]["gates"]["main_story"][
        "reported_unassisted_completion_rate"] is None


def test_empty_summary_has_zero_physical_attempts_and_null_gate_rates():
    report = summarize_attempts([], enabled=True)
    assert report["row_counts"]["supplied"] == 0
    assert report["physical_attempts"] == 0
    assert all(report["gates"][gate]["started"] == 0
               and report["gates"][gate]["reported_unassisted_completion_rate"] is None
               for gate in GATES)


def test_disabled_summary_stays_inert_with_the_versioned_shape():
    def poison():
        raise AssertionError("disabled summarizer consumed its input")
        yield

    report = summarize_attempts(poison())
    assert report == {"kind": "campaign_attempt_summary/2", "enabled": False,
                      "evaluated": False, "eligibility": "not_evaluated"}


def test_manifest_projection_carries_the_gate_field():
    projected = project_attempt(EXAMPLE, cohort_id="cohort-1", enabled=True)
    assert projected.gate == "main_story"


def test_old_schema_version_is_refused_not_silently_migrated():
    assert SCHEMA_VERSION == "pokegent-evaluation/2"
    old = dict(EXAMPLE, schema_version="pokegent-evaluation/1")
    with pytest.raises(CampaignAttemptRejected, match="schema_version"):
        project_attempt(old, cohort_id="cohort-1", enabled=True)


def test_report_rejects_an_old_manifest_instead_of_defaulting_a_gate(tmp_path):
    old = dict(EXAMPLE, schema_version="pokegent-evaluation/1")
    old.pop("gate")
    path = tmp_path / "old.json"
    path.write_text(json.dumps(old), encoding="utf-8")
    with pytest.raises(CampaignAttemptRejected, match="schema_version"):
        build_report([str(path)], cohort_id="cohort-1", enabled=True)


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
    assert cohort["gates"]["postgame"]["reported_unassisted_completion_rate"] == 1.0
    assert cohort["gates"]["main_story"]["started"] == 0
    assert report["gates"]["postgame"]["started"] == 1
    assert report["physical_attempts"] == 1
