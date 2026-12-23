"""Offline, read-only comparison of the action contract in runner event JSONL files (#690).

Give one events file per run, each labelled (for example ``old=...`` from a run with the
selector contract and ``new=...`` from the same start state with ``external.free_actions``).
For each run the report counts agent decisions, rejected choices, stuck verdicts and
escalations, and for free-mode presses joins the three logged stages by ``request_id``:
``action.direct.requested`` -> ``action.direct.resolved`` -> ``action.direct.outcome``. A stall
can then be attributed to the model (no request), the validator (rejected, with reason) or the
executor (outcome). No game, ROM, save, network or write is involved; values are only counted
and bounded, never interpreted as progress beyond the logged outcome.
"""

import argparse
import json
import sys
from collections import Counter
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

REPORT_KIND = "direct-action-trace/1"
MAX_LINE_BYTES, MAX_RECORDS, MAX_TRACE, MAX_TEXT = 1024 * 1024, 200_000, 200, 160
REQUESTED, RESOLVED, OUTCOME = (
    "action.direct.requested", "action.direct.resolved", "action.direct.outcome")
COUNTED = {
    "decision.agent.completed": "agent_decisions",
    "option.rejected": "options_rejected",
    "decision.systemone.invalid": "invalid_choices",
    "progress.stuck": "stuck_verdicts",
    "escalation.requested": "escalations",
    "action.verified": "actions_verified",
    "action.failed": "actions_failed",
}


class TraceError(ValueError):
    """Unreadable or malformed input; messages never echo record values."""


def _text(value: Any) -> str | None:
    return value[:MAX_TEXT] if isinstance(value, str) else None


def read_events(path: Path) -> Iterator[Mapping[str, Any]]:
    try:
        handle = path.open("rb")
    except OSError as exc:
        raise TraceError(f"cannot read events file ({type(exc).__name__})") from None
    with handle:
        for count, line in enumerate(handle, 1):
            if count > MAX_RECORDS:
                raise TraceError(f"more than {MAX_RECORDS} records")
            if len(line) > MAX_LINE_BYTES:
                raise TraceError(f"record {count} exceeds {MAX_LINE_BYTES} bytes")
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                raise TraceError(f"record {count} is not JSON") from None
            if isinstance(record, dict) and isinstance(record.get("type"), str):
                yield record


def summarize(records: Iterator[Mapping[str, Any]]) -> dict[str, Any]:
    counts: Counter[str] = Counter()
    outcomes: Counter[str] = Counter()
    rejections: Counter[str] = Counter()
    presses: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for record in records:
        kind = record["type"]
        if kind in COUNTED:
            counts[COUNTED[kind]] += 1
        if kind not in (REQUESTED, RESOLVED, OUTCOME):
            continue
        key = _text(record.get("request_id")) or f"#{len(order)}"
        details = record.get("details") if isinstance(record.get("details"), Mapping) else {}
        if key not in presses:
            presses[key] = {"request_id": key, "scene": _text(record.get("scene_id"))}
            order.append(key)
        entry = presses[key]
        if kind == REQUESTED:
            counts["press_requested"] += 1
            entry["requested"] = {
                "direction": _text(details.get("direction")),
                "duration": details.get("duration")
                if isinstance(details.get("duration"), int) else None,
                "offered": details.get("offered") if isinstance(details.get("offered"), bool)
                else None,
            }
        elif kind == RESOLVED:
            verdict = _text(record.get("outcome")) or "unknown"
            counts[f"press_{verdict}"] += 1
            entry["resolved"] = verdict
            if verdict == "rejected":
                reason = _text(details.get("reason")) or "unknown"
                rejections[reason] += 1
                entry["reason"] = reason
        else:
            outcome = _text(record.get("outcome")) or "unknown"
            outcomes[outcome] += 1
            entry["outcome"] = outcome
    not_offered = sum(
        1 for entry in presses.values()
        if entry.get("requested", {}).get("offered") is False and entry.get("outcome") in
        {"moved", "map_changed", "dialog_started", "battle_started"}
    )
    return {
        "counts": dict(sorted(counts.items())),
        "press_outcomes": dict(sorted(outcomes.items())),
        "press_rejections": dict(sorted(rejections.items())),
        # Presses the candidate generator did not offer that still changed the game state:
        # the exploration actions the selector contract could not express.
        "effective_presses_not_offered": not_offered,
        "presses": [presses[key] for key in order[:MAX_TRACE]],
        "presses_truncated": len(order) > MAX_TRACE,
    }


def report(runs: list[tuple[str, Path]]) -> dict[str, Any]:
    labels = [label for label, _path in runs]
    if len(set(labels)) != len(labels):
        raise TraceError("run labels must be unique")
    return {
        "kind": REPORT_KIND,
        "runs": {label: summarize(read_events(path)) for label, path in runs},
        "note": ("Counts from logged events only. A press outcome is the executor's RAM-verified "
                 "movement result; no story progress or model quality is evaluated."),
    }


def _run_arg(value: str) -> tuple[str, Path]:
    label, sep, path = value.partition("=")
    if not sep or not label or not path:
        raise argparse.ArgumentTypeError("expected LABEL=EVENTS_JSONL")
    return label, Path(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("runs", nargs="+", type=_run_arg, metavar="LABEL=EVENTS_JSONL")
    args = parser.parse_args(argv)
    try:
        value = report(args.runs)
    except TraceError as exc:
        print(f"direct_action_trace: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(value, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
