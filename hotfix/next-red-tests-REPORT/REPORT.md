# HOTFIX REPORT — two red tests on `next` (the line every PR merges into)

Status: FIXED in tests, no production change
Author: pokejev-dev (agency #418)
Date: 2026-12-12

## Symptom

`next` — the live line and the base of every open PR — carries two failing tests:

```
FAILED tests/test_ruin_valley_door_target_step_hotfix.py::test_truncated_frontier_still_offers_a_door_forward_step
FAILED tests/test_ruby_surfacing_pickup_surface.py::test_item_ball_key_item_pickup_carries_approach_coordinates
2 failed, 3 passed in 1.25s
```

Found while reproducing PR CI locally (`tools/shard_tests.py 2 4 | xargs pytest`, a `main` + branch
merge preview). Both are red on plain `origin/next` at `2db74dd` and on `b09d7f7`, so they pre-date
the CB2 / conformance hotfixes. They are part of why open PRs sit at `CHANGES_REQUESTED`/red CI.

## Cause 1 — stale map id in a test

`4888cda` corrected `cut_door.DOTTED_HOLE_MAP` from `(3, 67)` to `(1, 115)` (ROM truth:
SixIsland_DottedHole_1F is group 1 number 115; Ruin Valley is 3:61). The builder's door-forward
fallback is scoped by that constant:

```python
if resolved is not None and resolved.target.map_key == DOTTED_HOLE_MAP:
    door_walk = cut_door.walk_toward(snap, state, nav, search)
```

`tests/test_ruin_valley_door_target_step_hotfix.py` kept `DOTTED_HOLE = (3, 67)`, so the fallback
never ran and the frame offered only `['tile:20:39', 'tile:38:30', 'tile:0:30', 'tile:20:0',
'warp:3:61:0']` — no `cut_door:` step.

Fix: point the test at `(1, 115)`, with the ROM fact and the reason it matters recorded inline.

## Cause 2 — a test still asserting the contract `33db389` deliberately reversed

`33db389` made `resolve_collect_navigation` route **every** `item_ball` source stand-adjacent: the
ball's own tile is blocked, so the resolved target keeps the ball's local id as `npc` and carries
**no** x/y, letting the planner's adjacent-tile matcher pick the stand tile. Its comment says so
explicitly (`objectives.py:228-249`).

`test_item_ball_key_item_pickup_carries_approach_coordinates` still demanded `(x, y) == (29, 11)`.
The requirement it was written for (the Mt Ember B5F Ruby, a `npc`-kind pickup, live 2026-12-03)
is unchanged and still covered by `test_npc_kind_key_item_pickup_carries_approach_coordinates`.

Fix: the `item_ball` test now asserts the current contract — `npc == source.object_id` and
`(x, y) == (None, None)` — renamed to `..._resolves_stand_adjacent`.

## Verification

RED (`red.txt`, branch at `origin/next`, no edits): `2 failed, 3 passed in 1.25s`, exact two tests
above.

GREEN (`green.txt`): `5 passed in 1.29s`.

`ruff check` on both touched files: `All checks passed!`

No production code touched; both files are tests.

## Not validated

* Not yet re-run through the full 4-way CI shard locally after this change (the shard replay is
  what flagged the pair); PR CI will confirm.
* The `test_wheel_packages_references.py` errors seen in the local shard replay are an environment
  gap on this host (`.venv` has no `pip`, so `pip wheel` cannot run) — not addressed here and not a
  code defect.
* `test_system1_predispatch_cleanup.py::test_prepared_loopback_peer_cleanup[chunked-health]` is
  intermittently red locally (timing), independent of these files.
