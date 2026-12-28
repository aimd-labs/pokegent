"""Shared, ROM-free run-end classification for live operations."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any


def read_json(path: Path) -> dict[str, Any] | None:
    try:
        with path.open(encoding="utf-8") as source:
            raw = source.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            return None
        value = json.loads(raw)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, UnicodeError):
        return None


def verdict(run_dir: str | Path) -> str:
    out = Path(run_dir)
    exit_record = read_json(out / "exit.json") or {}
    data = read_json(out / "summary.json")
    if (exit_record.get("verdict") == "owner_review"
            or (data or {}).get("verdict") == "owner_review"):
        return "owner_review"
    if exit_record.get("requested") is True:
        return "interrupted"
    if data is None:
        return "none"
    if data.get("stop_reason") in ("interrupted", "forced_interrupt", "graceful_stop_timeout"):
        return "interrupted"
    if data.get("game_cleared") is True:
        return "clear"
    scenes = data.get("scenes_entered") or {}
    if isinstance(scenes, dict) and isinstance(scenes.get("system.whiteout"), int):
        if scenes["system.whiteout"] > 0:
            return "whiteout"
    objective = data.get("objective") or {}
    if isinstance(objective, dict) and (
        objective.get("done") or objective.get("completed") or objective.get("aborted")
    ):
        return "objective_done"
    return "other"


class NoPublishedSuccessor(ValueError):
    """The run published no successor state at all.

    Raised only for genuine absence (no ``final.state`` and no accepted checkpoint). A
    controlled-interrupt recovery may then fall back to the run's own verified start
    pointer. A successor that EXISTS but is refused (the summary does not accept it, the
    accepted file is missing, empty or unsafe) stays a plain ValueError and is
    fail-closed: recovery must not claim the run finished on a state it did not use.
    """


def successor_state(run_dir: Path, *, allow_checkpoint: bool = False) -> Path:
    """Trust only this run's atomic publications, never a previous run's state.

    Native/RAM validation belongs to the runner. A summary that refuses a final save must
    not be overridden by the mere presence of a file. Without a summary (hard stop), only
    the runner's atomic final publication or explicitly enabled checkpoint recovery is used.
    """
    summary_path = run_dir / "summary.json"
    summary_present = summary_path.exists() or summary_path.is_symlink()
    summary = read_json(summary_path) if summary_present else None
    if summary_present and summary is None:
        # Present-but-unreadable metadata is NOT absence: a malformed, unreadable or
        # non-object summary must fail closed instead of taking the hard-stop path
        # (accepting a final without an accepted-state receipt) or the absence path
        # that lets a controlled interrupt fall back to an old pointer.
        raise ValueError("summary.json is present but unreadable")
    states = summary.get("states") if summary is not None else None
    final = run_dir / "final.state"
    if final.is_symlink() or final.exists():
        if summary is not None and (
            not isinstance(states, dict) or states.get("final") != final.name
        ):
            raise ValueError("final state was not accepted by the runner")
        candidate = final
    elif isinstance(states, dict) and states.get("final") is not None:
        raise ValueError("runner's accepted final state is missing")
    elif allow_checkpoint:
        if summary is None:
            names = [p.name for p in (run_dir / "checkpoints").glob("ckpt-*.state")]
        else:
            names = states.get("checkpoints", []) if isinstance(states, dict) else []
        if names == []:
            raise NoPublishedSuccessor("no accepted checkpoint")
        if not isinstance(names, list) or any(
            not isinstance(name, str) or not re.fullmatch(r"ckpt-\d{7,}\.state", name)
            for name in names
        ):
            raise ValueError("accepted checkpoint list is invalid")
        candidate = run_dir / "checkpoints" / max(names, key=lambda name: int(name[5:-6]))
    else:
        raise NoPublishedSuccessor("no final state; checkpoint recovery is disabled")
    if candidate.is_symlink() or not candidate.is_file() or candidate.stat().st_size == 0:
        raise ValueError("successor state is missing, empty or a symlink")
    if not candidate.resolve().is_relative_to(run_dir.resolve()):
        raise ValueError("successor state is outside the run directory")
    return candidate.resolve()


def payload(
    metadata: str | dict, run_dir: str | Path, verdict_name: str | None = None
) -> dict[str, Any]:
    metadata = json.loads(metadata) if isinstance(metadata, str) else metadata
    out = Path(run_dir)
    summary = read_json(out / "summary.json") or {}
    exit_record = read_json(out / "exit.json") or {}
    objective = summary.get("objective") or {}
    active = (objective.get("active") or {}) if isinstance(objective, dict) else {}
    state = exit_record.get("state_path")
    if not exit_record:
        try:
            state = str(successor_state(out))
        except (ValueError, OSError):
            state = None
    return {
        "run_id": metadata["run_id"],
        "verdict": verdict_name or verdict(out),
        "rc": exit_record.get("rc", summary.get("exit_code")),
        "state_path": state,
        "active_objective_revision": active.get("revision") if isinstance(active, dict) else None,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--payload", nargs=3, metavar=("METADATA_JSON", "RUN_DIR", "VERDICT"))
    parser.add_argument("run_dir", nargs="?")
    args = parser.parse_args(argv)
    if args.payload:
        print(json.dumps(payload(*args.payload), sort_keys=True))
    elif args.run_dir:
        print(verdict(args.run_dir))
    else:
        parser.error("run_dir or --payload is required")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
