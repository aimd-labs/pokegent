"""Where the Exp. Share (item 182) is when no party member holds it (field and battle frames)."""

from typing import Any


def exp_share_context(snapshot: Any, tables: Any) -> dict[str, Any] | None:
    """Return the holder facts, or None when a party member holds the item.

    ``team_review.exp_share`` only rides on Pokemon Center frames; on the field and in battle a
    boxed holder (e.g. a training mon deposited holding it, live-1161 04:00Z) is invisible and
    the party members that do not fight gain no EXP.
    """
    party = getattr(snapshot, "party", ()) or ()
    if any(getattr(mon, "held_item", None) == 182 for mon in party):
        return None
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
