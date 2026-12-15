"""Deterministic, offline capability-failure baseline report (#618).

The tool reads only caller-named repository documents (inventory + compatibility).  It never
starts an emulator, reads a ROM/save, calls a provider, scans a directory or writes outside the
explicit ``--output`` path.  With ``--check-references`` it additionally checks that every cited
source, test path and named test definition stays inside a clean exported-tree boundary of a
git repository: the reference root is exported with ``git archive`` (tracked files only) and
each reference must resolve inside that export and stay symlink-free.  It still makes no
content, native or support claim beyond a defined Python test function.  Scenario
classifications are derived by :func:`pokegent.failure_layers.classify_incident`; a reviewed
``primary_layer`` that the recorded signals do not support is a report error, not a silently
preferred label.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from pokegent.failure_layers import (
    FAILURE_LAYERS,
    FailureLayer,
    classify_incident,
    normalize_layer,
)

MAX_BYTES = 2 * 1024 * 1024
EVIDENCE_KINDS = ("report", "static_inspection", "synthetic", "native")
OUTCOMES = ("failure", "success", "prevented")
IMPLEMENTATIONS = ("present", "partial", "gap", "unknown", "not_applicable")
_STATUS_NAMES = {
    "present": "supported",
    "partial": "partial",
    "gap": "unsupported",
    "unknown": "unknown",
    "not_applicable": "not_applicable",
}
_LAYER_ORDER = {
    layer: index
    for index, layer in enumerate(
        (
            FailureLayer.OBSERVATION,
            FailureLayer.SCENE,
            FailureLayer.TIMING,
            FailureLayer.PREREQUISITE,
            FailureLayer.OPTION,
            FailureLayer.MODEL,
            FailureLayer.VERIFICATION,
            FailureLayer.EXECUTOR,
            FailureLayer.UNKNOWN,
            FailureLayer.NONE,
        )
    )
}
_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{2,80}$")
_CAPABILITY_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_COMMIT = re.compile(r"^[0-9a-f]{7,40}$")
_TEST_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_EXPORT_TIMEOUT_SECONDS = 120
_DEFAULT_INVENTORY = (
    Path(__file__).resolve().parents[1] / "docs/capabilities/failure-scenarios.yaml"
)
_DEFAULT_CAPABILITIES = (
    Path(__file__).resolve().parents[1] / "docs/capabilities/compatibility.yaml"
)


class ReportError(Exception):
    """Rejected document; messages name a field and never echo private input."""


def _load(source: Any, default: Path, label: str) -> dict[str, Any]:
    if source is None:
        source = default
    if isinstance(source, Mapping):
        return dict(source)
    if not isinstance(source, (str, Path)):
        raise ReportError(f"invalid {label}")
    try:
        raw = Path(source).read_bytes()
    except OSError:
        raise ReportError(f"cannot read {label}") from None
    if len(raw) > MAX_BYTES:
        raise ReportError(f"{label} exceeds byte limit")
    try:
        document = yaml.safe_load(raw)
    except (UnicodeDecodeError, yaml.YAMLError, RecursionError):
        raise ReportError(f"malformed {label}") from None
    if not isinstance(document, Mapping):
        raise ReportError(f"invalid {label}")
    return dict(document)


def _text(value: Any, field: str, *, nullable: bool = False, limit: int = 240) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or not value or len(value) > limit:
        raise ReportError(f"invalid {field}")
    return value


def _integer(value: Any, field: str) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 1 or value > 10**9:
        raise ReportError(f"invalid {field}")
    return value


def _boolean(value: Any, field: str, *, nullable: bool = True) -> bool | None:
    if value is None and nullable:
        return None
    if type(value) is not bool:
        raise ReportError(f"invalid {field}")
    return value


def _list(value: Any, field: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ReportError(f"invalid {field}")
    return list(value)


def _repo_path(value: Any, field: str) -> str:
    path = _text(value, field, limit=300)
    assert path is not None
    if (
        path.startswith(("/", "\\"))
        or ".." in path.split("/")
        or "\\" in path
        or ":" in path
    ):
        raise ReportError(f"invalid {field}")
    return path


def _evidence(entry: Any) -> dict[str, Any]:
    if not isinstance(entry, Mapping):
        raise ReportError("invalid evidence")
    kind = _text(entry.get("kind"), "evidence kind", limit=32)
    if kind not in EVIDENCE_KINDS:
        raise ReportError("invalid evidence kind")
    available = _boolean(
        entry.get("available_in_baseline"), "available_in_baseline", nullable=True
    )
    if available is None:
        available = True
    commit = entry.get("commit")
    if commit is not None:
        commit = _text(commit, "evidence commit", limit=40)
        if not _COMMIT.fullmatch(commit):
            raise ReportError("invalid evidence commit")
    sources = tuple(_repo_path(item, "evidence source") for item in _list(
        entry.get("sources"), "evidence sources"))
    tests = []
    for item in _list(entry.get("tests"), "evidence tests"):
        raw = _text(item, "evidence test", limit=400)
        assert raw is not None
        file_name, separator, test_name = raw.partition("::")
        _repo_path(file_name, "evidence test")
        if separator and not _TEST_NAME.fullmatch(test_name):
            raise ReportError("invalid evidence test")
        tests.append(raw)
    return {
        "kind": kind,
        "available_in_baseline": available,
        "commit": commit,
        "sources": sources,
        "tests": tuple(tests),
    }


def _scenario(entry: Any) -> dict[str, Any]:
    if not isinstance(entry, Mapping):
        raise ReportError("invalid scenario")
    scenario_id = _text(entry.get("id"), "scenario id", limit=80)
    assert scenario_id is not None
    if not _ID.fullmatch(scenario_id):
        raise ReportError("invalid scenario id")
    title = _text(entry.get("title"), "scenario title", limit=300)
    issue = _integer(entry.get("issue"), "scenario issue")
    outcome = _text(entry.get("outcome"), "scenario outcome", limit=20)
    if outcome not in OUTCOMES:
        raise ReportError("invalid scenario outcome")
    capabilities = []
    for item in _list(entry.get("capability_ids"), "scenario capability_ids"):
        capability = _text(item, "scenario capability", limit=80)
        assert capability is not None
        if not _CAPABILITY_ID.fullmatch(capability):
            raise ReportError("invalid scenario capability")
        capabilities.append(capability)
    signals = entry.get("signals")
    if not isinstance(signals, Mapping):
        raise ReportError("invalid scenario signals")
    primary = normalize_layer(entry.get("primary_layer"), field="primary_layer")
    secondary = tuple(
        normalize_layer(item, field="secondary_layer")
        for item in _list(entry.get("secondary_layers"), "secondary_layers")
    )
    evidence = tuple(_evidence(item) for item in _list(entry.get("evidence"), "evidence"))
    if not evidence:
        raise ReportError("invalid scenario evidence")
    conclusion = classify_incident(signals)
    if conclusion.primary is not primary:
        raise ReportError(f"primary_layer mismatch for {scenario_id}")
    if (outcome == "success") is not (primary is FailureLayer.NONE):
        raise ReportError("inconsistent scenario outcome")
    merged = {conclusion.primary, *conclusion.secondary, *secondary}
    if primary is not FailureLayer.NONE:
        merged.discard(FailureLayer.NONE)
    ordered = tuple(sorted(merged, key=lambda layer: _LAYER_ORDER[layer]))
    return {
        "id": scenario_id,
        "title": title,
        "issue": issue,
        "outcome": outcome,
        "capability_ids": tuple(capabilities),
        "primary": primary,
        "secondary": tuple(layer for layer in ordered if layer is not primary),
        "candidates": tuple(sorted(
            set(conclusion.candidates) | merged, key=lambda layer: _LAYER_ORDER[layer]
        )),
        "evidence_gaps": conclusion.evidence_gaps,
        "evidence": evidence,
    }


def _scenarios(document: Mapping[str, Any]) -> tuple[tuple[dict[str, Any], ...], str]:
    if document.get("schema_version") != 1:
        raise ReportError("invalid inventory schema_version")
    baseline = _text(document.get("baseline_commit"), "baseline_commit", limit=40)
    assert baseline is not None
    if not _COMMIT.fullmatch(baseline):
        raise ReportError("invalid baseline_commit")
    entries = _list(document.get("scenarios"), "scenarios")
    rows = tuple(_scenario(entry) for entry in entries)
    seen = set()
    for row in rows:
        if row["id"] in seen:
            raise ReportError("duplicate scenario id")
        seen.add(row["id"])
    return rows, baseline


def _capability_mapping(document: Mapping[str, Any]) -> Mapping[str, Any]:
    game = document.get("games")
    if isinstance(game, Mapping) and isinstance(game.get("firered_us_rev0"), Mapping):
        rows = game["firered_us_rev0"].get("capabilities")
    else:
        rows = document.get("capabilities")
    if not isinstance(rows, Mapping):
        raise ReportError("invalid capability rows")
    return rows


def _capability_rows(document: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    rows = _capability_mapping(document)
    out = []
    for capability, row in rows.items():
        if not isinstance(capability, str) or not isinstance(row, Mapping):
            raise ReportError("invalid capability row")
        implementation = _text(
            row.get("implementation"), "capability implementation", limit=20
        )
        if implementation not in IMPLEMENTATIONS:
            raise ReportError("invalid capability implementation")
        out.append(
            {
                "id": capability,
                "implementation": implementation,
                "recognized": _boolean(
                    row.get("recognized"), "capability recognized"
                ),
                "native_verified": _boolean(
                    row.get("native_verified"), "capability native_verified"
                ),
            }
        )
    return tuple(out)


def _capability_summary(
    document: Mapping[str, Any], scenarios: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    rows = _capability_rows(document)
    implementation = Counter(row["implementation"] for row in rows)
    native = Counter(
        "verified" if row["native_verified"] is True
        else "not_verified" if row["native_verified"] is False
        else "unknown"
        for row in rows
    )
    status = Counter(_STATUS_NAMES[row["implementation"]] for row in rows)
    recognized = [row for row in rows if row["recognized"] is True]
    unimplemented = sorted(
        row["id"] for row in recognized if row["implementation"] in {"gap", "unknown"}
    )
    supported = [row for row in rows if row["implementation"] in {"present", "partial"}]
    supported_without_native = sum(row["native_verified"] is not True for row in supported)
    status_by_id = {row["id"]: row["implementation"] for row in rows}

    failures = [row for row in scenarios if row["outcome"] == "failure"]
    touching_present_or_partial = sum(
        any(status_by_id.get(capability) in {"present", "partial"}
            for capability in row["capability_ids"])
        for row in failures
    )
    touching_gap = sum(
        any(status_by_id.get(capability) == "gap" for capability in row["capability_ids"])
        for row in failures
    )
    touching_only_gap = sum(
        bool(row["capability_ids"])
        and all(status_by_id.get(capability) == "gap" for capability in row["capability_ids"])
        for row in failures
    )
    touching_only_present_or_partial = sum(
        bool(row["capability_ids"])
        and all(
            status_by_id.get(capability) in {"present", "partial"}
            for capability in row["capability_ids"]
        )
        for row in failures
    )
    unknown_capability = sum(
        any(capability not in status_by_id for capability in row["capability_ids"])
        for row in failures
    )
    return {
        "game": "firered_us_rev0",
        "total": len(rows),
        "implementation_denominator": "capability_rows",
        "implementation": {key: implementation[key] for key in IMPLEMENTATIONS},
        "status": {key: status[key] for key in (
            "supported", "partial", "unsupported", "unknown", "not_applicable")},
        "native_verification": {
            "verified": native["verified"],
            "not_verified": native["not_verified"],
            "unknown": native["unknown"],
            "denominator": "capability_rows",
        },
        "supported_without_native_verification": {
            "count": supported_without_native,
            "denominator": "supported_or_partial_capabilities",
        },
        "recognized_not_implemented": {
            "count": len(unimplemented),
            "ids": unimplemented,
            "marked_recognized": len(recognized),
            "denominator": "capabilities_marked_recognized_true",
        },
        "failure_scope": {
            "failure_scenarios": len(failures),
            "touching_present_or_partial": touching_present_or_partial,
            "touching_gap": touching_gap,
            "touching_only_present_or_partial": touching_only_present_or_partial,
            "touching_only_gap": touching_only_gap,
            "unknown_capability": unknown_capability,
            "denominator": "failure_scenarios",
            "overlap_note": "A scenario may touch more than one implementation status.",
        },
    }


def _exported_tree(repository: Path) -> tuple[Path, tempfile.TemporaryDirectory[str]]:
    """Export the tracked tree with ``git archive`` so reference checks read only tracked files.

    The export comes from the repository's HEAD (``--format=tar``); untracked local files and
    uncommitted edits are therefore never part of the boundary.  Symlinks in the tree are not
    followed, so a repository-relative symlink cannot resolve outside the reference root.  The
    caller removes the temporary export.
    """
    if not repository.is_dir():
        raise ReportError("invalid reference root")
    export = tempfile.TemporaryDirectory(prefix="pokegent-reference-export-")
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv, repository path is caller-named
            ["git", "-C", str(repository), "archive", "--format=tar", "HEAD"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_EXPORT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        shutil.rmtree(export.name, ignore_errors=True)
        raise ReportError("cannot export tracked tree for reference checks") from None
    if result.returncode != 0:
        shutil.rmtree(export.name, ignore_errors=True)
        raise ReportError("reference root is not a git repository at HEAD")
    try:
        extraction = subprocess.run(  # noqa: S603 - fixed argv; tar refuses symlink extraction
            ["tar", "-x", "-f", "-", "-C", export.name],
            input=result.stdout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_EXPORT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        export.cleanup()
        raise ReportError("cannot extract tracked-tree export") from None
    if extraction.returncode != 0:
        export.cleanup()
        raise ReportError("cannot extract tracked-tree export")
    return Path(export.name), export


def _inside_root(root: Path, candidate: Path) -> bool:
    """True only when the normalized candidate path stays inside the export root."""
    try:
        candidate.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _reference_file(root: Path, value: Any, field: str) -> Path:
    """Resolve one reference inside the clean export; never follow a symlink out of it."""
    path = _repo_path(value, field)
    candidate = root / path
    for part in (candidate, *candidate.parents):
        if part == root:
            break
        if part.is_symlink():
            raise ReportError(f"symlinked {field}")
    if not candidate.is_file():
        raise ReportError(f"missing {field}")
    if not _inside_root(root, candidate):
        raise ReportError(f"{field} resolves outside the exported tree")
    return candidate


def _defines_test(source: Path, test_name: str) -> bool:
    """True only for an AST ``def``/``async def`` named ``test_name`` in the parsed module.

    A regex match inside a string literal is not a defined test, so the reference must parse.
    """
    try:
        text = source.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return False
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == test_name
        for node in ast.walk(tree)
    )


def _check_scenario_references(rows: Sequence[Mapping[str, Any]], root: Path) -> int:
    checked = 0
    for row in rows:
        for evidence in row["evidence"]:
            if not evidence["available_in_baseline"]:
                continue
            for source in evidence["sources"]:
                _reference_file(root, source, f"evidence source for {row['id']}")
                checked += 1
            for test in evidence["tests"]:
                file_name, separator, test_name = test.partition("::")
                source = _reference_file(
                    root, file_name, f"evidence test for {row['id']}"
                )
                if separator and not _defines_test(source, test_name):
                    raise ReportError(f"missing evidence test for {row['id']}")
                checked += 1
    return checked


def _check_capability_references(document: Mapping[str, Any], root: Path) -> int:
    rows = _capability_mapping(document)
    definitions = document.get("evidence_definitions", {})
    if not isinstance(definitions, Mapping):
        raise ReportError("invalid evidence_definitions")
    checked = 0
    for capability, row in rows.items():
        if not isinstance(row, Mapping):
            raise ReportError("invalid capability row")
        for value in _list(row.get("evidence"), "capability evidence"):
            name = _text(value, "capability evidence", limit=80)
            assert name is not None
            if name not in definitions:
                raise ReportError(f"unknown evidence definition for {capability}")
            checked += 1
        for key, field in (("sources", "evidence source"), ("test_paths", "evidence test")):
            for value in _list(row.get(key), field):
                _reference_file(root, value, f"{field} for {capability}")
                checked += 1
    return checked


def _check_references(
    rows: Sequence[Mapping[str, Any]],
    capabilities: Mapping[str, Any],
    reference_root: str | Path | None,
) -> dict[str, Any]:
    repository = (
        Path(reference_root)
        if reference_root is not None
        else Path(__file__).resolve().parents[1]
    )
    root, export = _exported_tree(repository)
    try:
        return {
            "scenario_references": _check_scenario_references(rows, root),
            "capability_references": _check_capability_references(capabilities, root),
            "scope": (
                "clean git-archive export of the tracked HEAD tree only; "
                "untracked or outside-root references fail; "
                "presence is not content or native proof"
            ),
        }
    finally:
        export.cleanup()


def build_report(
    inventory: Any = None,
    capabilities: Any = None,
    *,
    check_references: bool = False,
    reference_root: str | Path | None = None,
) -> dict[str, Any]:
    """Return the deterministic report for the two caller-named documents."""
    inventory_doc = _load(inventory, _DEFAULT_INVENTORY, "inventory")
    scenarios, baseline = _scenarios(inventory_doc)
    capability_doc = _load(capabilities, _DEFAULT_CAPABILITIES, "capabilities")
    if capability_doc.get("schema_version") != 1:
        raise ReportError("invalid capabilities schema_version")
    capability_baseline = capability_doc.get("baseline_commit")
    if capability_baseline is not None and capability_baseline != baseline:
        raise ReportError("baseline_commit mismatch")

    layer_counts = Counter(row["primary"] for row in scenarios)
    secondary_counts = Counter(
        layer for row in scenarios for layer in row["secondary"]
    )
    outcome_counts = Counter(row["outcome"] for row in scenarios)
    evidence_counts = Counter(
        entry["kind"] for row in scenarios for entry in row["evidence"]
    )
    scenarios_with_kind = {
        kind: sum(any(entry["kind"] == kind for entry in row["evidence"]) for row in scenarios)
        for kind in EVIDENCE_KINDS
    }
    available_evidence = [
        entry for row in scenarios for entry in row["evidence"]
        if entry["available_in_baseline"]
    ]
    unavailable_evidence = [
        entry for row in scenarios for entry in row["evidence"]
        if not entry["available_in_baseline"]
    ]
    unavailable_scenarios = [
        row["id"] for row in scenarios
        if any(not entry["available_in_baseline"] for entry in row["evidence"])
    ]
    examples = [
        {
            "id": row["id"],
            "issue": row["issue"],
            "outcome": row["outcome"],
            "primary_layer": row["primary"].value,
            "secondary_layers": [layer.value for layer in row["secondary"]],
            "capability_ids": list(row["capability_ids"]),
            "evidence_kinds": sorted({entry["kind"] for entry in row["evidence"]}),
            "evidence_available_in_baseline": all(
                entry["available_in_baseline"] for entry in row["evidence"]
            ),
            "evidence_gaps": list(row["evidence_gaps"]),
        }
        for row in sorted(scenarios, key=lambda item: item["id"])
    ]
    report = {
        "tool": "capability_baseline",
        "version": 1,
        "schema_version": 1,
        "baseline_commit": baseline,
        "scenario_counts": {
            "total": len(scenarios),
            "denominator": "scenarios",
            "failure": sum(row["outcome"] == "failure" for row in scenarios),
            "success": sum(row["outcome"] == "success" for row in scenarios),
            "prevented": sum(row["outcome"] == "prevented" for row in scenarios),
            "by_primary_layer": {layer.value: layer_counts[layer] for layer in FailureLayer},
            "by_secondary_layer": {
                layer.value: secondary_counts[layer]
                for layer in (*FAILURE_LAYERS, FailureLayer.UNKNOWN)
            },
            "by_outcome": {outcome: outcome_counts[outcome] for outcome in OUTCOMES},
            "by_evidence_kind": {
                kind: scenarios_with_kind[kind] for kind in EVIDENCE_KINDS
            },
            "evidence_mentions": {
                kind: evidence_counts[kind] for kind in EVIDENCE_KINDS
            },
            "evidence_availability": {
                "available_mentions": len(available_evidence),
                "unavailable_mentions": len(unavailable_evidence),
                "unavailable_scenarios": unavailable_scenarios,
                "denominator": "scenarios",
            },
            "evidence_denominator": len(scenarios),
            "unknown_scenarios": [
                row["id"] for row in scenarios if row["primary"] is FailureLayer.UNKNOWN
            ],
        },
        "examples": examples,
        "capabilities": _capability_summary(capability_doc, scenarios),
    }
    if check_references:
        report["reference_checks"] = _check_references(
            scenarios, capability_doc, reference_root
        )
    return report


def build_markdown(report: Mapping[str, Any]) -> str:
    """Render the report as the human baseline; data remains the JSON output."""
    counts = report["scenario_counts"]
    capabilities = report["capabilities"]
    lines = [
        "# Capability failure baseline",
        "",
        f"Baseline commit: `{report['baseline_commit']}`",
        "",
        "This is a deterministic, ROM-free baseline. Scenario counts are reported by primary",
        "layer; evidence levels are counted separately and never promote a capability by",
        "themselves. Native verification is reported separately from implementation status.",
        "",
        "## Scenarios",
        "",
        "| primary layer | scenarios |",
        "| --- | ---: |",
    ]
    for layer in FailureLayer:
        lines.append(f"| `{layer.value}` | {counts['by_primary_layer'][layer.value]} |")
    lines += [
        "",
        f"Total: {counts['total']} scenarios ({counts['denominator']}); "
        f"failure={counts['failure']}, success={counts['success']}, "
        f"prevented={counts['prevented']}.",
        "",
        "## Evidence levels",
        "",
        "| evidence kind | scenarios | mentions |",
        "| --- | ---: | ---: |",
    ]
    for kind in EVIDENCE_KINDS:
        lines.append(
            f"| `{kind}` | {counts['by_evidence_kind'][kind]} | "
            f"{counts['evidence_mentions'][kind]} |"
        )
    availability = counts["evidence_availability"]
    lines += [
        "",
        f"Evidence mentions available in this baseline: {availability['available_mentions']}; "
        f"unavailable: {availability['unavailable_mentions']} across "
        f"{len(availability['unavailable_scenarios'])} scenarios.",
        "",
        "## Capability status",
        "",
        f"Denominator: {capabilities['total']} "
        f"{capabilities['implementation_denominator']}.",
        "",
        "| status | capabilities |",
        "| --- | ---: |",
    ]
    for status in ("supported", "partial", "unsupported", "unknown", "not_applicable"):
        lines.append(f"| `{status}` | {capabilities['status'][status]} |")
    native = capabilities["native_verification"]
    lines += [
        "",
        "## Native verification",
        "",
        "| native verified | capabilities |",
        "| --- | ---: |",
        f"| `true` | {native['verified']} |",
        f"| `false` | {native['not_verified']} |",
        f"| `unknown` | {native['unknown']} |",
        "",
        "Recognized but unimplemented: "
        f"{capabilities['recognized_not_implemented']['count']} "
        f"({capabilities['recognized_not_implemented']['denominator']}).",
        "",
        "## Examples",
        "",
        "| scenario | issue | outcome | primary | evidence |",
        "| --- | ---: | --- | --- | --- |",
    ]
    for example in report["examples"]:
        issue = "" if example["issue"] is None else str(example["issue"])
        evidence = ", ".join(example["evidence_kinds"])
        if not example["evidence_available_in_baseline"]:
            evidence += " (partly unavailable)"
        lines.append(
            f"| `{example['id']}` | {issue} | {example['outcome']} | "
            f"`{example['primary_layer']}` | {evidence} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("inventory", nargs="?", default=None, help="failure-scenarios YAML")
    parser.add_argument("--capabilities", default=None, help="compatibility YAML")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument("--output", default=None, help="write the report to this file")
    parser.add_argument(
        "--check-references",
        action="store_true",
        help="verify cited tracked sources and tests exist",
    )
    args = parser.parse_args(argv)
    try:
        report = build_report(
            args.inventory,
            args.capabilities,
            check_references=args.check_references,
        )
        text = (
            json.dumps(report, sort_keys=True, allow_nan=False)
            if args.format == "json"
            else build_markdown(report)
        )
        if args.output is None:
            print(text, end="" if text.endswith("\n") else "\n")
        else:
            Path(args.output).write_text(text, encoding="utf-8")
    except (ReportError, ValueError, OSError) as exc:
        print(f"capability_baseline: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
