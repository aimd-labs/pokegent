"""Where the Exp. Share (item 182) is on field and battle frames: party holder, bag or boxes."""

from typing import Any


def exp_share_context(snapshot: Any, tables: Any) -> dict[str, Any] | None:
    """Return the holder facts, or None when the item is nowhere the frame can name.

    ``team_review.exp_share`` only rides on Pokemon Center frames; on the field and in battle a
    holder is otherwise invisible and the party members that do not fight gain no EXP. A party
    holder is named first (``party_holder``) because the field frame carries no per-member held
    item row: without it a Player cannot tell which member holds the Share (#1058, live-1182).
    """
    party = getattr(snapshot, "party", ()) or ()
    for slot_index, mon in enumerate(party, start=1):
        if getattr(mon, "held_item", None) != 182:
            continue
        name = None
        try:
            name = str(tables.species_name(int(mon.species))).title()
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            pass
        return {"party_holder": {"slot": slot_index, "species": name}}
    try:
        in_bag = any(
            getattr(item, "item_id", None) == 182 and (getattr(item, "quantity", 0) or 0) > 0
            for pocket in getattr(snapshot, "bag", ()) or ()
            for item in (getattr(pocket, "items", ()) or ())
        )
    except (AttributeError, TypeError):
        in_bag = False
    if in_bag:
        return {"in_bag": True}
    storage = getattr(snapshot, "storage", None)
    holders: list[dict[str, Any]] = []
    for box_index, box in enumerate(getattr(storage, "boxes", ()) or (), start=1):
        for slot_index, mon in enumerate(box or (), start=1):
            if mon is None or getattr(mon, "held_item", None) != 182:
                continue
            name = None
            try:
                name = str(tables.species_name(int(mon.species))).title()
            except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                pass
            holders.append({"box": box_index, "slot": slot_index, "species": name})
    if holders:
        return {"boxed_holders": holders}
    return None
