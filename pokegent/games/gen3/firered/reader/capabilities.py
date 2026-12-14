"""Field-move capability facts used by the field option builder.

The move ids come from ``include/constants/moves.h`` and the badge gates from the
FireRed field-move checks.  This module only answers whether the current snapshot
proves a capability; it never teaches a move or changes the game.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pokegent.games.gen3 import mechanics_constants as MK
from pokegent.games.gen3 import mechanics_ids as I
from pokegent.games.gen3.firered.reader.schemas import StateSnapshot
from pokegent.games.gen3.firered.rom import constants as C


@dataclass(frozen=True)
class Capability:
    name: str
    move_id: int | None = None
    badge: int | None = None
    badge_name: str | None = None
    known: bool = False
    available: bool = False
    carrier_species: tuple[int, ...] = ()
    #: Species that know the move but cannot use it now (fainted or still an egg).
    fainted_species: tuple[int, ...] = ()
    item_id: int | None = None


_FIELD_MOVES = {
    "cut": ("Cut", I.MOVE_CUT, MK.BADGE_CASCADE, "Cascade"),
    "smash": ("Rock Smash", I.MOVE_ROCK_SMASH, MK.BADGE_THUNDER, "Thunder"),
    "strength": ("Strength", I.MOVE_STRENGTH, MK.BADGE_RAINBOW, "Rainbow"),
    "flash": ("Flash", I.MOVE_FLASH, MK.BADGE_BOULDER, "Boulder"),
}


class FireRedCapabilities:
    """Capability predicates owned by the FireRed add-on.

    Core planners can depend on this small semantic surface without importing badge, item, or
    move ids.  The legacy module-level function remains for callers that have not migrated.
    """

    def field(self, snapshot: StateSnapshot, kind: str) -> Capability:
        return field_capability(snapshot, kind)

    def has_field_move(self, snapshot: StateSnapshot, kind: str) -> bool:
        return self.field(snapshot, kind).available


def can_use_field_move(member: Any) -> bool:
    """Whether the game will let this party member use a field move right now.

    A fainted member has no party action that uses an HM, so it is not a carrier: live-0790 offered
    ``surf:9:10`` as LEGAL while the only Surf user was a fainted Lapras.  An egg cannot use moves
    either.  Unknown HP stays a carrier — a missing signal is not evidence of absence.
    """
    if getattr(member, "is_egg", False) is True:
        return False
    hp = getattr(member, "hp", None)
    return not (isinstance(hp, int) and hp <= 0)


def field_move_carriers(
    snapshot: StateSnapshot, move_id: int
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """``(able, unable)`` species that know ``move_id``, split by whether they can use it now."""
    able: set[int] = set()
    unable: set[int] = set()
    for member in snapshot.party:
        if not any(move.move_id == move_id for move in member.moves):
            continue
        (able if can_use_field_move(member) else unable).add(member.species)
    return tuple(sorted(able)), tuple(sorted(unable - able))


def field_capability(snapshot: StateSnapshot, kind: str) -> Capability:
    """Return a fail-closed capability fact for an obstacle kind."""
    if kind == "snorlax":
        known = snapshot.usable
        item = I.ITEM_POKE_FLUTE
        present = any(
            item_.item_id == item and item_.quantity > 0
            for pocket in snapshot.bag
            for item_ in pocket.items
        )
        return Capability("Poke Flute", known=known, available=known and present, item_id=item)
    entry = _FIELD_MOVES.get(kind)
    if entry is None:
        return Capability(kind, known=snapshot.usable, available=snapshot.usable)
    name, move_id, badge, badge_name = entry
    known = snapshot.usable and snapshot.player is not None
    carriers, fainted = field_move_carriers(snapshot, move_id)
    badges = snapshot.player.badges if snapshot.player is not None else ()
    return Capability(
        name,
        move_id,
        badge,
        badge_name,
        known=known,
        available=known and bool(carriers) and badge in badges,
        carrier_species=carriers,
        fainted_species=fainted,
    )


def badge_flag(badge: int) -> int:
    """The saved flag for a badge, kept local to capability checks."""
    return C.FLAG_BADGE01_GET + badge - 1
