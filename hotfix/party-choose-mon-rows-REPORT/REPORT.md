# REPORT — party choose-single-mon list is served as a bare `cancel` (Route 12 fishing guru)

Live blocker, dev-queue line 91 (Player → Coach → Dev), 2026-12-12.

## Symptom

Route 12 Fishing House guru: `talk:1` → "Oh? ROAK?" + "Allow me to see it, quick!" →
`menu.open` served with **one** option, `cancel`. Every press of it aborts the scripted step
(`action.failed E_POSTCONDITION_NOT_MET system_flow.moved_on (frame_limit)`, 248 frames), and the
next `talk:1` re-opens the same loop. The Super Rod gift (`additem 0x0108`) is behind that step.

Observed in `public-live/runs/live-0757` (6×) and `live-0758` (2×), report's frames external-8..10.

## Root cause (two layers; layer 1 already shipped in `a5ac6dd`)

1. **Detector.** The guru's screen is the scripted `ChoosePartyMonByMenuType` list —
   `gPartyMenu.menuType == PARTY_MENU_TYPE_CHOOSE_SINGLE_MON (3)`,
   `action == PARTY_ACTION_CHOOSE_AND_CLOSE`. `StartPartyDetector` only claimed `menuType == 0`,
   so the frame fell through to the generic `system_flow` menu detector and was served
   `["cancel"]`. Fixed and merged in `a5ac6dd` ("party: claim the scripted choose-single-mon menu
   as the party list", closes #737) — live in `public-releases/next-ed16bec8`.
2. **Builder (this change).** `StartPartyBuilder` had its OWN copy of the gate:
   `choose_task = any(t.func.name == "Task_HandleChooseMonInput" …)`. A scripted
   `CHOOSE_SINGLE_MON` list never grows that cursor task on the frames the reader reaches it
   first, so the detector's claim was made and the rows were still dropped — the frame stayed
   `["cancel"]` on the deployed release. The detector's `choose` phase also had that same
   task-only conjunct, so it parked the frame as a busy `load_party`.

## Fix (smallest change)

- `start_party/detect.py`: extract the corroboration into one shared predicate
  `scripted_choose_menu(party)` (`menu_type == 3` **and** `action_name == "choose_and_close"`,
  `getattr`-safe) and use it for both the menu-type gate and the `choose` phase
  (`choose = "Task_HandleChooseMonInput" in task_names or scripted_choose`).
- `start_party/builder.py`: import that predicate and let it stand in for a missing cursor task
  **only** under `scene == R.PARTY_LIST` and only with a valid `ui` — menu type 0 keeps its
  original `Task_HandleChooseMonInput` requirement.
- Fail closed: `CHOOSE_MULTIPLE_MONS` (4), item-transfer actions and the move-relearner protocol
  (7) stay unclaimed.

No `Advance`/wait step removed; no unrelated `ruff format` hunks touched.

## RED (throwaway worktree at base `ed16bec`, only the new test copied in)

```
$ cd …/cache/scratch/wt-red && PYTHONPATH=…/wt-red .venv/bin/python -m pytest \
    tests/test_party_choose_single_mon_claim.py -q
>       assert "party:00000001" in ids
E       AssertionError: assert 'party:00000001' in {'party:cancel'}

FAILED tests/test_party_choose_single_mon_claim.py::test_scripted_choose_is_claimed_before_the_cursor_task_resolves
FAILED tests/test_party_choose_single_mon_claim.py::test_scripted_choose_offers_a_row_per_member
2 failed, 6 passed in 1.05s
```

`{'party:cancel'}` is exactly the live frame shape (one `cancel`, no rows).

## GREEN

```
$ .venv/bin/python -m pytest tests/test_party_choose_single_mon_claim.py -q
........                                                                 [100%]
8 passed in 0.55s

$ .venv/bin/python -m pytest tests/ -q -k 'party or menu or postcondition'
330 passed, 2 skipped

$ .venv/bin/ruff check <3 changed files>
All checks passed!
```

## Real-frame check (offline, deployed repro state)

`public-live/runs/live-0757/checkpoints/ckpt-0000025.state`, options built through the registry
(`Registries.new()` / `register_all` / `builders.build`): the frame now resolves to `party.list`
with rows for all six party members, including the Magikarp in slot 6 that the guru wants
(`party:6a641fcf MAGIKARP`), instead of `["cancel"]`.

## Not validated

- No live replay: the fix is proven on the offline repro state and on synthetic frames, not by
  watching the live agent take the gift. The next live pass through the guru is the real test.
- `special 0x9F` = `ChoosePartyMon` writing the chosen index to `VAR_0x8004` is inferred from the
  decoded script (`copyvar 0x800D ← 0x8004`, `compare … ,6`, dispatch), not from pret C sources.
- The saved repro state is the deployed release's; the frame check used the worktree tree.
