"""live-0779: one unchanged pocket read must not cancel a sale.

The mart sell bag is navigated one pocket per tap.  FireRed can still be consuming the
previous input when the read-back frame arrives, so the RAM pocket can report the old
value for one frame after a press.  `_sell_item` treated that as a cursor mismatch and
aborted the whole sale (`sell:218:1`, live-0779 seq 1394/1401), leaving the player in
`dialog.end` with the mart menu gone.

An unchanged read is a retry, not a mismatch; a read that moved somewhere unexpected
still raises, and the retries are bounded.
"""
from types import SimpleNamespace as NS

import pytest

from pokegent.actions._exec.models import Advance, Tap, WaitUntil
from pokegent.actions.menu.shop import macros

ITEM = 218


def _snap(pocket, cursor=0, above=0, listing=None):
    bag_ui = NS(pocket=pocket, cursor_pos=[cursor] * 3, items_above=[above] * 3)
    menu = NS(bag=bag_ui, list_menu=listing)
    ui = NS(valid=True, main=NS(valid=True, held_keys=0), menu=menu)
    bag = (
        NS(pocket="items", items=(NS(item_id=ITEM, quantity=1),)),
        NS(pocket="key_items", items=()),
        NS(pocket="poke_balls", items=()),
    )
    return NS(usable=True, emulator_frame=1, state_hash="h", ui=ui, bag=bag)


def _obs(snap):
    return NS(snapshot=snap)


def _ctx(snapshot, pocket_index=0, item_index=0):
    args = {"pocket_index": pocket_index, "item_index": item_index, "item_ref": ITEM}
    return NS(args=args, snapshot=snapshot)


def _drive(gen, snapshots):
    """Step the real macro, feeding one scripted read-back per input. Returns the taps."""
    taps = []
    it = iter(snapshots)
    step = next(gen)
    while True:
        if isinstance(step, (Advance, Tap)):
            if isinstance(step, Tap):
                taps.append(step.buttons)
            snap = next(it, None)
            if snap is None:
                return taps
            step = gen.send(_obs(snap))
        elif isinstance(step, WaitUntil):
            for snap in it:
                if step.predicate(_obs(snap)):
                    step = gen.send(_obs(snap))
                    break
            else:
                return taps
        else:  # pragma: no cover - defensive
            raise AssertionError(step)


def test_unchanged_pocket_read_retries_the_same_press():
    before = _snap(1)
    # left from pocket 1: the read-back frame still reports 1, the next one reports 0.
    readbacks = [_snap(1), _snap(0), _snap(0)]

    taps = _drive(macros._sell_item(_ctx(before)), readbacks)

    assert taps[:3] == ["left", "left", "a"], taps


def test_pocket_that_moved_somewhere_else_still_raises():
    before = _snap(1)
    readbacks = [_snap(2)]

    with pytest.raises(macros.CursorMismatch):
        _drive(macros._sell_item(_ctx(before)), readbacks)


def test_pocket_press_retries_are_bounded():
    before = _snap(1)
    readbacks = [_snap(1)] * 12

    with pytest.raises(macros.CursorMismatch):
        _drive(macros._sell_item(_ctx(before)), readbacks)
