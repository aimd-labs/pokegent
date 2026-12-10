"""The Ruin Valley braille door: using Cut on the Dotted Hole entrance.

pret ``src/fldeff_cut.c`` ``CutMoveRuinValleyCheck`` opens the door when
``FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE`` (0x2E3) is clear, the player is on
``SIX_ISLAND_RUIN_VALLEY`` (map group 3, number 61), stands on (24, 25) and faces north.
The game checks the field move there, so the option walks to that tile, turns north and
then uses Cut from the party menu.  No other map has this interaction.
"""

from __future__ import annotations

from pokegent.actions.field import nav as N
from pokegent.actions.field import targets as T
from pokegent.actions.field.capabilities import field_capability
from pokegent.games.gen3 import mechanics_ids as I
from pokegent.games.gen3.firered.maps.map_schema import MapState
from pokegent.games.gen3.firered.reader.schemas import StateSnapshot
from pokegent.options.models import Legality, Option

#: executor/postcondition refs (names an option may carry)
USE_CUT_DOOR = "field.use_cut_door"
PC_CUT_DOOR_DONE = "field.cut_door_done"

#: pret ``include/constants/map_groups.h``: SIX_ISLAND_RUIN_VALLEY is map (3, 61)
RUIN_VALLEY_MAP = (3, 61)
#: pret ``src/fldeff_cut.c``: the braille tile in front of the door, facing DIR_NORTH
BRAILLE_TILE = (24, 25)
BRAILLE_FACING = "N"
#: pret ``include/constants/flags.h``: FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE
FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE = 0x2E3

#: written by the party-menu field move, so the aperture is the braille-door mechanic
MOVE_NAME = "Cut"


def target(
    option_id: str,
    x: int = BRAILLE_TILE[0],
    y: int = BRAILLE_TILE[1],
    facing: str = BRAILLE_FACING,
) -> T.Target:
    """The field target: stand on the braille tile and leave the interaction facing north.

    ``final="cut_door"`` tells the field macro to use the party-menu field move after the
    verified final turn instead of pressing A at an object.
    """
    return T.Target(
        option_id,
        "tile",
        "cut_door",
        "Use Cut on the braille door",
        (T.Approach((x, y), facing),),
        at=(x, y),
        info={
            "role": "cut_door",
            "x": x,
            "y": y,
            "facing": facing,
            "field_move": MOVE_NAME.lower(),
            "flag": FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE,
        },
    )


def carrier_slot(snapshot: StateSnapshot) -> int | None:
    """The first party member that knows Cut with PP left; None when no carrier is proven."""
    for member in snapshot.party:
        for move in member.moves:
            if int(move.move_id) != I.MOVE_CUT:
                continue
            if int(getattr(move, "pp", 0) or 0) <= 0:
                continue
            return int(member.slot)
    return None


def offer(
    snapshot: StateSnapshot,
    state: MapState,
    nav: N.Navigator,
    search: N.Search,
) -> Option | None:
    """One Cut-on-the-door option, or None when the ROM would refuse it.

    Fail closed: no option on another map, without readable flags, with the door already
    open, without a proven Cut carrier and Cascade Badge, or when the braille tile cannot be
    reached right now (the navigation plan is the reachability proof).
    """
    if (state.identity.group, state.identity.number) != RUIN_VALLEY_MAP:
        return None
    flags = snapshot.flags
    if flags is None:
        return None
    try:
        if flags.is_set(FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE):
            return None
    except KeyError:
        return None
    if not field_capability(snapshot, "cut").available:
        return None
    slot = carrier_slot(snapshot)
    if slot is None:
        return None
    option_id = f"cut_door:{RUIN_VALLEY_MAP[0]}:{RUIN_VALLEY_MAP[1]}"
    door = target(option_id)
    plan = T.plan_target(nav, search, door)
    if plan is None:
        return None
    x, y = BRAILLE_TILE
    return Option(
        id=option_id,
        label="Use Cut on the braille door",
        description=(
            f"Walk to ({x}, {y}), face north and use Cut. The braille door of the "
            "Dotted Hole opens once; success is verified from the ROM flag."
        ),
        legality=Legality.LEGAL,
        facts={
            "target": {
                "kind": "tile",
                "map": list(RUIN_VALLEY_MAP),
                "at": [x, y],
                "x": x,
                "y": y,
                "facing": BRAILLE_FACING,
            },
            "field_move": "cut",
            "move_id": I.MOVE_CUT,
            "party_slot": slot,
            "flag": FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE,
            "steps": plan.length,
            "grass_tiles": plan.grass_tiles,
            "encounter_tiles": plan.encounter_tiles,
            "ledges": plan.ledges,
            "one_way": plan.ledges > 0,
            "script_tiles": plan.script_tiles,
            "forced_tiles": plan.forced_tiles,
        },
        executor_ref=USE_CUT_DOOR,
        executor_args={
            "x": x,
            "y": y,
            "direction": BRAILLE_FACING,
            "party_slot": slot,
            "move_id": I.MOVE_CUT,
        },
        postcondition_ref=PC_CUT_DOOR_DONE,
        verb="USE_FIELD_MOVE",
    )


