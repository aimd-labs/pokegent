"""The Ruin Valley braille door: using Cut on the Dotted Hole entrance.

pret ``src/fldeff_cut.c`` ``CutMoveRuinValleyCheck`` opens the door when
``FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE`` (0x2E3) is clear, the player is on
``SIX_ISLAND_RUIN_VALLEY`` (map group 3, number 61), stands on (24, 25) and faces north.
The game checks the field move there, so the option walks to that tile, turns north and
then uses Cut from the party menu.  No other map has this interaction.
"""

from __future__ import annotations

from pokegent.actions._exec.models import FIELD_WALK_MAX_INPUTS
from pokegent.actions.field import nav as N
from pokegent.actions.field import targets as T
from pokegent.actions.field.capabilities import field_capability
from pokegent.games.gen3 import mechanics_ids as I
from pokegent.games.gen3.firered.maps.map_schema import MapState
from pokegent.games.gen3.firered.reader.schemas import StateSnapshot
from pokegent.games.gen3.firered.rom.move_mappings import HM_MOVE_IDS
from pokegent.goals.models import Objective
from pokegent.goals.validate import ResolvedObjective, normalize_map_name
from pokegent.options.models import Legality, Option, Risk

#: executor/postcondition refs (names an option may carry)
USE_CUT_DOOR = "field.use_cut_door"
PC_CUT_DOOR_DONE = "field.cut_door_done"
TEACH_HM = "field.teach_hm"
#: pret map groups: SixIsland_DottedHole_1F is map (1, 115), not (3, 67). Map (3, 67)
#: does not exist; the door warp (Ruin Valley (3,61) index 0) dest is (1,115).
DOTTED_HOLE_MAP = (1, 115)

#: pret ``include/constants/map_groups.h``: SIX_ISLAND_RUIN_VALLEY is map (3, 61)
RUIN_VALLEY_MAP = (3, 61)
#: pret ``src/fldeff_cut.c``: the braille tile in front of the door, facing DIR_NORTH
BRAILLE_TILE = (24, 25)
BRAILLE_FACING = "N"
#: pret ``include/constants/flags.h``: FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE
FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE = 0x2E3

#: written by the party-menu field move, so the aperture is the braille-door mechanic
MOVE_NAME = "Cut"

#: A step costs at most two inputs (a turn, then the step itself), so a prefix of this many
#: steps cannot exhaust the bounded ``field.walk_to`` executor even if every step has to turn
#: first and the rest of the budget is spent re-planning: ``2 * WALK_SEGMENT_MAX_STEPS` stays
#: inside ``FIELD_WALK_MAX_INPUTS`` with room to spare.
WALK_SEGMENT_MAX_STEPS = FIELD_WALK_MAX_INPUTS // 4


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
        if getattr(member, "is_egg", False):
            continue
        for move in member.moves:
            if int(move.move_id) != I.MOVE_CUT:
                continue
            if int(getattr(move, "pp", 0) or 0) <= 0:
                continue
            return int(member.slot)
    return None


def gate_closed(snapshot: StateSnapshot, state: MapState) -> bool:
    return bool(
        snapshot.usable and state.identity.identity_verified
        and (state.identity.group, state.identity.number) == RUIN_VALLEY_MAP
        and snapshot.flags is not None
        and not snapshot.flags.is_set(FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE)
    )


def serves_objective(objective: Objective | ResolvedObjective | None) -> bool:
    if isinstance(objective, ResolvedObjective):
        return bool(
            objective.navigation_reason is None and objective.objective.kind == "reach"
            and objective.objective.target.map is not None
            and normalize_map_name(objective.objective.target.map)
            == "sixislanddottedhole1f"
        )
    return bool(
        objective is not None and objective.kind == "reach" and objective.target.map
        and normalize_map_name(objective.target.map) == "sixislanddottedhole1f"
    )


