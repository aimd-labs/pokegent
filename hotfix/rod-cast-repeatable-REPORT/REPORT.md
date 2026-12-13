# Rod cast counted as "no progress" - run rolled over mid-grind

Status: fix on `hotfix/rod-cast-repeatable` (based on `origin/next` `139bc88`). PR pending.
Queue: `crew/dev-queue.md` line 249 (Coach run-churn false positive) and line 255 (Player AA:
repeated runner rollovers during the Seadra grind) - the two items share one cause.

## What the live lane did

`live-0774`, `live-0775` and `live-0776` (Kindle Road, Super Rod `item:264:none`, rev 3310) were
short chained children: 178 / 212 / 455 events, each ended `rc:1 verdict:clear
requested:false`, i.e. the supervisor rolled them forward on its own. `stalled_segments` climbed
0 -> 1 -> 2. The 04:38-04:49Z interrupts (`requested:true`) are a different, earlier cluster.

`runs/live-0774/events.jsonl` shows the shape: 8 verified casts of the same option, all
`action.verified status=applied error_code=null`, with no durable change in between
(nothing bit). That is the generic no-effect guard:

```
pokegent/loop.py  _record_result -> "_note_attempt"
  reason: "repeated action without progress: item:264:none (8 repeats)"
  recovery_reason: "no_effect_action"
  -> _stop_stuck(EscalationKind.NO_PROGRESS, E_NO_PROGRESS)
  -> supervisor.py:307  stop_reason in {"safe_pause","no_progress"} -> rollover
```

The next child starts from `runs/live-NNNN/final.state`, so world state resumes but the in-flight
cast does not - exactly the "dropped mid-cast" the Player reported. Not a game bug.

## Cause

`_note_attempt` keys on `(scene_id, option_id, target, state_fingerprint)`. A fishing cast is
item-use with a random outcome: on a miss the party, bag, flags and fingerprint are unchanged, so
eight legitimate casts look identical to eight stuck decisions. `field.fish` is a bounded macro
with its own verifier (the cast terminal has to be observed), so a verified cast is proof that
real work happened.

## Fix (smallest change that holds)

`pokegent/loop.py`:

- new module constant `REPEATABLE_FIELD_EXECUTORS = frozenset({"field.fish"})`;
- in `_record_result`, `repeatable_field_work` = the option's executor ref is in that set **and**
  `result.status is APPLIED` **and** `result.verified_outcome is True`;
- that case skips the attempt counter and calls `_progress.reset_window(...)` so the decision
  limit cannot call the same grind a stall either. Loop evidence stays armed
  (`clear_loop=False`): a real closed loop still trips `loop_reason`.

Nothing else is exempt. A rejected, failed, unverified or non-`field.fish` repeat keeps the old
bound at `no_progress_limit`.

## Checks actually run

RED, on `origin/next` `139bc88` with the new test file only:

```
$ PYTHONPATH=$PWD python -m pytest -q tests/test_repeatable_rod_cast_no_stall.py
FAILED tests/test_repeatable_rod_cast_no_stall.py::test_verified_rod_casts_do_not_count_as_no_progress
FAILED tests/test_repeatable_rod_cast_no_stall.py::test_verified_rod_casts_do_not_trip_the_decision_limit_either
2 failed, 3 passed in 1.18s
```

The run reproduces the live string verbatim before the fix:
`repeated action without progress: item:264:none (8 repeats)`, `recovery_reason=no_effect_action`,
8 casts, `RunStatus.ESCALATED`.

GREEN, same trees after the fix:

```
$ PYTHONPATH=$PWD python -m pytest -q tests/test_repeatable_rod_cast_no_stall.py
5 passed in 1.18s
```

Regression set (progress/recovery/loop-guard families, 12 files):

```
$ python -m pytest -q tests/test_progress_loop_detection.py tests/test_progress_sdk.py \
    tests/test_repeat_without_progress.py tests/test_recovery_reason_133.py \
    tests/test_repeated_typed_rejection_pause.py tests/test_repeated_rejected_choice.py \
    tests/test_loop_guard_133a.py tests/test_loop_guard_133b.py \
    tests/test_hybrid_stuck_escalation.py tests/test_field_repeated_failure.py \
    tests/test_objective_stuck_review.py tests/test_ruin_valley_624_bounded_recovery.py
202 passed in 20.34s
```

Main-based recut (`origin/main` `b3959cb`, same two hunks applied by hand - the cherry-pick
conflicts only on the next-only typed-recovery-reason block):

```
$ python -m pytest -q tests/test_repeatable_rod_cast_no_stall.py   # RED first, tests only
2 failed, 3 passed
$ python -m pytest -q tests/test_repeatable_rod_cast_no_stall.py
5 passed
$ python -m pytest -q <10 of the 12 files above; 2 are next-only>  164 passed
```

`ruff check pokegent/loop.py tests/test_repeatable_rod_cast_no_stall.py` -> `All checks passed!`
(no `ruff format` on `loop.py`: the file is not format-clean on `next` and reformatting it would
bury the change in 300 unrelated lines).

Full suite on the next-based branch (`--ignore` only for the pip-dependent wheel test, see Limits):

```
$ python -m pytest -q -x                                    # first pass, no ignore
5856 passed, 93 skipped, 1 error      # error = tests/test_wheel_packages_references.py: no pip
$ python -m pytest -q --ignore=tests/test_wheel_packages_references.py
5873 passed, 93 skipped, 5 subtests passed in 473.81s
```

The single error is the environment, not the change: the shared `.venv` is a uv venv with no pip, and
the same test errors identically on unmodified `next`.

All tests are synthetic: fake executor, fake perceiver, `MemoryEventLog`, no ROM, no provider, no
emulator, no wall clock.

## Limits

- Half of the Coach's ask, deliberately: the item-id/executor exemption, not a session-length or
  time-window heuristic. A grind that keeps the same option on the same fingerprint forever
  without ever verifying still stops at `no_progress_limit`.
- `field.fish` covers `item:262/263/264` (old/good/super rod) because they all route through that
  one macro; any future rod that bypasses it needs its ref added to the set.
- Not covered: a cast the executor reports `applied` but never `verified` still counts - correct
  fail-closed behaviour, and pinned by a test.
- Live confirmation is still owed: the next Kindle Road session has to run past 8 casts without a
  rollover.
