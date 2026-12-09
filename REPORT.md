# PR #652 — P1 contract fixes (exit/obstacle)

Branch: `hotfix/exit-obstacle-p1fix` · base `main` (head `d641418` upstream)
Author of review: maintainer `artguerilla` + Carlos (consolidated). This worktree-only patch fixes exactly
the three P1 defects and passes both CI lint gates. Nothing was merged, pushed, installed, or run on the
release dirs; no player/battle/catch logic or ROM data were touched.

---

## DEFECT 1 — CONDITIONAL exit mispredicate (`builder.py` `_gated_exit_conditional_options`)

**Problem (review):** the relaxed-region control reconstructed a *selectable* CONDITIONAL exit from a
presently-UNSUPPORTED `needs_field_move` diagnostic whenever *any* clearable obstacle was present.
CONDITIONAL means "input legal now, outcome uncertain" — it is **not** a future prerequisite. An unrelated
smash rock could still enable an unrelated blocked exit; ordering/sorting the clearable moves cannot
establish causality. `_exit_executor_args` read `target['warp']` while `_target_facts` emits `'index'`; the
old tests invented a `warp` key with a string destination and never checked destination integers or the
final postcondition.

**Fix (`pokegent/actions/field/builder.py`):**
- Kept gated `warp`/`edge` exits **NON-chooseable** (UNSUPPORTED legality preserved; removed the fabricated
  `Legality.CONDITIONAL` + enforced `condition_ok` route upgrade).
- Attached **advisory** target-specific facts instead of executor admission: `reason` stays
  `needs_field_move`, plus `prereq_move` (sorted clearable moves) and `typed_reason`.
- **Deleted** `_exit_executor_args` (and the now-unused `FrozenMap` / `ENTER_WARP` / `TRAVEL_EDGE` /
  `VERBS` wiring that keyed on the wrong `warp` field). No executor is admitted before the obstacle clears;
  the real clearing action is the still-legal `smash:*`/`strength:*`/`cut:*` option, and after it clears a
  normal typed exit is built on the next observe.
- Stripped the live-incident reference (Kindle Road / WARP_PINGPONG / `live-0677`) from the docstring
  (public-checks constraint) and generalized the comment.

**Regression tests (rewritten, `tests/test_field_obstacle_gated_exit_conditional.py`):**
`test_gated_warp_stays_non_chooseable_with_advisory_facts`,
`test_gated_edge_stays_non_chooseable_with_advisory_facts`,
`test_unrelated_breakable_obstacle_does_not_admit_executor`,
`test_repeated_call_is_stable_no_escalation`,
`test_two_same_heading_seams_both_stay_advisory_and_distinct`,
plus no-executor-admission checks. All drive the **actual** `FieldBuilder` output via integer-destination
`index` facts.

---

## DEFECT 2 — Unknown Cut state (`builder.py` braille-door path)

**Problem (review):** a bespoke `elif` mapped unreadable flags / KeyError to CLOSED and treated
`not capability.available` as *proven* MISSING, with no objective gate and no reachable-approach gate.

**Fix (`pokegent/actions/field/builder.py`):**
- **Removed** the bespoke `cut_door:missing` diagnostic (the duplicate path). It was replaced by the
  already-merged **#637 gate/carrier path** (`cut_gate` → `needs_cut` → `cut_door.carrier_offer`), which is
  already objective-gated via `serves_objective`.
- Added a **reachable-approach gate** `_cut_approach_legal(nav, search)`: the "missing Cut" *diagnostic* is
  only emitted when a plan exists to stand and face the braille tile. A chooseable teach lesson remains an
  independent prep action regardless of reachability.
- **UNKNOWN preserved separately:** `gate_closed()` already returns False on unreadable flags — unreadable
  flags, an unrelated objective, an open door, or an unreachable approach each yield no diagnostic instead
  of a false "missing Cut".
- Controls added per review: missing-flag/capability, unrelated-objective, unreachable-approach, open-door.

**Regression tests (rewritten, `tests/test_cut_gated_teach_or_diagnostic.py`):**
`test_missing_capability_yields_cut_diagnostic_when_gate_holds`,
`test_diagnostic_is_informational_not_chooseable`, `test_unrelated_objective_no_diagnostic`,
`test_unreadable_flags_no_diagnostic`, `test_unreachable_approach_no_diagnostic`,
`test_open_door_no_diagnostic_even_without_carrier`, all driving `FieldBuilder` with the `_UNRELATED_GOAL` /
`_DOTTED_HOLE_GOAL` objectives.

---

## DEFECT 3 — Geometry predicate mismatch (`boulder_options.py`, `maps/boulders.py`, `targets.py`)

**Problem (review):** `_exit_gating_boulder` compared a counterfactual door **TILE** (pixel XY in the
walkable `dist` set) against the live/relaxed region, but the actual solver exit predicate is
`warp index in region.warps` / `edge dir in region.edges` (see `boulders.py _reach_goal`). Door approach is
the adjacent stand/facing tile; directional (arrow/stairs) and step triggers have distinct semantics.

**Fix (`pokegent/actions/field/boulder_options.py`):**
- Rewrote `_exit_gating_boulder` to compare the **same typed exit predicate the solver tests**: `reached`
  is `goal.key[0] in r.warps` (warp) / `in r.edges` (edge). No invented XY tile in `dist`.
- **Removed** `_exit_tile` entirely (and its `options`/`state` dependence).
- Retains **UNKNOWN on disagreement** with an independently legal approach: an already-reachable exit returns
  False; a fake world without solver geometry returns False via the `(AttributeError, TypeError, KeyError,
  IndexError)` guard; a sealed wall (not the boulder) keeping the door unreachable returns False.
