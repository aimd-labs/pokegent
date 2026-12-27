"""MOVE ITEMS (storage.box_option == 3) in the typed builder: the boxed mon's menu and its rows.

pret/pokefirered ``src/pokemon_storage_system_data.c::SetMenuTextsForItem``: in OPTION_MOVE_ITEMS
pressing A on a boxed Pokemon opens its item menu: GIVE/CANCEL when it holds nothing, TAKE/BAG/
INFO/CANCEL for a held non-mail item, INFO/CANCEL for mail; an egg has no menu. Live 27.12.
(run live-1105, main 507af0a0) the typed builder offered only ``log_off`` and ``back_to_pc_menu``
on that screen, so the Player could not reach the EXP. SHARE held by the boxed GOLBAT (#979).
"""

from test_open_choices_pc import MON_MENU, _evidence, _ids, _mon, _pc, _snapshot, _storage

from pokegent.actions.menu.system_flow import refs as R
from pokegent.actions.menu.system_flow import symbols as S
from pokegent.actions.menu.system_flow.build_pc import item_menu_rows, typed_item_menu_rows
from pokegent.options.models import Legality

EXP_SHARE = 226


def _storage3(*more, **kw):
    storage = _storage(mode=3, **kw)
    if more:
        boxes = list(storage.boxes)
        boxes[0] = more
        storage = type(storage)(**{**vars(storage), "boxes": tuple(boxes)})
    return storage


def _item_storage(held: int, **kw):
    return _storage3(_mon(11, held_item=held), None, None, **kw)


def test_move_items_offers_the_menu_of_every_pokemon_in_the_box_on_screen():
    snapshot = _snapshot(_evidence(name=S.PC_STORAGE_TASK), storage=_storage3())
    draft, verdict = _pc(snapshot, open_mode=False)
    assert verdict.evidence["phase"] == "storage"
    ids = _ids(draft)
    assert "menu:11" in ids and "menu:12" in ids
    assert not any(i.split(":")[0] in {"withdraw", "deposit", "move"} for i in ids)
    option = draft.options[ids.index("menu:11")]
    assert option.legality is Legality.LEGAL
    assert option.executor_ref == "storage.open_menu"
    assert option.executor_args == {"box": 0, "place": 0, "pid": 11}


def test_move_items_offers_the_other_boxes_so_the_box_on_screen_is_not_a_wall():
    """live-1115 (27.12. 04:31Z): the Player opened MOVE ITEMS to fetch the boxed GOLBAT's
    EXP. SHARE (BOX3 slot 16), saw only the box on screen and no way to turn the page -> backed
    out (#976/#979).  The other boxes are typed options now (same executor as the open form)."""
    snapshot = _snapshot(_evidence(name=S.PC_STORAGE_TASK), storage=_storage3())
    draft, verdict = _pc(snapshot, open_mode=False)
    assert verdict.evidence["phase"] == "storage"
    ids = _ids(draft)
    assert "box:2" in ids and "box:3" in ids and "box:1" not in ids
    option = draft.options[ids.index("box:2")]
    assert option.legality is Legality.LEGAL
    assert option.executor_ref == "storage.go_to_box"
    assert option.executor_args == {"box": 1}
    assert option.postcondition_ref == "storage.box_shown"
    assert option.facts["operation"] == "items" and option.facts["box"] == 1


def test_an_open_item_menu_offers_its_rows_read_from_the_pointed_pokemon():
    snapshot = _snapshot(_evidence(task=MON_MENU, rows=4), storage=_item_storage(EXP_SHARE))
    draft, verdict = _pc(snapshot, open_mode=False)
    assert verdict.evidence["phase"] == "storage_menu"
    rows = [o for o in draft.options if o.id.startswith("row:")]
    assert [o.id for o in rows] == ["row:take", "row:bag", "row:info", "row:cancel"]
    bag = rows[1]
    assert bag.label == "Bag" and bag.legality is Legality.LEGAL
    assert bag.executor_ref == R.REF_PC_ITEM_ROW
    assert bag.executor_args == {"row": 1, "stable_key": "bag"}
    assert bag.postcondition_ref == R.POST_MENU_CLOSED


def test_a_menu_count_that_does_not_match_the_rule_offers_no_row():
    # An item being moved shows GIVE/SWITCH/CANCEL (3 rows): not this rule, so nothing is guessed.
    snapshot = _snapshot(_evidence(task=MON_MENU, rows=3), storage=_item_storage(EXP_SHARE))
    draft, _ = _pc(snapshot, open_mode=False)
    assert not [o for o in draft.options if o.id.startswith("row:")]
    assert typed_item_menu_rows(snapshot) is None


def test_without_an_item_the_menu_is_give_and_cancel():
    snapshot = _snapshot(_evidence(task=MON_MENU, rows=2), storage=_item_storage(0))
    draft, _ = _pc(snapshot, open_mode=False)
    assert [o.id for o in draft.options if o.id.startswith("row:")] == ["row:give", "row:cancel"]


def test_mail_offers_info_and_cancel():
    snapshot = _snapshot(_evidence(task=MON_MENU, rows=2), storage=_item_storage(121))
    draft, _ = _pc(snapshot, open_mode=False)
    assert [o.id for o in draft.options if o.id.startswith("row:")] == ["row:info", "row:cancel"]


def test_an_egg_and_other_modes_have_no_item_rows():
    assert item_menu_rows(_mon(11, is_egg=True)) is None
    other = _snapshot(_evidence(task=MON_MENU, rows=4), storage=_item_storage(EXP_SHARE))
    typed = typed_item_menu_rows(other)
    assert typed is not None and len(typed) == 4
    move_mode = _storage3(_mon(11, held_item=EXP_SHARE), None, None)
    move_mode = type(move_mode)(**{**vars(move_mode), "box_option": 2})
    snap = _snapshot(_evidence(task=MON_MENU, rows=4), storage=move_mode)
    assert typed_item_menu_rows(snap) is None
