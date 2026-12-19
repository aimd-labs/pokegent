"""SELL: failure cleanup closes a stray ``menu.open`` and restores the shop prompt.

Symptom (live-0790, Cerulean Mart): ``sell:96:1`` hit ``menu.open`` mid-sell; the
executor raised "unexpected scene 'menu.open' after step 1" and ran
``_sell_failure_cleanup``. The cleanup matched none of its sell-specific branches
(yes_no=None, no text waiting, no sell tasks, bag closed), so it spun until
``RuntimeError("sell failure cleanup did not restore the shop prompt")`` and the
shop stayed closed with the item unsold.

Contract: when the START menu is open (``menu.open``), the cleanup presses B
(the universal escape for an open START/system menu) until it returns to the shop
prompt instead of raising.

Synthetic, no ROM.
"""

from types import SimpleNamespace as NS

from pokegent.actions.menu.shop import macros as M
from pokegent.actions.menu.shop import refs as R

SHOP_PROMPT = NS(scene_id=R.SHOP_PROMPT, busy=False)


def _snap(start_menu_open: bool, valid: bool = True):
    """Build a snapshot whose UI is either at the START menu or at the shop prompt.

    Synthetic fixture only: nothing here is native evidence.
    """
    if start_menu_open:
        menu = NS(
            valid=True,
            start_menu=NS(task_active=True, cursor_pos=0, num_items=5),
            bag=None,
            yes_no=None,
        )
        menu_type = "start_menu"
    else:
        menu = NS(
            valid=True,
            start_menu=None,
            menu=NS(
                cursor_pos=0,
                min_cursor_pos=0,
                max_cursor_pos=2,
                window_in_use=True,
                consistent=True,
            ),
            bag=None,
            yes_no=None,
        )
        menu_type = None
    ui = NS(
        valid=valid,
        callback_id=None,
        main=NS(valid=True, in_battle=False, held_keys=0),
        tasks=NS(active=()),
        text=NS(waiting_for_button=False, printing=False),
        menu=menu,
        field=NS(fade_active=False),
        menu_type=menu_type,
    )
    return NS(
        usable=True,
        snapshot_seq=1,
        emulator_frame=100,
        rom_profile="firered-us-rev0",
        state_hash="",
        health=NS(valid=True),
        ui=ui,
        party=(),
        bag=(NS(pocket="items", items=[NS(item_id=1, quantity=1)]),),
        player=NS(map_group=0, map_num=0, money=0),
        map=None,
        flags=None,
        battle=None,
    )


class _P:
    def __init__(self, snapshots):
        self.snapshots = list(snapshots)
        self.index = 0

    def observe(self):
        snap = self.snapshots[min(self.index, len(self.snapshots) - 1)]
        self.index += 1
        return NS(snapshot=snap)


class _A:
    def __init__(self):
        self.buttons = []
        self.advances = 0

    def tap(self, button, hold_frames=4, wait_frames=2):
        self.buttons.append(button)

    def advance_frames(self, frames):
        self.advances += frames


def _classify(snapshot):
    """classify() returns None for menu.open (not a shop scene), SHOP_PROMPT otherwise."""
    ui = snapshot.ui
    if ui is None or not ui.valid:
        return None
    menu = getattr(ui, "menu", None)
    if menu is None:
        return None
    start = getattr(menu, "start_menu", None)
    if (
        start is not None
        and getattr(start, "task_active", False)
        and getattr(ui, "menu_type", None) == "start_menu"
    ):
        return None  # menu.open — not a shop scene
    return SHOP_PROMPT


def test_cleanup_presses_b_for_menu_open_then_restores_shop_prompt(monkeypatch):
    monkeypatch.setattr(M.E, "classify", _classify)
    perceiver = _P([_snap(True), _snap(True), _snap(False)])
    actor = _A()
    ctx = NS()
    M._sell_failure_cleanup(actor, perceiver, ctx)
    assert actor.buttons == ["b", "b"]
    assert actor.advances == 0


def test_cleanup_still_bounds_menu_open_presses_then_fails_closed(monkeypatch):
    monkeypatch.setattr(M.E, "classify", _classify)
    perceiver = _P([_snap(True)] * 700)
    actor = _A()
    ctx = NS()

    import pytest

    with pytest.raises(RuntimeError, match="exceeded its verified input budget"):
        M._sell_failure_cleanup(actor, perceiver, ctx)
    assert actor.buttons == ["b"] * 10