- Used **actual target construction** (`Goal("warp", (0,))` from `_exit_goals`).
- **Bound** the extra region work: at most one region solve per non-hidden boulder slot, never a fresh plan.
- **Removed the tautological assertion** in `test_exit_obstacle_contract_geometry.py`.
- The `boulder_options` demote only fires on a *proven* cut (`reason == "unsolvable"` AND
  `_exit_gating_boulder` True) — final frame admission incl. bound/rearm preserved.

**Regression tests (`tests/test_exit_obstacle_contract_geometry.py`, rewritten):**
`test_boulder_occupying_the_only_gap_is_a_proven_gate`, `test_exit_gating_boulder_reports_proven_cut_for_gap_boulder`,
`test_exit_gating_boulder_false_when_no_geometry`, `test_open_door_is_not_a_boulder_gate`,
`test_unrelated_nearby_boulder_does_not_reconnect_door`, `test_integration_proven_gate_demotes_goal_warp`.

---

## RED evidence (failing before, against origin/`main` head with only the new tests applied)

The two source files were reverted to `HEAD` (`d641418`) and only the rewritten regression tests kept, then
run. Exact failing summary:

```
...  (TypeError: _exit_gating_boulder() missing 2 required positional arguments: 'start' and 'options')
FAILED tests/test_field_obstacle_gated_exit_conditional.py::test_gated_warp_stays_non_chooseable_with_advisory_facts
FAILED tests/test_field_obstacle_gated_exit_conditional.py::test_gated_edge_stays_non_chooseable_with_advisory_facts
FAILED tests/test_field_obstacle_gated_exit_conditional.py::test_unrelated_breakable_obstacle_does_not_admit_executor
FAILED tests/test_field_obstacle_gated_exit_conditional.py::test_repeated_call_is_stable_no_escalation
FAILED tests/test_field_obstacle_gated_exit_conditional.py::test_two_same_heading_seams_both_stay_advisory_and_distinct
FAILED tests/test_cut_gated_teach_or_diagnostic.py::test_unreachable_approach_no_diagnostic
FAILED tests/test_exit_obstacle_contract_geometry.py::test_exit_gating_boulder_reports_proven_cut_for_gap_boulder
FAILED tests/test_exit_obstacle_contract_geometry.py::test_exit_gating_boulder_false_when_no_geometry
FAILED tests/test_exit_obstacle_contract_geometry.py::test_open_door_is_not_a_boulder_gate
FAILED tests/test_exit_obstacle_contract_geometry.py::test_unrelated_nearby_boulder_does_not_reconnect_door
FAILED tests/test_exit_obstacle_contract_geometry.py::test_integration_proven_gate_demotes_goal_warp
============================ 11 failed, 10 passed in 2.19s ============================
```

## GREEN evidence (with the fixes applied, full related suite)

```
============================= test session starts ==============================
platform linux -- Python 3.11.15, pytest-9.2.0, pluggy-1.7.0
collected 88 items

tests/test_field_obstacle_gated_exit_conditional.py .........            [ 10%]
tests/test_cut_gated_teach_or_diagnostic.py ......                       [ 17%]
tests/test_ruin_valley_cut_door.py ........................              [ 44%]
tests/test_exit_obstacle_contract_geometry.py ......                     [ 51%]
tests/test_boulder_exit_push_depth.py ......                             [ 57%]
tests/test_boulder_plan_cache_geometry.py ............                   [ 71%]
tests/test_boulder_pocket_respawn.py .                                   [ 72%]
tests/test_exit_cycle_guard.py .................                         [ 92%]
tests/test_ruin_valley_boulder_door_step_warp.py ..                      [ 94%]
tests/test_summit_strength_boulder.py ..                                 [ 96%]
tests/test_party_field_move_strength_avoids_boulder_hang.py .            [ 97%]
tests/test_navigation_seafoam_boulder_articuno.py ..                     [100%]

============================== 88 passed in 9.00s ==============================
```

(PER-file confirmations from the cut-off sweep: `test_cut_gated_teach_or_diagnostic.py` 6 passed;
`test_ruin_valley_cut_door.py` + that file 30 passed; `test_exit_obstacle_contract_geometry.py` 6 passed.)

---

## CI lint gates

```
$ /home/hermes/pokejev-private/pokegent-live/.venv/bin/ruff check .   # ruff 0.17.6 (pinned)
All checks passed!
RUFF_EXIT=0
```

Before the fixes ruff reported 4 errors (F401 unused `FrozenMap`, two E501 long lines, one import-block
I001). All were fixed (removed the unused import, wrapped the long comment / `_walled_state` signature,
re-sorted the import block); `All checks passed!` with exit 0. Public-checks constraint is satisfied by
removing the incident identifiers from comments (generalizable/synthetic evidence only).

## Files touched (worktree only)
- `pokegent/actions/field/builder.py` — DEFECT 1, DEFECT 2, lint
- `pokegent/actions/field/boulder_options.py` — DEFECT 3
- `tests/test_field_obstacle_gated_exit_conditional.py` — DEFECT 1 regressions
- `tests/test_cut_gated_teach_or_diagnostic.py` — DEFECT 2 regressions
- `tests/test_exit_obstacle_contract_geometry.py` — DEFECT 3 regressions

Note: the review's named `tests/test_field_obstacle_exit_rework_regression.py` and
`tests/test_capability_failure_layers.py` do **not exist** in this worktree at `d641418`; the equivalent
coverage lives in the rewritten files above (verified not to exist via `find tests`). No merge, push,
install, or release-dir operation was performed.
