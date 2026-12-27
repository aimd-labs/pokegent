"""Compact, read-only preparation context; no option or fingerprint inputs."""
import os
from typing import Any

from pokegent.games.gen3.firered.rom.rom_data import ProfileError, UnsupportedRomError
from pokegent.games.gen3.mechanics.next_opponent import _trainer_table_from_rom, next_opponent
from pokegent.games.gen3.mechanics.team_planning import _mon_level


def team_review(ctx: Any, tables: Any) -> dict[str, Any]:
    """Rows use explicit column names to fit six party and six boxed members cheaply.

    Slots are RAM's zero-based party slots. Missing row cells are null and named in unknown.
    Box ranking is omitted if any candidate's level is unreadable.
    """
    from pokegent.actions.field.league import heal_advice, league_readiness
    from pokegent.actions.menu.start_party.builder import _training_targets

    snap = ctx.snapshot
    unknown: list[str] = []

    def read(key, get):
        try:
            return get()
        except (AttributeError, IndexError, KeyError, TypeError, ValueError,
                ZeroDivisionError, OSError, RuntimeError, ProfileError, UnsupportedRomError):
            if key not in unknown:
                unknown.append(key)
            return None

    def types(mon):
        ids = dict.fromkeys(tables.species(mon.species).types)
        return "/".join(tables.type_name(t) for t in ids)

    def species(mon):
        return tables.species_name(mon.species)

    def move_power(move_id):
        # Battle lookups expose move_data(); the ROM GameTables exposes move().
        getter = getattr(tables, "move_data", None) or tables.move
        return getter(move_id).power

    result: dict[str, Any] = {}
    result["next_opponent"] = read("next_opponent", lambda: next_opponent(
        snap, _trainer_table_from_rom(os.environ.get("FIRERED_ROM_PATH", "")), tables)
    ) or {"unknown": "opponent data unreadable"}
    party = read("party", lambda: tuple(snap.party))
    if party is not None:
        members = []
        for i, mon in enumerate(party[:6]):
            if getattr(mon, "is_egg", None) is not False:
                if getattr(mon, "is_egg", None) is None:
                    unknown.append(f"party.{i}.is_egg")
                continue
            moves = read(f"party.{i}.moves", lambda: [m for m in mon.moves if m.move_id])
            members.append([
                read(f"party.{i}.species", lambda: species(mon)),
                read(f"party.{i}.level", lambda: _mon_level(mon, tables)),
                read(f"party.{i}.hp_pct", lambda: 100 * mon.hp // mon.max_hp),
                read(f"party.{i}.types", lambda: types(mon)),
                len(moves) if moves is not None else None,
                read(f"party.{i}.damaging", lambda: sum(
                    move_power(m.move_id) > 0 for m in moves)),
            ])
        result["party"] = {"columns": ("species", "level", "hp_pct", "types", "moves", "damaging"),
                           "members": members}
        targets = read("training_targets", lambda: _training_targets(ctx, tables))
        if targets is not None:
            result["training_targets"] = targets
    exp = {}
    # FireRed's held-item identifier, using the same decoded bag/held-item fields as GIVE.
    bag = read("exp_share.in_bag", lambda: any(
        item.item_id == 182 and item.quantity > 0 for pocket in snap.bag for item in pocket.items))
    holders = read("exp_share.holder_slots", lambda: [m.slot for m in party if m.held_item == 182])
    if bag is not None:
        exp["in_bag"] = bag
    if holders is not None:
        exp["holder_slots"] = holders
    # A held item can sit on a Pokemon parked in the PC: party rows and the bag say nothing
    # about it, and a player that only reads holder_slots/in_bag calls the item lost.
    boxed_holders = read("exp_share.boxed_holders", lambda: [
        {"box": names[bi] if bi < len(names) else bi + 1, "slot": si + 1, "species": species(mon)}
        for bi, box in enumerate(snap.storage.boxes)
        for si, mon in enumerate(box)
        if mon is not None and getattr(mon, "held_item", None) == 182
        for names in (getattr(snap.storage, "names", ()) or (),)
    ])
    if boxed_holders:
        exp["boxed_holders"] = boxed_holders
    result["exp_share"] = exp
    boxed = read("box", lambda: [m for box in snap.storage.boxes for m in box if m is not None])
    if boxed is not None:
        candidates = [m for m in boxed if getattr(m, "is_egg", None) is False]
        top = read("box.top", lambda: [[species(m), _mon_level(m, tables), types(m)] for m in
                   sorted(candidates, key=lambda m: -_mon_level(m, tables))[:6]])
        result["box"] = {"count": len(boxed), "truncated": len(candidates) > 6}
        if top is not None:
            result["box"]["top"] = top
    for key, get in (
        ("heal_advice", lambda: heal_advice(snap, tables)),
        ("league_readiness", lambda: league_readiness(
            snap, snap.map.identity.name, ctx.objective_levels, tables)),
    ):
        if key == "heal_advice" and bag is None:
            unknown.append(key)
            continue
        value = read(key, get)
        if value is not None:
            result[key] = value
    result["unknown"] = unknown
    return result
