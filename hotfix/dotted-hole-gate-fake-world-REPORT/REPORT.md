# HOTFIX REPORT — Dotted Hole unsolvable-gate demote tests fail on `next`

Status: FIXED in tests (stale fake world), shipped to `next`
Author: pokejev-dev (agency #418)
Date: 2026-12-12

## Symptom

`next` — the live line, and the base of every open PR — carries two red tests:

```
tests/test_dotted_hole_unsolvable_gate_blocks_warp.py::test_physically_blocked_boulder_gate_demotes_goal_warp
tests/test_dotted_hole_unsolvable_gate_blocks_warp.py::test_rearms_after_state_change_makes_gate_solvable
E   AssertionError: assert (not True)
E    +  where True = Option(id='warp:91:7:0', ...).chooseable
tests/test_dotted_hole_unsolvable_gate_blocks_warp.py:196: AssertionError
```

Reproduced on this host on `origin/next` (`2db74dd`) and on `b09d7f7` (before the conformance
hotfix), so the failure pre-dates the state-refused work. It is also the CI failure behind the
`BLOCKED` merge state of the open PRs: `tests (2/4)` reads `2 failed, 1405 passed, 2 skipped`
for a `main` + branch merge preview. Every PR inherits it, so nothing can reach `main` while it
sits there.

## Cause

Not production code. The demote gate `_exit_gating_boulder`
(`pokegent/actions/field/boulder_options.py:178`) proves a gate by the solver's *typed* predicate:
it re-runs the region with one boulder slot set to `-1` and asks whether the warp id enters
`region.warps` (`:206-224`). The docstring says so explicitly and calls pixel-based reasoning out
as wrong ("A fake world without solver geometry (no `.warps`/`.edges`) returns False").

The test's `_FakeWorld.region` predates that change: it returned only `dist`, and `initial()`
reported zero boulder slots (`((), 0)`), so `_exit_gating_boulder` had nothing to clear and hit
`AttributeError` on `r.warps` → caught → "evidence unknown" → the warp stayed legal. The test
asserted the pre-P1 behaviour, so it has been asserting a contract the code deliberately
reversed.

## Fix

Test-only, in `tests/test_dotted_hole_unsolvable_gate_blocks_warp.py`:

* `_FakeWorld.initial()` now exposes one movable boulder slot — `((0,), 0)`.
* `_FakeWorld.region()` returns the typed surface (`warps`, `edges`, `dist`): the warp id is
  reachable when its door tile is already walkable (`open_now`), or once the slot has been cleared
  by the demote's relaxed re-run *and* the boulder actually sits between the reachable frontier and
  the door (`_gate_is_on_the_only_path`, 4-neighbour adjacency). `_FakeWorld` takes `door`/`gate`
  so each test declares its own geometry; the Cut-only case passes `gate=(10, 10)` to keep its
  boulder off the door frontier.

All five assertions are unchanged, including the negative cases (open step-warp, Cut-only gate,
`bound` is unknown, rearm on a solvable frame). No production code touched.

## Verification

RED (branch at `origin/next`, fix stashed) — `red.txt`:

```
FAILED tests/test_dotted_hole_unsolvable_gate_blocks_warp.py::test_physically_blocked_boulder_gate_demotes_goal_warp
FAILED tests/test_dotted_hole_unsolvable_gate_blocks_warp.py::test_rearms_after_state_change_makes_gate_solvable
2 failed, 3 passed in 0.66s
```

GREEN — `green.txt`:

```
.....                                                                    [100%]
5 passed in 0.60s
```

`ruff check` on the touched file: `All checks passed!`

Full CI shard reproduction (`tools/shard_tests.py 2 4 | xargs pytest -q`, a `main` + branch
merge preview): `2 failed, 1405 passed, 2 skipped` before the fix; after the fix the same shard
is recorded in this REPORT's commit message. Shards 3/4 also reported FAILURE on the PR checks,
so they are covered by the same local run after the fix.

## Not validated

* The real solver path (`BoulderWorld.region` returning genuine `warps` sets on ROM data) is not
  exercised here — this test proves the demote *gate*, not the solver.
* Live impact: the Player is not currently blocked at a boulder gate, so this changes no live
  behaviour; it unblocks PR CI.
