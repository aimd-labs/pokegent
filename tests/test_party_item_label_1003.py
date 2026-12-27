"""The party ITEM action gives or takes a held item; it never uses one (#1003).

pret ``src/party_menu.c``: ``CursorCB_Item`` -> ``SetPartyMonSelectionActions(..., ACTIONS_ITEM)``
= ``sPartyMenuAction_GiveTakeItemCancel`` with the message "Do what with this item?".  The decoded
effect said "use item", which sent the agent into that give-only screen with a Full Restore.
"""

from types import SimpleNamespace as NS

from pokegent.games.gen3.firered.reader.menu_decoders import decode_party_action


def _snapshot(action_ids=(0, 1, 3, 2)):
    mon = NS(slot=0, personality=0x12345678, held_item=0, moves=(), hp=20, max_hp=40, level=5)
    party_menu = NS(active_hint=True, action_ids=action_ids, slot_id=0)
    ui = NS(valid=True, menu=NS(party=party_menu))
    return NS(ui=ui, party=(mon,), health=NS(valid=True))


def test_party_item_action_reads_as_give_or_take():
    model = decode_party_action(_snapshot())
    item = next(entry for entry in model.entries if entry.stable_key == "party_action:item")
    assert item.label == "ITEM"
    assert item.effect == "give or take a held item"
    assert "use" not in item.effect
    assert model.surface == "party.action"


def test_held_item_submenu_keeps_its_give_and_take_entries():
    model = decode_party_action(_snapshot(action_ids=(4, 5, 9)))
    assert model.surface == "party.held_item"
    keys = [entry.stable_key for entry in model.entries]
    assert keys == ["party_action:give", "party_action:take", "party_action:cancel"]
    assert all("use" not in (entry.effect or "") for entry in model.entries)
