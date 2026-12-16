# hotfix/dex-grass-serves — every grass patch claimed the count-only dex objective

Queue item: `dev-queue.md` dex line (`dev-goal.txt` = `dex_any_unseen_88`). Live symptom
(2026-12-12, Ruin Valley): the player ground the same tall-grass patch for an hour while the
frame labelled it `Objective: serves`; navigation had nothing left to route to.

## Diagnosis (from code, before editing)

- `pokegent/navigation/serving.py` `serves_goal`, `obj.kind == "dex"` branch:
  `return kind == "grass" and (t.species is None or t.species in facts["encounter_species"])`.
  With a count-only dex objective (`target.map = null`, `target.species = null`) `t.species is
  None` is always true, so **any** grass option served the goal — no matter what the patch holds.
- `pokegent/actions/field/builder.py` grass and fishing branches repeated the same test inline
  (`local and method in (None, surface_method) and (wanted is None or wanted in
  facts["encounter_species"])`) and wrote `facts["serves_goal"]` unconditionally.
- `unseen_species` on the frame is map-level: it says nothing about the tile a child would
  actually step into, so it cannot answer the question. The answer has to come from the patch's
  own encounter rows, which the builder already carries as `facts["encounters"]` with a per-row
  `caught` flag (`builder.py:2174-2185`, `:2223-2234`, `:2273-2284`).

So: not a navigation regression and not a dex-decode regression. `serves_goal` was answering
"is this the right *kind* of option" when the caller asked "can this option still advance the
count".

## RED (before the fix)

`tests/test_field_serves_requires_novel_species.py`, with the two production files reverted to
`HEAD` (`git checkout -- pokegent/actions/field/builder.py pokegent/navigation/serving.py`):

```
FAILED tests/test_field_serves_requires_novel_species.py::test_all_owned_patch_does_not_claim_a_species_less_dex_objective
FAILED tests/test_field_serves_requires_novel_species.py::test_unreadable_dex_rows_leave_the_patch_unjudged
FAILED tests/test_field_serves_requires_novel_species.py::test_serving_on_a_pinned_map_refuses_an_all_owned_patch
3 failed, 4 passed in 1.64s
```

Representative failure:

```
>       assert serves_goal(owned, resolved, here) is False
E       AssertionError: assert True is False
```

The four tests that already passed are the controls: an all-owned patch must still be judged
`None` when the dex rows are unreadable, a patch with an uncaught row must stay `True`, and a
non-grass dex target (fish) must stay unaffected.

## Fix (smallest change that makes the question answerable)

- New `patch_has_uncaught(facts)` in `pokegent/navigation/serving.py`: `True` when a row is known
  uncaught, `False` only when every row is known caught, `None` when the frame carries no readable
  row (undecoded dex / no table). Never guesses.
- `serves_goal` dex branch now refuses non-grass kinds explicitly and, for a species-less dex
  objective, asks `patch_has_uncaught` instead of trusting the map-level list.
- `FieldBuilder` grass and fishing branches call the same helper, and only overwrite
  `facts["serves_goal"]` when the helper has an opinion (`serves is not None`).
- Nothing changes *when* controls are withheld: `legality`, `chooseable`, tap emission and every
  other `facts` key are untouched. Only the `serves_goal` / `satisfies_objective` claim moves.

## GREEN

```
pytest -q tests/test_field_serves_requires_novel_species.py tests/test_dotted_hole_strength_cut_ground_entry.py
7 passed in 1.57s

ruff check pokegent/actions/field/builder.py pokegent/navigation/serving.py \
    tests/test_field_serves_requires_novel_species.py
All checks passed!
```

## Left open

- `tests/test_dotted_hole_strength_cut_ground_entry.py` is an untracked guard for the Six Island
  ground entry to Dotted Hole 1F (Strength boulder legs -> Cut six-dot door, warp stays
  `cut_door_closed`). It passes on `next` as-is; shipping it is a separate decision, so it is not
  part of this hotfix.
- `action.interrupted` events carry `reason` but never `interrupted_scene` (0 non-null in 56
  interruptions on `live-0753`), so the wire cannot show which scene broke a walk. Separate item.