def _move_power(tables, move_id: int) -> int | None:
    try:
        return tables.move(move_id).power
    except (AttributeError, IndexError, KeyError, ValueError):
        return None


def _replacement(member, tables) -> tuple[int, int] | None:
    """Return (power, move to forget), preferring a free slot and retaining a usable attack."""
    moves = [move for move in member.moves if move.move_id]
    if len(moves) < 4:
        return -1, 0
    powers = [_move_power(tables, move.move_id) for move in moves]
    attacks = {
        index for index, (move, power) in enumerate(zip(moves, powers))
        if power is not None and power > 0 and move.pp > 0
    }
    return min(
        ((power, move.move_id) for index, (move, power) in enumerate(zip(moves, powers))
         if move.move_id not in HM_MOVE_IDS and power is not None and attacks - {index}),
        default=None,
    )


def _carrier_diagnostic(missing: dict[str, str]) -> Option:
    return Option(
        id="missing_capability:cut",
        label="Cut is required for the Dotted Hole",
        description=f"The braille door requires Cut. Missing {', '.join(missing.values())}.",
        legality=Legality.UNAVAILABLE,
        facts={"reason": "missing_capability", "capability": "cut", "missing": list(missing)},
    )


def _unknown_diagnostic() -> Option:
    """Name the doubt, not a prerequisite: an unreadable state proves nothing missing."""
    return Option(
        id="missing_capability:cut",
        label="Cut is required for the Dotted Hole",
        description=(
            "The braille door requires Cut, but the player state could not be read to say "
            "what is missing."
        ),
        legality=Legality.UNAVAILABLE,
        facts={"reason": "capability_unknown", "capability": "cut", "missing": []},
    )