def walk_toward(
    snapshot: StateSnapshot,
    state: MapState,
    nav: N.Navigator,
    search: N.Search,
) -> Option | None:
    """A LEGAL, short bounded forward walk toward the still-closed braille door.

    ``offer()`` builds a plan to the door tile and returns None when that plan is
    unavailable (e.g. a ``route search truncated to keep the frontier reserve`` frame that
    withholds the deep goal-warp behind the corridor gate).  When the door is a *reachable*
    forward goal (door closed + Cut available + right map), the builder must still give the
    child at least one concrete forward step.  We walk to the closest reachable tile toward
    the braille door: a SHORT step (never a long one-shot WALK_TO), so it cannot exhaust the
    bounded ``field.walk_to`` executor and frame-limit the way a far single warp does
    (live-0681).
    """
    if (state.identity.group, state.identity.number) != RUIN_VALLEY_MAP:
        return None
    flags = snapshot.flags
    if flags is None:
        return None
    try:
        if flags.is_set(FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE):
            return None
    except KeyError:
        return None
    if not field_capability(snapshot, "cut").available:
        return None
    bx, by = BRAILLE_TILE
    best = None
    best_key = None
    for node, cost in search.cost.items():
        if node in search.terminal:
            continue
        key = (abs(node[0] - bx) + abs(node[1] - by), cost, node)
        if best_key is None or key < best_key:
            best, best_key = node, key
    if best is None or best == search.start:
        return None
    x, y = best[0], best[1]
    return Option(
        id=f"cut_door:walk:{x}:{y}",
        label="Walk toward the braille door",
        description=(
            f"Step toward the closed Dotted Hole braille door at ({bx}, {by}); the full "
            "route to it is behind this frame's frontier reserve, so keep moving forward "
            "toward it."
        ),
        legality=Legality.LEGAL,
        facts={
            "target": {
                "kind": "tile",
                "map": list(RUIN_VALLEY_MAP),
                "at": [x, y],
                "x": x,
                "y": y,
            },
            "walk_toward_door": True,
            "serves_goal": True,
            "route_step": True,
            "field_move": MOVE_NAME.lower(),
        },
        executor_ref="field.walk_to",
        executor_args={"x": x, "y": y},
        postcondition_ref="field.at_tile",
        verb="WALK",
    )


def door_open(ctx) -> bool:
    """Postcondition: the ROM flag that opens the Dotted Hole door is set."""
    flags = getattr(ctx.after, "flags", None)
    if flags is None:
        return False
    try:
        return flags.is_set(FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE)
    except KeyError:
        return False


__all__ = [
    "BRAILLE_FACING",
    "BRAILLE_TILE",
    "FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE",
    "PC_CUT_DOOR_DONE",
    "RUIN_VALLEY_MAP",
    "USE_CUT_DOOR",
    "carrier_slot",
    "door_open",
    "offer",
    "target",
    "walk_toward",
]
