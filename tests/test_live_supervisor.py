"""Supervisor integration drills use a synthetic child; no ROM, emulator or services."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_hybrid_stuck_escalation import harness as hybrid_harness  # noqa: F401

from pokegent.live import NoPublishedSuccessor, payload, successor_state, verdict
from pokegent.supervisor import Settings, Supervisor, atomic_write, write_json

FAKE_RUNNER = r'''
import argparse
import json
import os
import signal
import time
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("command", choices=["run"])
for key in ("state", "config", "objective", "on-objective-done", "decider", "max-steps",
            "run-id", "out", "objective-plan"):
    p.add_argument("--" + key)
p.add_argument("--allow-remote", action="store_true")
p.add_argument("--no-state-fallback", action="store_true")
a = p.parse_args()
home = Path(os.environ["LIVE_HOME"])
out = Path(a.out)
n = int(a.run_id.split("-")[-1])
steps = json.loads((home / "scenario.json").read_text())
step = steps[min(n - 1, len(steps) - 1)]
writer = home / "writer"
fd = os.open(writer, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
os.close(fd)
calls = home / "calls.jsonl"
with calls.open("a") as log:
    log.write(json.dumps({**vars(a), "pid": os.getpid(),
                          "input": Path(a.state).read_text()}) + "\n")
stopped = False
def stop(*_):
    global stopped
    stopped = True
signal.signal(signal.SIGTERM, signal.SIG_IGN if step.get("ignore_term") else stop)
signal.signal(signal.SIGINT, stop)
(out / "ready").touch()
if step.get("wait"):
    while not stopped:
        time.sleep(.01)
if step.get("objective"):
    pending = home / "objective.pending"
    pending.write_text(json.dumps(step["objective"]))
    pending.replace(Path(a.objective))
if step.get("checkpoint"):
    (out / "checkpoints").mkdir()
    (out / "checkpoints" / "ckpt-0000001.state").write_text("checkpoint")
if step.get("final", True):
    pending = out / "pending.state"
    pending.write_text(step.get("bytes", a.run_id))
    pending.replace(out / "final.state")
summary = {"run_id": a.run_id, "exit_code": step.get("rc", 0),
           "stop_reason": "interrupted" if stopped else "max_steps",
           "states": {"final": "final.state" if step.get("final", True) else None,
                      "checkpoints": ["ckpt-0000001.state"] if step.get("checkpoint") else []},
           **step.get("summary", {})}
if not step.get("no_summary"):
    (out / "summary.json").write_text(json.dumps(summary))
(out / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in step.get("events", [])))
writer.unlink()
raise SystemExit(step.get("rc", 0))
'''


def wait_until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.01)
    raise AssertionError("synthetic child did not reach expected boundary")


@pytest.fixture
def live(tmp_path):
    home = tmp_path / "live data"
    home.mkdir()
    initial = home / "initial.state"
    initial.write_text("initial")
    (home / "current.state").write_text(str(initial) + "\n")
    (home / "run.yaml").write_text("run: {}\n")
    runner = tmp_path / "fake runner"
    runner.write_text(f"#!{sys.executable}\n" + FAKE_RUNNER)
    runner.chmod(0o700)
    env = {
        key: value for key, value in os.environ.items()
        if key not in {
            "PORT", "DECIDER", "RUN_CONFIG", "OBJECTIVE_FILE", "OBJECTIVE_PLAN", "ALLOW_REMOTE",
            "ALLOW_CHECKPOINT_RECOVERY", "STOP_ON_CLEAR", "RUNNER_BIN", "MAX_WHITEOUTS",
            "ON_OBJECTIVE_DONE", "MAX_STALLED_SEGMENTS",
        }
    }
    env.update(
        LIVE_HOME=str(home), RUNNER_BIN=str(runner), SEGMENT_DELAY_S="0.02",
        STOP_ON_CLEAR="true",
        CRASH_BACKOFF_S="0.03", CRASH_BACKOFF_MAX_S="0.06", POLL_INTERVAL_S="0.01",
        STOP_TIMEOUT_S="0.1", MAX_CRASHES="3", CRASH_WINDOW_S="10",
    )
    children = []

    def start(steps, **overrides):
        (home / "scenario.json").write_text(json.dumps(steps))
        log = (tmp_path / f"supervisor-{len(children)}.log").open("w")
        child = subprocess.Popen(
            [sys.executable, "-m", "pokegent.supervisor"], env={**env, **overrides},
            stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
        log.close()
        children.append(child)
        return child

    yield home, start
    for child in children:
        # Includes synthetic orphans created by the lock inheritance drill.
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        child.wait(timeout=5)


def load(path):
    return json.loads(path.read_text())


def calls(home):
    return [json.loads(line) for line in (home / "calls.jsonl").read_text().splitlines()]


def test_two_segments_continuity_and_explicit_config(live):
    home, start = live
    plan = home / "plan.json"
    plan.write_text('{"objectives": []}')
    child = start(
        [{"checkpoint": True}, {"summary": {"game_cleared": True}}],
        ALLOW_REMOTE="true", DECIDER="first", OBJECTIVE_PLAN=str(plan),
    )
    assert child.wait(timeout=5) == 0
    first, second = calls(home)
    assert first["run_id"] != second["run_id"]
    assert first["out"] != second["out"]
    assert second["state"] == str(Path(first["out"]) / "final.state")
    assert second["input"] == first["run_id"]
    assert first["on_objective_done"] == "continue"
    assert first["no_state_fallback"]
    assert first["allow_remote"]
    assert first["objective_plan"] == str(plan) and first["decider"] == "first"
    metadata = load(home / "live-run.json")
    assert metadata["status"] == "finished" and metadata["verdict"] == "clear"
    assert (home / "current.state").read_text().strip() == metadata["state_path"]
    assert load(Path(first["out"]) / "exit.json")["state_path"].endswith("final.state")


@pytest.mark.parametrize("policy", ["hold", "pause", "continue"])
def test_objective_done_policy_is_configurable(live, policy):
    home, start = live
    child = start([{"summary": {"game_cleared": True}}], ON_OBJECTIVE_DONE=policy)
    assert child.wait(timeout=5) == 0
    assert calls(home)[0]["on_objective_done"] == policy


@pytest.mark.parametrize("objective_end", [{"done": True}, {"aborted": "changed"}])
def test_objective_done_or_changed_never_stops_or_clears_newer_owner(live, objective_end):
    home, start = live
    newer = {"revision": 8, "set_by": "operator", "forbid": ["pc"]}
    child = start([
        {"objective": newer, "rc": 3, "summary": {
            "objective": {"active": {"revision": 7}, **objective_end},
        }},
        {"summary": {"game_cleared": True}},
    ])
    assert child.wait(timeout=5) == 0
    assert len(calls(home)) == 2
    assert load(home / "objective.json") == newer
    first = load(home / "runs/live-0001/exit.json")
    assert first["verdict"] == "objective_done" and first["active_objective_revision"] == 7
    assert load(home / "live-run.json")["objective_revision"] == 8


@pytest.mark.parametrize("trigger", ["restart", "stop", "signal"])
def test_graceful_restart_stop_and_sigterm(live, trigger):
    home, start = live
    child = start([{"wait": True}, {"summary": {"game_cleared": True}}])
    wait_until(lambda: (home / "runs/live-0001/ready").exists())
    if trigger == "signal":
        child.send_signal(signal.SIGTERM)
    else:
        (home / trigger).touch()
    assert child.wait(timeout=5) == 0
    assert len(calls(home)) == (2 if trigger == "restart" else 1)
    first = load(home / "runs/live-0001/exit.json")
    assert first["requested"] and first["verdict"] == "interrupted"
    assert first["state_path"].endswith("final.state")
    assert verdict(home / "runs/live-0001") == "interrupted"


def test_controlled_interrupt_without_successor_recovers_from_last_verified_state(live):
    """A blocked record from a controlled interrupt with a valid start-state pointer must
    resume from that state on the next start instead of staying blocked forever.

    Regression for issue #33: a ``requested`` stop (SIGTERM/restart/stop) whose runner
    never published a final.state left ``live-run.json`` with ``status=blocked``; every
    restart then exited rc=4 ("previous run is blocked") and nothing played.
    """
    home, start = live
    initial = (home / "initial.state")
    (home / "runs").mkdir(exist_ok=True)
    out = home / "runs" / "live-0099"
    out.mkdir()
    blocked = {
        "run_id": "live-0099", "out": str(out), "state": str(initial),
        "status": "blocked", "verdict": "interrupted", "requested": True, "forced": False,
        "rc": -15, "state_error": "no final state", "state_path": None,
    }
    (home / "live-run.json").write_text(json.dumps(blocked))

    # Supervisor should recover the start state and run a normal segment, not exit 4.
    child = start([{"summary": {"game_cleared": True}}])
    assert child.wait(timeout=5) == 0
    assert len(calls(home)) == 1
    assert calls(home)[0]["input"] == "initial"
    assert load(out / "exit.json")["recovered"] is True
    metadata = load(home / "live-run.json")
    assert metadata["status"] == "finished"


def test_interrupted_run_with_published_successor_promotes_current_state(live):
    """Issue #936: a controlled interrupt whose run DID publish an accepted final.state
    must resume from that successor and advance current.state — not fall back to the run's
    original start pointer, which can be weeks stale after a deploy churn (04.12. live-0560
    vs 25.12. live-1054). Regression: current.state stayed on the start pointer although the
    interrupted run was state_ok=True."""
    home, start = live
    initial = (home / "initial.state")
    (home / "runs").mkdir(exist_ok=True)
    out = home / "runs" / "live-0090"
    out.mkdir()
    (out / "final.state").write_text("successor-0090")
    (out / "summary.json").write_text(json.dumps({
        "run_id": "live-0090", "exit_code": -15, "stop_reason": "interrupted",
        "states": {"final": "final.state", "checkpoints": []},
    }))
    (home / "live-run.json").write_text(json.dumps({
        "run_id": "live-0090", "out": str(out), "state": str(initial),
        "status": "blocked", "verdict": "interrupted", "requested": True, "forced": False,
        "rc": -15, "state_error": None, "state_path": None,
    }))
    child = start([{"summary": {"game_cleared": True}}])
    assert child.wait(timeout=5) == 0
    assert len(calls(home)) == 1
    # Resumed from the run's OWN published successor, not the original start pointer.
    assert calls(home)[0]["input"] == "successor-0090"
    # The blocked run's recovery promoted its successor; the new segment then ran to
    # completion and advanced the pointer once more to ITS successor — the pointer only
    # ever moves forward, never back to the weeks-stale start (issue #936's damage).
    exit_record = load(out / "exit.json")
    assert exit_record["recovered"] is True
    assert exit_record["state_path"].endswith("final.state")
    assert str(Path(exit_record["state_path"]).resolve()) == str((out / "final.state").resolve())
    new_run = load(home / "runs/live-0001/exit.json")
    assert new_run["state_path"].endswith("final.state")
    assert (home / "current.state").read_text().strip() == new_run["state_path"]
    assert load(home / "live-run.json")["status"] == "finished"


def test_controlled_interrupt_without_valid_state_stays_fail_closed(live):
    """A controlled-interrupt blocked record with a missing or empty start-state pointer
    must NOT resume: the fail-closed check is preserved when the last verified state is
    unavailable (genuine corruption / rejected successor).
    """
    home, start = live
    (home / "runs").mkdir(exist_ok=True)
    for state_value in (str(home / "does-not-exist.state"), ""):
        out = home / "runs" / ("live-0098" if state_value else "live-0097")
        out.mkdir()
        (home / "live-run.json").write_text(json.dumps({
            "run_id": out.name, "out": str(out), "state": state_value,
            "status": "blocked", "verdict": "interrupted", "requested": True, "forced": False,
            "rc": -15, "state_error": "no final state", "state_path": None,
        }))
        child = start([{"summary": {"game_cleared": True}}])
        assert child.wait(timeout=5) == 4
        # No segment may have been launched: fail-closed blocked must not fake progress.
        assert not (home / "calls.jsonl").exists()
        # Make sure the next fixture reuse leaves a clean journal/counter for the next case.
        (home / "live-run.json").unlink()


def test_unrequested_missing_successor_stays_fail_closed(live):
    """A blocked record from an unrequested (crash/corruption) run with no successor stays
    blocked: the recovery path only applies to the controlled-interrupt case (#33).
    """
    home, start = live
    initial = (home / "initial.state")
    (home / "runs").mkdir(exist_ok=True)
    out = home / "runs" / "live-0096"
    out.mkdir()
    (home / "live-run.json").write_text(json.dumps({
        "run_id": "live-0096", "out": str(out), "state": str(initial),
        "status": "blocked", "verdict": "other", "requested": False, "forced": False,
        "rc": 7, "state_error": "no final state", "state_path": None,
    }))
    child = start([{"summary": {"game_cleared": True}}])
    assert child.wait(timeout=5) == 4
    # No segment may have been launched: genuine unrequested failure stays blocked.
    assert not (home / "calls.jsonl").exists()
    assert load(home / "live-run.json")["status"] == "blocked"


def test_interrupt_recovery_rejects_invalid_out_dir(live, tmp_path):
    """Recovery must validate the record's ``out`` directory (home/runs/<run_id>) before
    writing exit.json: a missing/mismatched ``out`` must stay fail-closed and must not write
    exit.json into the current working directory (review).
    """
    home, start = live
    initial = (home / "initial.state")
    (home / "runs").mkdir(exist_ok=True)
    # out points outside home/runs (and no run_id) — must NOT recover.
    (home / "live-run.json").write_text(json.dumps({
        "run_id": "live-0095", "out": str(tmp_path / "elsewhere"),
        "state": str(initial), "status": "blocked", "verdict": "interrupted",
        "requested": True, "forced": False, "rc": -15, "state_path": None,
    }))
    child = start([{"summary": {"game_cleared": True}}])
    assert child.wait(timeout=5) == 4
    assert not (home / "calls.jsonl").exists()
    # No stray exit.json may have been written into the cwd.
    assert not (tmp_path / "elsewhere").exists() or not (
        (tmp_path / "elsewhere" / "exit.json").exists()
        or Path("exit.json").exists()
    )
    assert load(home / "live-run.json")["status"] == "blocked"


def test_interrupt_recovery_requires_real_boolean_flags(live):
    """The requested/forced flags must be actual booleans: a JSON string \"false\" must NOT
    resume the run (review). Fail-closed otherwise."""
    home, start = live
    initial = (home / "initial.state")
    (home / "runs").mkdir(exist_ok=True)
    out = home / "runs" / "live-0094"
    out.mkdir()
    for requested, forced in (("false", False), (False, "false"), ("true", False)):
        (home / "live-run.json").write_text(json.dumps({
            "run_id": "live-0094", "out": str(out), "state": str(initial),
            "status": "blocked", "verdict": "interrupted",
            "requested": requested, "forced": forced,
            "rc": -15, "state_error": "no final state", "state_path": None,
        }))
        child = start([{"summary": {"game_cleared": True}}])
        assert child.wait(timeout=5) == 4
        assert not (home / "calls.jsonl").exists()
    assert load(home / "live-run.json")["status"] == "blocked"


def test_controlled_stop_without_final_restarts_from_last_verified_state(live):
    """End-to-end drill for issue #33: run a real segment, interrupt it (requested stop) so it
    leaves a NO-final-state blocked record, then restart and verify the supervisor resumes from
    the last verified state instead of exiting rc=4 forever.
    """
    home, start = live
    # Segment stays alive (wait) and publishes NO final.state when it exits (final: False),
    # simulating a hard SIGTERM before a save landed. That produces a blocked record; the
    # supervisor must exit 4 (blocked) in THIS process and resume on the NEXT start.
    child = start([{"wait": True, "final": False}, {"summary": {"game_cleared": True}}])
    wait_until(lambda: (home / "runs/live-0001/ready").exists())
    child.send_signal(signal.SIGTERM)
    assert child.wait(timeout=5) == 4  # blocked this process (no successor, owner-review shape)
    record = load(home / "live-run.json")
    assert record["status"] == "blocked" and record["requested"] is True
    assert record["state_path"] is None  # no successor published

    # Restart: systemd Restart=on-failure relaunches; recover() must resume from the last
    # verified state (initial.state), not block forever.
    child = start([{"summary": {"game_cleared": True}}])
    assert child.wait(timeout=5) == 0
    assert len(calls(home)) == 2
    assert calls(home)[1]["input"] == "initial"
    metadata = load(home / "live-run.json")
    assert metadata["status"] == "finished"
    assert load(home / "runs/live-0001/exit.json")["recovered"] is True


@pytest.mark.parametrize("stalled", [-1, True, "1", 1.5, None])
def test_interrupt_recovery_rejects_invalid_stalled_segments(live, stalled):
    """A controlled-interrupt blocked record with an invalid stalled_segments count must
    NOT resume: reuse the existing counter validation so a corrupt/invalid record cannot
    launch (review)."""
    home, start = live
    initial = (home / "initial.state")
    (home / "runs").mkdir(exist_ok=True)
    out = home / "runs" / "live-0093"
    out.mkdir()
    (home / "live-run.json").write_text(json.dumps({
        "run_id": "live-0093", "out": str(out), "state": str(initial),
        "status": "blocked", "verdict": "interrupted",
        "requested": True, "forced": False, "rc": -15,
        "stalled_segments": stalled, "state_error": "no final state", "state_path": None,
    }))
    child = start([{"summary": {"game_cleared": True}}])
    assert child.wait(timeout=5) == 4
    assert not (home / "calls.jsonl").exists()
    assert load(home / "live-run.json")["status"] == "blocked"


def test_controlled_interrupt_without_successor_recovers_with_valid_stalled(live):
    """A controlled-interrupt record with a valid (non-negative) stalled_segments count
    resumes normally — the counter is preserved, not reset, and recovery still works."""
    home, start = live
    initial = (home / "initial.state")
    (home / "runs").mkdir(exist_ok=True)
    out = home / "runs" / "live-0092"
    out.mkdir()
    (home / "live-run.json").write_text(json.dumps({
        "run_id": "live-0092", "out": str(out), "state": str(initial),
        "status": "blocked", "verdict": "interrupted",
        "requested": True, "forced": False, "rc": -15,
        "stalled_segments": 1, "state_error": "no final state", "state_path": None,
    }))
    child = start([{"summary": {"game_cleared": True}}])
    assert child.wait(timeout=5) == 0
    assert load(home / "runs/live-0092/exit.json")["recovered"] is True


def test_stop_marker_at_start_does_not_spawn(live):
    home, start = live
    (home / "stop").touch()
    assert start([{}]).wait(timeout=5) == 0
    assert not (home / "calls.jsonl").exists()


def test_restart_marker_at_start_is_stale(live):
    home, start = live
    (home / "restart").touch()
    assert start([{"summary": {"game_cleared": True}}]).wait(timeout=5) == 0
    assert not load(home / "runs/live-0001/exit.json")["requested"]


def test_lock_prevents_second_writer_even_after_supervisor_killed(live):
    home, start = live
    first = start([{"wait": True}])
    wait_until(lambda: (home / "runs/live-0001/ready").exists())
    assert start([{"wait": True}]).wait(timeout=5) == 4
    first.kill()
    first.wait(timeout=5)
    assert start([{"wait": True}]).wait(timeout=5) == 4
    assert len(calls(home)) == 1


def test_live_pid_record_is_never_signalled_or_retried(live):
    home, start = live
    (home / "live-run.json").write_text(json.dumps({"status": "running", "pid": os.getpid()}))
    assert start([{}]).wait(timeout=5) == 4
    assert not (home / "calls.jsonl").exists()


def test_stale_dead_pid_recovers_only_its_final_state_and_unique_counter(live):
    home, start = live
    old = home / "runs/live-0001"
    old.mkdir(parents=True)
    (old / "final.state").write_text("recovered")
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait(timeout=5)
    (home / "live-run.json").write_text(json.dumps({
        "run_id": old.name, "out": str(old), "status": "running", "pid": dead.pid,
    }))
    child = start([{}, {"summary": {"game_cleared": True}}])
    assert child.wait(timeout=5) == 0
    assert calls(home)[0]["run_id"] == "live-0002"
    assert calls(home)[0]["input"] == "recovered"
    assert load(old / "exit.json")["recovered"]


@pytest.mark.parametrize("stop_on_clear", [True, False])
def test_recovered_clear_applies_policy_before_launching(live, stop_on_clear):
    home, start = live
    old = home / "runs/live-0001"
    old.mkdir(parents=True)
    (old / "final.state").write_text("recovered clear")
    (old / "summary.json").write_text(json.dumps({
        "game_cleared": True, "exit_code": 0,
        "states": {"final": "final.state", "checkpoints": []},
    }))
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait(timeout=5)
    (home / "live-run.json").write_text(json.dumps({
        "run_id": old.name, "out": str(old), "status": "running", "pid": dead.pid,
    }))
    child = start([{}, {"wait": True}], STOP_ON_CLEAR=str(stop_on_clear).lower())
    if not stop_on_clear:
        wait_until(lambda: (home / "runs/live-0002/ready").exists())
        (home / "stop").touch()
    assert child.wait(timeout=5) == 0
    recovered = load(old / "exit.json")
    assert recovered["recovered"] and recovered["verdict"] == "clear"
    if stop_on_clear:
        assert not (home / "calls.jsonl").exists()
        assert not (home / "counter").exists()
        assert (home / "current.state").read_text().strip() == str(old / "final.state")
        # A subsequent supervisor restart must keep honoring the finished clear.
        assert start([{}]).wait(timeout=5) == 0
        assert not (home / "calls.jsonl").exists()
    else:
        assert len(calls(home)) == 1 and calls(home)[0]["input"] == "recovered clear"


def test_recovered_stall_limit_applies_before_launching(live, hybrid_segment):
    home, start = live
    old = home / "runs/live-0001"
    old.mkdir(parents=True)
    paused = hybrid_segment()
    (old / "final.state").write_text("recovered pause")
    (old / "summary.json").write_text(json.dumps({
        **paused["summary"], "states": {"final": "final.state", "checkpoints": []},
    }))
    (home / "live-run.json").write_text(json.dumps({
        "run_id": old.name, "out": str(old), "status": "running", "stalled_segments": 2,
    }))
    assert start([{}]).wait(timeout=5) == 3
    assert not (home / "calls.jsonl").exists()
    assert load(home / "live-run.json")["verdict"] == "owner_review"


@pytest.mark.parametrize("step", [
    {"final": False},
    {"final": False, "no_summary": True},
    {"summary": {"states": {"final": None}}},
    {"bytes": ""},
])
def test_missing_or_rejected_successor_blocks_without_old_save_retry(live, step):
    home, start = live
    before = (home / "current.state").read_text()
    assert start([step]).wait(timeout=5) == 4
    assert len(calls(home)) == 1
    assert (home / "current.state").read_text() == before
    assert load(home / "live-run.json")["status"] == "blocked"
    assert start([{}]).wait(timeout=5) == 4
    assert len(calls(home)) == 1


@pytest.mark.parametrize("allow", [False, True])
def test_checkpoint_recovery_requires_explicit_policy(live, allow):
    home, start = live
    child = start([
        {"final": False, "checkpoint": True}, {"summary": {"game_cleared": True}},
    ], ALLOW_CHECKPOINT_RECOVERY=str(allow).lower())
    assert child.wait(timeout=5) == (0 if allow else 4)
    assert len(calls(home)) == (2 if allow else 1)
    if allow:
        assert calls(home)[1]["input"] == "checkpoint"


@pytest.mark.parametrize("step", [{"rc": 7}, {"no_summary": True}, {"no_summary": True, "rc": 7}])
def test_crashes_and_missing_summary_are_bounded_with_backoff(live, step):
    home, start = live
    assert start([step]).wait(timeout=5) == 4
    assert len(calls(home)) == 3
    assert calls(home)[1]["input"] == "live-0001"
    log = (home / "journal.log").read_text()
    assert "backoff 0.03s" in log and "backoff 0.06s" in log
    assert "crash limit reached" in log
    assert start([{}]).wait(timeout=5) == 4
    assert len(calls(home)) == 3


def test_expired_crashes_leave_the_window(live):
    home, start = live
    assert start([
        {"rc": 7}, {"rc": 7}, {"summary": {"game_cleared": True}},
    ], CRASH_WINDOW_S="0.01", MAX_CRASHES="2").wait(timeout=5) == 0
    assert len(calls(home)) == 3


def test_stop_interrupts_crash_backoff(live):
    home, start = live
    child = start([{"rc": 7}], CRASH_BACKOFF_S="30", CRASH_BACKOFF_MAX_S="30")
    wait_until(lambda: "backoff 30s" in (home / "journal.log").read_text()
               if (home / "journal.log").exists() else False)
    (home / "stop").touch()
    assert child.wait(timeout=5) == 0
    assert len(calls(home)) == 1


@pytest.mark.parametrize("rc", [2, 4])
def test_usage_or_environment_failure_is_not_retried(live, rc):
    home, start = live
    assert start([{"rc": rc}]).wait(timeout=5) == 4
    assert len(calls(home)) == 1


def test_requested_timeout_is_bounded_and_blocks(live):
    home, start = live
    child = start([{"wait": True, "ignore_term": True}])
    wait_until(lambda: (home / "runs/live-0001/ready").exists())
    (home / "restart").touch()
    assert child.wait(timeout=5) == 4
    result = load(home / "runs/live-0001/exit.json")
    assert result["forced"] and result["verdict"] == "interrupted"
    assert len(calls(home)) == 1


def test_whiteout_limit_uses_current_scene_schema(live):
    home, start = live
    assert start([
        {"summary": {"scenes_entered": {"system.whiteout": 1}}},
    ], MAX_WHITEOUTS="2").wait(timeout=5) == 3
    assert len(calls(home)) == 2


@pytest.fixture
def hybrid_segment(hybrid_harness):  # noqa: F811
    def build(**kwargs):
        runner, _, actions, _, events = hybrid_harness(**kwargs)
        summary = runner.run()
        assert summary.status.value == "safe_pause" and summary.verdict == "no_progress"
        assert len(actions) == (7 if kwargs.get("progress_at") else 4)
        return {"rc": 1, "summary": {
            "stop_reason": summary.status.value, "verdict": summary.verdict,
        }, "events": [e.model_dump(mode="json") for e in events.events]}
    return build


@pytest.mark.parametrize("limit", [None, 2])
def test_hybrid_stalled_segments_stop_for_owner_review(live, hybrid_segment, limit):
    home, start = live
    paused = hybrid_segment(semantic_at=range(3, 31))
    overrides = {} if limit is None else {"MAX_STALLED_SEGMENTS": str(limit)}
    child = start([paused], MAX_CRASHES="2", **overrides)
    assert child.wait(timeout=5) == 3
    assert len(calls(home)) == (limit or 3)
    result = load(home / "live-run.json")
    assert result["status"] == "blocked" and result["verdict"] == "owner_review"
    assert result["stalled_segments"] == (limit or 3)
    assert result["state_path"].endswith("final.state")
    assert load(Path(result["out"]) / "exit.json")["verdict"] == "owner_review"
    assert verdict(result["out"]) == "owner_review"
    assert start([{}]).wait(timeout=5) == 4
    assert len(calls(home)) == (limit or 3)


def test_durable_progress_resets_streak_even_if_segment_later_pauses(live, hybrid_segment):
    home, start = live
    paused = hybrid_segment()
    progressed = hybrid_segment(progress_at=(3,))
    child = start([paused, paused, progressed, paused])
    assert child.wait(timeout=5) == 3
    assert len(calls(home)) == 6
    streaks = [load(home / f"runs/live-{n:04d}/exit.json")["stalled_segments"]
               for n in range(1, 7)]
    assert streaks == [1, 2, 0, 1, 2, 3]


@pytest.mark.parametrize("stop_reason", ["safe_pause", "no_progress"])
def test_stall_limit_accepts_stop_reason_without_runner_verdict(live, stop_reason):
    home, start = live
    assert start([{"rc": 1, "summary": {"stop_reason": stop_reason}}],
                 MAX_STALLED_SEGMENTS="2").wait(timeout=5) == 3
    assert len(calls(home)) == 2


def test_stall_streak_survives_supervisor_restart(live, hybrid_segment):
    home, start = live
    (home / "live-run.json").write_text(json.dumps({
        "status": "finished", "stalled_segments": 2,
    }))
    assert start([hybrid_segment()]).wait(timeout=5) == 3
    assert len(calls(home)) == 1


def test_unset_stop_on_clear_continues_by_default(monkeypatch, tmp_path):
    monkeypatch.setenv("LIVE_HOME", str(tmp_path))
    monkeypatch.delenv("STOP_ON_CLEAR", raising=False)
    assert Settings.from_env().stop_on_clear is False


@pytest.mark.parametrize("stop_on_clear", ["false", "0"])
def test_game_clear_policy_can_continue(live, tmp_path, stop_on_clear):
    home, start = live
    sent = tmp_path / "clear-notification.txt"
    command = _owner_command(
        tmp_path, f"import sys\nopen({str(sent)!r}, 'a').write(sys.argv[-1] + '\\n')\n"
    )
    child = start([{"summary": {"game_cleared": True}}, {"wait": True}],
                  STOP_ON_CLEAR=stop_on_clear, POKEGENT_OWNER_COMMAND=command)
    wait_until(lambda: (home / "runs/live-0002/ready").exists())
    (home / "stop").touch()
    assert child.wait(timeout=5) == 0
    assert len(calls(home)) == 2
    success = load(home / "runs/live-0001/cleared.json")
    assert success["kind"] == "cleared" and success["level"] == "info"
    assert success["run_id"] == "live-0001"
    assert (home / "journal.log").read_text().count("game clear: continuing") == 1
    assert len(sent.read_text().splitlines()) == 1
    assert sent.read_text().startswith("info cleared run live-0001:")
    assert not (home / "incident.json").exists()
    # A recovered finished run must not notify twice.
    settings = Settings(home, home / "run.yaml", home / "objective.json", "unused",
                        stop_on_clear=False)
    Supervisor(settings).game_clear({**load(home / "runs/live-0001/exit.json"),
                                     "out": str(home / "runs/live-0001")})
    assert (home / "journal.log").read_text().count("game clear: continuing") == 1
    assert len(sent.read_text().splitlines()) == 1


@pytest.mark.parametrize(("summary", "expected"), [
    ({"game_cleared": True}, "clear"),
    ({"game_cleared": "false"}, "other"),
    ({"game_cleared": True, "stop_reason": "interrupted"}, "interrupted"),
    ({"scenes_entered": {"system.whiteout": 1}}, "whiteout"),
    ({"objective": {"done": True}}, "objective_done"),
    ({"objective": {"active": {"objective_id": "some_campaign_step"}}}, "other"),
])
def test_shared_verdict_schema(tmp_path, summary, expected):
    (tmp_path / "summary.json").write_text(json.dumps(summary))
    assert verdict(tmp_path) == expected


def test_missing_corrupt_summary_and_small_payload(tmp_path):
    assert verdict(tmp_path) == "none"
    (tmp_path / "summary.json").write_text("{")
    assert verdict(tmp_path) == "none"
    (tmp_path / "exit.json").write_text(json.dumps({
        "rc": 0, "requested": True, "state_path": None,
    }))
    assert verdict(tmp_path) == "interrupted"
    assert payload({"run_id": "synthetic"}, tmp_path) == {
        "run_id": "synthetic", "verdict": "interrupted", "rc": 0,
        "state_path": None, "active_objective_revision": None,
    }


@pytest.mark.parametrize("content", ["{", '{"status":"unrecognized"}'])
def test_bad_ownership_metadata_blocks(live, content):
    home, start = live
    (home / "live-run.json").write_text(content)
    assert start([{}]).wait(timeout=5) == 4
    assert not (home / "calls.jsonl").exists()


def test_invalid_initial_pointer_blocks_before_spawn(live):
    home, start = live
    (home / "current.state").write_text("missing.state\n")
    assert start([{}]).wait(timeout=5) == 4
    assert not (home / "calls.jsonl").exists()


@pytest.mark.parametrize(("kind", "step", "overrides", "code"), [
    ("stalled", {"rc": 1, "summary": {"stop_reason": "safe_pause"}},
     {"MAX_STALLED_SEGMENTS": "1"}, 3),
    ("provider", {"rc": 3, "summary": {"verdict": "owner_review"}}, {}, 3),
    ("crash", {"rc": 9}, {"MAX_CRASHES": "1"}, 4),
    ("whiteout", {"summary": {"scenes_entered": {"system.whiteout": 1}}},
     {"MAX_WHITEOUTS": "1"}, 3),
    ("other", {"rc": 2}, {}, 4),
    ("other", {"rc": 4}, {}, 4),
])
def test_owner_stops_publish_incident_without_resuming(live, kind, step, overrides, code):
    home, start = live
    assert start([step], **overrides).wait(timeout=5) == code
    incident = load(home / "incident.json")
    assert incident["kind"] == kind and incident["exit_code"] == code
    assert incident["run_id"] == "live-0001" and incident["at"].endswith("+00:00")
    assert incident["reason"] == load(home / "live-run.json")["supervisor_stop_reason"]
    assert incident["last_accepted_state"] == str(home / "runs/live-0001/final.state")
    steps = incident["suggested_steps"]
    assert "stop" in steps[0] and "archive" in steps[1] and "never delete" in steps[1]
    assert incident["last_accepted_state"] in steps[2] and "ONE text line" in steps[2]
    assert steps[3] == "systemctl --user reset-failed pokegent-live"
    assert steps[4] == "systemctl --user start pokegent-live"
    assert "start live-0002" in steps[5]
    assert f"incident {kind}: see incident.json" in (home / "journal.log").read_text()
    assert len(calls(home)) == 1


@pytest.mark.parametrize(("content", "kind"), [
    ('{"status":"blocked","run_id":"live-0007"}', "blocked_record"),
    ('{"status":"unrecognized"}', "other"),
    ("{", "other"),
])
def test_startup_review_incidents_preserve_metadata(live, content, kind):
    home, start = live
    (home / "live-run.json").write_text(content)
    assert start([{}]).wait(timeout=5) == 4
    incident = load(home / "incident.json")
    assert incident["kind"] == kind and incident["exit_code"] == 4
    assert incident["last_accepted_state"] is None
    assert (home / "live-run.json").read_text() == content
    assert not (home / "calls.jsonl").exists()


@pytest.mark.parametrize("data", [b"\x88\x00\xff", b"relative.state\n", b"/missing.state\n",
                                   b"/missing.state\n/another.state\n", None])
def test_bad_pointer_incident_names_bytes_and_reviewed_hint(live, data):
    home, start = live
    old = home / "runs/live-0007"
    old.mkdir(parents=True)
    (old / "final.state").write_text("accepted synthetic state")
    write_json(old / "summary.json", {"states": {"final": "final.state"}})
    pointer = home / "current.state"
    if data is None:
        pointer.unlink()
    else:
        pointer.write_bytes(data)
    assert start([{}]).wait(timeout=5) == 4
    incident = load(home / "incident.json")
    assert incident["kind"] == "bad_pointer" and incident["exit_code"] == 4
    assert f"{len(data or b'')} bytes" in incident["reason"]
    assert str(old / "final.state") in incident["reason"]
    assert incident["last_accepted_state"] == str(old / "final.state")
    assert "codec" not in incident["reason"]
    assert pointer.read_bytes() == data if data is not None else not pointer.exists()
    assert not (home / "calls.jsonl").exists()


@pytest.mark.parametrize("bad_final", ["rejected", "empty", "symlink", "checkpoint", "no_summary"])
def test_incident_hint_skips_unaccepted_final_and_never_uses_checkpoint(live, bad_final):
    home, start = live
    out = home / "runs/live-0001"
    out.mkdir(parents=True)
    final = out / "final.state"
    if bad_final == "symlink":
        final.symlink_to(home / "initial.state")
    elif bad_final != "checkpoint":
        final.write_text("" if bad_final == "empty" else "unaccepted")
    (out / "checkpoints").mkdir()
    (out / "checkpoints/ckpt-0000001.state").write_text("checkpoint")
    if bad_final != "no_summary":
        write_json(out / "summary.json", {"states": {
            "final": None if bad_final in {"rejected", "checkpoint"} else "final.state",
            "checkpoints": ["ckpt-0000001.state"],
        }})
    (home / "current.state").write_bytes(b"\x88")
    assert start([{}], ALLOW_CHECKPOINT_RECOVERY="true").wait(timeout=5) == 4
    assert load(home / "incident.json")["last_accepted_state"] is None


def test_successful_segment_start_clears_old_incident(live):
    home, start = live
    write_json(home / "incident.json", {"kind": "old incident"})
    child = start([{"wait": True}])
    # Deterministic wait: a successful segment start must clear any old incident
    # before we consider it done. Poll the incident absent observable itself rather
    # than asserting right after `ready`, which the clear can still race (issue 493).
    wait_until(lambda: (home / "runs/live-0001/ready").exists())
    wait_until(lambda: not (home / "incident.json").exists())
    (home / "stop").touch()
    assert child.wait(timeout=5) == 0


def test_segment_start_clear_survives_slow_metadata_write(tmp_path, monkeypatch):
    """GREEN: force the loaded-CI timing where the child signals `runs/.../ready`
    before the supervisor's old-incident clear lands (simulated slow live-run.json
    write). A deterministic test must await the clear observable itself, not trust
    `ready`; waiting for incident.json absence passes here and in normal timing."""
    import fcntl
    import threading

    import pokegent.supervisor as module

    home = tmp_path / "live"
    home.mkdir()
    initial = home / "initial.state"
    initial.write_text("initial")
    (home / "current.state").write_text(str(initial) + "\n")
    (home / "run.yaml").write_text("run: {}\n")
    (home / "runs").mkdir(exist_ok=True)
    (home / "incident.json").write_text(json.dumps({"kind": "old incident"}))
    slow_runner = r'''
import argparse, json, os, time
from pathlib import Path
p = argparse.ArgumentParser(); p.add_argument("command", choices=["run"])
for key in ("state","config","objective","on-objective-done","decider","max-steps",
            "run-id","out","objective-plan"):
    p.add_argument("--"+key)
p.add_argument("--allow-remote", action="store_true")
p.add_argument("--no-state-fallback", action="store_true")
a = p.parse_args()
home = Path(os.environ["LIVE_HOME"]); out = Path(a.out)
(out / "ready").touch()
while not (home / "stop").exists():
    time.sleep(.01)
(out / "final.state").write_text(a.run_id)
(out / "summary.json").write_text(json.dumps({"run_id": a.run_id, "exit_code": 0,
    "stop_reason": "max_steps", "states": {"final": "final.state"}}))
(out / "events.jsonl").write_text("")
raise SystemExit(0)
'''
    runner = tmp_path / "slow runner"
    runner.write_text(f"#!{sys.executable}\n" + slow_runner)
    runner.chmod(0o700)
    monkeypatch.setenv("LIVE_HOME", str(home))

    # Simulate a slow/full disk in CI: the supervisor's live-run.json write before
    # the incident clear takes long enough for the child to signal `ready` first.
    real_write_json = module.write_json

    def slow_running_metadata(path, value):
        if path.name == "live-run.json" and value.get("status") == "running":
            time.sleep(0.75)
        real_write_json(path, value)

    monkeypatch.setattr(module, "write_json", slow_running_metadata)

    supervisor = Supervisor(Settings(
        home=home, config=home / "run.yaml", objective=home / "objective.json",
        runner=str(runner),
    ))

    def drive_segment():
        with (home / "live.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            supervisor.segment(lock.fileno(), initial)

    thread = threading.Thread(target=drive_segment)
    thread.start()
    try:
        wait_until(lambda: (home / "runs/live-0001/ready").exists())
        # Deterministic: await the clear observable itself until it lands, rather
        # than asserting right after `ready` (which the slow write still precedes).
        wait_until(lambda: not (home / "incident.json").exists())
    finally:
        (home / "stop").touch()
        thread.join(timeout=10)


def test_incident_not_written_without_the_lifecycle_lock(live):
    import fcntl

    home, start = live
    (home / "current.state").write_bytes(b"\x88")
    with (home / "live.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert start([{}]).wait(timeout=5) == 4
    assert not (home / "incident.json").exists()


def test_unremovable_old_incident_does_not_abort_the_new_segment(live):
    home, start = live
    (home / "incident.json").mkdir()
    (home / "incident.json" / "keep").write_text("x")
    child = start([{"wait": True}])
    wait_until(lambda: (home / "runs/live-0001/ready").exists())
    (home / "stop").touch()
    assert child.wait(timeout=5) == 0


def test_incident_uses_newest_accepted_run_and_next_unused_number(live):
    home, start = live
    for number in (9999, 10000, 10001):
        out = home / f"runs/live-{number:04d}"
        out.mkdir(parents=True)
        (out / "final.state").write_text("synthetic final")
        write_json(out / "summary.json", {"states": {
            "final": None if number == 10001 else "final.state",
        }})
    (home / "counter").write_text("1\n")
    (home / "current.state").write_bytes(b"\x88")
    assert start([{}]).wait(timeout=5) == 4
    incident = load(home / "incident.json")
    assert incident["last_accepted_state"] == str(home / "runs/live-10000/final.state")
    assert "start live-0002" in incident["suggested_steps"][-1]  # next_run(): counter + 1


def test_successor_refuses_missing_accepted_final_or_untrusted_checkpoint(tmp_path):
    checkpoints = tmp_path / "checkpoints"
    checkpoints.mkdir()
    (checkpoints / "ckpt-0000001.state").write_text("older")
    (tmp_path / "summary.json").write_text(json.dumps({
        "states": {"final": "final.state", "checkpoints": ["ckpt-0000001.state"]},
    }))
    with pytest.raises(ValueError, match="final state is missing"):
        successor_state(tmp_path, allow_checkpoint=True)
    (tmp_path / "summary.json").write_text(json.dumps({
        "states": {"final": None, "checkpoints": ["../outside.state"]},
    }))
    with pytest.raises(ValueError, match="accepted checkpoint"):
        successor_state(tmp_path, allow_checkpoint=True)


def test_newest_checkpoint_is_never_skipped_and_symlink_final_is_refused(tmp_path):
    checkpoints = tmp_path / "checkpoints"
    checkpoints.mkdir()
    old = checkpoints / "ckpt-0000001.state"
    old.write_text("older")
    (checkpoints / "ckpt-0000002.state").write_text("")
    with pytest.raises(ValueError, match="empty"):
        successor_state(tmp_path, allow_checkpoint=True)
    (tmp_path / "final.state").symlink_to(old)
    with pytest.raises(ValueError, match="symlink"):
        successor_state(tmp_path, allow_checkpoint=True)


@pytest.mark.parametrize("states", [{"checkpoints": {"a": 1}}, {"checkpoints": "ckpt"}, None])
def test_an_unreadable_successor_is_not_an_absent_one(tmp_path, states):
    if states is None:
        (tmp_path / "final.state").symlink_to(tmp_path / "gone")
    else:
        (tmp_path / "summary.json").write_text(json.dumps({"states": states}))
    with pytest.raises(ValueError) as refused:
        successor_state(tmp_path, allow_checkpoint=True)
    assert not isinstance(refused.value, NoPublishedSuccessor)


@pytest.mark.parametrize("bad", ["{not json", "[]", "\"text\"", ""])
def test_a_malformed_summary_with_a_final_is_refused(tmp_path, bad):
    # QA #936 classification boundary: present-but-unreadable metadata is not absence.
    (tmp_path / "summary.json").write_text(bad)
    (tmp_path / "final.state").write_text("state")
    with pytest.raises(ValueError, match="unreadable") as refused:
        successor_state(tmp_path, allow_checkpoint=True)
    assert not isinstance(refused.value, NoPublishedSuccessor)


@pytest.mark.parametrize("bad", ["{not json", "[]"])
def test_a_malformed_summary_without_a_final_is_not_absence(tmp_path, bad):
    # No final.state: a malformed summary must not become NoPublishedSuccessor, which
    # would let a controlled interrupt fall back to an old pointer.
    (tmp_path / "summary.json").write_text(bad)
    with pytest.raises(ValueError, match="unreadable") as refused:
        successor_state(tmp_path)
    assert not isinstance(refused.value, NoPublishedSuccessor)


def test_an_absent_summary_still_accepts_the_atomic_final(tmp_path):
    (tmp_path / "final.state").write_text("state")
    assert successor_state(tmp_path) == (tmp_path / "final.state").resolve()


def test_an_absent_summary_without_publication_is_absence(tmp_path):
    # #33: nothing was published at all -> the genuine absence path stays.
    with pytest.raises(NoPublishedSuccessor):
        successor_state(tmp_path)


def test_atomic_pointer_replaces_only_after_complete_write(tmp_path, monkeypatch):
    pointer = tmp_path / "current.state"
    pointer.write_text("previous\n")
    replace = os.replace

    def inspect(source, destination):
        assert pointer.read_text() == "previous\n"
        assert Path(source).read_text() == "successor\n"
        replace(source, destination)

    monkeypatch.setattr(os, "replace", inspect)
    atomic_write(pointer, "successor\n")
    assert pointer.read_text() == "successor\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["current.state"]


@pytest.mark.parametrize(("name", "value"), [
    ("CRASH_WINDOW_S", "nan"), ("STOP_TIMEOUT_S", "0"), ("MAX_STEPS", "-1"),
    ("ALLOW_REMOTE", "yes"), ("PORT", "80"), ("DECIDER", "unexpected"),
    ("ON_OBJECTIVE_DONE", "unexpected"),
    ("MAX_STALLED_SEGMENTS", "0"), ("MAX_STALLED_SEGMENTS", "-1"),
])
def test_invalid_environment_fails_before_launch(tmp_path, monkeypatch, name, value):
    monkeypatch.setenv("LIVE_HOME", str(tmp_path))
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        Settings.from_env()


@pytest.mark.parametrize("fallback", [False, True])
def test_native_strict_startup_does_not_load_older_checkpoint(tmp_path, monkeypatch, fallback):
    from pokegent import app
    from pokegent.games.gen3.firered.reader import live as reader

    requested = tmp_path / "final.state"
    requested.write_text("rejected synthetic state")
    checkpoints = tmp_path / "checkpoints"
    checkpoints.mkdir()
    (checkpoints / "ckpt-0000001.state").write_text("valid synthetic checkpoint")
    loaded = []
    actor = SimpleNamespace(load_state=lambda path: loaded.append(Path(path).name))
    monkeypatch.setattr(reader, "LiveReader", lambda *_: SimpleNamespace(
        after_state_load=lambda stem: SimpleNamespace(ok=stem != "final", conformance={}),
    ))

    def reached_runner(**kwargs):
        raise RuntimeError("runner reached after checkpoint")

    monkeypatch.setattr(app, "build_runner", reached_runner)
    error = RuntimeError if fallback else app.StateRefused
    message = "runner reached" if fallback else "no valid state"
    with pytest.raises(error, match=message):
        app.play_state(
            actor, None, requested, config=app.AppConfig(), decider=None, decider_name="first",
            facts=None, events=None, **({} if fallback else {"state_fallback": False}),
        )
    assert loaded == (["final.state", "ckpt-0000001.state"] if fallback else ["final.state"])


@pytest.mark.parametrize("strict", [False, True])
def test_run_cli_forwards_state_fallback_flag(tmp_path, monkeypatch, strict):
    from pokegent import app, cli

    forwarded = {}

    def run(**kwargs):
        forwarded.update(kwargs)
        return SimpleNamespace(exit_code=0)

    monkeypatch.setattr(app, "run_offline", run)
    config = tmp_path / "run.yaml"
    config.write_text("{}")
    command = ["run", "--state", str(tmp_path / "synthetic.state"), "--config", str(config)]
    with pytest.raises(SystemExit) as ended:
        cli.main(command + (["--no-state-fallback"] if strict else []))
    assert ended.value.code == 0
    assert forwarded["state_fallback"] is not strict


def test_provider_configuration_ends_chain_without_promoting_successor(live):
    home, start = live
    initial_pointer = (home / "current.state").read_text()
    details = {"reason": "provider_configuration", "status": 404,
               "error": "server rejected HTTP 404: unknown model; check request_model"}
    child = start([{"rc": 3, "summary": {"verdict": "owner_review", "stop_details": details}}])
    assert child.wait(timeout=5) == 3
    assert len(calls(home)) == 1
    record = load(home / "live-run.json")
    assert record["status"] == "blocked" and record["verdict"] == "owner_review"
    assert record["stop_details"] == details
    assert load(Path(record["out"]) / "exit.json")["stop_details"] == details
    assert (Path(record["out"]) / "final.state").is_file()
    assert (home / "current.state").read_text() == initial_pointer
    # Persisted block survives another supervisor process; the valid final state is retained.
    restarted = start([{"summary": {"game_cleared": True}}])
    assert restarted.wait(timeout=5) != 0
    assert len(calls(home)) == 1
    assert (home / "current.state").read_text() == initial_pointer


@pytest.mark.parametrize("status", ["running", "finished", "blocked"])
@pytest.mark.parametrize("publication", ["summary", "exit", "lifecycle"])
def test_terminal_recovery_windows_precede_any_promotion(live, status, publication):
    home, start = live
    initial_pointer = (home / "current.state").read_text()
    old = home / "runs/live-0001"
    old.mkdir(parents=True)
    (old / "final.state").write_text("valid successor retained for owner review")
    record = {"run_id": old.name, "out": str(old), "status": status}
    summary = {"states": {"final": "final.state"}, "game_cleared": True,
               "objective": {"done": True}}
    if publication == "summary":
        summary["verdict"] = "owner_review"
    elif publication == "exit":
        # Interrupted/requested metadata must not hide an already published rejection.
        (old / "exit.json").write_text(json.dumps({"verdict": "owner_review", "requested": True}))
    else:
        record["verdict"] = "owner_review"
    (old / "summary.json").write_text(json.dumps(summary))
    (home / "live-run.json").write_text(json.dumps(record))
    objective = {"revision": 8, "set_by": "operator", "forbid": ["pc"]}
    (home / "objective.json").write_text(json.dumps(objective))
    (home / "objective.json.history.jsonl").write_text('{"revision":8}\n')
    child = start([{"summary": {"game_cleared": True}}])
    assert child.wait(timeout=5) != 0
    assert not (home / "calls.jsonl").exists()
    assert load(home / "live-run.json")["status"] == "blocked"
    assert (home / "current.state").read_text() == initial_pointer
    assert load(home / "objective.json") == objective
    assert (home / "objective.json.history.jsonl").read_text() == '{"revision":8}\n'


TERMINAL_DETAILS = {
    "reason": "provider_configuration",
    "status": 401,
    "error": "synthetic rejection",
}


@pytest.mark.parametrize("publication", ["summary", "exit", "lifecycle", "all"])
@pytest.mark.parametrize("status", ["preparing", "running", "finished", "blocked"])
@pytest.mark.parametrize(
    "flags", [{"requested": True}, {"forced": True}, {"requested": True, "forced": True}]
)
@pytest.mark.parametrize("final", [False, True])
def test_terminal_survives_every_interrupt_publication(tmp_path, publication, status, flags, final):
    home = tmp_path / "synthetic"
    out = home / "runs/live-0001"
    out.mkdir(parents=True)
    initial = home / "initial.state"
    initial.write_text("invented prior state")
    pointer = home / "current.state"
    pointer.write_text(str(initial) + "\n")
    objective = home / "objective.json"
    objective.write_text('{"revision": 7}')
    history = home / "objective.json.history.jsonl"
    history.write_text("invented history\n")
    saved = {p: p.read_bytes() for p in (pointer, objective, history)}
    record = dict(
        status=status,
        out=str(out),
        run_id=out.name,
        state=str(initial),
        verdict="interrupted",
        state_path=None,
        state_error="no final state",
        **flags,
    )
    terminal = dict(verdict="owner_review", stop_details=TERMINAL_DETAILS)
    summary = dict(stop_reason="interrupted", states={"final": "final.state" if final else None})
    if final:
        (out / "final.state").write_text("invented successor")
    if publication in ("summary", "all"):
        summary.update(terminal)
    if publication in ("lifecycle", "all"):
        record.update(terminal)
    write_json(out / "summary.json", summary)
    if publication in ("exit", "all"):
        write_json(out / "exit.json", terminal)
    write_json(home / "live-run.json", record)
    supervisor = Supervisor(
        Settings(home=home, config=home / "run.yaml", objective=objective, runner="unused")
    )
    recovered = supervisor.recover()
    assert recovered["status"] == "blocked", recovered
    assert recovered["verdict"] == "owner_review", recovered
    assert recovered["stop_details"] == TERMINAL_DETAILS, recovered
    published = load(home / "live-run.json")
    assert published["status"] == "blocked", published
    assert load(out / "summary.json") == summary
    assert load(out / "exit.json")["verdict"] == "owner_review"
    assert load(out / "exit.json")["stop_details"] == TERMINAL_DETAILS
    assert all(p.read_bytes() == content for p, content in saved.items())


@pytest.mark.parametrize("trigger", ["signal", "restart"])
@pytest.mark.parametrize("final", [False, True])
def test_concurrent_interrupt_terminal_remains_blocked_on_second_start(live, trigger, final):
    home, start = live
    first = start(
        [
            dict(
                wait=True,
                final=final,
                rc=3,
                summary={"verdict": "owner_review", "stop_details": TERMINAL_DETAILS},
            )
        ]
    )
    out = home / "runs/live-0001"
    wait_until(lambda: (out / "ready").exists())
    pointer = (home / "current.state").read_bytes()
    if trigger == "signal":
        first.send_signal(signal.SIGTERM)
    else:
        (home / "restart").touch()
    assert first.wait(timeout=5) == 3
    blocked = load(home / "live-run.json")
    assert blocked["status"] == "blocked" and blocked["requested"] is True
    assert blocked["verdict"] == "owner_review"
    assert (home / "current.state").read_bytes() == pointer
    publications = {p: p.read_bytes() for p in (out / "summary.json", out / "exit.json")}
    second = start([{"summary": {"game_cleared": True}}])
    rc = second.wait(timeout=5)
    assert len(calls(home)) == 1, {"rc": rc, "calls": calls(home)}
    assert rc in (3, 4)
    assert load(home / "live-run.json")["status"] == "blocked"
    assert verdict(out) == "owner_review"
    assert load(home / "live-run.json")["stop_details"] == TERMINAL_DETAILS
    assert all(p.read_bytes() == content for p, content in publications.items())
    assert (home / "current.state").read_bytes() == pointer


@pytest.mark.parametrize("status", ["preparing", "running", "finished", "blocked"])
@pytest.mark.parametrize("bad_path", [
    "missing", "empty", "number", "list", "absent", "mismatch", "outside", "symlink", "parent",
])
def test_terminal_without_usable_run_path_blocks_before_publication_access(
    tmp_path, monkeypatch, status, bad_path,
):
    from pokegent import supervisor as module

    home = tmp_path / "synthetic"
    runs = home / "runs"
    runs.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    # Foreign publications must never be consulted or overwritten.
    write_json(outside / "summary.json", {"game_cleared": True})
    write_json(outside / "exit.json", {"verdict": "interrupted"})
    saved = {p: p.read_bytes() for p in outside.iterdir()}
    initial = home / "initial.state"
    initial.write_text("invented verified state")
    pointer = home / "current.state"
    pointer.write_text(str(initial) + "\n")
    saved[pointer] = pointer.read_bytes()
    out = runs / "live-0001"
    run_id = out.name
    if bad_path == "symlink":
        out.symlink_to(outside, target_is_directory=True)
    elif bad_path == "mismatch":
        out.mkdir()
        run_id = "live-0002"
    elif bad_path == "outside":
        out = outside
        run_id = outside.name
    elif bad_path == "parent":
        out = runs / ".."
        run_id = ".."
    out_value = {"missing": None, "empty": "", "number": 17, "list": []}.get(bad_path, str(out))
    record = dict(
        status=status, out=out_value, run_id=run_id, state=str(initial),
        verdict="owner_review", stop_details=TERMINAL_DETAILS, requested=True, forced=True,
    )
    record_path = home / "live-run.json"
    write_json(record_path, record)

    def read_metadata(path):
        assert path == record_path, "unvalidated publication read"
        return load(path)

    monkeypatch.setattr(module, "read_json", read_metadata)
    supervisor = Supervisor(Settings(
        home=home, config=home / "run.yaml", objective=home / "objective.json", runner="unused",
    ))
    recovered = supervisor.recover()
    assert recovered["status"] == "blocked"
    assert recovered["verdict"] == "owner_review"
    assert recovered["stop_details"] == TERMINAL_DETAILS
    assert load(record_path) == recovered
    assert all(p.read_bytes() == content for p, content in saved.items())
    if bad_path == "absent":
        assert not (out / "exit.json").exists()


def _owner_command(tmp_path, script):
    tool = tmp_path / "owner tool"
    tool.write_text(f"#!{sys.executable}\n" + script)
    tool.chmod(0o700)
    return json.dumps([str(tool), "{target}", "{message}"])


def test_incident_is_sent_once_to_the_owner_target(live, tmp_path):
    home, start = live
    sent = tmp_path / "sent.txt"
    command = _owner_command(
        tmp_path, f"import sys\nopen({str(sent)!r}, 'a').write(' | '.join(sys.argv[1:]) + '\\n')\n"
    )
    (home / "current.state").write_bytes(b"\x88")
    child = start([{}], POKEGENT_OWNER_COMMAND=command, POKEGENT_OWNER_TARGET="hermes-pokejev")
    assert child.wait(timeout=10) == 4
    lines = sent.read_text().splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("hermes-pokejev | incident bad_pointer run None:")
    assert str(home / "incident.json") in lines[0] and "\n" not in lines[0]


def test_hanging_owner_command_cannot_block_or_change_the_incident(live, tmp_path):
    home, start = live
    command = _owner_command(tmp_path, "import time\ntime.sleep(60)\n")
    (home / "current.state").write_bytes(b"\x88")
    started = time.monotonic()
    child = start([{}], POKEGENT_OWNER_COMMAND=command, POKEGENT_OWNER_TARGET="hermes-pokejev")
    assert child.wait(timeout=20) == 4
    assert time.monotonic() - started < 18
    assert load(home / "incident.json")["kind"] == "bad_pointer"


def test_no_owner_target_sends_nothing(live):
    home, start = live
    (home / "current.state").write_bytes(b"\x88")
    assert start([{}]).wait(timeout=5) == 4
    assert "notification failed" not in (home / "journal.log").read_text()


def test_owner_command_descendants_are_killed_and_bad_config_is_contained(live, tmp_path):
    home, start = live
    pidfile = tmp_path / "descendant.pid"
    command = _owner_command(
        tmp_path,
        "import os, time\n"
        "if os.fork() == 0:\n"
        f"    open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
        "    time.sleep(60)\n"
        "time.sleep(60)\n",
    )
    (home / "current.state").write_bytes(b"\x88")
    assert start([{}], POKEGENT_OWNER_COMMAND=command).wait(timeout=20) == 4
    pid = int(pidfile.read_text())
    wait_until(lambda: not _alive(pid))
    # Malformed and deeply nested configurations never replace the exit code.
    for raw in ('["/bin/true", false, null]', "[" * 1200 + "]" * 1200, "not json"):
        (home / "incident.json").unlink(missing_ok=True)
        assert start([{}], POKEGENT_OWNER_COMMAND=raw).wait(timeout=10) == 4
        assert load(home / "incident.json")["kind"] == "bad_pointer"


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        stat = (Path("/proc") / str(pid) / "stat").read_text()
        return stat.rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def test_interrupted_rejected_successor_stays_fail_closed(live):
    """Issue #936 review: a controlled interrupt whose run leaves a final.state the
    runner did NOT accept is a rejected publication, not an absent one.  Recovery must
    not fall back to the weeks-stale start pointer nor claim the run finished."""
    home, start = live
    initial = home / "initial.state"
    (home / "runs").mkdir(exist_ok=True)
    out = home / "runs" / "live-0091"
    out.mkdir()
    (out / "final.state").write_text("refused-successor")
    (out / "summary.json").write_text(json.dumps({
        "run_id": "live-0091", "exit_code": 1, "stop_reason": "safe_pause",
        "states": {"final": None, "checkpoints": []},
    }))
    before = (home / "current.state").read_text()
    (home / "live-run.json").write_text(json.dumps({
        "run_id": "live-0091", "out": str(out), "state": str(initial),
        "status": "blocked", "verdict": "interrupted", "requested": True, "forced": False,
        "rc": -15, "state_error": "no final state", "state_path": None,
    }))
    child = start([{"summary": {"game_cleared": True}}])
    assert child.wait(timeout=5) == 4
    # No segment launched and no recovery receipt claimed.
    assert not (home / "calls.jsonl").exists()
    assert (home / "current.state").read_text() == before
    assert not (out / "exit.json").exists()
    record = load(home / "live-run.json")
    assert record["status"] == "blocked" and record["requested"] is True
    assert "not accepted" in record["state_error"]


@pytest.mark.parametrize("with_final", [True, False])
def test_interrupted_malformed_summary_stays_fail_closed(live, with_final):
    """#936 acceptance: a malformed summary is not an absent one at the supervisor boundary.

    Disposable live home, real supervisor: blocked/requested record kept, current.state
    unchanged, no launch and no exit receipt.
    """
    home, start = live
    initial = home / "initial.state"
    (home / "runs").mkdir(exist_ok=True)
    out = home / "runs" / "live-0092"
    out.mkdir()
    if with_final:
        (out / "final.state").write_text("unaccepted-final")
    (out / "summary.json").write_text("{not json")
    before = (home / "current.state").read_text()
    (home / "live-run.json").write_text(json.dumps({
        "run_id": "live-0092", "out": str(out), "state": str(initial),
        "status": "blocked", "verdict": "interrupted", "requested": True, "forced": False,
        "rc": -15, "state_error": "no final state", "state_path": None,
    }))
    child = start([{"summary": {"game_cleared": True}}])
    assert child.wait(timeout=5) == 4
    assert not (home / "calls.jsonl").exists()
    assert (home / "current.state").read_text() == before
    assert not (out / "exit.json").exists()
    record = load(home / "live-run.json")
    assert record["status"] == "blocked" and record["requested"] is True
    assert "unreadable" in record["state_error"]


def _blocked_interrupt(home, run_id, *, summary_states=None, final=None):
    out = home / "runs" / run_id
    out.mkdir(parents=True)
    if final is not None:
        (out / "final.state").write_text(final)
    if summary_states is not None:
        (out / "summary.json").write_text(json.dumps({
            "run_id": run_id, "exit_code": -15, "stop_reason": "interrupted",
            "states": summary_states,
        }))
    record = {
        "run_id": run_id, "out": str(out), "state": str(home / "initial.state"),
        "status": "blocked", "verdict": "interrupted", "requested": True, "forced": False,
        "rc": -15, "state_error": "no final state", "state_path": None,
    }
    write_json(home / "live-run.json", record)
    return out, record


def _supervisor(home):
    return Supervisor(Settings(
        home=home, config=home / "run.yaml", objective=home / "objective.json",
        runner="unused",
    ))


def test_recovery_pointer_write_failure_never_claims_recovery(tmp_path, monkeypatch):
    """Issue #936 review: a pointer write failure is not 'no successor'.  Recovery must
    raise instead of marking the record finished on a state the launch will not use."""
    import pokegent.supervisor as module

    home = tmp_path / "live data"
    home.mkdir()
    (home / "initial.state").write_text("initial")
    (home / "current.state").write_text(str(home / "initial.state") + "\n")
    out, _ = _blocked_interrupt(
        home, "live-0092", summary_states={"final": "final.state", "checkpoints": []},
        final="successor-0092",
    )
    real = module.atomic_write

    def fail_pointer(path, content):
        if path == home / "current.state":
            raise OSError("disk full")
        real(path, content)

    monkeypatch.setattr(module, "atomic_write", fail_pointer)
    with pytest.raises(OSError, match="disk full"):
        _supervisor(home).recover()
    assert (home / "current.state").read_text().strip() == str(home / "initial.state")
    record = load(home / "live-run.json")
    assert record["status"] == "blocked" and record["requested"] is True
    assert record["state_error"] == "disk full"
    assert not (out / "exit.json").exists()


def test_recovery_reconciles_pointer_against_promoted_successor(tmp_path, monkeypatch):
    """Issue #936 review: after promote() the launching pointer must hold the promoted
    successor; if it does not, recovery is not a success."""
    import pokegent.supervisor as module

    home = tmp_path / "live data"
    home.mkdir()
    (home / "initial.state").write_text("initial")
    other = home / "other.state"
    other.write_text("other")
    (home / "current.state").write_text(str(home / "initial.state") + "\n")
    out, _ = _blocked_interrupt(
        home, "live-0093", summary_states={"final": "final.state", "checkpoints": []},
        final="successor-0093",
    )
    real = module.atomic_write

    def wrong_pointer(path, content):
        if path == home / "current.state":
            real(path, str(other) + "\n")
        else:
            real(path, content)

    monkeypatch.setattr(module, "atomic_write", wrong_pointer)
    with pytest.raises(ValueError, match="does not hold the promoted successor"):
        _supervisor(home).recover()
    assert load(home / "live-run.json")["status"] == "blocked"
    assert not (out / "exit.json").exists()


def test_recovery_fallback_requires_current_state_match(tmp_path):
    """Issue #936 review: the genuine no-publication fallback also has to agree with the
    launching pointer (current.state); otherwise the receipt and the launch disagree."""
    home = tmp_path / "live data"
    home.mkdir()
    (home / "initial.state").write_text("initial")
    other = home / "other.state"
    other.write_text("other")
    (home / "current.state").write_text(str(other) + "\n")
    out, _ = _blocked_interrupt(
        home, "live-0094", summary_states={"final": None, "checkpoints": []},
    )
    with pytest.raises(ValueError, match="disagrees with current.state"):
        _supervisor(home).recover()
    assert load(home / "live-run.json")["status"] == "blocked"
    assert not (out / "exit.json").exists()


def test_recovery_genuine_no_publication_still_falls_back_to_start(tmp_path):
    """The #33 contract is preserved: when the runner published nothing at all, the
    controlled interrupt resumes from its own verified start pointer."""
    home = tmp_path / "live data"
    home.mkdir()
    (home / "initial.state").write_text("initial")
    (home / "current.state").write_text(str(home / "initial.state") + "\n")
    out, _ = _blocked_interrupt(
        home, "live-0095", summary_states={"final": None, "checkpoints": []},
    )
    recovered = _supervisor(home).recover()
    assert recovered["status"] == "finished" and recovered["recovered"] is True
    assert Path(recovered["state_path"]).resolve() == (home / "initial.state").resolve()
    assert load(out / "exit.json")["recovered"] is True
    assert load(home / "live-run.json")["status"] == "finished"
