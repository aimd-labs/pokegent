"""ROM-free classification and baseline-report checks for capability resilience (#618).

The classifier consumes producer-written signals only.  A missing boolean is unknown, never
evidence of absence, and a selected option is compared with the offered frame only when both
are present.  The repository inventory is exercised as data so the checked-in report cannot
silently drift from the code that classifies it.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from pokegent.failure_layers import FailureLayer, classify_incident
from tools.capability_baseline import (
    ReportError,
    build_markdown,
    build_report,
    main,
)

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = ROOT / "docs/capabilities/failure-scenarios.yaml"
COMPATIBILITY = ROOT / "docs/capabilities/compatibility.yaml"


def signals(**overrides):
    """A complete successful decision, overridden by the case under test.

    The base names only producer facts: the frame offered the expected option, the option was
    admitted from that frame and the objective state was observed.  Whether the *selected* option
    serves the objective is deliberately absent, so a differing pick cannot become model blame.
    """
    base = {
        "observation_valid": True,
        "scene_recognized": True,
        "expected_legal": True,
        "expected_option_id": "walk",
        "offered": True,
        "offered_option_ids": ["walk"],
        "selected_option_id": "walk",
        "selected_option_admitted": True,
        "prerequisite_available": True,
        "status": "applied",
        "verified_outcome": True,
        "expected_state_observed": True,
        "stale": False,
    }
    base.update(overrides)
    return base


def wrong_choice(**overrides):
    """An admitted off-route pick with an independent producer fact that it serves no objective."""
    base = {
        "selected_option_id": "walk_around",
        "offered_option_ids": ["walk", "walk_around"],
        "objective_relation": "does_not_serve_current_objective",
    }
    base.update(overrides)
    return signals(**base)


@pytest.mark.parametrize(
    ("layer", "case"),
    [
        (
            FailureLayer.OBSERVATION,
            signals(observation_valid=False, status="rejected", error_code="E_SNAPSHOT_INVALID"),
        ),
        (
            FailureLayer.SCENE,
            signals(scene_recognized=False, status="rejected", error_code="E_SCENE_UNKNOWN"),
        ),
        (
            FailureLayer.OPTION,
            signals(expected_option_id="missing", offered=False, selected_option_id=None),
        ),
        (
            FailureLayer.PREREQUISITE,
            signals(
                expected_legal=False,
                expected_option_id="route:strength",
                offered=False,
                prerequisite_available=False,
                selected_option_id=None,
                status=None,
                verified_outcome=None,
                expected_state_observed=None,
            ),
        ),
        (FailureLayer.MODEL, wrong_choice()),
        (
            FailureLayer.EXECUTOR,
            signals(
                status="rejected",
                error_code="E_EMULATOR",
                verified_outcome=False,
                expected_state_observed=False,
            ),
        ),
        (
            FailureLayer.VERIFICATION,
            signals(
                status="timed_out",
                error_code="E_POSTCONDITION_NOT_MET",
                verified_outcome=False,
                expected_state_observed=True,
            ),
        ),
        (
            FailureLayer.TIMING,
            signals(stale=True, status="rejected", error_code="E_STALE_DECISION"),
        ),
        (
            FailureLayer.UNKNOWN,
            {
                "observation_valid": None,
                "scene_recognized": None,
                "expected_legal": None,
                "offered": None,
            },
        ),
        (FailureLayer.NONE, signals()),
    ],
)
def test_each_primary_layer_has_a_minimal_signal_case(layer, case):
    result = classify_incident(case)
    assert result.primary is layer
    assert result.failure is (layer is not FailureLayer.NONE)


def test_missing_observation_is_unknown_and_lists_the_gap():
    result = classify_incident({"observation_valid": None, "status": None})
    assert result.primary is FailureLayer.UNKNOWN
    assert "observation_valid" in result.evidence_gaps
    assert result.secondary == ()


def test_missing_offer_is_not_proof_that_a_legal_option_was_filtered():
    result = classify_incident(
        {
            "observation_valid": True,
            "scene_recognized": True,
            "expected_legal": True,
            "expected_option_id": "warp:1",
            "offered": None,
        }
    )
    assert result.primary is FailureLayer.UNKNOWN
    assert "offered" in result.evidence_gaps


def test_missing_selection_is_not_automatic_model_blame():
    result = classify_incident(signals(selected_option_id=None))
    assert result.primary is FailureLayer.UNKNOWN
    assert "selected_option_id" in result.evidence_gaps


def test_two_equally_legal_alternatives_are_never_model_blame():
    """A differing but proven-legal option is not evidence that the choice was wrong."""
    result = classify_incident(
        signals(selected_option_id="walk_around", offered_option_ids=["walk", "walk_around"])
    )
    assert result.primary is FailureLayer.UNKNOWN
    assert "wrong_choice_evidence" in result.evidence_gaps
    assert FailureLayer.MODEL not in result.candidates


def test_model_blame_requires_an_independent_wrong_choice_fact():
    result = classify_incident(
        signals(
            selected_option_id="walk_around",
            offered_option_ids=["walk", "walk_around"],
            serves_objective=False,
        )
    )
    assert result.primary is FailureLayer.MODEL


def test_an_unproven_fact_never_supports_model_blame():
    """Missing/stale/unknown signals stay UNKNOWN instead of becoming a heuristic blame."""
    proven = {
        "selected_option_id": "walk_around",
        "offered_option_ids": ["walk", "walk_around"],
        "objective_relation": "does_not_serve_current_objective",
    }
    for fact in ("observation_valid", "scene_recognized", "stale", "offered_option_ids"):
        result = classify_incident(signals(**{**proven, fact: None}))
        assert result.primary is FailureLayer.UNKNOWN, fact
        assert FailureLayer.MODEL not in result.candidates, fact
    result = classify_incident(signals(**{**proven, "selected_option_admitted": None}))
    assert result.primary is FailureLayer.UNKNOWN
    assert "wrong_choice_evidence" not in result.evidence_gaps


def test_a_selected_option_outside_the_offered_frame_is_never_model_blame():
    result = classify_incident(
        signals(
            selected_option_id="walk_around",
            offered_option_ids=["walk"],
            objective_relation="does_not_serve_current_objective",
        )
    )
    assert result.primary is FailureLayer.UNKNOWN
    assert FailureLayer.MODEL not in result.candidates


@pytest.mark.parametrize(
    "note",
    ["routine tie-break between two valid exits", "the selected option serves the objective"],
)
def test_a_selection_note_alone_never_supports_model_blame(note):
    result = classify_incident(
        signals(
            selected_option_id="walk_around",
            offered_option_ids=["walk", "walk_around"],
            selection_reason=note,
        )
    )
    assert result.primary is FailureLayer.UNKNOWN
    assert FailureLayer.MODEL not in result.candidates
    assert "wrong_choice_evidence" in result.evidence_gaps


@pytest.mark.parametrize(
    "conflict",
    [
        {"route_relation": "off route", "serves_objective": True},
        {
            "route_relation": "on route",
            "objective_relation": "does_not_serve_current_objective",
        },
    ],
)
def test_conflicting_positive_and_negative_route_facts_stay_unknown(conflict):
    result = classify_incident(
        signals(
            selected_option_id="walk_around",
            offered_option_ids=["walk", "walk_around"],
            **conflict,
        )
    )
    assert result.primary is FailureLayer.UNKNOWN
    assert FailureLayer.MODEL not in result.candidates


def test_a_contradictory_producer_fact_is_dropped_and_named_instead_of_overwritten():
    result = classify_incident(
        {
            "signals": {"observation_valid": True, "scene_recognized": True},
            "observed": {"snapshot_valid": False},
        }
    )
    assert result.primary is FailureLayer.UNKNOWN
    assert "signals/observation_valid" in result.evidence_gaps
    assert "observed/snapshot_valid" in result.evidence_gaps
    assert "observation_valid" in result.evidence_gaps


def test_two_producers_may_not_assert_one_fact_in_contradiction():
    result = classify_incident(
        {
            "signals": {"expected_legal": True, "offered": False},
            "expected": {"legal_expected": False},
        }
    )
    assert result.primary is FailureLayer.UNKNOWN
    assert "signals/expected_legal" in result.evidence_gaps
    assert "expected/legal_expected" in result.evidence_gaps
    assert "expected_legal" in result.evidence_gaps


def test_restating_one_fact_in_two_groups_is_not_a_contradiction():
    result = classify_incident(
        {"signals": {"stale": False}, "result": {"stale": False}, **signals()}
    )
    assert result.primary is FailureLayer.NONE
    assert result.evidence_gaps == ()


def test_equal_independently_decoded_lists_are_not_a_contradiction():
    result = classify_incident(
        {
            "signals": {**signals(), "offered_option_ids": ["walk", "walk_around"]},
            "expected": {"option_ids": ["walk", "walk_around"]},
        }
    )
    assert result.primary is FailureLayer.NONE
    assert result.evidence_gaps == ()


def test_equal_independently_decoded_strings_are_not_a_contradiction():
    result = classify_incident(
        {
            "signals": {**signals(), "status": "applied"},
            "result": {"action_status": "applied"},
        }
    )
    assert result.primary is FailureLayer.NONE
    assert result.evidence_gaps == ()


def test_matching_boolean_aliases_are_not_a_contradiction():
    result = classify_incident(
        {
            "signals": {**signals(), "observation_valid": True},
            "observed": {"snapshot_valid": True},
        }
    )
    assert result.primary is FailureLayer.NONE
    assert result.evidence_gaps == ()


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ({"offered_option_ids": ["walk"]}, {"option_ids": ["walk", "walk_around"]}),
        ({"status": "applied"}, {"action_status": "rejected"}),
        ({"observation_valid": True}, {"snapshot_valid": 1}),
    ],
)
def test_conflicting_or_differently_typed_alias_values_stay_a_contradiction(first, second):
    result = classify_incident(
        {"signals": {**signals(), **first}, "observed": second}
    )
    assert result.primary is FailureLayer.UNKNOWN
    assert result.evidence_gaps


def test_secondary_layer_is_exposed_without_changing_the_primary():
    result = classify_incident(
        signals(
            status="timed_out",
            error_code="E_POSTCONDITION_NOT_MET",
            verified_outcome=False,
            expected_state_observed=True,
        )
    )
    assert result.primary is FailureLayer.VERIFICATION
    assert result.secondary == (FailureLayer.EXECUTOR,)


def test_explicit_ambiguity_stays_unknown_even_with_downstream_codes():
    result = classify_incident(
        signals(ambiguous=True, status="rejected", error_code="E_EMULATOR")
    )
    assert result.primary is FailureLayer.UNKNOWN
    assert FailureLayer.EXECUTOR in result.candidates


def test_bad_signal_type_is_rejected_without_echoing_the_value():
    secret = "SENTINEL_SECRET_VALUE"
    with pytest.raises(ValueError) as caught:
        classify_incident({"observation_valid": secret})
    assert secret not in str(caught.value)


def test_repository_inventory_is_derived_by_the_classifier_and_paths_exist():
    document = yaml.safe_load(INVENTORY.read_text(encoding="utf-8"))
    assert document["schema_version"] == 1
    seen = set()
    for scenario in document["scenarios"]:
        assert scenario["id"] not in seen
        seen.add(scenario["id"])
        assert scenario["primary_layer"] in {layer.value for layer in FailureLayer}
        for evidence in scenario["evidence"]:
            assert evidence["kind"] in {
                "report",
                "static_inspection",
                "synthetic",
                "native",
            }
            if evidence.get("available_in_baseline", True):
                for path in evidence.get("sources", ()):
                    assert (ROOT / path).is_file(), (scenario["id"], path)
                for path in evidence.get("tests", ()):
                    file_name, _, test_name = path.partition("::")
                    source = ROOT / file_name
                    assert source.is_file(), (scenario["id"], file_name)
                    if test_name:
                        assert f"def {test_name}(" in source.read_text(encoding="utf-8")
    report = build_report(INVENTORY, COMPATIBILITY)
    assert report["schema_version"] == 1
    assert report["scenario_counts"]["total"] == len(document["scenarios"])
    assert sum(report["scenario_counts"]["by_primary_layer"].values()) == len(
        document["scenarios"]
    )
    assert sum(report["scenario_counts"]["by_outcome"].values()) == len(document["scenarios"])
    assert report["scenario_counts"]["failure"] == report["scenario_counts"]["by_outcome"][
        "failure"
    ]
    assert report["scenario_counts"]["success"] == report["scenario_counts"]["by_outcome"][
        "success"
    ]
    assert report["scenario_counts"]["prevented"] == report["scenario_counts"]["by_outcome"][
        "prevented"
    ]
    assert set(report["scenario_counts"]["by_primary_layer"]) == {
        layer.value for layer in FailureLayer
    }
    assert report["scenario_counts"]["by_primary_layer"][
        FailureLayer.EXECUTOR.value
    ] >= 1
    assert report["scenario_counts"]["by_primary_layer"][FailureLayer.UNKNOWN.value] >= 1
    assert report["scenario_counts"]["by_primary_layer"][FailureLayer.NONE.value] >= 1
    # Evidence levels are counted separately; no native scenario is claimed here.
    assert report["scenario_counts"]["by_evidence_kind"]["native"] == 0
    assert report["scenario_counts"]["evidence_denominator"] == len(document["scenarios"])
    availability = report["scenario_counts"]["evidence_availability"]
    assert availability["unavailable_mentions"] >= 1
    assert availability["unavailable_scenarios"]
    assert all(
        not example["evidence_available_in_baseline"]
        for example in report["examples"]
        if example["id"] in availability["unavailable_scenarios"]
    )
    assert len(report["examples"]) == len(document["scenarios"])


def test_reference_check_is_opt_in_and_counts_tracked_evidence(capsys):
    plain = build_report(INVENTORY, COMPATIBILITY)
    assert "reference_checks" not in plain
    report = build_report(INVENTORY, COMPATIBILITY, check_references=True)
    checks = report["reference_checks"]
    assert checks["scenario_references"] >= 1
    assert checks["capability_references"] >= 1
    assert "tracked HEAD tree only" in checks["scope"]
    assert "not content or native proof" in checks["scope"]
    assert main(
        [str(INVENTORY), "--capabilities", str(COMPATIBILITY), "--check-references"]
    ) == 0
    assert json.loads(capsys.readouterr().out)["reference_checks"] == checks


def test_reference_check_refuses_a_missing_synthetic_test_without_echoing_it():
    document = yaml.safe_load(INVENTORY.read_text(encoding="utf-8"))
    for evidence in document["scenarios"][0]["evidence"]:
        if evidence["kind"] == "synthetic":
            evidence["tests"] = [
                "tests/test_reach_step_warp_typed.py::test_missing_reference"
            ]
    with pytest.raises(ReportError, match="missing evidence test") as caught:
        build_report(
            document,
            COMPATIBILITY,
            check_references=True,
            reference_root=ROOT,
        )
    assert "test_missing_reference" not in str(caught.value)


@pytest.mark.parametrize(("mutation", "message"), [
    (
        lambda row: row.__setitem__("sources", ["missing_source.py"]),
        "missing evidence source",
    ),
    (
        lambda row: row.__setitem__("evidence", ["unknown_evidence"]),
        "unknown evidence definition",
    ),
])
def test_reference_check_refuses_uncheckable_capability_evidence(mutation, message):
    document = yaml.safe_load(COMPATIBILITY.read_text(encoding="utf-8"))
    row = document["games"]["firered_us_rev0"]["capabilities"]["runtime.backend"]
    mutation(row)
    with pytest.raises(ReportError, match=message):
        build_report(
            INVENTORY,
            document,
            check_references=True,
            reference_root=ROOT,
        )


def _scenario_reference_document() -> dict:
    """A minimal synthetic success scenario whose only cited evidence is a test reference."""
    return {
        "schema_version": 1,
        "baseline_commit": "0" * 40,
        "scenarios": [
            {
                "id": "synthetic.reference_control",
                "title": "Synthetic control for the tracked-tree reference boundary",
                "outcome": "success",
                "capability_ids": ["synthetic.control"],
                "primary_layer": "none",
                "signals": {
                    "observation_valid": True,
                    "scene_recognized": True,
                    "expected_legal": True,
                    "offered": True,
                    "selected_option_id": "walk",
                    "expected_option_id": "walk",
                    "status": "applied",
                    "verified_outcome": True,
                    "expected_state_observed": True,
                    "stale": False,
                },
                "evidence": [
                    {
                        "kind": "synthetic",
                        "tests": ["tests/fake_control.py::test_control_defined"],
                    }
                ],
            }
        ],
    }


def _run_reference_check(root: Path, tests: list[str]) -> None:
    """Run one reference check against ``root``; raises :class:`ReportError` when refused."""
    document = _scenario_reference_document()
    document["scenarios"][0]["evidence"][0]["tests"] = tests
    build_report(
        document,
        yaml.safe_load('{"schema_version": 1, "capabilities": {}}'),
        check_references=True,
        reference_root=root,
    )


def _init_repository(path: Path) -> None:
    subprocess.run(
        ["git", "init", "-q", str(path)], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "-C", str(path), "config", "user.email", "control@example.invalid"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(path), "config", "user.name", "Control"],
        check=True,
        capture_output=True,
    )


def test_reference_check_accepts_a_real_tracked_test_definition(tmp_path):
    _init_repository(tmp_path)
    tracked = tmp_path / "tests"
    tracked.mkdir()
    (tracked / "fake_control.py").write_text(
        "async def test_control_defined():\n    assert True\n", encoding="utf-8"
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "add", "tests/fake_control.py"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "commit", "-qm", "control fixture"],
        check=True,
        capture_output=True,
    )
    _run_reference_check(tmp_path, ["tests/fake_control.py::test_control_defined"])


def test_reference_check_refuses_an_untracked_local_file(tmp_path):
    _init_repository(tmp_path)
    target = tmp_path / "tests"
    target.mkdir()
    # Present in the working tree but never committed, so the tracked-tree export lacks it.
    (target / "fake_control.py").write_text(
        "def test_control_defined():\n    assert True\n", encoding="utf-8"
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "commit", "--allow-empty", "-m", "empty control"],
        check=True,
        capture_output=True,
    )
    with pytest.raises(ReportError, match="missing evidence test"):
        _run_reference_check(tmp_path, ["tests/fake_control.py"])


def test_reference_check_refuses_an_outside_root_symlink(tmp_path):
    _init_repository(tmp_path)
    outside = tmp_path.parent / "outside_control_target.py"
    outside.write_text("def test_control_defined():\n    assert True\n", encoding="utf-8")
    tracked = tmp_path / "tests"
    tracked.mkdir()
    (tracked / "escape.py").symlink_to("../outside_control_target.py")
    subprocess.run(
        ["git", "-C", str(tmp_path), "add", "tests/escape.py"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "commit", "-qm", "symlink control"],
        check=True,
        capture_output=True,
    )
    with pytest.raises(ReportError, match="symlinked evidence test"):
        _run_reference_check(tmp_path, ["tests/escape.py"])


def test_reference_check_refuses_a_string_only_fake_test_definition(tmp_path):
    _init_repository(tmp_path)
    tracked = tmp_path / "tests"
    tracked.mkdir()
    (tracked / "fake_control.py").write_text(
        'TEXT = """\ndef test_control_defined():\n    pass\n"""\n', encoding="utf-8"
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "add", "tests/fake_control.py"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "commit", "-qm", "string-only control"],
        check=True,
        capture_output=True,
    )
    with pytest.raises(ReportError, match="missing evidence test"):
        _run_reference_check(
            tmp_path, ["tests/fake_control.py::test_control_defined"]
        )


def test_reference_check_refuses_a_root_that_is_not_a_git_tree(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "fake_control.py").write_text(
        "def test_control_defined():\n    assert True\n", encoding="utf-8"
    )
    with pytest.raises(ReportError, match="not a git repository"):
        _run_reference_check(tmp_path, ["tests/fake_control.py"])


@pytest.mark.parametrize("failure", ["timeout", "missing-tool", "nonzero"])
def test_reference_check_sanitizes_extraction_failure_and_cleans_export(
    tmp_path, monkeypatch, failure
):
    exported_paths = []

    def fake_run(argv, **kwargs):
        if argv[0] == "git":
            assert argv[-3:] == ["archive", "--format=tar", "HEAD"]
            return subprocess.CompletedProcess(argv, 0, stdout=b"synthetic archive")
        assert argv[0] == "tar"
        assert kwargs["input"] == b"synthetic archive"
        root = Path(argv[-1])
        assert root.is_dir()
        exported_paths.append(root)
        (root / "partial.txt").write_text("synthetic", encoding="utf-8")
        if failure == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        if failure == "missing-tool":
            raise FileNotFoundError("synthetic private detail")
        return subprocess.CompletedProcess(argv, 2)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(ReportError) as error:
        _run_reference_check(tmp_path, ["tests/fake_control.py"])
    assert str(error.value) == "cannot extract tracked-tree export"
    assert len(exported_paths) == 1
    assert not exported_paths[0].exists()


def test_capability_report_separates_status_from_native_verification():
    report = build_report(INVENTORY, COMPATIBILITY)
    capabilities = report["capabilities"]
    implementation = capabilities["implementation"]
    assert sum(implementation.values()) == capabilities["total"]
    assert capabilities["status"]["supported"] == implementation["present"]
    assert capabilities["status"]["unsupported"] == implementation["gap"]
    assert capabilities["status"]["unknown"] == implementation["unknown"]
    native = capabilities["native_verification"]
    assert sum(native[key] for key in ("verified", "not_verified", "unknown")) == (
        capabilities["total"]
    )
    assert native["verified"] == 0
    assert "world.ice_slide" in capabilities["recognized_not_implemented"]["ids"]
    assert capabilities["recognized_not_implemented"]["denominator"] == (
        "capabilities_marked_recognized_true"
    )
    assert capabilities["failure_scope"]["denominator"] == "failure_scenarios"
    assert capabilities["failure_scope"]["touching_present_or_partial"] >= 1


def test_report_refuses_a_reviewed_primary_that_the_signals_do_not_support():
    document = yaml.safe_load(INVENTORY.read_text(encoding="utf-8"))
    document["scenarios"][0]["primary_layer"] = FailureLayer.TIMING.value
    with pytest.raises(ReportError, match="primary_layer"):
        build_report(document, COMPATIBILITY)


def test_report_refuses_duplicate_scenario_ids_without_echoing_them():
    document = yaml.safe_load(INVENTORY.read_text(encoding="utf-8"))
    document["scenarios"].append(dict(document["scenarios"][0]))
    with pytest.raises(ReportError, match="scenario id") as caught:
        build_report(document, COMPATIBILITY)
    assert document["scenarios"][0]["id"] not in str(caught.value)


def test_main_json_and_markdown_are_deterministic(capsys):
    assert main([str(INVENTORY), "--capabilities", str(COMPATIBILITY)]) == 0
    first = capsys.readouterr()
    assert first.err == ""
    report = json.loads(first.out)
    assert report["tool"] == "capability_baseline"
    assert main([str(INVENTORY), "--capabilities", str(COMPATIBILITY)]) == 0
    assert capsys.readouterr().out == first.out

    assert main(
        [str(INVENTORY), "--capabilities", str(COMPATIBILITY), "--format", "markdown"]
    ) == 0
    text = capsys.readouterr().out
    assert text.startswith("# Capability failure baseline\n")
    assert "| primary layer | scenarios |" in text
    assert build_markdown(report).startswith("# Capability failure baseline\n")
