"""Continuous foreground supervisor for installed ``pokegent run`` segments (POSIX).

Configuration is declarative environment data; see docs/live-supervisor.md.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pokegent.events import EventType, read_events
from pokegent.fsutil import lock_file
from pokegent.live import NoPublishedSuccessor, payload, read_json, successor_state, verdict
from pokegent.removed import VIEWER


def atomic_write(path: Path, content: str) -> None:
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            target.write(content)
            target.flush()
            os.fsync(target.fileno())
        os.replace(name, path)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        Path(name).unlink(missing_ok=True)


def write_json(path: Path, value: dict) -> None:
    atomic_write(path, json.dumps(value, sort_keys=True) + "\n")


@dataclass(frozen=True)
class Settings:
    home: Path
    config: Path
    objective: Path
    runner: str
    decider: str = "system1"
    on_objective_done: str = "continue"
    max_steps: int = 3000
    plan: Path | None = None
    allow_remote: bool = False
    allow_checkpoint: bool = False
    stop_on_clear: bool = False
    max_whiteouts: int = 10
    max_stalled_segments: int = 3
    max_crashes: int = 5
    crash_window: float = 600
    crash_backoff: float = 10
    crash_backoff_max: float = 60
    segment_delay: float = 1
    stop_timeout: float = 15
    poll_interval: float = 0.2

    @classmethod
    def from_env(cls) -> Settings:
        def number(name, default, cast=float, minimum=0):
            value = cast(os.environ.get(name, default))
            if not math.isfinite(value) or value < minimum:
                raise ValueError(f"{name} must be finite and >= {minimum}")
            return value

        def boolean(name, default=False):
            value = os.environ.get(name, str(default)).lower()
            if value not in {"true", "false", "1", "0"}:
                raise ValueError(f"{name} must be true or false")
            return value in {"true", "1"}

        if not os.environ.get("LIVE_HOME"):
            raise ValueError("LIVE_HOME is required")
        home = Path(os.environ["LIVE_HOME"]).expanduser().resolve()
        if os.environ.get("PORT", "") not in ("", "0"):
            raise ValueError(f"PORT: {VIEWER}")
        decider = os.environ.get("DECIDER", "system1")
        if decider not in {"agent", "system1", "hybrid", "first", "forced", "external"}:
            raise ValueError("invalid DECIDER")
        on_objective_done = os.environ.get("ON_OBJECTIVE_DONE", "continue")
        if on_objective_done not in {"continue", "hold", "pause"}:
            raise ValueError("ON_OBJECTIVE_DONE must be continue, hold or pause")
        default_runner = Path(sys.executable).with_name("pokegent")
        return cls(
            home=home,
            config=Path(os.environ.get("RUN_CONFIG", home / "run.yaml")).resolve(),
            objective=Path(os.environ.get("OBJECTIVE_FILE", home / "objective.json")).resolve(),
            runner=os.environ.get("RUNNER_BIN", str(default_runner)),
            decider=decider,
            on_objective_done=on_objective_done,
            max_steps=number("MAX_STEPS", 3000, int, 1),
            plan=Path(os.environ["OBJECTIVE_PLAN"]).resolve()
            if os.environ.get("OBJECTIVE_PLAN") else None,
            allow_remote=boolean("ALLOW_REMOTE"),
            allow_checkpoint=boolean("ALLOW_CHECKPOINT_RECOVERY"),
            stop_on_clear=boolean("STOP_ON_CLEAR", False),
            max_whiteouts=number("MAX_WHITEOUTS", 10, int),
            max_stalled_segments=number("MAX_STALLED_SEGMENTS", 3, int, 1),
            max_crashes=number("MAX_CRASHES", 5, int, 1),
            crash_window=number("CRASH_WINDOW_S", 600, minimum=0.01),
            crash_backoff=number("CRASH_BACKOFF_S", 10),
            crash_backoff_max=number("CRASH_BACKOFF_MAX_S", 60),
            segment_delay=number("SEGMENT_DELAY_S", 1),
            stop_timeout=number("STOP_TIMEOUT_S", 15, minimum=0.01),
            poll_interval=number("POLL_INTERVAL_S", 0.2, minimum=0.01),
        )


class Supervisor:
    # Owner-review exit codes. A process manager must never auto-revive these
    # (RestartPreventExitStatus in the supported unit drop-in, ops/systemd/).
    exit_owner_review = 3
    exit_blocked = 4

    def __init__(self, settings: Settings):
        self.settings = settings
        self.home = settings.home
        self.stopping = False
        self.crashes: deque[float] = deque()
        self.whiteouts = 0
        self.stalled_segments = 0

    def journal(self, message: str) -> None:
        line = f"{datetime.now(timezone.utc).isoformat()} {message}\n"
        with (self.home / "journal.log").open("a", encoding="utf-8") as target:
            target.write(line)
        print(line, end="", flush=True)

    def last_accepted_state(self) -> str | None:
        runs = (p for p in (self.home / "runs").glob("live-*") if p.name[5:].isdigit())
        for out in sorted(runs, key=lambda p: int(p.name[5:]), reverse=True):
            if (not out.is_dir() or out.resolve() != out
                    or read_json(out / "summary.json") is None):
                continue
            with suppress(ValueError, OSError):
                return str(successor_state(out))
        return None

    def incident(self, reason: str, exit_code: int) -> None:
        record = read_json(self.home / "live-run.json") or {}
        kind = next((kind for text, kind in (
            ("stalled segment limit", "stalled"), ("previous run is blocked", "blocked_record"),
            ("provider_configuration", "provider"), ("crash limit", "crash"),
            ("whiteout limit", "whiteout"), ("current.state", "bad_pointer"),
        ) if text in reason), "other")
        state = self.last_accepted_state()
        # Same allocation as next_run(): the counter, then the first free run directory.
        next_run = 0
        with suppress(ValueError, OSError):
            next_run = max(0, int((self.home / "counter").read_text().strip()))
        next_run += 1
        while (self.home / "runs" / f"live-{next_run:04d}").exists():
            next_run += 1
        write_json(self.home / "incident.json", {
            "at": datetime.now(timezone.utc).isoformat(), "kind": kind,
            "run_id": record.get("run_id"), "reason": reason, "exit_code": exit_code,
            "last_accepted_state": state,
            "suggested_steps": [
                "stop the unit: systemctl --user stop pokegent-live",
                "archive live-run.json aside (never delete)",
                "write current.state as ONE text line with the absolute last_accepted_state path: "
                + (state or "unavailable; owner must review state before restarting"),
                "systemctl --user reset-failed pokegent-live",
                "systemctl --user start pokegent-live",
                f"expected journal line 'start live-{next_run:04d}'",
            ],
        })
        self.journal(f"incident {kind}: see incident.json")
        self.notify_owner(kind, record.get("run_id"), reason, state)

    def game_clear(self, record: dict) -> None:
        """Publish one informational success per segment, including recovered segments."""
        if (record.get("verdict") != "clear" or self.settings.stop_on_clear
                or record.get("status") == "blocked"):
            return
        path = Path(record["out"]) / "cleared.json"
        if path.exists():
            return
        write_json(path, {"at": datetime.now(timezone.utc).isoformat(), "kind": "cleared",
                          "level": "info", "run_id": record["run_id"],
                          "state_path": record.get("state_path")})
        self.journal("game clear: continuing")
        self.notify_owner("cleared", record["run_id"], "game clear: continuing",
                          record.get("state_path"))

    def notify_owner(self, kind: str, run_id: Any, reason: str, state: str | None) -> None:
        """Best-effort one-line message to the owner terminal; never raises, 10 s bound."""
        target = os.environ.get("POKEGENT_OWNER_TARGET", "")
        try:
            raw = os.environ.get("POKEGENT_OWNER_COMMAND")
            command = json.loads(raw) if raw else (
                ["hc", "send", "{target}", "{message}"] if target else []
            )
            if not command:
                return
            if not isinstance(command, list) or not all(
                isinstance(arg, str) and arg and "\x00" not in arg for arg in command
            ):
                raise ValueError("POKEGENT_OWNER_COMMAND must be a JSON argv of strings")
            message = " ".join((
                f"info cleared run {run_id}: {reason}. State {state}."
                if kind == "cleared" else
                f"incident {kind} run {run_id}: {reason}. Last accepted state {state}. "
                f"Exact steps: {self.home / 'incident.json'}"
            ).split())[:600]
            argv = [arg.replace("{target}", target).replace("{message}", message)
                    for arg in command]
            child = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True,
            )
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            finally:
                # The notifier owns its own session: end the whole group, then reap it.
                with suppress(OSError):
                    os.killpg(child.pid, signal.SIGKILL)
                with suppress(OSError, subprocess.SubprocessError):
                    child.wait(timeout=2)
        except Exception:  # noqa: BLE001 - reporting must never change the exit path
            with suppress(Exception):
                self.journal("incident owner notification failed")

    def current_state(self) -> Path:
        data = b""
        try:
            data = (self.home / "current.state").read_bytes()
            pointer = data.decode("utf-8").strip()
            state = Path(pointer)
            if (len(pointer.splitlines()) == 1 and state.is_absolute() and state.is_file()
                    and state.stat().st_size > 0):
                return state
        except (UnicodeDecodeError, OSError):
            pass
        raise ValueError(
            "current.state must be a text pointer holding one absolute path; "
            f"found {len(data)} bytes of non-text or invalid pointer data; "
            f"suggested pointer line: {self.last_accepted_state() or 'unavailable'}"
        )

    def stop_requested(self) -> bool:
        return self.stopping or (self.home / "stop").exists()

    def delay(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while not self.stop_requested() and not (self.home / "restart").exists():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(self.settings.poll_interval, remaining))

    def command(self, state: Path, run_id: str, out: Path) -> list[str]:
        s = self.settings
        args = [
            s.runner, "run", "--state", str(state), "--no-state-fallback",
            "--config", str(s.config),
            "--objective", str(s.objective), "--on-objective-done", s.on_objective_done,
            "--decider", s.decider, "--max-steps", str(s.max_steps),
            "--run-id", run_id, "--out", str(out),
        ]
        if s.allow_remote:
            args.append("--allow-remote")
        if s.plan:
            args += ["--objective-plan", str(s.plan)]
        return args

    def promote(self, out: Path) -> Path:
        state = successor_state(out, allow_checkpoint=self.settings.allow_checkpoint)
        atomic_write(self.home / "current.state", str(state) + "\n")
        return state

    def objective_revision(self) -> int | None:
        value = (read_json(self.settings.objective) or {}).get("revision")
        return value if type(value) is int else None

    def block(self, result: dict, reason: str) -> None:
        result.update(status="blocked", supervisor_stop_reason=reason)
        write_json(self.home / "live-run.json", result)
        self.journal(reason)

    def track_stalls(self, result: dict) -> None:
        out = Path(result["out"])
        summary = read_json(out / "summary.json") or {}
        stalled = not result.get("requested") and (
            summary.get("stop_reason") in {"safe_pause", "no_progress"}
            or summary.get("verdict") == "no_progress"
        )
        progressed = any(
            event.type in {
                EventType.ACTION_VERIFIED.value, EventType.ACTION_INTERRUPTED.value,
                EventType.ACTION_FAILED.value,
            } and event.details.get("progressed") is True
            for event in read_events(out, skip_corrupt=True)
        )
        self.stalled_segments = self.stalled_segments + 1 if stalled and not progressed else 0
        result["stalled_segments"] = self.stalled_segments
        if (result["status"] != "blocked"
                and self.stalled_segments >= self.settings.max_stalled_segments):
            result.update(
                status="blocked", verdict="owner_review",
                supervisor_stop_reason="stalled segment limit reached: owner review required",
            )

    def block_provider(self, record: dict, out: Path) -> bool:
        """A published terminal disposition wins over recovery and state promotion."""
        if record.get("verdict") != "owner_review" and verdict(out) != "owner_review":
            return False
        record.update(status="blocked", verdict="owner_review",
                      supervisor_stop_reason="provider_configuration: owner review required")
        # Publish both artifacts before returning; either one prevents restart recovery.
        result = payload(record, out, "owner_review")
        result["reason"] = "provider_configuration"
        result["rc"] = record.get("rc", result["rc"])
        details = ((read_json(out / "summary.json") or {}).get("stop_details")
                   or (read_json(out / "exit.json") or {}).get("stop_details")
                   or record.get("stop_details"))
        if isinstance(details, dict):
            result["stop_details"] = details
            record["stop_details"] = details
        write_json(out / "exit.json", result)
        write_json(self.home / "live-run.json", record)
        return True

    def recover(self) -> dict | None:
        record_path = self.home / "live-run.json"
        if not record_path.exists():
            return None
        record = read_json(record_path)
        if not record or record.get("status") not in (
            "preparing", "running", "finished", "blocked"
        ):
            raise ValueError("unrecognized live-run metadata; ownership needs review")
        if (record["status"] == "blocked" and record.get("requested") is not True
                and record.get("forced") is not True):
            raise ValueError("previous run is blocked; review live-run.json before resuming")
        out_value = record.get("out")
        run_id = record.get("run_id")
        valid_out = (
            isinstance(out_value, str) and isinstance(run_id, str)
            and Path(out_value).parent == self.home / "runs"
            and Path(out_value).name == run_id
            and Path(out_value).is_dir() and not Path(out_value).is_symlink()
            and Path(out_value).resolve().parent == (self.home / "runs").resolve()
        )
        # Check terminal publications before any controlled-interrupt fallback.
        if valid_out:
            if self.block_provider(record, Path(out_value)):
                return record
        elif record.get("verdict") == "owner_review":
            self.block(record, "provider_configuration: owner review required")
            return record
        if record["status"] == "blocked":
            # A controlled interrupt (a ``requested`` stop — the operator touched
            # ``restart``/``stop`` or the unit got SIGTERM/SIGINT) must resume from
            # the run's OWN published successor when one exists: the runner wrote an
            # accepted final.state (state_ok=True) before being stopped, so the
            # current.state pointer must advance to it (issue #936 — previously the
            # pointer stayed on the segment's start state, which could be weeks stale
            # after a deploy churn).  Only when the runner never published a
            # successor does a controlled interrupt fall back to the last verified
            # state the run started from (that start pointer was validated as a
            # nonempty absolute file before the segment launched).  Genuine
            # unrequested failures (corruption, rejected/missing successor) stay
            # fail-closed below.
            requested_flag = record.get("requested")
            forced_flag = record.get("forced")
            # Only genuine boolean flags resume; a JSON string like "false" must not.
            requested = requested_flag is True or forced_flag is True
            state_value = record.get("state")
            valid_start = (
                requested and isinstance(state_value, str) and bool(state_value)
                and Path(state_value).is_absolute()
                and Path(state_value).is_file()
                and Path(state_value).stat().st_size > 0
            )
            if valid_start and valid_out:
                assert isinstance(out_value, str) and isinstance(run_id, str)
                assert isinstance(state_value, str)
                # Reuse the counter validation the regular path applies: a negative or
                # non-int stalled_segments in the record must not resume (issue #33 review).
                stalled = record.get("stalled_segments", 0)
                if type(stalled) is not int or stalled < 0:
                    raise ValueError(
                        "invalid stalled segment count; ownership needs review"
                    )
                out = Path(out_value)
                # Prefer the interrupted run's OWN published successor when the runner
                # accepted one (state_ok=True, issue #936): promote() validates the
                # final.state and advances current.state to it, so a controlled
                # interrupt no longer leaves the pointer on the run's start state,
                # which can be weeks stale after a deploy churn (04.12. live-0560 vs
                # 25.12. live-1054).  Only when the runner never published a valid
                # successor fall back to the last verified start pointer below.
                try:
                    start = self.promote(out)
                except NoPublishedSuccessor:
                    # The runner published nothing at all: its own verified start
                    # pointer is the only successor there is.  It must still be the
                    # state the launch will read (current.state), otherwise the receipt
                    # and the launched state would disagree (#936 review).
                    start = Path(state_value)
                    if self.current_state().resolve() != start.resolve():
                        raise ValueError(
                            "recovery fallback disagrees with current.state: the "
                            f"verified start {start.resolve()} is not the pointer "
                            f"{self.current_state().resolve()}"
                        ) from None
                except (ValueError, OSError) as exc:
                    # A successor EXISTS but the runner refused it, or the pointer could
                    # not be written: never report recovery as finished on a state the
                    # launch will not use (#936 review).  Keep the blocked record and
                    # stop for owner review.
                    record.update(state_error=str(exc))
                    write_json(record_path, record)
                    raise
                else:
                    if self.current_state().resolve() != start.resolve():
                        raise ValueError(
                            "current.state does not hold the promoted successor "
                            f"{start.resolve()}"
                        )
                self.journal(
                    "blocked record was a controlled interrupt; resuming from "
                    + str(start.resolve())
                )
                result = payload(record, out)
                result.update(
                    state_path=str(start.resolve()), recovered=True,
                    verdict="interrupted",
                )
                record.update(
                    result, status="finished", state_error=None,
                    state=result["state_path"],
                    objective_revision=self.objective_revision(),
                )
                self.stalled_segments = record.get("stalled_segments", 0)
                write_json(out / "exit.json", result)
                write_json(record_path, record)
                return record
            # Invalid start pointer or out directory, or a non-interrupt block: the
            # metadata cannot be trusted enough to resume; keep the whole record
            # fail-closed and require an owner review (issue #33).
            raise ValueError(
                "previous run is blocked; review live-run.json before resuming"
            )
        self.stalled_segments = record.get("stalled_segments", 0)
        if type(self.stalled_segments) is not int or self.stalled_segments < 0:
            raise ValueError("invalid stalled segment count; ownership needs review")
        if record["status"] == "finished" and not record.get("out"):
            return record
        if not valid_out:
            raise ValueError("invalid previous run directory")
        out = Path(out_value)
        if record["status"] == "finished":
            return record
        pid = record.get("pid")
        if pid is not None:
            if type(pid) is not int or pid <= 0:
                raise ValueError("invalid previous PID; ownership needs review")
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                pass
            else:
                raise ValueError("previous PID still exists; ownership needs review")
        state = self.promote(out)
        result = payload(record, out)
        result.update(state_path=str(state), recovered=True)
        record.update(result, status="finished", objective_revision=self.objective_revision())
        self.track_stalls(record)
        result.update(verdict=record["verdict"], stalled_segments=record["stalled_segments"])
        write_json(out / "exit.json", result)
        write_json(record_path, record)
        self.journal(f"recovered {out.name} from atomic state publication")
        return record

    def next_run(self) -> tuple[str, Path]:
        counter = self.home / "counter"
        number = int(counter.read_text().strip()) if counter.exists() else 0
        if number < 0:
            raise ValueError("invalid run counter")
        while True:
            number += 1
            run_id = f"live-{number:04d}"
            out = self.home / "runs" / run_id
            try:
                out.mkdir()
            except FileExistsError:
                continue
            atomic_write(counter, f"{number}\n")
            return run_id, out

    def segment(self, lock_fd: int, state: Path) -> tuple[dict, bool]:
        run_id, out = self.next_run()
        metadata = {
            "run_id": run_id, "out": str(out), "state": str(state), "pid": None,
            "supervisor_pid": os.getpid(), "status": "preparing",
            "started_at": datetime.now(timezone.utc).isoformat(),
            "objective_revision": self.objective_revision(),
            "stalled_segments": self.stalled_segments,
        }
        record_path = self.home / "live-run.json"
        write_json(record_path, metadata)
        self.journal(f"start {run_id}")
        requested = False
        forced = False
        deadline = None
        with (self.home / "runs" / f"{run_id}.log").open("wb") as log:
            # The child retains the lock if its supervisor dies. Never start a second writer.
            child = subprocess.Popen(
                self.command(state, run_id, out), stdout=log, stderr=subprocess.STDOUT,
                pass_fds=(lock_fd,),
            )
            try:
                metadata.update(pid=child.pid, status="running")
                write_json(record_path, metadata)
                with suppress(OSError):
                    (self.home / "incident.json").unlink(missing_ok=True)
                while child.poll() is None:
                    if deadline is None and (
                        self.stop_requested() or (self.home / "restart").exists()
                    ):
                        requested = True
                        (self.home / "restart").unlink(missing_ok=True)
                        with suppress(ProcessLookupError):
                            child.terminate()
                        deadline = time.monotonic() + self.settings.stop_timeout
                    if deadline is not None and time.monotonic() >= deadline:
                        with suppress(ProcessLookupError):
                            child.kill()
                        forced = True
                        break
                    time.sleep(self.settings.poll_interval)
                rc = child.wait(timeout=5)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
        metadata.update(rc=rc, requested=requested, forced=forced)
        if self.block_provider(metadata, out):
            return metadata, read_json(out / "summary.json") is not None
        name = "interrupted" if requested else verdict(out)
        state_error = None
        try:
            successor = str(self.promote(out))
        except (ValueError, OSError) as exc:
            successor = None
            state_error = str(exc)
        result = payload(metadata, out, name)
        result.update(rc=rc, state_path=successor, requested=requested, forced=forced)
        metadata.update(
            result, status="blocked" if state_error or forced else "finished",
            finished_at=datetime.now(timezone.utc).isoformat(), state_error=state_error,
            objective_revision=self.objective_revision(),
        )
        self.track_stalls(metadata)
        result.update(
            verdict=metadata["verdict"], stalled_segments=metadata["stalled_segments"],
        )
        write_json(out / "exit.json", result)
        write_json(record_path, metadata)
        self.journal(f"end {run_id} rc={rc} verdict={name} state_ok={successor is not None}")
        return metadata, read_json(out / "summary.json") is not None

    def report_incident(self, reason: str, exit_code: int) -> None:
        """Write the incident only while holding the lifecycle lock (skipped if held elsewhere)."""
        with suppress(ValueError, OSError), (self.home / "live.lock").open("a") as lock:
            try:
                lock_file(lock, blocking=False)
            except BlockingIOError:
                return
            self.incident(reason, exit_code)

    def run(self) -> int:
        try:
            code = self._run()
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            self.report_incident(str(exc), 4)
            raise
        if code in {3, 4, 78}:
            record = read_json(self.home / "live-run.json") or {}
            self.report_incident(record.get("supervisor_stop_reason") or record.get("state_error")
                                 or "blocked: successor state or shutdown needs review", code)
        return code

    def _run(self) -> int:
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "runs").mkdir(exist_ok=True)
        # Do not unlink this file: replacing it would allow two independent flock inodes.
        with (self.home / "live.lock").open("a") as lock:
            try:
                lock_file(lock, blocking=False)
            except BlockingIOError as exc:
                raise ValueError("live lifecycle lock is held") from exc
            if self.stop_requested():
                (self.home / "stop").unlink(missing_ok=True)
                return 0
            if not self.settings.config.is_file():
                raise ValueError("RUN_CONFIG must name an existing file")
            if self.settings.plan is not None and not self.settings.plan.is_file():
                raise ValueError("OBJECTIVE_PLAN must name an existing file")
            recovered = self.recover()
            if recovered:
                self.game_clear(recovered)
                if recovered["status"] == "blocked":
                    self.journal(recovered["supervisor_stop_reason"])
                    return 3 if recovered["verdict"] == "owner_review" else 4
                if recovered.get("verdict") == "clear" and self.settings.stop_on_clear:
                    self.journal("recovered game clear: stopping")
                    return 0
            while not self.stop_requested():
                (self.home / "restart").unlink(missing_ok=True)
                state = self.current_state()
                result, has_summary = self.segment(lock.fileno(), state)
                self.game_clear(result)
                if result["status"] == "blocked":
                    self.journal(result.get("supervisor_stop_reason")
                                 or "blocked: successor state or shutdown needs review")
                    return 3 if result["verdict"] == "owner_review" else 4
                if self.stop_requested():
                    (self.home / "stop").unlink(missing_ok=True)
                    return 0
                if result["verdict"] == "clear" and self.settings.stop_on_clear:
                    self.journal("game clear: stopping")
                    return 0
                self.whiteouts = self.whiteouts + 1 if result["verdict"] == "whiteout" else 0
                if self.settings.max_whiteouts and self.whiteouts >= self.settings.max_whiteouts:
                    self.block(result, "whiteout limit reached: owner review required")
                    return 3
                if result["rc"] in {2, 4} and not result["requested"]:
                    self.block(result, "usage/environment failure: owner review required")
                    return 4
                crashed = not result["requested"] and result["verdict"] != "interrupted" and (
                    not has_summary or result["rc"] not in {0, 1, 3}
                )
                delay = self.settings.segment_delay
                if crashed:
                    now = time.monotonic()
                    self.crashes.append(now)
                    while self.crashes and now - self.crashes[0] > self.settings.crash_window:
                        self.crashes.popleft()
                    if len(self.crashes) >= self.settings.max_crashes:
                        self.block(result, "crash limit reached: owner review required")
                        return 4
                    delay = min(
                        self.settings.crash_backoff_max,
                        self.settings.crash_backoff * 2 ** (len(self.crashes) - 1),
                    )
                    self.journal(f"crash: backoff {delay:g}s")
                self.delay(delay)
            (self.home / "stop").unlink(missing_ok=True)
            return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    try:
        supervisor = Supervisor(Settings.from_env())
        previous = {}
        try:
            for signum in (signal.SIGTERM, signal.SIGINT):
                previous[signum] = signal.signal(
                    signum, lambda *_: setattr(supervisor, "stopping", True)
                )
            return supervisor.run()
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"supervisor: {exc}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
