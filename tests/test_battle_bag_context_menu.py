"""A bag frame with the item context menu open must offer USE, not only "Close the bag".

A ``battle.bag`` frame with phase ``context`` means the game has an item selected and is asking
USE/CANCEL.  The cursor position is the only evidence of WHICH entry A would take: ``(0, 1)`` is
USE, ``(1, 1)`` is CANCEL.  Offering ``bag:use`` on the phase alone would let a frame whose cursor
sits on CANCEL -- or whose menu evidence is missing or inconsistent -- advertise "press A" while A
throws away the item the player just picked, so the option exists only for a readable USE cursor.
"""

from types import SimpleNamespace as NS

from pokegent.actions.battle import refs as R
from pokegent.actions.battle.builder import BattleBuilder


def _view():
    return NS(
        kind="wild",
        is_trainer=False,
        bag={4: 2},
        bag_pocket={4: "poke_balls"},
        opponent=NS(name="Seaking", level=28, hp_percent=100, status=()),
        block=NS(active=True, turn=3, lookups=NS(items={})),
        party=(),
        tables=None,
    )


def _snapshot(cursor=(0, 1), *, window_in_use=True, consistent=True):
    """A snapshot whose menu evidence describes the bag's item context menu."""
    menu = NS(window_in_use=window_in_use, consistent=consistent, cursor_pos=cursor[0],
              max_cursor_pos=cursor[1])
    return NS(ui=NS(menu=NS(menu=menu)))


def _frame(monkeypatch, phase, snapshot=None):
    builder = BattleBuilder()
    monkeypatch.setattr(builder, "_context", lambda *a, **kw: {})
    monkeypatch.setattr(builder, "_fp", lambda *a, **kw: "synthetic")
    ctx = NS(snapshot=snapshot if snapshot is not None else _snapshot(),
             scene=NS(scene_id="battle.bag"))
    return builder._bag(ctx, _view(), phase)


def test_the_item_context_menu_offers_use(monkeypatch):
    draft = _frame(monkeypatch, "context")
    ids = [option.id for option in draft.options]
    assert "bag:use" in ids, f"the USE entry is missing from the context menu: {ids}"


def test_the_use_entry_presses_a_and_is_choosable(monkeypatch):
    draft = _frame(monkeypatch, "context")
    use, = [option for option in draft.options if option.id == "bag:use"]
    assert use.chooseable
    assert use.executor_ref == "battle.bag_use"
    assert use.postcondition_ref == R.PC_BAG_USE


def test_a_cancel_selected_cursor_does_not_offer_use(monkeypatch):
    """A on a cursor sitting on CANCEL is a cancellation, not a USE."""
    ids = [option.id for option in _frame(monkeypatch, "context", _snapshot((1, 1))).options]
    assert ids == ["back"], f"CANCEL-selected context menu offered {ids}"


def test_unreadable_menu_evidence_does_not_offer_use(monkeypatch):
    for snapshot in (
        _snapshot((0, 1), window_in_use=False),
        _snapshot((0, 1), consistent=False),
        NS(ui=None),
        NS(),
    ):
        ids = [option.id for option in _frame(monkeypatch, "context", snapshot).options]
        assert ids == ["back"], f"unreadable menu offered {ids}"


def test_an_unexpected_context_menu_shape_does_not_offer_use(monkeypatch):
    ids = [option.id for option in _frame(monkeypatch, "context", _snapshot((0, 2))).options]
    assert ids == ["back"], f"a three-entry context menu offered {ids}"


def test_list_and_settling_frames_still_only_close(monkeypatch):
    for phase in ("list", "settling"):
        ids = [option.id for option in _frame(monkeypatch, phase).options]
        assert ids == ["back"], f"{phase}: {ids}"
