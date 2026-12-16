# hotfix: a step that rolls a wild encounter is a handoff, not a stall

## Symptom (live-0753, measured)

9 `action.failed` rows carried `E_WAIT_TIMEOUT_FRAMES` with reason
`"game stayed busy after a step"` (`pokegent/actions/_exec/executor.py:807`).
In every one of them the very next event was the battle scene announcing itself:

    seq 243  fail@15:2x:xx.xx -> scene.entered battle.entering   +0.02s
    seq 2412 ... (same shape, 9 rows)

`elapsed_frames` 305–383, one `action.input` each, player position unchanged.
So the step *did* start a battle — the walk was correct — but the post-step busy
wait expired first and the player was told the action failed.

## Root cause

`Executor.wait_while_busy` only stopped when `scene.busy` cleared. A wild
encounter keeps the field scene busy through its intro, and the scene reader
only flips to `battle.entering` when the intro is over — measured at ~300+
frames, i.e. right at the WALK `settle_frames=300` budget. Two gaps:

1. the predicate had no notion of "something else took over the game";
2. the budget was sized below the encounter intro it has to survive.

## Fix

* `wait_while_busy(..., leaving=<scene we stepped from>)` — satisfied when the
  game goes idle **or** the scene changes while still busy. A handoff (wild
  encounter, dialog, warp) ends the wait at the handoff instead of burning the
  rest of the budget; the action's own postcondition then describes the result
  (`moved` already returns `ctx.after.usable` for a non-movement scene → APPLIED).
* WALK `settle_frames` 300 → 480 so the intro that is *still* `field.free`+busy
  is covered.

`leaving` defaults to `None`, so every other caller keeps the old semantics.

## Verification

* RED on the pre-fix code: `tests/test_core_field_controls.py::test_walk_that_rolls_a_wild_encounter_is_not_a_timeout`
  → `TIMED_OUT / E_WAIT_TIMEOUT_FRAMES / "game stayed busy after a step"`, 300 frames, 1 tap —
  the live row reproduced exactly.
* GREEN after: `APPLIED`, wait ends at frame 414 (the handoff), 1 tap.
* `tests/test_core_field_controls.py` 28/28.

Nothing here is native evidence: the battle frames are synthetic, the two
timings (`battle_at=420`) are invented to sit above the old budget and below the
new one.
