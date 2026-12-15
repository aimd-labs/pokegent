# The bag item context menu offered only "Close the bag"

Status: fix on `hotfix/bag-context-menu-offers-use` (based on `origin/next` `30e1e5a`).
PR #761 (base `main`, review only; `next` is what runs live).

## What the frame looked like

`battle.bag` is detected in three shapes (`pokegent/actions/battle/detect.py:503-506`):

| phase | confidence | what the game is asking |
|---|---|---|
| `list` | 0.96 | pick a pocket / row |
| `context` | 0.94 | `USE` / `CANCEL` for the item under the cursor |
| `settling` | 0.85 (busy) | the bag is still animating |

`BattleBuilder._bag` (`pokegent/actions/battle/builder.py:911`) ignored `phase` and returned a
single option for all three:

```python
return FrameDraft(
    options=(self._back_option("Close the bag", verb="CANCEL"),),
    ...
)
```

`back` presses **B**. So on a `context` frame — the one frame in the bag where an item is already
selected and the game is waiting for the confirmation that uses it — the only input the model could
choose was the one that throws the selection away. The throw itself is not lost to the model being
wrong; it is lost because the frame never offered the input the game was waiting for.

Observed on the live lane in the `live-0778` child on 13 Dec (`battle.bag` frame with
`phase == "context"`, cursor on `USE`, one option `back`, then a `CANCEL` decision). That run file
now keeps only its last 499 records, so those sequence numbers can no longer be re-read; the fix
below stands on the builder body and on the board, not on the row numbers.

Related but distinct, and readable today: `live-0758` seq 808/823/1686, `option_id: "ball:4"` →
`E_POSTCONDITION_NOT_MET / MacroAborted: the bag did not open (battle.bag/settling)`. That is the
bag-*open* settle problem (`hotfix/battle-bag-fade-in`, #726), not this one.

## Fix (smallest change that holds)

- `pokegent/actions/battle/refs.py`: new executor ref `BAG_USE = "battle.bag_use"`.
- `pokegent/actions/battle/macros.py`: `bag_use` — one `press(obs, "a", NAV_WAIT)`; it verifies the
  `(scene, phase)` pair moved and otherwise aborts with
  `the item context menu did not react to A`. Registered as `ExecutionKind.ATOMIC`,
  `allowed_scenes={"battle.bag"}`, `max_inputs=2`.
- `pokegent/actions/battle/builder.py` `_bag`: `phase == "context"` now builds
  `bag:use` ("Use the highlighted item", `Legality.LEGAL`, executor `R.BAG_USE`) ahead of
  `back`. `list` and `settling` frames are unchanged — they keep `back` only.

The option is item-agnostic on purpose: `BuildContext` carries no observation, so the builder cannot
name the row under the cursor, and inventing an item id would be a guess. The bag cursor already
chooses the item; this option confirms it, which is exactly what `_pick_bag_item`
(`macros.py:556-583`) does after its own `press(obs, "a", 10)` on the same menu.

## Evidence

RED — the new test against the parent commit (`30e1e5a`) with only `tests/test_battle_bag_context_menu.py`
copied in, so the only difference under test is the fix:

```
$ PYTHONPATH=. .venv/bin/python -m pytest tests/test_battle_bag_context_menu.py -q       # at 30e1e5a
E       assert 'bag:use' in ['back']
tests/test_battle_bag_context_menu.py:38: AssertionError
E       ValueError: not enough values to unpack (expected 1, got 0)
tests/test_battle_bag_context_menu.py:43: ValueError
FAILED tests/test_battle_bag_context_menu.py::test_the_item_context_menu_offers_use
FAILED tests/test_battle_bag_context_menu.py::test_the_use_entry_presses_a_and_is_choosable
2 failed, 1 passed in 1.36s
```

Full text: `red.txt`.

GREEN — branch head, the new test together with its neighbours in the same area:

```
$ .venv/bin/ruff check .
All checks passed!
$ PYTHONPATH=. .venv/bin/python -m pytest tests/test_battle_bag_context_menu.py \
      tests/test_catch_macro_throw_ball.py tests/test_catch_options.py -q
8 passed in 1.85s
$ .venv/bin/python -m compileall -q pokegent addons tools tests
(no output)
```

Full text: `green.txt`. Whole suite on the same head (`pytest tests/ -q`, 463 s):
`5889 passed, 93 skipped, 4 errors, 5 subtests passed`. All 4 errors are
`tests/test_wheel_packages_references.py`, which shells out to `python -m pip wheel` and this venv
has no `pip`; it errors the same way on the untouched parent tree.

## Not validated

- No ROM in this checkout, so the frame was not exercised against the real bag menu; the RED/GREEN
  pair is the synthetic frame only.
- After this fix the model *can* press `A` on the context menu; whether it prefers `USE` over
  `Close the bag` on a live catch is a behaviour question the next catch attempt answers.
- `bag_use` does not verify the throw landed — `battle.ball_thrown` stays the throw macro's own
  postcondition. If the game ignores the press, this action fails with
  `the item context menu did not react to A` and the loop recovers from that frame.