def carrier_offer(
    snapshot: StateSnapshot, tables, *, menu_openable: bool, teaching_allowed: bool,
) -> Option:
    """Offer a single provable Cut lesson or name the missing prerequisites."""
    capability = field_capability(snapshot, "cut")
    if not capability.known or snapshot.player is None:
        return _unknown_diagnostic()
    if capability.badge not in snapshot.player.badges:
        return _carrier_diagnostic({"cascade_badge": "Cascade Badge"})
    missing = {}
    bag_items = {
        pocket.pocket: {item.item_id for item in pocket.items if item.quantity > 0}
        for pocket in snapshot.bag
    }
    if I.ITEM_HM01_CUT not in bag_items.get("tms_hms", ()):
        missing["hm01"] = "HM01 (Cut) in the Bag"
    if I.ITEM_TM_CASE not in bag_items.get("key_items", ()):
        missing["tm_case"] = "TM Case"
    if not teaching_allowed:
        missing["teaching_forbidden"] = "objective permission to teach HMs"
    if not menu_openable:
        missing["start_menu"] = "input-ready START menu access"

    compatible = False
    exhausted_cut = False
    candidates = []
    if tables is None or tables.tmhm_move(I.ITEM_HM01_CUT) != I.MOVE_CUT:
        missing["hm01_mapping"] = "verified HM01 compatibility data"
    else:
        for member in snapshot.party:
            if member.is_egg:
                continue
            cut_moves = [move for move in member.moves if move.move_id == I.MOVE_CUT]
            if cut_moves:
                exhausted_cut |= all(move.pp <= 0 for move in cut_moves)
                continue
            if tables.can_learn_tmhm(member.species, I.ITEM_HM01_CUT) is not True:
                continue
            compatible = True
            replacement = _replacement(member, tables)
            if replacement is not None:
                power, forget = replacement
                candidates.append((power, member.slot, forget, member.personality))
        if not candidates:
            if exhausted_cut:
                missing["cut_pp"] = "PP for the party's existing Cut move"
            elif compatible:
                missing["safe_move_slot"] = "a move slot that can be replaced safely"
            else:
                missing["compatible_party_member"] = "a compatible Pokémon in the party"

    if missing:
        return _carrier_diagnostic(missing)

    _, slot, forget, personality = min(candidates)
    replacement_text = (
        f"Learns Cut and forgets {tables.move(forget).name.title()}." if forget
        else "Learns Cut in an empty move slot."
    )
    return Option(
        id=f"teach_cut:{slot}",
        label=f"Teach Cut to party slot {slot + 1}",
        description="Use HM01 to prepare for the Dotted Hole braille door.",
        legality=Legality.LEGAL,
        executor_ref=TEACH_HM,
        executor_args={
            "item_id": I.ITEM_HM01_CUT, "move_id": I.MOVE_CUT,
            "party_slot": slot, "forget_move": forget, "target_personality": personality,
        },
        postcondition_ref="item.applied",
        facts={
            "field_move": "cut", "effect_classes": ["teach_move"], "irreversible": True,
            "item_id": I.ITEM_HM01_CUT, "move_id": I.MOVE_CUT, "party_slot": slot,
            "forget_move": forget,
        },
        verb="TEACH_MOVE",
        risk=Risk.HIGH,
        semantic_prompt=f"Teach Cut to the Pokémon in party slot {slot + 1}?",
        effect_description=replacement_text,
        irreversible=True,
    )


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
    if not gate_closed(snapshot, state) or not field_capability(snapshot, "cut").available:
        return None
    slot = carrier_slot(snapshot)
    if slot is None:
        return None
    option_id = f"cut_door:{RUIN_VALLEY_MAP[0]}:{RUIN_VALLEY_MAP[1]}"
    door = target(option_id)
    plan = T.plan_target(nav, search, door)
    if plan is None:
        # Fail closed on reachability.  A genuinely-present, blocking static Scientist keeps
        # the stand node absent under default ``statics=True``, so there is no path and no
        # option — the route is never loosened.  When the Scientist is verified stale (its
        # ROM hide flag set, or a non-colliding/hidden body) ``blocks_navigation`` is already
        # False, so the object is not a blocker and the default navigator reaches (24,25)
        # with no constraint downgrade at all.  No ``statics=False`` anywhere: that would
        # open every standing NPC/item ball along the whole route.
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
    """A LEGAL, short *bounded* forward walk toward the still-closed braille door.

    ``offer()`` builds a plan to the door tile and returns None when that plan is
    unavailable (e.g. a ``route search truncated to keep the frontier reserve`` frame that
    withholds the deep goal-warp behind the corridor gate).  When the door is a *reachable*
    forward goal (door closed + Cut available + right map), the builder must still give the
    child at least one concrete forward step.  We walk to the in-budget tile with the best
    route progress toward the braille door -- steps already spent plus the distance still to
    go, never straight-line distance alone -- so the step is a SHORT prefix the bounded
    ``field.walk_to`` executor can always finish, and it can never frame-limit the way a far
    single warp does (live-0681).  A tile that is merely geometrically close, or that gets
    closer only along a long winding detour, is not offered: with no in-budget progress there
    is no option at all.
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
    start_gap = abs(search.start[0] - bx) + abs(search.start[1] - by)
    best = None
    best_key = None
    for node, cost in search.cost.items():
        if node in search.terminal:
            continue
        # The route cost is the constraint, not a tie-breaker: a tile that is geometrically
        # close but only reachable along a long winding detour would hand the child a segment
        # the bounded walk executor cannot finish (frame_limit, live-0681).
        if cost > WALK_SEGMENT_MAX_STEPS:
            continue
        gap = abs(node[0] - bx) + abs(node[1] - by)
        if gap >= start_gap:
            continue  # no net progress toward the door
        # Steps already spent plus the distance still to cover: prefer the cheapest route
        # progress, not the smallest straight-line gap.
        key = (gap + cost, cost, node)
        if best_key is None or key < best_key:
            best, best_key = node, key
    if best is None:
        return None
    path_cost = search.cost[best]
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
            "path_cost": path_cost,
            "segment_bound": WALK_SEGMENT_MAX_STEPS,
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
