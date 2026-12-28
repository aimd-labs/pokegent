"""Option builder of the field family: semantic, intent-level options for the overworld.

The model never chooses a button. In ``field.free`` it chooses a *target* of the current map
(a door, an exit, a person, a sign, an item, a spot the objective names) and the executor walks
there. Every option states its consequences as facts and in the English description (the model sees
the label and the description, nothing else):

====================  =========================================================================
fact                  meaning
====================  =========================================================================
``steps``             length of the path in moves (a ledge jump is one move)
``grass_tiles``       tall-grass tiles on the path (wild encounter risk)
``encounter_tiles``   ROM-marked land/water encounter tiles on the path
``ledges``            one-way ledge jumps on the path (no way back that way)
``script_tiles``      tiles on the path that start a script and take the controls
``blocked_by_npc``    reachable only if a walking person moves out of the way (CONDITIONAL)
``serves_goal``       the active objective (``True`` only when the builder can tell)
``already_visited``   the destination map was visited before (this run's builds)
``destination``       English name of the map a warp / exit leads to
``target``            machine facts (kind, map, ids) for ``serves_goal`` and the logs
====================  =========================================================================

Legality: LEGAL (a path exists now), CONDITIONAL (a path exists once a walking NPC moves),
UNAVAILABLE (no path: ``no_path`` / ``blocked_by_static_npc``), UNSUPPORTED
(only with a field move, surfing or forced movement: the typed reason says which). Unreachable
targets are diagnostics: never offered, always explained.

Order: by path length, then by id. The fingerprint is the decision-relevant state (map, the
player's tile, facing, the chooseable ids and their arguments, the objective): the positions of
walking NPCs are NOT part of it, so a rebuilt frame only differs when something that matters did.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Any

from pokegent.actions._exec.contracts import ActionContract, ExpectedState
from pokegent.actions._exec.models import ActionResult, ActionStatus
from pokegent.actions.field import bike, controls, cut_door, fieldmenu, fly, thin_ice
from pokegent.actions.field import evidence as E
from pokegent.actions.field import nav as N
from pokegent.actions.field import targets as T
from pokegent.actions.field.attempts import (
    AttemptLedger,
    capability_signature,
    field_failure_scope,
    typed_action_key,
)
from pokegent.actions.field.boulder_options import PUSH_BOULDERS, BoulderPlans, boulder_options
from pokegent.actions.field.capabilities import field_capability
from pokegent.actions.field.league import heal_advice, league_readiness
from pokegent.actions.field.open import Route
from pokegent.actions.field.open import draft as draft_open_field
from pokegent.actions.field.surf.options import surf_options
from pokegent.actions.field.surf.rules import surf_capability
from pokegent.actions.field.surf.targets import movement_tiles
from pokegent.actions.items import ItemCatalog, ItemOptionBuilder
from pokegent.actions.menu.start_party.builder import _training_targets
from pokegent.actions.team_review import team_review
from pokegent.frozen import FrozenDict
from pokegent.games.gen3 import mechanics_ids as I
from pokegent.games.gen3.firered.maps import map_constants as K
from pokegent.games.gen3.firered.maps.map_boulders import puzzles
from pokegent.games.gen3.firered.maps.map_motion import predict_step
from pokegent.games.gen3.firered.maps.map_schema import MapState, snapshot_map_identity
from pokegent.games.gen3.firered.maps.obstacles import kind_for_role
from pokegent.games.gen3.firered.maps.world import WorldAdapter, WorldView
from pokegent.games.gen3.firered.reader.schemas import StateSnapshot
from pokegent.games.gen3.firered.rom.constants import FLAG_BADGE01_GET, NUM_BADGES
from pokegent.games.gen3.firered.rom.wild import ROD_ITEMS
from pokegent.goals.models import Objective, probe_leaves
from pokegent.goals.tracker import evaluate_probe
from pokegent.goals.validate import ResolvedObjective
from pokegent.navigation.objectives import resolve_collect_navigation, resolve_shop_navigation
from pokegent.navigation.routing import MapGraph
from pokegent.navigation.serving import patch_has_uncaught, serves_goal
from pokegent.navigation.trigger_matching import first_planned_gate_at
from pokegent.options.models import (
    OBJECTIVE_RELATION_NOT_SERVING,
    DecisionFrame,
    Legality,
    Option,
    Risk,
    fingerprint,
)
from pokegent.options.registry import BuildContext, FrameDraft
from pokegent.options.render import render_facts, route_blockers

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from pokegent.navigation.adapter import NavigationAdapter

# executor and postcondition references (the only names options may carry)
ENTER_WARP = "field.enter_warp"
TRAVEL_EDGE = "field.travel_edge"
USE_WATERFALL = "field.use_waterfall"
TALK_TO = "field.talk_to"
INTERACT_WITH = "field.interact_with"
USE_PC = "field.use_pc"
BEGIN_TEACH_TM = "field.begin_teach_tm"
FINISH_TEACH_TM = "field.finish_teach_tm"
CANCEL_TEACH_TM = "field.cancel_teach_tm"
PC_TEACH_TARGET_READY = "field.teach_target_ready"
PC_TEACH_CANCELLED = "field.teach_cancelled"
PICK_UP = "field.pick_up"
WALK_TO = "field.walk_to"
CLAIM_COLLECT = "field.claim_collect"
FACE = "field.face"
WAIT_SCRIPT = "field.wait_script"
WALK_IN_GRASS = "field.walk_in_grass"
#: SixIsland_DottedHole_1F (the map behind the Ruin Valley braille Cut door) —
#: pret map groups: map (1, 115), not (3, 67)
DOTTED_HOLE_MAP = (1, 115)
TOGGLE_BIKE = "field.toggle_bike"
TEACH_HM = cut_door.TEACH_HM
USE_FLASH = "field.use_flash"
FLY_MAP_CANCEL = "field.fly_map_cancel"
FLY_MAP_RESUME = "field.fly_map_resume"
FLY_MAP_WAIT = "field.fly_map_wait"
PC_FLY_MAP_CANCEL = "field.fly_map_cancelled"
PC_FLY_MAP_WAIT = "field.fly_map_ready"


def _party_species_name(member: Any, tables: Any) -> str:
    """Display the member by decoded species, then a safe RAM nickname or native id."""
    if tables is not None:
        try:
            name = tables.species_name(int(member.species))
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            name = None
        if name:
            return str(name)
    nickname = str(getattr(member, "nickname", "") or "").strip()
    return nickname or f"species {int(member.species)}"


# -- field.free map observation (issue #827) ---------------------------------------------------
#
# Bounded, player-readable RAM/ROM map facts shown in the field.free frame: the avatar's tile
# and its four neighbours, this map's warps, the live NPC/trainer objects, and the visible
# item-ball spots. Only public-safe values end up here: no executor references, pointers,
# scripts or nav stable keys (the payload leak guard would reject them anyway).

_MAP_INFO_WARP_LIMIT = 8
_MAP_INFO_OBJECT_LIMIT = 10
_MAP_INFO_ITEM_LIMIT = 6
_MAP_INFO_NEXT_DIRECTIONS = ((1, 0), (-1, 0), (0, 1), (0, -1))
# Object roles that are scenery, not something the player would talk to.
_MAP_INFO_SCENERY_ROLES = frozenset(
    {"item_ball", "cut_tree", "rock_smash", "boulder", "berry_tree"}
)


def _tile_facts(tile: Any) -> dict[str, Any]:
    """A compact, leak-safe summary of one :class:`Tile` for the model.

    Static collision/terrain knowledge only. ``terrain_walkable`` is not a legal
    movement claim: the executor must never derive the right to step from it
    (legality depends on elevation/occupancy checks owned by the Navigator).
    """
    return {
        "terrain_walkable": tile.walkable,
        "surfable": tile.surfable,
        "terrain": tile.terrain,
        "behavior": tile.behavior_name,
        "ledge": tile.ledge,
        "forced_move": tile.forced_move,
        "tall_grass": tile.tall_grass,
        "ice": tile.ice,
        "interactive": tile.interactive,
        "warp": tile.warp_index is not None,
    }


def map_info_observation(
    state: MapState, player: Any, world_view: WorldView | None
) -> dict[str, Any]:
    """Build the ``map_info`` context for a ``field.free`` frame (#827).

    Everything is derived from the live map state read from RAM (plus ROM-declared
    warps and item spots of the current map). Sparse keys are omitted so an empty
    map stays small; each list is capped so the payload stays bounded.
    """
    info: dict[str, Any] = {"avatar": {"x": player.x, "y": player.y}}
    here = state.tile(player.x, player.y)
    info["tile"] = _tile_facts(here)
    neighbours: dict[str, Any] = {}
    for dx, dy in _MAP_INFO_NEXT_DIRECTIONS:
        nx, ny = player.x + dx, player.y + dy
        if state.in_grid(nx, ny):
            key = f"{dx:+d},{dy:+d}".replace("+0", "0")
            neighbours[key] = _tile_facts(state.tile(nx, ny))
    if neighbours:
        info["neighbours"] = neighbours
    warps = []
    for warp in state.warps:
        if len(warps) >= _MAP_INFO_WARP_LIMIT:
            break
        # Observation scope (#827 review): only warps whose tile is currently
        # seen/in view are exposed; unseen warps stay out entirely.
        if state.tile(warp.x, warp.y).knowledge != "observed":
            continue
        # Destination knowledge: there is no discovery capability for warp
        # destinations yet, so a visible entry exposes only its footprint.
        # dest_name/dest_* and dynamic are ROM-technical fields, never
        # player-visible knowledge (coach policy 2026-12-20, #690 thread).
        warps.append(
            {
                "index": warp.index,
                "x": warp.x,
                "y": warp.y,
            }
        )
    if warps:
        info["warps"] = warps
    people = sorted(
        (
            obj
            for obj in state.objects
            if obj.role not in _MAP_INFO_SCENERY_ROLES
            and obj.spawned
            and obj.live is not None
            and not obj.live.invisible
            and not obj.live.off_screen
        ),
        key=lambda obj: (abs(obj.x - player.x) + abs(obj.y - player.y), obj.local_id),
    )[:_MAP_INFO_OBJECT_LIMIT]
    if people:
        info["npcs"] = [
            {
                "id": obj.local_id,
                "x": obj.x,
                "y": obj.y,
                "role": obj.role,
                "knowledge": obj.knowledge,
            }
            for obj in people
        ]
    if world_view is not None:
        visible_balls = {
            obj.local_id
            for obj in state.objects
            if obj.role == "item_ball"
            and obj.spawned
            and obj.live is not None
            and not obj.live.invisible
            and not obj.live.off_screen
            and obj.hidden_flag_set is not True
        }
        item_spots = [
            {"x": item.x, "y": item.y, "kind": "item_ball"}
            for item in world_view.items
            if item.source == "object" and item.ref in visible_balls
        ][:_MAP_INFO_ITEM_LIMIT]
        if item_spots:
            info["item_spots"] = item_spots
    return info


def _usable_escape_moves(map_state, party) -> tuple[tuple[int, str, int], ...]:
    """Return RAM-proven Dig/Teleport carriers usable on the current ROM map."""
    identity = snapshot_map_identity(map_state)
    if not identity.identity_verified:
        return ()
    allowed: dict[int, str] = {}
    if identity.allow_escaping:
        allowed[I.MOVE_DIG] = "Dig"
    if identity.map_type in fly.FLY_MAP_TYPES:
        allowed[I.MOVE_TELEPORT] = "Teleport"
    usable: list[tuple[int, str, int]] = []
    for mon in party:
        for move in mon.moves:
            name = allowed.get(move.move_id)
            if name is not None and int(move.pp) > 0:
                usable.append((move.move_id, name, mon.slot))
    return tuple(usable)


def _mark_teach_options_serving_objective(
    options: list[Option], objective: Objective | ResolvedObjective | None, snapshot: Any
) -> list[Option]:
    """Mark legal teaching options for an unmet ``party_knows_move`` probe."""
    if objective is None:
        return options
    resolved = objective if isinstance(objective, ResolvedObjective) else None
    obj = resolved.objective if resolved is not None else objective
    probes = resolved.probes if resolved is not None else obj.success_probes
    move_ids = {
        probe.move_id
        for probe in probe_leaves(probes)
        if probe.kind == "party_knows_move" and probe.move_id is not None
    }
    known_moves = {
        move.move_id
        for mon in getattr(snapshot, "party", ())
        for move in getattr(mon, "moves", ())
        if move.move_id
    }
    unmet = move_ids - known_moves
    if not unmet:
        return options
    marked: list[Option] = []
    for option in options:
        if (
            option.chooseable
            and "teach_move" in option.facts.get("effect_classes", ())
            and option.facts.get("move_id") in unmet
        ):
            marked.append(
                option.model_copy(update={"facts": {**dict(option.facts), "serves_goal": True}})
            )
        else:
            marked.append(option)
    return marked


def _forced_run_tiles(plan: T.Plan) -> tuple[tuple[int, int], ...]:
    """Every tile a relaxed plan's forced runs travel over, in path order.

    ``Move.forced_tiles`` carries the slide/spin corridor and ``dst`` the landing, which is where a
    static blocker leaves the run — together they cover the tiles a blocker can stand on.
    """
    tiles: list[tuple[int, int]] = []
    for move in plan.moves:
        tiles.extend(move.forced_tiles)
        tiles.append(move.dst)
    return tuple(tiles)


def _objective_order_key(option: Option, objective: object | None) -> tuple[int, int, str]:
    """Put the planner's one immediate step first for an explicit objective."""
    return (
        0 if objective is not None and option.facts.get("route_step") is True else 1,
        *_order_key(option),
    )


def _cut_approach_legal(nav: N.Navigator, search: N.Search) -> bool:
    """The braille tile's approach is reachable right now (a plan exists to stand and face).

    Only claim "missing Cut" when the door tiles are actually reachable: an unreachable
    approach is a reachability blocker, not proof Cut is missing.  Absence of a plan (or a
    plan-construction failure) is UNKNOWN, so this returns False and no diagnostic is emitted.
    This is the reachable-approach gate of the merged #637 carrier path.
    """
    option_id = f"cut_door:{cut_door.RUIN_VALLEY_MAP[0]}:{cut_door.RUIN_VALLEY_MAP[1]}"
    try:
        return T.plan_target(nav, search, cut_door.target(option_id)) is not None
    except Exception:
        return False


def _fingerprint_options(chooseable) -> list[list]:
    """Canonical, order-independent options part of the field fingerprint.

    Walking NPCs change path costs and therefore the display order of the chooseable
    options; the decision-relevant part is the SET of (id, args), not the order — a
    reordered frame would otherwise reject every pending choice as E_FINGERPRINT_CHANGED
    in NPC-dense rooms (live: Route 10 Pokemon Center reject-loop).

    The path-derived ``tile:<x>:<y>`` walk options are excluded from the SET, not just
    the order: their coordinates are re-chosen from the live path costs of the moment,
    so they churn on *every* NPC step (tile:8:4 -> tile:9:4 -> tile:8:5 under walkers).
    A stale tile coordinate is not decision-relevant and is guarded by the executor's own
    per-option revalidation (E_OPTION_GONE / args comparison), so counting it in the
    whole-frame fingerprint would again reject a perfectly stable nurse/warp choice.  The
    stable action set (warps, PCs, menu actions, field moves) stays in the digest.

    The ``talk:<local_id>`` entries are excluded as well (issue #1009): on NPC-dense outdoor
    maps every walking NPC that enters or leaves talk range adds or drops a talk entry, so a
    pending warp/walk choice was still rejected as E_FINGERPRINT_CHANGED whenever anyone
    stepped nearby (live-1132 Kindle Road 18:18Z, live-1130 Vermilion City 17:21Z).  A stale
    talk choice is caught per-option by the executor's own revalidation (the rebuilt frame no
    longer offers it -> E_OPTION_GONE, which is retryable).
    """
    def _sort_key(row):
        args = json.dumps(dict(row[1]), sort_keys=True, separators=(",", ":"))
        return (row[0], args)

    stable = (o for o in chooseable if not o.id.startswith(("tile:", "talk:")))
    return [
        [row[0], row[1]]
        for row in sorted(
            ((o.id, dict(o.executor_args)) for o in stable),
            key=_sort_key,
        )
    ]


def _shop_clerk_local_id(state: MapState, view: WorldView, item_id: int | None) -> int | None:
    """Select the ROM clerk whose decoded mart contains the requested item."""
    if item_id is not None:
        for local_id, offers in view.marts:
            if any(offer.item_id == item_id for offer in offers):
                return local_id
    return next(
        (obj.local_id for obj in state.objects if obj.graphics_id == K.OBJ_EVENT_GFX_CLERK),
        None,
    )


def _clerk_goal_facts(rows: list[dict], row_index: int, quantity: Any, snapshot: Any) -> dict:
    """Price and affordability of the goal item; unreadable values are left out."""
    price = rows[row_index].get("price")
    if not isinstance(price, int) or isinstance(price, bool):
        return {}
    if not isinstance(quantity, int):
        return {"goal_item_price": price}
    item_id = rows[row_index].get("item_id")
    bag = getattr(snapshot, "bag", None)
    player = getattr(snapshot, "player", None)
    money = getattr(player, "money", None)
    if bag is None or not isinstance(money, int):
        return {"goal_item_price": price}
    owned = sum(i.quantity for p in bag for i in p.items if i.item_id == item_id)
    remaining = max(0, quantity - owned)
    return {
        "goal_item_price": price,
        "goal_item_remaining": remaining,
        "money_sufficient": remaining == 0 or money >= price * remaining,
    }


def _shop_target_is_local(resolved: ResolvedObjective | None, map_key: tuple[int, int]) -> bool:
    return resolved is not None and resolved.target.map_key == map_key


def _shop_target_serves_here(resolved: ResolvedObjective | None, map_key: tuple[int, int]) -> bool:
    """A shop objective is served by the clerk on ``map_key``.

    The clerk on the named target map always serves; so does a clerk on any district
    merchant map the navigation resolves to (a CeladonCity shop target routes to the
    Celadon Dept Store floors, #941), making the goal reachable from inside the mart.
    """
    return _shop_target_is_local(resolved, map_key) or bool(
        resolved is not None and map_key in resolved.navigation_map_keys
    )


def _shop_objective_reason(world_view, resolved: ResolvedObjective, ident, world) -> str | None:
    """Why a shop objective cannot be served on the CURRENT map, or ``None``.

    The claim is only about this map's merchants.  When the item is absent here but
    the objective's navigation already points at a district merchant of the same city
    (Celadon Dept Store 4F sells the elemental stones the outdoor city does not;
    issue #941), no not-sold claim is emitted — the planner is routing to that mart.
    """
    target_item = resolved.target.item
    offers = {
        offer.item_id: offer.name
        for _local_id, rows in world_view.marts
        for offer in rows
    }
    if target_item in offers or resolved.navigation_map_keys:
        return None
    stock = ", ".join(dict.fromkeys(offers.values())) or "none"
    item_name = str(resolved.objective.target.item)
    if world is not None:
        try:
            item_name = world.tables.item(target_item).name
        except (IndexError, TypeError, ValueError):
            pass
    return f"unmet: {item_name} is not sold on {ident.name} (stock: {stock})"


_DEX_TARGETS_MEMO: dict[tuple[Any, ...], tuple[Any, Any, list[dict[str, Any]] | None]] = {}


def _evolve_need(tables: Any, base_name: Any, target_name: Any) -> tuple[str, int | None] | None:
    """How the pre-evolution reaches the missing species: (text, required item id or None)."""
    if not isinstance(base_name, str) or not isinstance(target_name, str):
        return None
    try:
        from pokegent.games.gen3.firered.rom.rom_tables import DRIVEABLE_EVOLUTION_METHODS
    except ImportError:  # pragma: no cover - ROM tables always ship with the package
        return None
    by_name: dict[str, int] = {}
    try:
        for entry in tables.all_species:
            species_id = int(getattr(entry, "species_id", 0) or 0)
            if species_id <= 0:
                continue
            label = getattr(entry, "name", None)
            if isinstance(label, str) and label:
                by_name.setdefault(label.title(), species_id)
    except (AttributeError, TypeError, ValueError):
        return None
    base_id = by_name.get(base_name.title())
    target_id = by_name.get(target_name.title())
    if base_id is None or target_id is None:
        return None
    try:
        evolutions = tuple(tables.evolutions_for(base_id))
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    for evolution in evolutions:
        if int(getattr(evolution, "target_species", 0) or 0) != target_id:
            continue
        method = getattr(evolution, "method", None)
        if method not in DRIVEABLE_EVOLUTION_METHODS:
            continue
        parameter = int(getattr(evolution, "parameter", 0) or 0)
        if method == 1:  # EVO_FRIENDSHIP: friendship 220 on level-up, parameter 0 in FRLG
            return ("friendship", None)
        if method == 4:  # EVO_LEVEL
            return (f"level {parameter}", None) if parameter > 0 else None
        if method == 7:  # EVO_ITEM (stone)
            try:
                item = str(tables.item_name(parameter)).title()
            except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                return None
            return (item, parameter) if item else None
    return None


def _shop_places(world: Any) -> dict[int, str]:
    """item id -> the places whose clerks sell it (Errands.services, the map-script index).

    Only computed for a ``dex`` objective that actually needs an item, and memoised with the
    targets list, so the all-maps script scan is not paid per frame.
    """
    try:
        from pokegent.navigation.errands import Errands, places

        services = Errands(world).services
    except Exception:  # a bare world (tests) or a broken ROM index carries no shops
        return {}
    sites: dict[int, set[tuple[int, int]]] = {}
    for service in services:
        for item_id in service.sells:
            sites.setdefault(int(item_id), set()).add(service.map_key)
    return {item_id: places(keys) for item_id, keys in sites.items()}


def _collect_places(world: Any, snapshot: Any, item_id: int, limit: int = 2) -> str | None:
    """Where an item no shop sells can be picked up (world.collect_sources, live status)."""
    names: list[str] = []
    try:
        sources = world.collect_sources(snapshot, int(item_id))
    except Exception:  # bare worlds carry no source index
        sources = ()
    for source in sources:
        if getattr(source, "status", None) in ("used", "locked"):
            continue
        label = _place_label(
            getattr(source, "map_name", None),
            getattr(source, "x", None),
            getattr(source, "y", None),
        )
        if label and label not in names:
            names.append(label)
    # Hidden items are deliberately left out: field.hidden_item is a REAL_GAP and the documented
    # limitation is "do not reveal hidden locations by default" (compatibility.yaml, issue #1039).
    # Only visible item balls and NPC gifts from collect_sources are named.
    return ", ".join(names[:limit]) if names else None


def _place_label(name: Any, x: Any, y: Any) -> str | None:
    """'MtMoon_B2F (20,16)' so a hidden-item spot can be reached by tile; 'Map' without coords."""
    if not isinstance(name, str) or not name:
        return None
    if isinstance(x, int) and isinstance(y, int):
        return f"{name} ({x},{y})"
    return name


def _exp_share_context(snapshot: Any, tables: Any) -> dict[str, Any] | None:
    """Where the Exp. Share (item 182) is when no party member holds it.

    ``team_review.exp_share`` only rides on Pokemon Center frames; on the field a boxed holder
    (e.g. a training mon deposited holding it, live-1161 04:00Z) is invisible and the party
    members that do not fight gain no EXP (issue #1037 follow-up, same shape as the shops note).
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


def _dex_targets_for_context(
    objective: Any, snapshot: Any, world: Any, tables: Any
) -> list[dict[str, Any]] | None:
    """The compact missing-species rows for a ``dex`` objective or for free play (#1013).

    ``objective is None`` is the window after one objective completes and before the next is
    set (live-1152/1153, 28.12. 01:23Z: Kingler evolved, pokedex 119, no objective for 5 min):
    the frame keeps the list so the agent can pick its next dex target from facts.
    """
    if objective is None or getattr(objective, "kind", None) == "dex":
        return _dex_targets_context(snapshot, world, tables)
    return None


def _dex_targets_context(
    snapshot: Any, world: Any, tables: Any
) -> list[dict[str, Any]] | None:
    """Up to four missing dex species and how to obtain them, for a ``dex`` objective.

    The briefing carries the whole list (#1013).  The frame carries the compact form so the
    agent itself sees that the wild tables are already owned and which pre-evolution (and
    whether it sits in the party or a box) still yields an entry.  Memoised per
    (world, tables, owned, party, boxed) because the ROM wild index is scanned once per
    pokedex change, not per frame.
    """
    if world is None or tables is None:
        return None
    pokedex = getattr(snapshot, "pokedex", None)
    owned = tuple(sorted(int(number) for number in getattr(pokedex, "owned", ()) or ()))
    if not owned:
        return None

    def _name(species: int) -> str | None:
        try:
            # briefing._name title-cases the raw ROM species name ("PIKACHU" -> "Pikachu"), and
            # the evolve rows' ``from`` carries that shape, so the sets must match it.
            return str(tables.species_name(int(species))).title()
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            return None

    party = frozenset(
        name
        for member in getattr(snapshot, "party", ()) or ()
        if (name := _name(getattr(member, "species", 0))) is not None
    )
    storage = getattr(snapshot, "storage", None)
    boxes = (getattr(storage, "boxes", ()) if storage is not None else ()) or ()
    boxed: dict[str, tuple[int, int]] = {}
    for box_index, box in enumerate(boxes, start=1):
        for slot_index, mon in enumerate(box or (), start=1):
            if mon is None:
                continue
            name = _name(getattr(mon, "species", 0))
            if name is not None:
                boxed.setdefault(name, (box_index, slot_index))
    key = (
        id(world),
        id(tables),
        owned,
        tuple(sorted(party)),
        tuple(sorted(boxed.items())),
    )
    hit = _DEX_TARGETS_MEMO.get(key)
    if hit is not None and hit[0] is world and hit[1] is tables:
        return hit[2]
    try:
        from pokegent.state.briefing import _dex_targets

        # Rank before the eight-row briefing cap (#1013): the party pre-evolution may sit past
        # the eighth evolve row, so the full list is ranked here and only the frame keeps four.
        result = _dex_targets(snapshot, world, tables, limit=None)
    except Exception:  # a broken ROM index must never break the frame
        result = None
    rows: list[dict[str, Any]] | None = None
    if result:
        targets, _no_source = result
        rows = []
        shop_places: dict[int, str] | None = None
        for row in targets:
            name = row.get("name")
            if not name:
                continue
            how = row.get("how")
            if how == "evolve":
                base = row.get("from")
                entry: dict[str, Any] = {"species": name, "how": f"evolve {base}"}
                if base in party:
                    entry["where"] = "party"
                elif base in boxed:
                    box_index, slot_index = boxed[base]
                    entry["where"] = f"box {box_index} slot {slot_index}"
                need = _evolve_need(tables, base, name)
                if need:
                    entry["needs"] = need[0]
                    if need[1] is not None:
                        if shop_places is None:
                            shop_places = _shop_places(world)
                        if need[1] in shop_places:
                            entry["buy_at"] = shop_places[need[1]]
                        else:
                            get_at = _collect_places(world, snapshot, need[1])
                            if get_at:
                                entry["get_at"] = get_at
                rows.append(entry)
            elif how == "gift":
                where = (row.get("where") or [{}])[0]
                rows.append({"species": name, "how": "gift", "where": where.get("map")})
            else:
                where = (row.get("where") or [{}])[0]
                rows.append(
                    {
                        "species": name,
                        "how": "wild",
                        "where": f"{where.get('map')} {where.get('method')}",
                    }
                )
        if rows:
            # The pre-evolution already in the party is the one entry that can be taken right
            # now; put those rows first (stable) before the list is capped to four.
            rows.sort(key=lambda entry: 0 if entry.get("where") == "party" else 1)
            rows = rows[:4]
        else:
            rows = None
    if len(_DEX_TARGETS_MEMO) > 16:
        _DEX_TARGETS_MEMO.clear()
    _DEX_TARGETS_MEMO[key] = (world, tables, rows)
    return rows


def _shop_clerk_context(world_view) -> list[dict]:
    """The clerks on this map that sell something (#1001).

    ``world_view.marts`` is ``((local_id, offers), ...)`` from the decoded ``pokemart``
    command in each object's script.  The field options call the same person
    ``talk:<local_id>``, so the frame names the pair: a model that has just whitened out
    can see that ``talk:3`` is the Mart clerk without a Coach hint.
    """
    clerks: list[dict] = []
    for local_id, offers in world_view.marts:
        names = list(dict.fromkeys(offer.name for offer in offers if offer.name))
        if not names:
            continue
        clerks.append({"option": f"talk:{local_id}", "sells": names[:16]})
    return clerks


def _start_menu_openable(ctx: BuildContext, snapshot) -> bool:
    """Whether this frame is a decoder-proven controllable overworld where START can open."""
    verdict = E.classify(snapshot) if snapshot.ui is not None else None
    return bool(
        ctx.scene.scene_id == E.FREE
        and not ctx.scene.busy
        and verdict is not None
        and verdict.scene_id == E.FREE
        and not verdict.busy
    )


def _recent_fly_failures(ctx: BuildContext) -> int:
    """Count non-progressing Fly failures in the runner's bounded failure window.

    Fly is one executor family: a failure at any destination is evidence that the whole
    family is stuck this frame.  Interrupted handoffs do not count (same rule as the
    option ledger), so a battle or dialog cannot disable Fly.
    """
    return sum(
        1
        for failure in ctx.recent_failed
        if failure.get("scene_id") == "field.free"
        and str(failure.get("option_id", "")).startswith("fly:")
        and _failure_counts_toward_demotion(failure)
    )


def _failure_counts_toward_demotion(failure: Mapping[str, Any]) -> bool:
    """Return whether a failed attempt is evidence that the option is genuinely stuck.

    An interrupted field macro has handed control to another RAM-observed scene (most commonly
    a battle or dialog). That is a resumable handoff, not a failed route, regardless of the
    option's target kind. Only an actual non-completion with no interruption evidence should
    consume the recent-failure demotion budget.
    """
    if failure.get("progressed") is True:
        return False
    if str(failure.get("status", "")).lower() == "interrupted":
        return False
    if failure.get("interrupted_scene"):
        return False
    error_code = str(failure.get("error_code", ""))
    if error_code in {"E_INTERRUPTED_SCENE", "ErrorCode.E_INTERRUPTED_SCENE"}:
        return False
    reason = str(failure.get("failure_reason", "")).lower()
    return "interrupted" not in reason


def _unavailable_action(option: Option, reason: str, explanation: str, **facts: Any) -> Option:
    return Option(
        id=option.id,
        label=option.label,
        description=f"{option.label}. {explanation}",
        legality=Legality.UNAVAILABLE,
        facts={**option.facts, **facts, "reason": reason},
        verb=option.verb,
    )


USE_FLY = "field.use_fly"
USE_BIKE = "field.use_bike"
PC_TOOL = "field.tool_done"
PC_FLY = "field.fly_done"
USE_DIG_TELEPORT = "field.use_dig_teleport"
PC_DIG_TELEPORT = "field.dig_teleport_done"
PC_WARP = "field.warp_done"
PC_EDGE = "field.edge_done"
PC_INTERACTION = "field.interaction_started"
PC_WATERFALL = "field.waterfall_done"
PC_AT_TILE = "field.at_tile"
PC_FACING = "field.facing"
PC_SCRIPT_DONE = "field.script_done"
SWAP_PARTY = "field.swap_party"
OPEN_START = "field.open_start"
PC_MENU_OPEN = "field.menu_open"

#: spec-6.B vocabulary tokens of the options (the catalog row ``field.free`` lists the raw MOVE_*
#: verbs; the interface uses semantic options, so these belong to sibling rows of section B)
VERBS = {
    "warp": "ENTER_WARP",
    "edge": "TRAVEL_TO_CONNECTED_MAP",
    "npc": "TALK_TO",
    "sign": "INTERACT_WITH",
    "item": "PICK_UP",
    "tile": "NAVIGATE_TO",
    "face": "FACE",
    "wait": "WAIT_FOR_SCRIPT",
    "obstacle": "INTERACT_WITH",
    "pc": "USE_PC",
    "grass": "WALK_IN_GRASS",
}

_COMPASS = {"N": "north", "S": "south", "W": "west", "E": "east"}

ObjectiveSource = Callable[[str | None], "Objective | ResolvedObjective | None"]


def store_source(store) -> ObjectiveSource:
    """Adapt an ``ObjectiveStore`` to the builder: the resolved active objective whose id
    matches."""

    def source(goal_id: str | None):
        if goal_id is None:
            return None
        current = store.current()
        if current is None or current.objective_id != goal_id:
            return None
        return store.resolved()

    return source


@dataclass
class VisitedMaps:
    """Maps this run has stood in (the builder notes the current one at every build)."""

    maps: set[tuple[int, int]] = field(default_factory=set)

    def note(self, key: tuple[int, int]) -> None:
        self.maps.add(key)

    def __contains__(self, key: object) -> bool:
        return key in self.maps


def _can_battle(member: Any) -> bool:
    """Whether a party member could be sent out: not an egg and with known HP above zero."""
    hp = getattr(member, "hp", None)
    return getattr(member, "is_egg", False) is not True and isinstance(hp, int) and hp > 0


def _training_lead_facts(member: Any, below_goal: set[int]) -> dict[str, bool]:
    """Swap facts for a level objective.

    A below-goal member stays a training target even when it cannot battle (the planner still has
    to heal it), but it is only described as a lead worth bringing forward when it can battle.
    """
    target = member.slot in below_goal
    able = _can_battle(member)
    facts = {"brings_training_target_to_lead": target and 0 not in below_goal and able}
    if target and not able:
        facts["training_target_cannot_battle"] = True
    return facts


class FieldBuilder:
    def __init__(
        self,
        ledger: AttemptLedger | None = None,
        *,
        objectives: ObjectiveSource | None = None,
        graph: MapGraph | None = None,
        visited: VisitedMaps | None = None,
        plans: BoulderPlans | None = None,
        tables=None,
        item_catalog: ItemCatalog | None = None,
        planning_caps: frozenset[str] | None = None,
        field_menu: bool | None = None,
        navigation: NavigationAdapter | None = None,
        world: WorldAdapter | None = None,
        planner: bool = True,
        open_field: bool = False,
    ) -> None:
        #: The whole map is offered and the objective only marks options (see :mod:`.open`).
        self.open_field = open_field
        self.route = Route()
        #: False = core mode (#673): no precomputed planner options, only the core controls.
        self.planner = planner
        env_menu = os.environ.get("POKEGENT_FIELD_MENU")
        self.field_menu = (
            field_menu
            if field_menu is not None
            else env_menu is None or env_menu.lower() in {"1", "true", "yes", "on"}
        )
        self.plans = plans if plans is not None else BoulderPlans()
        self.ledger = ledger if ledger is not None else AttemptLedger()
        self.route.looked_at = self.ledger.looked_at
        self.objectives = objectives
        self.graph = graph
        self.visited = visited if visited is not None else VisitedMaps()
        self.planning_caps = planning_caps
        self.tables = tables
        self.item_options = ItemOptionBuilder(item_catalog) if item_catalog is not None else None
        self.navigation = navigation
        if open_field and navigation is not None:
            navigation.guide = partial(self.route.guide, self)
        self.world = world
        #: Battle-cut warp whose retry is pending the next field.free build (Refs #653/#654).
        self._interrupted_attempt: tuple[str, str | None, int | None] | None = None
        self._approach_retry: tuple[str, str | None] | None = None

    # -- entry -------------------------------------------------------------------------------------

    def build(self, ctx: BuildContext) -> FrameDraft:
        scene_id = ctx.scene.scene_id
        if scene_id == "menu.fly_map":
            return self._fly_map(ctx)
        if scene_id == E.TRAINER_VISION:
            return self._trainer_vision(ctx)
        if scene_id not in (E.FREE, E.DARKNESS):
            return FrameDraft(options=(), state_fingerprint=fingerprint(scene_id))
        # Core controls (#673) are appended whatever the planner produced, so a missing or
        # truncated planner option never leaves a controllable avatar without a legal action.
        if self.open_field:
            draft = self._open(ctx)
        else:
            draft = self._free(ctx) if self.planner else self._core(ctx)
        return controls.with_controls(draft, ctx, start=self.field_menu)

    def _open(self, ctx: BuildContext) -> FrameDraft:
        state = ctx.snapshot.map
        if state is None or state.player is None or state.player.underwater:
            return self._core(ctx)
        self.ledger.settle_obstacle_checks(ctx.snapshot)
        self.visited.note((state.identity.group, state.identity.number))
        return draft_open_field(self, ctx)

    def on_the_way(self, ctx: BuildContext) -> dict[str, Any] | None:
        """What the route was about when this menu opened: which floor, which answer."""
        objective, _resolved = self._objective(ctx)
        goal, route = self.route.told
        if objective is None or goal != (objective.objective_id, objective.revision):
            return None
        kept = {"before_this": route.get("next"), "then": route.get("then")}
        return {key: value for key, value in kept.items() if value} or None

    # -- what the open field is made of (:mod:`.open`) ---------------------------------------------

    def current_objective(
        self, ctx: BuildContext
    ) -> tuple[Objective | None, ResolvedObjective | None]:
        objective, resolved = self._objective(ctx)
        resolved, _sources = resolve_collect_navigation(ctx.snapshot, resolved, self.world)
        return objective, resolved

    def target_options(
        self, ctx: BuildContext, targets, nav: N.Navigator, search: N.Search, signature: str
    ) -> list[Option]:
        state = ctx.snapshot.map
        relaxed = _Relaxed(state)
        return [
            self._option(ctx, state, target, nav, search, relaxed, signature, None, None)
            for target in targets
        ]

    def name_options(self, options: list[Option], snapshot: StateSnapshot) -> list[Option]:
        """Names of people, items, wares and wild Pokémon, read from the ROM."""
        return self._world_options(
            options, self.world.view(snapshot), None, snapshot=snapshot, tables=self.tables
        )

    def travel_options(self, ctx: BuildContext, state: MapState) -> list[Option]:
        return [
            *self._tool_options(ctx, state, None),
            *self._escape_options(state, ctx.snapshot),
        ]

    def route_step_label(self, edge) -> str:
        return self._navigation_step_label(edge)

    def _core(self, ctx: BuildContext) -> FrameDraft:
        """Core mode: the frame identity and map facts, without route search or planner options.

        The decider acts through the core controls alone; nothing here plans a route.
        """
        snap = ctx.snapshot
        state = snap.map
        scene_id = ctx.scene.scene_id
        if state is None or state.player is None:
            diag = self._diagnostic("map_unreadable", "The map could not be read",
                                    Legality.UNKNOWN, "map_unreadable")  # fmt: skip
            return FrameDraft((diag,), fingerprint(scene_id, diag="map_unreadable"))
        p = state.player
        ident = state.identity
        map_key = (ident.group, ident.number)
        self.visited.note(map_key)
        objective, _resolved = self._objective(ctx)
        # Same bounded observation as the planner frame (#827/#673 parity): the map's
        # visible, policy-approved facts. Built from the live map state alone, so core
        # mode never touches route search or loses the distinct observation.
        world_view = self.world.view(snap) if self.world is not None else None
        context: dict[str, Any] = {"map": T.pretty_map_name(ident.name)}
        map_info = map_info_observation(state, p, world_view)
        if map_info:
            context["map_info"] = map_info
        return FrameDraft(
            options=(),
            state_fingerprint=fingerprint(
                scene_id,
                map=list(map_key),
                at=[p.avatar_x, p.avatar_y, p.elevation],
                facing=p.facing,
                goal=[objective.objective_id, objective.revision] if objective else None,
                cap=capability_signature(snap),
                mode="core",
            ),
            context=context,
        )

    def record_action_result(
        self, snapshot: StateSnapshot, frame: DecisionFrame, option_id: str, result: ActionResult,
        *, window: int,
    ) -> None:
        if frame.scene_id not in (E.FREE, E.DARKNESS):
            return
        option = frame.get(option_id)
        if option is None or not option.chooseable or controls.is_control(option):
            return  # core controls are never demoted; the runner's no-progress guard bounds them
        scope = field_failure_scope(snapshot, frame.goal_id, frame.goal_revision)
        if scope is None:
            return
        interrupted = result.interrupted_scene is not None or (
            result.status is ActionStatus.INTERRUPTED
        )
        self.ledger.clear_interrupted_approach(option_id)
        if (
            interrupted
            and isinstance(result.interrupted_scene, str)
            and result.interrupted_scene.startswith("battle.")
            and option.executor_ref == ENTER_WARP
            and option.facts.get("serves_goal") is not False
        ):
            # The next field.free snapshot is the post-battle state.  Recording the retry there
            # (not from this pre-action snapshot) compares against where the game put the player.
            self._interrupted_attempt = (
                option_id, frame.goal_id, frame.goal_revision,
            )
        # A partial walk toward a boulder can report positional progress without moving it.
        # An eventual boulder move changes the observed geometry and retires the evidence.
        approach_only = (
            result.non_positional_progress is False
            and (option.facts.get("obstacle") == "boulder" or option.executor_ref == PUSH_BOULDERS)
        )
        clear = not interrupted and (
            result.status is ActionStatus.APPLIED
            or (result.progressed is True and not approach_only)
        )
        # A field macro generator dropped at a scene handoff writes a bounded cleanup row
        # (notably ``no_warp`` for a battle on the final warp input).  Stage/finalize it against
        # this exact attempt, never the shared option/map/capability key: an interruption discards
        # its own row, while any other terminal outcome (including a timeout) commits it.  Genuine
        # prior failures, their reason and ``total`` are never rewritten here (review of #653/#654).
        state = snapshot.map
        cleanup_finalized = False
        if state is not None:
            cleanup_finalized = self.ledger.finalize_cleanup(
                self.ledger.key(
                    option_id,
                    (state.identity.group, state.identity.number),
                    capability_signature(snapshot),
                ),
                frame.decision_id,
                interrupted=interrupted,
                clear=clear,
            )
        # A dropped generator's completed step is not a success of the option: its timeout or
        # later-tap interruption must leave earlier typed failures in place (review of #653/#654).
        clear_typed = clear and (
            not cleanup_finalized or result.status is ActionStatus.APPLIED
        )
        failed = result.status in (ActionStatus.TIMED_OUT, ActionStatus.UNCERTAIN)
        self.ledger.record_typed_outcome(
            scope, typed_action_key(snapshot, option),
            result.error_code if failed and not interrupted and not clear_typed else None,
            clear=clear_typed, window=window,
        )
        # A terminal APPLIED outcome whose postcondition the executor actually verified (the
        # destination verifier is satisfied: ``verified_outcome is True``) retires the shared
        # option/map/capability failure row.  APPLIED alone is not a landing: the executor
        # returns APPLIED with ``verified_outcome`` unknown when the action ends on a scene
        # handoff (a warp attempt that starts a battle, executor.py postcondition block), so
        # anything less than an affirmative verdict keeps the prior failures and the option
        # stays demotable (Refs #719, review of #887/#888).
        if (
            state is not None
            and not interrupted
            and result.status is ActionStatus.APPLIED
            and result.verified_outcome is True
        ):
            self.ledger.record_success(
                self.ledger.key(
                    option_id,
                    (state.identity.group, state.identity.number),
                    capability_signature(snapshot),
                )
            )

    def _fly_map(self, ctx: BuildContext) -> FrameDraft:
        """Recover a Fly map left open across restart, using only typed RAM evidence."""
        snap = ctx.snapshot
        ui = snap.ui
        current_map = getattr(snap, "map", None)
        current_identity = getattr(current_map, "identity", None)
        current_map_key = (
            (current_identity.group, current_identity.number)
            if current_identity is not None
            else None
        )
        info = getattr(ui, "fly_map", None) if ui is not None else None
        objective, resolved = self._objective(ctx)
        target = getattr(resolved, "target", None)
        target_key = getattr(target, "map_key", None)
        if target_key is None and objective is not None:
            target_key = getattr(getattr(objective, "target", None), "map_key", None)
        can_select = bool(
            info is not None
            and info.input_ready is True
            and info.region in (0, None)
            and isinstance(info.cursor_x, int)
            and isinstance(info.cursor_y, int)
        )
        # A Fly map opened on a Sevii map lists only Sevii towns, so no Kanto table destination
        # is reachable from there (same guard as can_fly_here).
        sevii = current_map_key is not None and fly.in_sevii(*current_map_key)
        options: list[Option] = []
        if can_select and not sevii:
            for destination in fly.visited(snap):
                if current_map_key is not None and destination.map_key == current_map_key:
                    continue
                serves_goal = tuple(destination.map_key) == tuple(target_key or ())
                options.append(
                    Option(
                        id=f"fly:{destination.name}",
                        label=f"Fly to {T.pretty_map_name(destination.name)}",
                        description=(
                            f"Select the visited {T.pretty_map_name(destination.name)} destination "
                            "from the open Fly map; arrival is verified by map RAM."
                        ),
                        legality=Legality.LEGAL,
                        facts={
                            "destination": destination.name,
                            "visited": True,
                            "serves_goal": serves_goal,
                            "route_step": serves_goal,
                            "next_route_step": serves_goal,
                            "target": {"kind": "fly", "dest": list(destination.map_key)},
                        },
                        executor_ref=FLY_MAP_RESUME,
                        executor_args={
                            "mapsec": destination.mapsec,
                            "destination_group": destination.map_key[0],
                            "destination_number": destination.map_key[1],
                            "cell_x": destination.cell[0],
                            "cell_y": destination.cell[1],
                        },
                        risk=Risk.NORMAL,
                        postcondition_ref=PC_FLY,
                        verb="FLY_TO",
                        expected_postcondition=(
                            f"Arrive at {T.pretty_map_name(destination.name)}."
                        ),
                    )
                )
        # The region map builds asynchronously: Task_FlyMap states 0..3 draw the map and wait
        # for the palette fade, state 4 is the first that reads buttons.  A frame served during
        # the build has no RAM-verified cursor yet (can_select False), so no destination may be
        # guessed -- but offering only Cancel would force the player to close a map that was
        # about to become usable.  Give the model a bounded wait; once the cursor is verified
        # the fingerprint changes and the next decision frame carries the destination list.
        if not can_select:
            options.insert(
                0,
                Option(
                    id="wait_fly_ready",
                    label="Wait for the Fly map to become ready",
                    description=(
                        "The Fly map is still drawing/animating (cursor not RAM-verified yet). "
                        "Wait a moment; destinations appear once the cursor is input-ready."
                    ),
                    legality=Legality.LEGAL,
                    facts={"effect": "wait for fly map input state", "target": {"kind": "wait"}},
                    executor_ref=FLY_MAP_WAIT,
                    risk=Risk.LOW,
                    postcondition_ref=PC_FLY_MAP_WAIT,
                    verb="WAIT",
                    expected_postcondition="The Fly map cursor is RAM-verified as input-ready.",
                ),
            )
        options.append(
            Option(
                id="cancel",
                label="Cancel",
                description="Close the open Fly map and return to field control; RAM verifies field.free.",  # noqa: E501
                legality=Legality.LEGAL,
                facts={"effect": "return to field", "target": {"kind": "cancel"}, "escape": True},
                executor_ref=FLY_MAP_CANCEL,
                risk=Risk.LOW,
                postcondition_ref=PC_FLY_MAP_CANCEL,
                verb="CANCEL",
                expected_postcondition="Return to field.free.",
            )
        )
        return FrameDraft(
            options=tuple(options),
            state_fingerprint=fingerprint(
                "menu.fly_map",
                cursor=(getattr(info, "cursor_x", None), getattr(info, "cursor_y", None)),
                visited=[d.map_key for d in fly.visited(snap)],
                can_select=can_select,
                objective=target_key,
            ),
            context={"situation": "The Fly region map was open when the run resumed."},
        )

    # -- field.trainer_vision: a deterministic wait ------------------------------------------------

    def _trainer_vision(self, ctx: BuildContext) -> FrameDraft:
        wait = Option(
            id="wait_script",
            label="Wait while the trainer approaches",
            description="A trainer has spotted you and the scene is playing out. Nothing to do.",
            legality=Legality.LEGAL,
            executor_ref=WAIT_SCRIPT,
            risk=Risk.LOW,
            postcondition_ref=PC_SCRIPT_DONE,
            verb=VERBS["wait"],
        )
        p = ctx.snapshot.player
        return FrameDraft(
            options=(wait,),
            state_fingerprint=fingerprint(
                ctx.scene.scene_id, map=[p.map_group, p.map_num] if p else None
            ),
            context={"situation": "A trainer saw you; the encounter is starting."},
        )

    # -- field.free --------------------------------------------------------------------------------

    def _free(self, ctx: BuildContext) -> FrameDraft:
        snap = ctx.snapshot
        state = snap.map
        scene_id = ctx.scene.scene_id
        scope = field_failure_scope(snap, ctx.goal_id, ctx.goal_revision)
        if scope is not None:
            self.ledger.observe_field_scope(scope)
        request, self._interrupted_attempt = self._interrupted_attempt, None
        if request is not None:
            self.ledger.note_interrupted_approach(
                request[0], snap, request[1], request[2]
            )
        self._approach_retry = self.ledger.take_interrupted_approach(
            snap, ctx.goal_id, ctx.goal_revision
        )
        if state is None or state.player is None:
            diag = self._diagnostic("map_unreadable", "The map could not be read",
                                    Legality.UNKNOWN, "map_unreadable")  # fmt: skip
            return FrameDraft((diag,), fingerprint(scene_id, diag="map_unreadable"))
        # The battle family owns Snorlax like any other wild battle.  Its first subsequent
        # field.free snapshot is therefore the safe point to confirm the post-battle script's
        # durable flag/object state before route planning resumes.
        self.ledger.settle_obstacle_checks(snap)
        p = state.player
        ident = state.identity
        map_key = (ident.group, ident.number)
        self.visited.note(map_key)
        if p.underwater:  # surfing is supported by surf/ (A4)
            diag = self._diagnostic(
                "mounted_underwater", "Moving while underwater is not supported",
                Legality.UNSUPPORTED, "mode_underwater",
            )  # fmt: skip
            return FrameDraft(
                (diag,), fingerprint(scene_id, map=list(map_key), diag="underwater"),
                context={"map": T.pretty_map_name(ident.name)},
            )  # fmt: skip

        objective, resolved = self._objective(ctx)
        resolved, collect_sources = resolve_collect_navigation(snap, resolved, self.world)
        resolved = resolve_shop_navigation(snap, resolved, self.world)
        resolved = self._avoid_failed_fly(ctx, resolved)
        nav = N.Navigator(state)
        search = nav.search()
        signature = capability_signature(snap)
        tiles = self._objective_tiles(resolved, map_key)
        # Only the objective's own DESTINATION tile may be walked onto when it is a step
        # warp (the Lorelei cave door, tile (4,1)); forward-walk / corridor-frontier
        # pass-through tiles never are standing places, so they must not surface as step
        # tiles (route decider #132 regression).  ``_objective_tiles`` returns exactly the
        # active objective's target tile, so that set is the warp-step set.
        warp_step_tiles = frozenset(self._objective_tiles(resolved, map_key))
        local_search = None
        local_tiles = ()
        if ctx.goal_id is None:
            local_search = nav.search(ordinary_land=True)
            local_tiles = self._no_objective_local_tiles(ctx, state, nav, local_search)
            tiles = tuple(dict.fromkeys((*tiles, *local_tiles)))
        navigation_result = None
        if self.navigation is not None:
            from pokegent.navigation.planner import OBJECTIVE_FRAME_PLAN_BUDGET

            navigation_result = self.navigation.plan_result(
                snap, resolved, objective_budget=OBJECTIVE_FRAME_PLAN_BUDGET
            )
            navigation_plan = navigation_result.plan
        else:
            navigation_plan = None
        # A reach/map-arrival objective whose target lies on ANOTHER map crosses the current
        # map on foot first.  ``_objective_tiles`` returns () for an off-map target, so in a
        # city/interior there would be NO walk option at all -- only border edges and building
        # warps -- and the agent would seam-ping instead of crossing the city toward the goal
        # (issue #56, live-0030: Cerulean -> Route 5).  Emit intra-map walk-forward tiles from
        # the plan's walk edges on the current map so the map can actually be crossed.
        # A same-map point behind a script switch is not locally reachable yet. Preserve
        # that target and expose only the existing walk prefix up to the first interaction.
        needs_toggle_approach = bool(
            tiles
            and navigation_plan is not None
            and navigation_plan.reachable
            and navigation_plan.target.map_key == map_key
            and next(
                (edge.kind for edge in navigation_plan.route
                 if edge.kind not in ("walk", "bike", "ledge", "forced")),
                None,
            ) == "toggle"
            and all(T.plan_target(nav, search, T.tile_target(state, x, y)) is None
                    for x, y in tiles)
        )
        nav_tiles = ()
        if navigation_plan is not None and (not tiles or needs_toggle_approach):
            nav_tiles = self._in_map_forward_walk_tiles(
                navigation_plan, map_key, resolved
            )
            if nav_tiles:
                if self._walk_prefix_ends_at_step_warp(navigation_plan, map_key):
                    # A corridor that ends at a door warp: keep the stepped walk tiles (bounded
                    # by _in_map_forward_walk_tiles) so the player approaches the door from its
                    # adjacent tile and the step warp fires from there.  Issue #576.
                    tiles = tuple(dict.fromkeys((*tiles, *nav_tiles)))
                else:
                    far = nav_tiles[-1]
                    nav_tiles = (far,) if T.plan_target(
                        nav, search, T.tile_target(state, *far)
                    ) is not None else nav_tiles[:1]
                    tiles = tuple(dict.fromkeys((*tiles, *nav_tiles)))
        objective_target = (
            None if resolved is None else resolved.navigation_target or resolved.target
        )
        route_map = (
            navigation_plan.target.map_key
            if navigation_plan is not None
            else objective_target.map_key
            if objective_target is not None
            else None
        )
        required_npc = (
            navigation_plan.target.local_id
            if navigation_plan is not None and navigation_plan.target.local_id is not None
            else objective_target.npc
            if objective_target is not None and objective_target.npc is not None
            else getattr(getattr(resolved, "target", None), "npc", None)
            if resolved is not None
            else None
        )
        world_view = self.world.view(snap) if self.world is not None else None
        shop_target_clerk = None
        if (
            world_view is not None
            and resolved is not None
            and resolved.objective.kind == "shop"
            and resolved.target.map_key == map_key
        ):
            shop_target_clerk = _shop_clerk_local_id(state, world_view, resolved.target.item)
        if (
            required_npc is None
            and resolved is not None
            and resolved.objective.kind == "shop"
            and resolved.target.map_key == map_key
        ):
            # Keep a ROM-declared clerk in the target set even when its live object slot is
            # outside the current camera window.  WorldAdapter then proves the mart from the
            # clerk script and the objective ranking can protect this direct interaction.
            required_npc = shop_target_clerk
        tiles = tuple(dict.fromkeys((*tiles, *movement_tiles(state, nav))))
        # tile from ``_objective_tiles`` (target is a different map) or
        # ``_in_map_forward_walk_tiles`` (no reachable route prefix), and goal-less exploration
        # is gated on ``goal_id``.  A controllable ground NPC on ordinary floor would otherwise
        # be offered nothing and stall as a dead frame (the Icefall Cave 1F ice-field interior
        # class).  Recover ordinary local walking for a genuinely resolved objective; the
        # exercise still runs the same ordinary-land search, which refuses forced/ice/ledge
        # intermediates, so the far-tile-through-forced safety and the ledge one-push reach
        # rules are untouched.  An unresolved/withdrawn goal id (``resolved`` is None) still
        # stays movement-less.
        if resolved is not None and resolved.objective.kind != "hold" and not tiles:
            fallback = nav.search(ordinary_land=True)
            tiles = self._no_objective_local_tiles(
                ctx, state, nav, fallback, with_goal=True
            )
        # A same-map collect/talk objective whose target tile the planner cannot reach
        # (sealed floor: ``blocked_route`` is a self-map dead end) must still offer the
        # adjacent walk tiles.  ``_objective_tiles`` keeps the target tile, so the
        # ``not tiles`` goal-less fallback above never fires; but that tile is UNAVAILABLE,
        # so ``enumerate_targets`` cannot plan to it and emits NO walk/move option at all
        # (live Mt Ember Ruby Path B5F, collect item 373 at tile (7,7) left the player
        # trapped).  Recover the ordinary adjacent walk tiles toward the sealed target.
        if (
            resolved is not None
            and resolved.objective.kind in {"collect", "talk"}
            and tiles
            and not any(
                T.plan_target(nav, search, T.tile_target(state, x, y)) is not None
                for x, y in tiles
            )
        ):
            local_walk = self._no_objective_local_tiles(
                ctx, state, nav, nav.search(ordinary_land=True), with_goal=True
            )
            if local_walk:
                tiles = tuple(dict.fromkeys((*tiles, *local_walk)))
        obj_required_npc = required_npc if route_map == map_key else None
        # A ROM-proven collect source can be a floor NPC gift whose hide flag is set
        # (status "locked") but which is still claimable in place: 83feeda keeps its
        # stand tile precisely because spawned_by is None (it is not a spawner refill).
        # Surface the talk option for exactly those validated collect NPCs on this map
        # without loosening the generic hidden-flag refusal for fight/unknown targets.
        claimable_collect_npcs = frozenset(
            source.object_id
            for source in collect_sources
            if source.map_key == map_key
            and getattr(source, "kind", None) == "npc"
            and source.status == "locked"
            and getattr(source, "spawned_by", None) is None
        )
        targets = T.enumerate_targets(
            state,
            nav,
            tiles=tiles,
            warp_step_tiles=warp_step_tiles,
            required_npc=obj_required_npc,
            exempt_required_npc_hidden=(
                objective is not None and objective.kind != "talk"
            ),
            claimable_collect_npcs=claimable_collect_npcs,
            surf_capable=surf_capability(snap).available,
            training=(
                objective is not None
                and (
                    objective.kind == "train"
                    or (
                        resolved is not None
                        and objective.kind in {"collect", "dex"}
                        and map_key in resolved.navigation_map_keys
                        and bool({"land", "water"} & dict(resolved.navigation_map_methods).get(
                            map_key, frozenset(),
                        ))
                    )
                )
                and (
                    resolved is None
                    or resolved.target.map_key is None
                    or resolved.target.map_key == map_key
                )
            ),
        )
        shop_objective_reason: str | None = None
        if (
            world_view is not None
            and resolved is not None
            and resolved.objective.kind == "shop"
            and resolved.target.map_key == map_key
        ):
            shop_objective_reason = _shop_objective_reason(
                world_view, resolved, ident, self.world
            )
        pokemon_gift_sources = (
            self.world.pokemon_gift_sources(snap, None, include_used=True)
            if self.world is not None
            and any(hasattr(source, "species") for source in collect_sources)
            else ()
        )
        relaxed = _Relaxed(state)

        options: list[Option] = []
        if self.field_menu and len(snap.party) > 1:
            lead = next((mon for mon in snap.party if mon.slot == 0), None)
            lead_name = _party_species_name(lead, self.tables) if lead else "the current lead"
            below_goal = {t["slot"] for t in _training_targets(ctx)}
            for member in snap.party:
                if member.slot == 0:
                    continue
                target_name = _party_species_name(member, self.tables)
                target_slot = member.slot + 1
                options.append(
                    Option(
                        id=f"swap:{member.personality:08x}",
                        label=(
                            f"Swap {lead_name} (slot 1) with "
                            f"{target_name} (slot {target_slot})"
                        ),
                        description=(
                            f"Swap the party order of {lead_name} (slot 1) and "
                            f"{target_name} (slot {target_slot}); "
                            "the resulting order is verified from party RAM."
                        ),
                        legality=Legality.LEGAL,
                        facts={
                            "party_order": True,
                            "party_slot": member.slot,
                            "personality": member.personality,
                            **(
                                _training_lead_facts(member, below_goal)
                                if ctx.objective_levels
                                else {}
                            ),
                        },
                        executor_ref=SWAP_PARTY,
                        executor_args={"target_personality": member.personality},
                        postcondition_ref="start_party.expected",
                        action_contract=ActionContract(
                            cursor_key=f"party:{member.personality:08x}",
                            expected=(ExpectedState(kind="party_order_changed"),),
                        ),
                        verb="SWAP_WITH",
                        risk=Risk.LOW,
                    )
                )
        if self.field_menu and _start_menu_openable(ctx, snap):
            options.append(
                Option(
                    id="open_start",
                    label="Open START menu",
                    description=(
                        "Press START once from the overworld and stop at the input-ready "
                        "START menu; the next decision chooses an existing menu action."
                    ),
                    legality=Legality.LEGAL,
                    facts={"menu_open": True},
                    executor_ref=OPEN_START,
                    postcondition_ref=PC_MENU_OPEN,
                    verb="OPEN_MENU",
                    risk=Risk.LOW,
                )
            )
        if (
            scene_id == E.DARKNESS
            and state.flash_level
            and field_capability(snap, "flash").available
        ):
            capability = field_capability(snap, "flash")
            carrier = next(
                mon
                for mon in snap.party
                if any(move.move_id == capability.move_id for move in mon.moves)
            )
            options.append(
                Option(
                    id="use_flash",
                    label="Use Flash to light the cave",
                    description=(
                        "Use Flash to illuminate this dark cave; walking remains available "
                        "without it."
                    ),
                    legality=Legality.LEGAL,
                    facts={
                        "field_action": "flash",
                        "move_id": capability.move_id,
                        "party_slot": carrier.slot,
                        "flash_level": state.flash_level,
                        "optional": True,
                    },
                    executor_ref=USE_FLASH,
                    executor_args={"party_slot": carrier.slot, "move_id": capability.move_id},
                    postcondition_ref="field.flash_done",
                    verb="USE_FLASH",
                )
            )
        for target in targets:
            target_search = (
                local_search if target.kind == "tile" and target.at in local_tiles else search
            )
            option = self._option(ctx, state, target, nav, target_search, relaxed,
                                  signature, objective, resolved)  # fmt: skip
            if target.kind in ("npc", "item", "obstacle") and claimable_collect_npcs:
                # Carry the builder-proven claimable collect NPC set onto the option facts
                # so the executor's _find can re-resolve the same hidden gem-giver at run
                # time (macros._claimable_from).  Without this the option surfaces but the
                # executor drops it again via the generic set-hidden refusal (target_gone,
                # inputs:0).  Only ever lists provably-claimable local_ids.
                local_id = target.info.get("local_id")
                if local_id in claimable_collect_npcs:
                    claimable = {"claimable_collect_npcs": sorted(claimable_collect_npcs)}
                    option = option.model_copy(
                        update={"facts": FrozenDict({**option.facts, **claimable})}
                    )
            if target.kind == "tile" and target.at in local_tiles:
                option = option.model_copy(update={
                    "executor_args": FrozenDict({**option.executor_args, "ordinary_land": True}),
                })
            options.append(option)
        # The Ruby - B5F pedestal collect: a hide-flag-hidden gem-giver (item 373, local_id 1,
        # status=locked, spawned_by None) is absent from the live object list, so object_targets
        # can never emit a ``talk`` for it and the frame leaves only warp/walk/sign tiles.  Once
        # the player is already standing on the gem trigger tile the only legal way to collect it
        # is an in-place claim (press A on the pedestal).  Emit it here, gated on the ROM-proven
        # claimable set so the generic hidden-flag refusal is never loosened for non-claimables.
        options += self._claim_collect_options(
            state, resolved, collect_sources, claimable_collect_npcs
        )
        # The Ruin Valley braille door is not an object: the ROM checks the party-menu Cut
        # move at a fixed tile/facing, so it is one map-specific offer.
        door_option = cut_door.offer(snap, state, nav, search)
        if door_option is not None:
            options.append(door_option)
        cut_gate = cut_door.gate_closed(snap, state) and cut_door.serves_objective(
            resolved or objective
        )
        cut_step = door_option if cut_gate else None
        needs_cut = cut_gate and (
            not field_capability(snap, "cut").available or cut_door.carrier_slot(snap) is None
        )
        if needs_cut:
            menu_openable = (
                _start_menu_openable(ctx, snap)
                and snap.ui.script.running is False
                and snap.ui.field.forced_movement is False
            )
            cut_step = cut_door.carrier_offer(
                snap, self.tables, menu_openable=menu_openable,
                teaching_allowed="tm" not in (*ctx.forbid, *objective.forbid),
            )
            if cut_step.chooseable or _cut_approach_legal(nav, search):
                options.append(cut_step)
        elif cut_gate and not needs_cut and door_option is None:
            # The gate is a closed reachable forward goal and Cut is genuinely available, but
            # cut_door.offer() gave no full route to the door tile (a ``route search truncated
            # to keep the frontier reserve`` frame withholds the deep goal-warp). Still hand the
            # child a concrete forward step toward Dotted Hole: a short bounded walk that cannot
            # frame-limit like a far one-shot warp (live-0681). walk_toward's own fail-closed
            # guards keep this additive and never redundant with carrier_offer above. Scoped to
            # the Dotted Hole approach so a random closed Cut gate elsewhere is not misled.
            if resolved is not None and resolved.target.map_key == DOTTED_HOLE_MAP:
                door_walk = cut_door.walk_toward(snap, state, nav, search)
                if door_walk is not None:
                    options.append(door_walk)
        # Icefall Cave 1F thin ice has no ROM warp row: the map-specific fall option
        # cracks the tile twice (or steps once onto a live cracked tile) to drop to B1F.
        options += thin_ice.offer(snap, state, nav, search)
        options += self._coord_trigger_options(
            ctx, state, nav, search, signature, objective, resolved, navigation_plan
        )
        # The closed Cut gate never proves an unrelated boulder or exit irrelevant: keep the
        # normal boulder plans so a separate Strength puzzle can still be solved, and let the
        # scoped repeated-failure ledger below retire only options that demonstrably failed.
        options += boulder_options(
            self.plans, snapshot=snap, state=state, options=options,
            objective=resolved or objective, graph=self.graph,
        )  # fmt: skip
        options += self._face_options(state)
        options += surf_options(snap, state, nav, search, ledger=self.ledger, signature=signature,
                                objective=objective, resolved=resolved, graph=self.graph, tiles=tiles,  # noqa: E501
                                caps=self._planning_caps(snap))  # fmt: skip
        options += self._tool_options(ctx, state, resolved, navigation_plan)
        options += self._escape_options(state, snap)
        field_items = (
            self.item_options.build(snap, context="field") if self.item_options is not None else []
        )
        options += [
            option
            for option in field_items
            if option.chooseable and option.facts.get("field_action") is not None
        ]
        teach_options = [
            option
            for option in field_items
            if "teach_move" in option.facts.get("effect_classes", ())
            and not (needs_cut and option.facts.get("item_id") == I.ITEM_HM01_CUT)
        ]
        teach_options = _mark_teach_options_serving_objective(
            teach_options, resolved or objective, snap
        )
        options += teach_options
        if self.item_options is not None:
            item_options = [
                option
                for option in field_items
                if "teach_move" not in option.facts.get("effect_classes", ())
                and option.facts.get("field_action") is None
            ]
            if objective is not None:
                item_options = self._authorized_item_options(item_options, objective)
            else:
                item_options = [option for option in item_options if option.chooseable]
            options += item_options
        elif self._menu_allowed(resolved):  # legacy tables path
            if objective is not None:
                options += fieldmenu.item_options(
                    snap, allow_heal=objective.kind == "heal", tables=self.tables
                )
        options += bike.options(snap, state, resolved)
        # Mansion statues are field interactions, not an exclusive scene.  Import lazily because
        # the special module's executor uses field navigation helpers at module import time.
        from pokegent.actions.special.mansion import statues_on_map
        from pokegent.actions.special.switch_puzzle import MansionBuilder

        if statues_on_map(state):
            options += list(
                MansionBuilder().build(BuildContext(snapshot=snap, scene=ctx.scene)).options
            )
        # Route annotation can add an executor to an ordinary route diagnostic. Hold these
        # diagnostics out of that pass so no route can reoffer a blocked action.
        blocked: list[Option] = []
        built = self._dedupe_options(options)
        options = []
        for option in built:
            code = self.ledger.repeated_failure(typed_action_key(snap, option))
            if code is not None and not self._is_interrupted_approach_retry(option.id):
                hint = f"The action failed twice for the same target and approach ({code.value})."
                blocked.append(_unavailable_action(
                    option, "repeated_failure", hint, history_hint=hint, error_code=code.value
                ))
            elif (
                option.facts.get("reason") in ("unsolvable", "search_bound")
                and option.id.startswith("boulder_plan:")
            ):
                blocked.append(option)
            else:
                options.append(option)
        lineage = {option.id: option for option in (*options, *blocked)}
        if self.navigation is not None:
            options, navigation_plan = self.navigation.annotate(
                options, snap, resolved, plan=navigation_plan
            )
        if nav_tiles and navigation_plan is not None and navigation_plan.reachable:
            forward_id = f"tile:{nav_tiles[0][0]}:{nav_tiles[0][1]}"
            forward = next((o for o in options if o.id == forward_id and o.chooseable
                and o.facts.get("selection_reason") != "repeated_failure"), None)
            if forward is not None:
                # Annotation relates transitions, so mark the executable walking prefix here.
                marked = []
                for option in options:
                    facts = dict(option.facts)
                    if option.id == forward_id:
                        facts.update(route_step=True, next_route_step=True, on_route=True,
                                     serves_goal=True, route_relation="next route step")
                    elif facts.get("route_step"):
                        facts.pop("route_step", None)
                        facts.pop("next_route_step", None)
                        facts["route_relation"] = "on route"
                    marked.append(option.model_copy(update={"facts": facts}))
                options = marked
        if world_view is not None:
            enriched = self._world_options(
                options,
                world_view,
                objective,
                resolved=resolved,
                snapshot=snap,
                pokemon_gift_sources=pokemon_gift_sources,
                tables=self.tables,
            )
            enriched = self._world_route_opportunity(enriched)
            options = enriched
            # World facts (story gates, gifts, trainers, healing, and PC gaps) are added
            # after navigation annotation. Re-run the generic composer over those enriched
            # legal options so the initial navigation pass cannot hide every alternative
            # before it receives its relevance facts.
        if objective is not None and objective.kind == "heal" and objective.target.map is None:
            options = [
                option.model_copy(
                    update={"facts": {**dict(option.facts), "objective_no_route": True}}
                )
                for option in options
            ]
        options = self._filter_closed_navigation_warps(options, snap, navigation_plan)
        options = self._filter_map_only_arrived_exits(options, navigation_plan)
        options = self._filter_alternating_exits(options, ctx.recent_failed)
        # A mounted player whose framed choices no longer include any walk/warp/surf (the
        # objective just completed, or every shore tile is blocked) must still be able to get
        # off the Bicycle: Surf options return nothing while biking (live Four Island deadlock).
        options = bike.ensure_dismount_fallback(options, snap, state)
        options = self._pin_interrupted_approach(options)
        if navigation_result is not None and navigation_result.unknown_reason is not None:
            options.append(
                self._diagnostic(
                    "route_budget",
                    "Objective route search budget exhausted",
                    Legality.UNAVAILABLE,
                    navigation_result.unknown_reason,
                )
            )
        options += blocked
        if cut_gate:
            # The navigation graph can see the warp row before the door's script opens it.
            options = [
                _unavailable_action(o, "cut_door_closed", "The braille door is closed.",
                                    serves_goal=False, route_step=False, next_route_step=False)
                if o.facts.get("target", {}).get("kind") == "warp"
                and tuple(o.facts["target"].get("dest") or ()) == cut_door.DOTTED_HOLE_MAP else o
                for o in options
            ]
            if cut_step is not None and any(o.id == cut_step.id and o.chooseable for o in options):
                for index, option in enumerate(options):
                    facts = dict(option.facts)
                    if option.id == cut_step.id:
                        facts.update(serves_goal=True, route_step=True, next_route_step=True,
                                     on_route=True, route_relation="next route step")
                    elif facts.get("next_route_step") or facts.get("route_step"):
                        facts.update(route_step=False, next_route_step=False,
                                     route_relation="on route")
                    else:
                        continue
                    options[index] = option.model_copy(update={"facts": facts})
        chooseable = [o for o in options if o.chooseable]
        chooseable.sort(key=lambda option: _objective_order_key(option, objective))
        diagnostics = [o for o in options if not o.chooseable]
        ordered = tuple(chooseable) + tuple(diagnostics)

        context: dict[str, Any] = {
            "map": T.pretty_map_name(ident.name),
            "facing": _COMPASS.get(p.facing or "", "unknown"),
        }
        map_info = map_info_observation(state, p, world_view)
        if map_info:
            context["map_info"] = map_info
        if collect_sources:
            context["collect_sources"] = [
                {
                    "map": source.map_name,
                    "object_id": source.object_id,
                    "kind": getattr(source, "kind", "npc"),
                    "status": source.status,
                    "spawned_by": getattr(source, "spawned_by", None),
                    **(
                        {
                            "species": source.species,
                            "level": source.level,
                            "gate_flags": list(source.gate_flags),
                            "gate_unset_flags": list(source.gate_unset_flags),
                            "gate_items": list(source.gate_items),
                            "gate_money": source.gate_money,
                            "gate_coins": source.gate_coins,
                            "gate_unknown": source.gate_unknown,
                            "gates": list(source.gates),
                        }
                        if hasattr(source, "species")
                        else {}
                    ),
                }
                for source in collect_sources
            ]
        if resolved is not None and resolved.navigation_reason is not None:
            context["blocked_route"] = resolved.navigation_reason
        if self._approach_retry is not None and self._approach_retry[1] is not None:
            context["interrupted_approach"] = {
                "option_id": self._approach_retry[0],
                "reason": self._approach_retry[1],
            }
        if p.biking:
            context["mode"] = "biking: mounted; walking macros verify each tile"
        elif p.surfing:
            context["mode"] = "surfing: on the water, land is reached by stepping ashore"
        exits = [
            option
            for option in options
            if option.facts.get("target", {}).get("kind") in ("warp", "edge")
        ]
        if exits and all(option.legality is Legality.UNAVAILABLE for option in exits):
            context["sealed"] = True
            context["no_reachable_exit"] = True
        if objective is not None:
            context["objective"] = objective.summary()
            unreachable_tile = _unreachable_objective_tile(resolved, options, map_key)
            if unreachable_tile is not None:
                context["objective_unreachable"] = unreachable_tile
        else:
            context["objective"] = (
                "none set: choose by the facts of each option, or set one with"
                " pokejev_set_objective; missing dex targets are listed in dex_targets"
            )
        if shop_objective_reason:
            context["objective_unmet_reason"] = shop_objective_reason.removeprefix(
                "unmet: "
            ).strip()
        if resolved is not None and tuple(resolved.target.map_key or ()) == map_key:
            unmet = [probe for probe in resolved.probes if not self._probe_satisfied(probe, snap)]
            if unmet:
                context["unmet_success_probes"] = [self._probe_text(probe) for probe in unmet]
        if world_view is not None:
            if world_view.marts:
                context["shops"] = _shop_clerk_context(world_view)
            context["pokedex"] = {
                "seen": world_view.dex.seen_count,
                "caught": world_view.dex.caught_count,
                "unseen_species_here": [row.name for row in world_view.dex.new_species],
            }
            if world_view.dex.oak_next_count is not None:
                context["pokedex"]["oak_next_evaluation"] = {
                    "caught": world_view.dex.oak_next_count,
                    "reward": world_view.dex.oak_next_reward,
                }
            dex_rows = _dex_targets_for_context(
                objective, snap, self.world, self.tables
            )
            if dex_rows:
                context["dex_targets"] = dex_rows
            if world_view.party_need:
                context["team_needs"] = list(world_view.party_need)
            exp_share = _exp_share_context(snap, self.tables)
            if exp_share:
                context["exp_share"] = exp_share
            if not snap.party:
                context["early_game_guidance"] = (
                    "You have no Pokémon yet: pick a starter at Professor Oak's lab table."
                )
            elif world_view.party_facts:
                context["starter_in_party"] = [
                    {
                        "name": member.name,
                        "species": member.species,
                        "level": member.level,
                        "moves": list(member.moves),
                    }
                    for member in world_view.party_facts
                ]
        readiness = league_readiness(snap, ident.name, ctx.objective_levels, self.tables)
        if readiness:
            context["league_readiness"] = readiness
        if advice := heal_advice(snap, self.tables):
            context["heal_advice"] = advice
        if ident.identity_verified and ident.name and "_PokemonCenter_" in ident.name:
            context["team_review"] = team_review(ctx, self.tables)
        failed = [
            f"a field action ({r['error_code']})"
            for r in ctx.recent_failed
            if str(r.get("scene_id", "")).startswith("field.")
        ]
        if failed:
            context["recent_failures"] = failed[-3:]
        bounced = max((int(o.facts.get("edge_bounced", 0)) for o in options), default=0)
        if bounced:
            context["navigation_warning"] = (
                "A repeated edge is not getting closer to the objective; choose the route marked "
                "as serving the objective when available."
            )
        route_needs = sorted(
            {need for option in options for need in option.facts.get("route_needs", ())}
        )
        route_blocked_fact = next(
            (
                option.facts.get("route_blocked")
                for option in options
                if isinstance(option.facts.get("route_blocked"), str)
            ),
            None,
        )
        if route_blocked_fact:
            context["blocked_route"] = route_blocked_fact
        serving = [
            option.facts.get("destination")
            for option in options
            if option.facts.get("serves_goal") and option.facts.get("destination")
        ]
        if route_needs and not route_blocked_fact:
            context["blocked_route"] = (
                "Blocked by "
                + " and ".join(route_blockers(route_needs))
                + "; route via "
                + (
                    ", ".join(dict.fromkeys(serving))
                    if serving
                    else "an unavailable gated transition"
                )
                + "."
            )
        navigation_block = (
            self.navigation.blocked_route(navigation_plan, snapshot=snap)
            if navigation_plan is not None and self.navigation is not None
            else None
        )
        if navigation_block is not None:
            context["blocked_route"] = navigation_block
        if navigation_plan is not None and navigation_plan.unmet and self.navigation is not None:
            context["blocked_route"] = navigation_block or (
                "blocked: needs " + " and ".join(route_blockers(navigation_plan.unmet))
            )
        if navigation_plan is not None and navigation_plan.cost is None and resolved is not None:
            context["blocked_route"] = navigation_block or "blocked: " + (
                "needs " + " and ".join(route_blockers(navigation_plan.unmet))
                if navigation_plan.unmet
                else (
                    navigation_plan.blocked_route_fact
                    or f"no verified route to {T.pretty_map_name(navigation_plan.target.map_key)}"
                )
            )
        if resolved is not None and resolved.navigation_reason is not None:
            context["blocked_route"] = resolved.navigation_reason
        if navigation_plan is not None and navigation_plan.reachable:
            first_nonwalk = next(
                (
                    edge
                    for edge in navigation_plan.route
                    if edge.kind not in {"walk", "bike", "forced", "ledge"}
                ),
                None,
            )
            if first_nonwalk is not None and not any(
                option.facts.get("route_step") is True for option in options
            ):
                at = first_nonwalk.target_dict().get("at")
                if first_nonwalk.kind == "gate" and isinstance(at, (tuple, list)):
                    map_state = (
                        self.navigation.graph.state(first_nonwalk.source.map_key)
                        if self.navigation is not None
                        else None
                    )
                    map_name = (
                        map_state.identity.name
                        if map_state is not None
                        else str(first_nonwalk.source.map_key)
                    )
                    context["blocked_route"] = (
                        f"next planned step: gate at ({at[0]},{at[1]}) on "
                        f"{T.pretty_map_name(map_name)}, "
                        "no option executes it"
                    )
            route_maps = []
            for edge in navigation_plan.route:
                state = (
                    self.navigation.graph.state(edge.destination.map_key)
                    if self.navigation
                    else None
                )
                name = T.pretty_map_name(state.identity.name) if state is not None else None
                if name and (not route_maps or route_maps[-1] != name):
                    route_maps.append(name)
            context["navigation"] = {
                "cost": navigation_plan.cost,
                "route": [self._navigation_step_label(edge) for edge in navigation_plan.route[:32]],
                "maps": route_maps[:6],
                "unmet": list(navigation_plan.unmet),
            }
        if objective is not None and objective.kind == "heal" and objective.target.map is None:
            no_route = "active heal objective has no route because no target map was given"
            prior = context.get("blocked_route")
            context["blocked_route"] = f"{prior}; {no_route}" if prior else no_route
        if needs_cut and cut_step is not None and not cut_step.chooseable:
            context["blocked_route"] = cut_step.description

        fp = fingerprint(
            scene_id,
            map=list(map_key),
            at=[p.avatar_x, p.avatar_y, p.elevation],
            facing=p.facing,
            options=_fingerprint_options(chooseable),
            goal=[objective.objective_id, objective.revision] if objective else None,
            cap=signature,
            world=(
                [[item.source, item.ref, item.item_id, item.collected] for item in world_view.items]
                if world_view is not None
                else None
            ),
        )
        visible_ids = {option.id for option in chooseable}
        filtered = tuple(
            lineage[option.id].model_copy(
                update={
                    "facts": {
                        **dict(lineage[option.id].facts),
                        **dict(option.facts),
                        "focus_filtered": option.facts["selection_reason"],
                    }
                }
            )
            for option in options
            if (
                option.facts.get("selection_suppressed")
                or (not option.chooseable and option.facts.get("selection_reason"))
            )
            and option.id not in visible_ids
            and option.facts.get("selection_reason")
            and lineage[option.id].chooseable
        )
        # Navigation is foundational, not an ordinary alternative: every legal warp/edge must
        # remain directly selectable even when the objective focus filtered other interactions.
        # The later pipeline pass caps the non-transition alternatives; keeping transitions here
        # also preserves the direct builder/ROM corpus contract.
        hidden_transitions = tuple(
            option
            for option in filtered
            if isinstance(option.facts.get("target"), dict)
            and option.facts["target"].get("kind")
            in {"warp", "edge", "ladder", "elevator", "door", "stairs"}
            and option.facts.get("selection_reason") != "alternating_without_progress"
            and option.facts.get("selection_reason") != "closed"
            and option.facts.get("selection_reason") != "arrived_map_only"
        )
        if hidden_transitions:
            promoted_ids = {option.id for option in hidden_transitions}
            ordered = tuple((*ordered, *hidden_transitions))
            filtered = tuple(option for option in filtered if option.id not in promoted_ids)
        return FrameDraft(
            options=ordered,
            state_fingerprint=fp,
            context=context,
            deadline_ms=3000,
            all_options=filtered,
        )

    def _coord_trigger_options(
        self, ctx, state, nav, search, signature, objective, resolved, navigation_plan=None
    ) -> list[Option]:
        """Expose every armed, reachable ROM coordinate-event script as a walk option."""
        from pokegent.navigation.capabilities import from_snapshot

        route_graph = self.graph
        script_graph = getattr(self.navigation, "graph", None)
        if script_graph is None or not hasattr(script_graph, "_script_gate_at"):
            script_graph = route_graph
        if script_graph is None or not hasattr(script_graph, "_script_gate_at"):
            return []
        out: list[Option] = []
        map_key = (state.identity.group, state.identity.number)
        caps = from_snapshot(ctx.snapshot)
        player = getattr(state, "player", None)
        here_xy = (player.avatar_x, player.avatar_y) if player is not None else None
        for event in state.coord_events:
            if (event.x, event.y) == here_xy:
                # Coordinate events fire on step-on; choosing the current tile does nothing.
                continue
            planned_gate = bool(
                navigation_plan is not None
                and first_planned_gate_at(
                    navigation_plan.route,
                    (event.x, event.y),
                    map_key,
                    player_xy=here_xy,
                    surfing=bool(getattr(player, "surfing", False)),
                )
            )
            planned_gate_edge = (
                next(
                    (
                        edge
                        for edge in navigation_plan.route
                        if edge.kind == "gate"
                        and edge.target_dict().get("at") == (event.x, event.y)
                        and edge.source.map_key == map_key
                    ),
                    None,
                )
                if planned_gate and navigation_plan is not None
                else None
            )
            if (
                (not event.active and not planned_gate)
                or event.weather_only
                or event.script_ptr is None
            ):
                continue
            gate = script_graph._script_gate_at(state, event.x, event.y)
            if gate is not None and gate.triggerable and not planned_gate:
                # NavigationAdapter will rewrite the route's #221 gate option into the
                # executable trigger; do not publish a second option for the same tile.
                continue
            target = T.tile_target(state, event.x, event.y)
            plan = T.plan_target(nav, search, target)
            if plan is None:
                continue
            try:
                result = script_graph._script_interpretation(
                    event.script_ptr,
                    state,
                    trigger=(event.var_id, event.var_value),
                    player_xy=(event.x, event.y),
                )
                effects = script_graph._complete_effects(
                    "coord_trigger_options", result, state=state, site=(event.x, event.y)
                )
            except (AttributeError, KeyError, TypeError, ValueError):
                effects = ()
            proven_effects = tuple(
                effect
                for effect in effects
                if all(
                    (requirement := script_graph._requirement_from_guard(guard, caps)) is not None
                    and requirement.met
                    for guard in effect.guards
                )
            )
            script_name = self._script_name(script_graph, event.script_ptr)
            writes = tuple(
                (effect.value("var"), effect.value("value"))
                for effect in proven_effects
                if effect.kind == "setvar"
                and isinstance(effect.value("var"), int)
                and isinstance(effect.value("value"), int)
            )
            facts = {
                "target": {"kind": "tile", "map": list(map_key), "x": event.x, "y": event.y},
                "trigger_var": event.var_id,
                "trigger_value": event.var_value,
                "script_name": script_name,
                "starts_scene": not planned_gate,
                "set_vars": [list(row) for row in writes],
                "steps": plan.length,
                "grass_tiles": plan.grass_tiles,
                "encounter_tiles": plan.encounter_tiles,
                "ledges": plan.ledges,
                "script_tiles": plan.script_tiles,
            }
            # A badge guard is a normal, passable graph edge once its ROM-derived flag is
            # present, but its coordinate event still appears as a separate walk option.  Tie
            # that executable option to the graph edge it crosses so it remains the objective's
            # route step (and not a goal-less trigger) without a per-map exception.
            if planned_gate:
                facts.update(
                    {
                        "route_relation": "next route step",
                        "route_step": True,
                        "next_route_step": True,
                        "on_route": True,
                        "serves_goal": True,
                    }
                )
            trainer_battle = any(effect.kind == "trainerbattle" for effect in effects)
            declinable = trainer_battle and script_graph._coordinate_battle_is_declinable(effects)
            gate_requirement = (
                planned_gate_edge.target_dict().get("requirement")
                if planned_gate_edge is not None
                else None
            )
            badge_text = gate_requirement or "the required requirement"
            badge_requirement = False
            if isinstance(gate_requirement, str) and gate_requirement.startswith("flag:"):
                try:
                    flag = int(gate_requirement.split(":", 1)[1])
                    badge_flags = range(FLAG_BADGE01_GET, FLAG_BADGE01_GET + NUM_BADGES)
                    if flag in badge_flags:
                        badge_text = f"badge {flag - FLAG_BADGE01_GET + 1}"
                        badge_requirement = True
                    else:
                        badge_text = f"flag 0x{flag:X} set"
                except ValueError:
                    pass
            facts.update(
                {
                    "starts_trainer_battle": trainer_battle,
                    "forced_battle": trainer_battle,
                    "declinable": declinable,
                    "scene_kind": "trainer_battle" if trainer_battle else "scripted_scene",
                }
            )
            serves = serves_goal(facts, resolved or objective, state, graph=route_graph)
            if serves is not None and not planned_gate:
                facts["serves_goal"] = serves
                if serves:
                    facts["satisfies_objective"] = True
            out.append(
                Option(
                    id=f"trigger:{event.x}:{event.y}",
                    label=f"Walk onto story trigger at ({event.x}, {event.y})",
                    description=(
                        (f"Walk past the badge check; passes with {badge_text}.")
                        if planned_gate and badge_requirement
                        else (
                            f"Walk past the requirement at ({event.x}, {event.y}); passes with "
                            f"{badge_text}."
                        )
                        if planned_gate
                        else (
                            f"Walk onto ({event.x}, {event.y}); ROM script {script_name} "
                            "starts a scene. "
                            f"It is armed by var 0x{event.var_id:X} == {event.var_value}."
                        )
                    ),
                    legality=Legality.LEGAL,
                    facts=facts,
                    executor_ref=WALK_TO,
                    executor_args={"x": event.x, "y": event.y},
                    postcondition_ref=PC_AT_TILE,
                    verb="NAVIGATE_TO",
                    risk=Risk.HIGH if trainer_battle else Risk.NORMAL,
                )
            )
        return out

    @staticmethod
    def _script_name(graph, pointer: int) -> str:
        profile = getattr(graph, "_profile", None)
        if profile is not None:
            for name, entry in profile.symbols.items():
                if (entry.address & ~1) == (pointer & ~1):
                    return name
        return f"script_{pointer:#010x}"

    @staticmethod
    def _probe_satisfied(probe, snapshot) -> bool:
        return evaluate_probe(probe, snapshot)

    @staticmethod
    def _probe_text(probe) -> str:
        if probe.kind in ("any_of", "event", "var_at_least"):
            return probe.label()
        if probe.kind == "var":
            return f"var 0x{probe.var:X} == {probe.value}"
        if probe.kind == "map_arrival":
            return f"map arrival at {probe.map_key}"
        return probe.kind

    def _filter_closed_navigation_warps(
        self, options: list[Option], snapshot, navigation_plan=None
    ) -> list[Option]:
        """Keep closed warps in external ``all`` output, but out of System One choices."""
        if self.navigation is None:
            return options
        # A closed-door verdict is meaningful only when the route planner has marked the
        # current navigation plan blocked.  Do not launch a separate planner search for every
        # visible warp on an otherwise reachable/current-map frame.
        if navigation_plan is None or not navigation_plan.unmet:
            return options
        out: list[Option] = []
        for option in options:
            target = option.facts.get("target")
            if (
                not option.chooseable
                or not isinstance(target, dict)
                or target.get("kind") != "warp"
                or not isinstance(target.get("index"), int)
                or not self.navigation.warp_is_closed(snapshot, target["index"])
            ):
                out.append(option)
                continue
            # This is the one visibility exception: ``warp_is_closed`` is a current RAM/ROM
            # proof, so the warp becomes a normal unavailable diagnostic.
            out.append(self._selection_suppressed(option, "closed", preserve_legal=False))
        return out

    def _filter_map_only_arrived_exits(
        self, options: list[Option], navigation_plan=None
    ) -> list[Option]:
        """An arrived map-only target must not be re-driven out of its own map: the planner
        matcher arrives on any tile, so its exit warps are suppressed (the PP bounce)."""
        if navigation_plan is None:
            return options
        target = navigation_plan.target
        arrived = (
            navigation_plan.cost is not None
            and not navigation_plan.route
            and navigation_plan.start.map_key == target.map_key
            and target.x is None and target.y is None
            and target.warp_index is None and target.local_id is None
        )
        if not arrived:
            return options
        out = []
        for option in options:
            facts_target = option.facts.get("target")
            leaving = (
                option.chooseable
                and isinstance(facts_target, dict)
                and facts_target.get("kind") in {"warp", "edge"}
                and facts_target.get("dest") is not None
                and tuple(facts_target["dest"]) != tuple(target.map_key)
            )
            if leaving:
                out.append(self._selection_suppressed(option, "arrived_map_only"))
            else:
                out.append(option)
        return out

    def _filter_alternating_exits(self, options: list[Option], records) -> list[Option]:
        """#133b: hide held looping exits; never leave no chooseable option."""
        named: set[str] = set()
        for record in records:
            reason = record.get("alternating") if record.get("scene_id") == "loop_guard" else None
            if isinstance(reason, str) and "options=" in reason:
                named.update(reason.split("options=", 1)[1].split("/"))
        out = [
            self._selection_suppressed(o, "alternating_without_progress")
            if o.chooseable and o.id in named else o
            for o in options
        ]
        return out if any(o.chooseable for o in out) else options

    def _is_interrupted_approach_retry(self, option_id: str) -> bool:
        retry = self._approach_retry
        return retry is not None and retry[0] == option_id and retry[1] is None

    def _pin_interrupted_approach(self, options: list[Option]) -> list[Option]:
        """Offer the battle-cut objective warp as the next step while its state is unchanged.

        A battle is a handoff, not evidence that the warp's route is gone.  The planner may now
        prefer a boulder stage from the tile the battle left the player on; the previously proven
        objective warp stays legal and is re-offered ahead of that stage.  A state change has
        already consumed the permission and surfaced its reason in the frame context.
        """
        retry = self._approach_retry
        if retry is None or retry[1] is not None:
            return options
        option_id = retry[0]
        target = next((option for option in options if option.id == option_id), None)
        if target is None or target.executor_ref != ENTER_WARP:
            return options
        if target.legality is Legality.UNSUPPORTED:
            return options
        restorable = {"route_focus", "local_objective_focus", "alternating_without_progress"}
        if (
            target.legality is Legality.UNAVAILABLE
            and target.facts.get("selection_reason") not in restorable
        ):
            return options
        out: list[Option] = []
        for option in options:
            facts = dict(option.facts)
            if option.id == option_id:
                for key in (
                    "reason", "selection_reason", "selection_suppressed", "history_hint",
                    "objective_relation",
                ):
                    facts.pop(key, None)
                facts.update(
                    route_step=True,
                    next_route_step=True,
                    on_route=True,
                    serves_goal=True,
                    route_relation="next route step",
                    battle_interrupted_retry=True,
                )
                legality = (
                    Legality.CONDITIONAL
                    if option.legality is Legality.CONDITIONAL
                    else Legality.LEGAL
                )
                out.append(
                    option.model_copy(update={"legality": legality, "facts": facts})
                )
            elif facts.get("route_step") or facts.get("next_route_step"):
                facts.update(route_step=False, next_route_step=False)
                if "route_relation" in facts:
                    facts["route_relation"] = "on route"
                out.append(option.model_copy(update={"facts": facts}))
            else:
                out.append(option)
        return out

    @staticmethod
    def _selection_suppressed(
        option: Option, reason: str, *, preserve_legal: bool = False
    ) -> Option:
        return option.model_copy(
            update={
                **({} if preserve_legal else {"legality": Legality.UNAVAILABLE}),
                "facts": {
                    **dict(option.facts),
                    "selection_reason": reason,
                    "selection_suppressed": preserve_legal,
                    **(
                        {"objective_relation": OBJECTIVE_RELATION_NOT_SERVING}
                        if preserve_legal and reason in {"route_focus", "local_objective_focus"}
                        else {}
                    ),
                    "reason": dict(option.facts).get("reason") or f"filtered: {reason}",
                },
            }
        )

    @staticmethod
    def _present_only(options, candidates, reason: str):
        selected = {option.id for option in candidates}
        return [
            option
            if not option.chooseable or option.id in selected
            else FieldBuilder._selection_suppressed(option, reason, preserve_legal=True)
            for option in options
        ]

    def _navigation_step_label(self, edge) -> str:
        if edge.kind in ("walk", "bike", "forced", "ledge", "surf", "waterfall"):
            return f"walk {_COMPASS.get(edge.direction, edge.direction or 'forward').lower()}"
        if edge.kind == "dismount":
            return "step ashore"
        destination = (
            self.navigation.graph.state(edge.destination.map_key) if self.navigation else None
        )
        name = (
            T.pretty_map_name(destination.identity.name) if destination is not None
            else "the next area"
        )
        labels = {
            "warp": "door to",
            "connection": "path to",
            "elevator": "elevator to",
            "fly": "fly to",
        }
        if edge.kind in labels:
            return f"{labels[edge.kind]} {name}"
        if edge.kind == "field_move":
            return f"use {str(dict(edge.executor_target).get('role', 'the obstacle')).replace('_', ' ')}"  # noqa: E501
        if edge.kind == "boulder_push":
            return "push the boulder"
        if edge.kind == "gate":
            return "open the gate"
        if edge.kind == "toggle":
            target = edge.target_dict()
            if target.get("local_id"):
                return f"interact with NPC {target['local_id']}"
            return f"interact with sign {target.get('event')}"
        return f"travel to {name}"

    @staticmethod
    def _world_options(
        options: list[Option],
        view: WorldView,
        objective: Objective | None,
        *,
        resolved: ResolvedObjective | None = None,
        snapshot=None,
        pokemon_gift_sources=(),
        tables=None,
    ) -> list[Option]:
        """Project ROM identities and live availability onto today's proven field actions."""
        method = objective.target.encounter_method if objective is not None else None
        identity = getattr(getattr(snapshot, "map", None), "identity", None)
        local = (
            resolved is None or resolved.target.map_key is None or identity is None
            or resolved.target.map_key == (identity.group, identity.number)
        )
        wanted = objective.target.species if objective is not None else None
        if objective is not None and objective.kind == "dex" and (wanted or 0) > 151:
            lookup = getattr(tables, "species_for_dex", None)
            wanted = (lookup(wanted) or 0) if callable(lookup) else 0
        out: list[Option] = []
        shop_step_assigned = False
        for option in options:
            target = option.facts.get("target", {})
            facts = dict(option.facts)
            label = option.label
            additions: list[str] = []
            if target.get("kind") == "item":
                npc = view.npc(int(target.get("local_id", -1)))
                if npc is not None and npc.gift is not None and npc.gift.kind == "pokemon":
                    gift = npc.gift
                    facts.update(
                        {
                            "starter_choice": True,
                            "gift_kind": gift.kind,
                            "gift_flag": npc.gift_flag,
                            "gift_received": npc.gift_received,
                            "set_flags": list(npc.set_flags),
                            "species": gift.id,
                            "species_name": gift.name,
                            "types": list(gift.types),
                            "level": gift.level,
                            "strength_vs_brock": gift.strength_vs_brock,
                            "irreversible": True,
                            "effect_known": True,
                        }
                    )
                    serves = serves_goal(
                        facts,
                        objective,
                        snapshot.map if snapshot is not None else None,
                    )
                    if serves is not None:
                        facts["serves_goal"] = serves
                    if serves is True:
                        facts["satisfies_objective"] = True
                    type_text = "/".join(gift.types)
                    display_type_text = "/".join(kind.title() for kind in gift.types)
                    strength = gift.strength_vs_brock or "strength vs Brock is unknown"
                    label = f"Choose {gift.name} ({type_text})"
                    additions.append(
                        f"This is {gift.name}, a {type_text}-type Pokémon at Lv {gift.level}; "
                        f"it is {strength}. Choosing it is your irreversible starter choice."
                    )
                    out.append(
                        option.model_copy(
                            update={
                                "facts": facts,
                                "label": label,
                                "description": (option.description + " " + " ".join(additions))[
                                    :600
                                ],
                                "irreversible": True,
                                "semantic_prompt": (
                                    f"Choose {gift.name} ({display_type_text}) as your starter; "
                                    "this cannot be undone."
                                ),
                                "effect_description": (
                                    f"Choose {gift.name} ({display_type_text}) as your starter "
                                    "Pokémon; this cannot be undone."
                                ),
                                "risk": Risk.HIGH,
                            }
                        )
                    )
                    continue
                item = view.item_object(int(target.get("local_id", -1)))
                if item is not None:
                    facts.update(
                        {
                            "item_id": item.item_id,
                            "item": item.item_name,
                            "quantity": item.quantity,
                            "collection_flag": item.flag_id,
                            "collected": item.collected,
                            "owned": item.owned,
                            "new_item": item.new,
                            "useful_for": item.useful,
                            "hidden": item.source == "hidden",
                        }
                    )
                    label = (
                        f"Pick up hidden {item.item_name}"
                        if item.source == "hidden"
                        else f"Pick up {item.item_name}"
                    )
                    additions.append(
                        f"It is {item.item_name}; you have {item.owned}, and it is useful for {item.useful}."  # noqa: E501
                    )
                    if objective is not None and objective.kind == "collect":
                        facts["serves_goal"] = objective.target.item == item.item_id
            elif target.get("kind") == "grass":
                surface_method = "water" if facts.get("surface") == "water" else "land"
                encounters = [row for row in view.dex.encounters if row.method == surface_method]
                facts["encounter_species"] = [row.species for row in encounters]
                facts["unseen_species"] = [row.name for row in encounters if row.seen is False]
                facts["encounters"] = [
                    {
                        "species": row.species,
                        "name": row.name,
                        "chance": row.probability,
                        "levels": [row.min_level, row.max_level],
                        "seen": row.seen,
                        "caught": row.caught,
                        "owned": row.caught,
                        "new": None if row.caught is None else row.caught is False,
                        "unseen": row.seen is False,
                    }
                    for row in encounters
                ]
                if objective is not None and (
                    objective.kind == "dex"
                    or (objective.kind == "collect" and objective.target.species is not None)
                ):
                    serves = (
                        local and method in (None, surface_method)
                        and (wanted is None or wanted in facts["encounter_species"])
                    )
                    if serves and objective.kind == "dex" and wanted is None:
                        # A count-only dex objective needs something catchable HERE; a patch
                        # whose whole table is owned must not read "Objective: serves" (live
                        # 2026-12-12: the player ground owned Ruin Valley grass for an hour).
                        serves = patch_has_uncaught(facts)
                    if serves is not None:
                        facts["serves_goal"] = serves
            elif option.executor_ref == "field.fish":
                # The rod cast is a field-action option with no target tile, so the generic
                # item branch loop never enriches it.  Surface the map's fishing wild table so
                # a fish-only dex entry (Qwilfish, Gyarados, Seadra, ...) is exposed as the
                # encounter and the option serves a dex/collect objective that names one of
                # them.  Without this the legal rod offer reads only as a generic "Use Good
                # Rod" (no species, no serves_goal, no outcome), so the agent never connects
                # fishing to an unseen fish-only goal and the player stalls on it.
                item_id = facts.get("item_id", option.executor_args.get("item_id"))
                rod = next((name for name, item in ROD_ITEMS.items() if item == item_id), None)
                fishing_encounters = [
                    row for row in view.dex.encounters if row.method == (rod or "fishing")
                ]
                facts["encounter_method"] = rod or "fishing"
                facts["encounter_species"] = [
                    row.species for row in fishing_encounters
                ]
                facts["unseen_species"] = [
                    row.name for row in fishing_encounters if row.seen is False
                ]
                facts["encounters"] = [
                    {
                        "species": row.species,
                        "name": row.name,
                        "chance": row.probability,
                        "levels": [row.min_level, row.max_level],
                        "seen": row.seen,
                        "caught": row.caught,
                        "owned": row.caught,
                        "new": None if row.caught is None else row.caught is False,
                        "unseen": row.seen is False,
                    }
                    for row in fishing_encounters
                ]
                if objective is not None and (
                    objective.kind == "dex"
                    or (objective.kind == "collect" and objective.target.species is not None)
                ):
                    serves = (
                        local and method in (None, rod)
                        and (wanted is None or wanted in facts["encounter_species"])
                    )
                    if serves and objective.kind == "dex" and wanted is None:
                        # Same fact as the grass branch: a count-only dex objective is advanced
                        # only by a table that still holds something uncaught.
                        serves = patch_has_uncaught(facts)
                    if serves is not None:
                        facts["serves_goal"] = serves
                    if serves is True:
                        facts["satisfies_objective"] = True
                if fishing_encounters:
                    additions.append(
                        "Fishing here can reel in "
                        + ", ".join(
                            dict.fromkeys(
                                f"{row.name} L{row.min_level}-{row.max_level}"
                                for row in fishing_encounters
                            )
                        )
                        + "."
                    )
                    unseen = ", ".join(
                        dict.fromkeys(
                            row.name for row in fishing_encounters if row.seen is False
                        )
                    )
                    if unseen:
                        additions.append(f"Sightings here: fishing only \u2014 {unseen}.")
            elif target.get("kind") in ("surf", "landing"):
                encounters = [row for row in view.dex.encounters if row.method == "water"]
                facts["encounters"] = [
                    {
                        "species": row.species,
                        "name": row.name,
                        "chance": row.probability,
                        "levels": [row.min_level, row.max_level],
                        "seen": row.seen,
                        "caught": row.caught,
                        "owned": row.caught,
                        "new": None if row.caught is None else row.caught is False,
                        "unseen": row.seen is False,
                    }
                    for row in encounters
                ]
            elif (target.get("kind") == "pc" and local and option.chooseable
                  and objective is not None and objective.set_by == "fallback:dex"
                  and any(probe.kind == "party_species" for probe in objective.success_probes)):
                facts["serves_goal"] = True
            elif target.get("kind") == "npc" and "local_id" in target:
                npc = view.npc(int(target["local_id"]))
                if npc is not None:
                    facts["role"] = npc.role
                    facts.update(
                        {
                            "trainer": npc.trainer_id is not None,
                            "trainer_id": npc.trainer_id,
                            "trainer_class": getattr(npc, "trainer_class", None),
                            "trainer_kind": getattr(npc, "trainer_kind", None),
                            "leader_badge": getattr(npc, "leader_badge", None),
                            "trainer_defeated": getattr(npc, "trainer_defeated", None),
                        }
                    )
                    target_map = tuple(target.get("map", ()))
                    object_gift_sources = tuple(
                        source
                        for source in pokemon_gift_sources
                        if source.map_key == target_map and source.object_id == npc.local_id
                    )
                    active_gift_sources = tuple(
                        source
                        for source in object_gift_sources
                        if source.status not in {"used", "locked"}
                    )
                    if object_gift_sources:
                        gift_species = tuple(sorted({row.species for row in active_gift_sources}))
                        facts.update(
                            {
                                "gift_kind": "pokemon",
                                "gift_species": list(gift_species),
                                "gift_received": (
                                    True
                                    if all(row.status == "used" for row in object_gift_sources)
                                    else False
                                    if any(row.status == "available" for row in active_gift_sources)
                                    else None
                                ),
                            }
                        )
                        if len(gift_species) == 1:
                            facts["species"] = gift_species[0]
                        if active_gift_sources:
                            facts.update(
                                {
                                    "npc_interaction": "gift",
                                    "gift_available": True,
                                    "exploration_opportunity": True,
                                }
                            )
                            names = ", ".join(
                                dict.fromkeys(row.species_name for row in active_gift_sources)
                            )
                            additions.append(f"Offers a Pokémon gift: {names}.")
                        elif all(row.status == "used" for row in object_gift_sources):
                            facts.update(
                                {
                                    "npc_interaction": "nothing_new",
                                    "no_new_information": True,
                                }
                            )
                            additions.append("Every Pokémon gift here was already received.")
                        else:
                            facts["npc_interaction"] = "gift_unavailable"
                        serves = serves_goal(
                            facts,
                            objective,
                            snapshot.map if snapshot is not None else None,
                        )
                        if serves is not None:
                            facts["serves_goal"] = serves
                        if serves is True:
                            facts["satisfies_objective"] = True
                    if npc.gift is not None and npc.gift.kind == "item":
                        facts.update(
                            {
                                "gift": {
                                    "kind": npc.gift.kind,
                                    "id": npc.gift.id,
                                    "name": npc.gift.name,
                                    "quantity": npc.gift.quantity,
                                    "level": npc.gift.level,
                                },
                                "gift_flag": npc.gift_flag,
                                "gift_received": npc.gift_received,
                                "set_flags": list(npc.set_flags),
                                "gift_kind": npc.gift.kind,
                                "item_id": npc.gift.id if npc.gift.kind == "item" else None,
                                "species": npc.gift.id if npc.gift.kind == "pokemon" else None,
                            }
                        )
                        if objective is not None and objective.kind in ("collect", "shop"):
                            if npc.gift_received is None:
                                facts["objective_unknown"] = True
                            else:
                                facts["serves_goal"] = npc.gift_received is False
                        if npc.gift_received is False:
                            facts.update(
                                {
                                    "npc_interaction": "gift",
                                    "gift_available": True,
                                    "exploration_opportunity": True,
                                }
                            )
                            additions.append(
                                f"Gives {npc.gift.name}; it has not been received yet."
                            )
                        elif npc.gift_received is True:
                            facts.update(
                                {
                                    "npc_interaction": "nothing_new",
                                    "no_new_information": True,
                                }
                            )
                            additions.append(f"The {npc.gift.name} gift was already received.")
                        else:
                            facts["npc_interaction"] = "gift_status_unknown"
                    if npc.trainer_id is not None:
                        facts.update(
                            {
                                "trainer_level_approx": npc.approximate_level,
                                "line_of_sight_risk": npc.line_of_sight,
                            }
                        )
                        trainer_unbattleable = npc.trainer_defeated or (
                            snapshot is not None
                            and snapshot.party
                            and not any(member.hp > 0 for member in snapshot.party)
                        )
                        if trainer_unbattleable:
                            facts["serves_goal"] = False
                            facts["trainer_unbattleable"] = True
                        if npc.trainer_defeated is True:
                            # A defeated trainer remains visible and selectable, but is a
                            # normal conversation: it must not carry trainer risk or the battle
                            # action contract that caused repeated rematch talks.
                            label = "Talk to a person"
                            facts["trainer"] = False
                            facts["npc_interaction"] = "conversation_only"
                        else:
                            facts["npc_interaction"] = "trainer"
                            if npc.trainer_kind == "gym_leader":
                                label = "Talk to a gym leader"
                            elif npc.trainer_kind == "elite_four":
                                label = "Talk to an Elite Four member"
                        state = (
                            "already defeated"
                            if npc.trainer_defeated is True
                            else "not defeated"
                            if npc.trainer_defeated is False
                            else "defeat status unknown"
                        )
                        level = (
                            f", around Lv {npc.approximate_level}"
                            if npc.approximate_level is not None
                            else ""
                        )
                        additions.append(f"Trainer is {state}{level}.")
                        if npc.trainer_defeated is not True:
                            facts["exploration_opportunity"] = True
                        if (
                            objective is not None
                            and not trainer_unbattleable
                            and npc.trainer_defeated is not True
                        ):
                            probes = objective.success_probes
                            if any(
                                getattr(probe, "kind", None) == "trainer_defeated"
                                and getattr(probe, "trainer_id", None) == npc.trainer_id
                                for probe in probe_leaves(probes)
                            ):
                                facts["serves_goal"] = True
                            if npc.trainer_kind == "gym_leader" and any(
                                getattr(probe, "kind", None) == "badge"
                                and getattr(probe, "badge", None) == facts["leader_badge"]
                                for probe in probe_leaves(probes)
                            ):
                                facts["serves_goal"] = True
                    if npc.gift is None and not object_gift_sources and npc.trainer_id is None:
                        facts.update(
                            {
                                "npc_interaction": "conversation_only",
                                "conversation_only": True,
                            }
                        )
                        additions.append("Conversation only; novelty is unknown.")
                    if npc.story_gate:
                        facts["story_gate"] = True
                        additions.append("This person's script checks or changes story progress.")
                    if npc.mart:
                        offers = next(
                            (offers for local_id, offers in view.marts if local_id == npc.local_id),
                            (),
                        )
                        facts["mart_inventory"] = [
                            {"item_id": row.item_id, "name": row.name, "price": row.price}
                            for row in offers
                        ]
                        additions.append(f"Sells {len(offers)} items.")
                        if (
                            objective is not None
                            and objective.kind == "shop"
                            and _shop_target_serves_here(
                                resolved,
                                tuple(facts["target"].get("map", ())),
                            )
                        ):
                            target_item = (
                                resolved.target.item
                                if resolved is not None
                                else objective.target.item
                            )
                            goal_rows = [
                                index
                                for index, row in enumerate(facts["mart_inventory"])
                                if row.get("item_id") == target_item
                                or (
                                    isinstance(objective.target.item, str)
                                    and str(row.get("name", "")).casefold()
                                    == objective.target.item.casefold()
                                )
                            ]
                            serves_shop = bool(goal_rows)
                            facts["serves_goal"] = serves_shop
                            if serves_shop:
                                facts.update(
                                    _clerk_goal_facts(
                                        facts["mart_inventory"],
                                        goal_rows[0],
                                        objective.target.quantity,
                                        snapshot,
                                    )
                                )
                            if serves_shop and not shop_step_assigned:
                                facts.update(
                                    {
                                        "route_relation": "next route step",
                                        "route_step": True,
                                        "next_route_step": True,
                                        "on_route": True,
                                    }
                                )
                                additions.append("Objective: next route step.")
                                shop_step_assigned = True
                    if npc.role == "nurse":
                        facts["heals_party"] = True
                        facts["heal_needed"] = bool(view.party_need)
                        facts["pc_access"] = "party healing"
                        if view.party_need:
                            additions.append(
                                "Healing is useful: " + "; ".join(view.party_need) + "."
                            )
                        if objective is not None and objective.kind == "heal":
                            facts["serves_goal"] = True
            description = option.description
            if facts.get("next_route_step") is True:
                description = description.replace(
                    "This does not serve the current objective.",
                    "Objective: next route step.",
                )
            if additions:
                description = (description + " " + " ".join(additions))[:600]
            out.append(
                option.model_copy(
                    update={"facts": facts, "label": label, "description": description}
                )
            )
        return out

    @staticmethod
    def _world_route_opportunity(options: list[Option]) -> list[Option]:
        available = [
            option
            for option in options
            if option.facts.get("target", {}).get("kind") == "item"
            and option.facts.get("collected") is False
            and option.chooseable
            and isinstance(option.facts.get("steps"), int)
        ]
        if not available:
            return options
        nearest = min(available, key=lambda option: (option.facts["steps"], option.id))
        if nearest.facts["steps"] > 20:
            return options
        opportunity = {
            "kind": "uncollected_item",
            "item": nearest.facts.get("item"),
            "distance_steps": nearest.facts["steps"],
            "option_id": nearest.id,
        }
        out = []
        annotated = 0
        for option in options:
            if option.facts.get("target", {}).get("kind") not in ("warp", "edge"):
                out.append(option)
                continue
            if annotated >= 3:
                out.append(option)
                continue
            facts = {**dict(option.facts), "nearby_opportunity": opportunity}
            out.append(option.model_copy(update={"facts": facts}))
            annotated += 1
        return out

    @staticmethod
    def _bike_options(
        snapshot, state: MapState, resolved: ResolvedObjective | None
    ) -> list[Option]:
        """Offer the key-item toggle only when it can advance a travel objective."""
        if not snapshot.usable or not any(
            i.item_id == 360 and i.quantity > 0 for p in snapshot.bag for i in p.items
        ):
            return []
        here = (state.identity.group, state.identity.number)
        goal = resolved.target.map_key if resolved is not None else None
        if state.player.biking:
            needed = (
                not state.identity.biking_allowed
                or bool(state.identity.cave)
                or (resolved is not None and goal == here)
            )
            if not needed:
                return []
            registered = snapshot.registered_item
            action = (
                "Press SELECT to dismount the registered Bicycle."
                if registered == bike.BICYCLE_ITEM_ID
                else "Use Bicycle from Key Items to walk on foot for this map or objective."
            )
            return [
                Option(
                    id="bike_off",
                    label="Dismount the Bicycle",
                    description=action,
                    legality=Legality.LEGAL if needed else Legality.UNAVAILABLE,
                    facts={
                        "mode": "biking",
                        "serves_goal": needed,
                        "item_id": bike.BICYCLE_ITEM_ID,
                        "registered_item": registered,
                        "uses_select": registered == bike.BICYCLE_ITEM_ID,
                    },
                    executor_ref=TOGGLE_BIKE if needed else None,
                    postcondition_ref="field.bike_off" if needed else None,
                    verb="DISMOUNT_BICYCLE",
                )
            ]
        if goal is None or goal == here or not state.identity.biking_allowed:
            return []
        registered = snapshot.registered_item
        if registered == bike.BICYCLE_ITEM_ID:
            action = "Press SELECT to ride the registered Bicycle."
        elif registered == 0:
            action = "Register the Bicycle through Key Items once, then press SELECT to ride it."
        else:
            action = "The registered item is in use; use Bicycle from Key Items as a safe fallback."
        return [
            Option(
                id="bike_on",
                label="Ride the Bicycle",
                description=action,
                legality=Legality.LEGAL,
                facts={
                    "mode": "on_foot",
                    "serves_goal": True,
                    "item_id": bike.BICYCLE_ITEM_ID,
                    "registered_item": registered,
                    "uses_select": registered == bike.BICYCLE_ITEM_ID,
                },
                executor_ref=TOGGLE_BIKE,
                postcondition_ref="field.bike_on",
                verb="RIDE_BICYCLE",
            )
        ]

    @staticmethod
    def _dedupe_options(options: list[Option]) -> list[Option]:
        """The first occurrence of each id wins. Two builders must never emit one option id: the
        frame fails validation and the run safe-pauses (live-0072: 'bike_on' from _tool_options
        and _bike_options once the Bicycle was in the bag)."""
        seen: dict[str, Any] = {}
        out: list[Option] = []
        for option in options:
            if option.id not in seen:
                seen[option.id] = option.facts.get("verb")
                out.append(option)
            else:
                logger.warning(
                    "dropped duplicate option %s (first verb=%s, later verb=%s; first wins)",
                    option.id,
                    seen[option.id],
                    option.facts.get("verb"),
                )
        return out

    # -- objective ---------------------------------------------------------------------------------

    def _avoid_failed_fly(
        self, ctx: BuildContext, resolved: ResolvedObjective | None
    ) -> ResolvedObjective | None:
        """Plan without Fly after repeated executor failures.

        The graph's Fly shortcut is cheaper than the walk/Surf corridor, so a broken Fly
        executor keeps winning the route even after every attempt failed (issue #586: a
        Cinnabar run dead-ended because the only planned off-island step was Fly).  Once the
        bounded recent-failure window reaches the ledger limit, exclude Fly from this
        frame's objective so the planner proves the on-foot corridor instead.  The exclusion
        is local to the frame: when the failure window clears, Fly is available again.
        """
        if resolved is None or _recent_fly_failures(ctx) < self.ledger.limit:
            return resolved
        if "fly" in resolved.objective.forbid:
            return resolved
        objective = resolved.objective.model_copy(
            update={"forbid": (*resolved.objective.forbid, "fly")}
        )
        return replace(resolved, objective=objective)

    def _objective(self, ctx: BuildContext) -> tuple[Objective | None, ResolvedObjective | None]:
        if self.objectives is None or ctx.goal_id is None:
            return None, None
        got = self.objectives(ctx.goal_id)
        if got is None:
            return None, None
        if isinstance(got, ResolvedObjective):
            return got.objective, got
        return got, None

    @staticmethod
    def _no_objective_local_tiles(
        ctx: BuildContext, state: MapState, nav: N.Navigator, search: N.Search,
        *, with_goal: bool = False,
    ) -> tuple[tuple[int, int], ...]:
        """Four cardinal exploration destinations and up to two useful approaches.

        ``with_goal`` lets an off-map objective recover the same local exploration as a
        dead frame falls back to (no objective/plan tile was produced), without turning
        the normal goal-assigned frames' tile set into exploratory noise.
        """
        p = state.player
        if (
            (ctx.goal_id is not None and not with_goal)
            or ctx.scene.busy
            or not ctx.snapshot.health.valid
            or not state.identity.identity_verified
            or p is None
            or p.surfing
            or p.underwater
            or not p.controllable_flag
            or p.forced
            or p.moving
        ):
            return ()
        out: list[tuple[int, int]] = []
        start = search.start
        far = [n for n in search.cost if n[:2] != start[:2]
               and n not in search.terminal and len(search.path_to(n)) > 1]
        for direction in N.DIRECTIONS:
            vx, vy = N.VECTOR[direction]
            candidates = [n for n in far
                          if (n[0] - start[0]) * vx + (n[1] - start[1]) * vy > 0]
            if candidates:
                best = min(candidates, key=lambda n: (
                    -((n[0] - start[0]) * vx + (n[1] - start[1]) * vy),
                    search.cost[n], n,
                ))
                if best[:2] not in out:
                    out.append(best[:2])
        if not out:
            return tuple(
                stepped[1].dst for direction in N.DIRECTIONS
                if (stepped := nav.step(start, direction)) is not None
                and nav.ordinary_land_move(stepped[1])
            )
        approaches = []
        targets = (T.object_targets(state, nav) + T.sign_targets(state, nav)
                   + T.pc_targets(state, nav))
        for target in targets:
            plan = T.plan_target(nav, search, target)
            if plan is not None and plan.length > 1 and plan.approach.stand not in out:
                approaches.append((plan.cost, target.option_id, plan.approach.stand))
        cap = min(6, len(out) + 2)
        for _cost, _id, tile in sorted(approaches):
            if tile not in out:
                out.append(tile)
                if len(out) == cap:
                    break
        return tuple(out[:6])

    def _claim_collect_options(
        self,
        state: MapState,
        resolved: ResolvedObjective | None,
        collect_sources,
        claimable_collect_npcs: frozenset[int],
    ) -> list[Option]:
        """Emit an in-place claim for a hide-flag-hidden collect source the player is ON.

        Mt Ember Ruby Path B5F: item 373 is gifted by an object (local_id 1) whose hide flag is
        set (status=locked, spawned_by None), so it is absent from the live object list and
        ``object_targets`` never produces a ``talk`` for it.  Once the sealed-floor walk-fallback
        has moved the player onto the gem trigger tile (7,3), the frame would otherwise offer
        only warp/walk/sign tiles.  The ROM-proven ``claimable_collect_npcs`` set authorizes an
        in-place zero-step claim (press A on the pedestal); the ``field.obstacle_cleared``
        postcondition then verifies the hide flag flipped (the item was taken).  Only a proven
        claimable source on the player's own tile is ever surfaced, never a generic hidden NPC.
        """
        p = state.player
        if (
            p is None
            or resolved is None
            or resolved.objective.kind != "collect"
            or not claimable_collect_npcs
        ):
            return []
        player_map = (state.identity.group, state.identity.number)
        out: list[Option] = []
        for source in collect_sources:
            if getattr(source, "kind", None) != "npc" or source.status != "locked":
                continue
            if getattr(source, "spawned_by", None) is not None:
                continue
            # The hidden gem-giver's ROM position can differ from the reachable pedestal
            # tile the sealed-floor walk-fallback parks the player on (live Mt Ember Ruby
            # Path B5F: the object 1 gem tile is recorded at (7,7), but the reachable
            # trigger stand where the player presses A is (7,3)).  The claim is a zero-step
            # in-place A-press executed at the player's own stand tile, so only require the
            # player to be ON the source's map and stationary -- never an exact coordinate
            # match against a hidden object we are not required to stand on.  The claimable
            # proof set still refuses every non-claimable locked NPC.
            if source.map_key != player_map or p.moving or p.forced:
                continue
            local_id = source.object_id
            if local_id not in claimable_collect_npcs:
                continue
            serves = (
                resolved.target.item is None or resolved.target.item == source.item_id
            )
            facts: dict[str, Any] = {
                "target": {
                    "kind": "item",
                    "map": [state.identity.group, state.identity.number],
                    "local_id": local_id,
                    "x": source.x,
                    "y": source.y,
                },
                "claimable_collect_npcs": sorted(claimable_collect_npcs),
                "serves_goal": serves,
                "item_id": source.item_id,
            }
            if serves:
                facts["satisfies_objective"] = True
            if isinstance(source.flag_id, int) and source.flag_id > 0:
                facts["hide_flag"] = source.flag_id  # so field.obstacle_cleared verifies the claim
            out.append(
                Option(
                    id=f"claim:{local_id}",
                    label="Claim the hidden collect item (press A in place)",
                    description=(
                        "Collect the hidden gem on this pedestal by pressing A while "
                        "standing on it. The ROM gift source is proven claimable here; "
                        "the objective verifies the item was taken."
                    ),
                    legality=Legality.LEGAL,
                    facts=facts,
                    executor_ref=CLAIM_COLLECT,
                    executor_args={"x": source.x, "y": source.y, "local_id": local_id},
                    postcondition_ref="field.obstacle_cleared",
                    risk=Risk.NORMAL,
                    verb="CLAIM",
                )
            )
        return out

    @staticmethod
    def _objective_tiles(
        resolved: ResolvedObjective | None, map_key: tuple[int, int]
    ) -> tuple[tuple[int, int], ...]:
        if resolved is None or resolved.objective.kind == "hold":
            return ()
        t = resolved.target
        if t.map_key == map_key and t.x is not None and t.y is not None:
            return ((t.x, t.y),)
        return ()

    @staticmethod
    def _in_map_forward_walk_tiles(
        navigation_plan, map_key: tuple[int, int], resolved: ResolvedObjective | None
    ) -> tuple[tuple[int, int], ...]:
        """Intra-map walk-forward tiles on the CURRENT map toward a plan's goal.

        For a reach/map-arrival objective whose target lies on another map (so ``_objective_tiles``
        is ()), the plan must CROSS the current map on foot to reach its exit before the next
        map.  City/interior frames otherwise offer no walk option at all (only border edges and
        building warps), which is the seam-ping root cause of issue #56.  We collect the
        destination tiles of the plan's ``walk`` edges that stay on the current map and lead
        forward, so the builder can emit genuine walk options to cross it.
        """
        if navigation_plan is None or resolved is None or not navigation_plan.route:
            return ()
        route = navigation_plan.route
        out: list[tuple[int, int]] = []
        seen: set[tuple[int, int]] = set()
        for edge in route:
            src = edge.source
            if (src.map_group, src.map_number) != map_key:
                continue  # we only cross THIS map first
            if edge.kind not in ("walk", "bike", "ledge", "forced"):
                if not out:
                    # A pinch lens (water-surrounded tile, e.g. One Island Kindle Road) can plan
                    # a surf/forced/connection leg on the CURRENT map BEFORE the walk legs that
                    # actually approach the target map's exit.  Skip it so the leading walk leg is
                    # still surfaced; once a walk prefix is found, keep the original stop-before-
                    # the-exit contract (issue #56).
                    continue
                # The plan leaves the current map via its border connection / warp next; any
                # pure walk prefix on this map has already been collected.
                break
            dst = edge.destination
            tile = (dst.x, dst.y)
            if tile not in seen:
                seen.add(tile)
                out.append(tile)
            # The forward path crosses the map boundary on the next non-walk edge; the walk
            # tiles collected so far let the agent walk toward the exit.
            if len(out) >= 8:
                break
        # Only emit walks when they actually PROGRESS toward the goal map (they all originate on
        # map_key and the destination crossed out above).  Empty when the plan doesn't walk on
        # this map.
        return tuple(out)

    @staticmethod
    def _walk_prefix_ends_at_step_warp(
        navigation_plan, map_key: tuple[int, int]
    ) -> bool:
        """True when the current-map walk prefix ends at a step-triggered door warp.

        A long corridor that ends in a cave/ladder door (see issue #576: Indigo Plateau
        E4 Pokemon Center 1F -> PokemonLeague_LoreleisRoom) must be walked to the door's
        ADJACENT tile, then the player fires the warp from there.  Collapsing the prefix to a
        single far tile hides the corridor (only the doomed one-shot warp stays) and a long
        single WALK_TO over many tiles exhausts the bounded executor (frame_limit,
        map_unchanged).  A border ``connection`` crossing is instead an open-city crossing
        (issue #56) and keeps the far-tile collapse.
        """
        if navigation_plan is None or not navigation_plan.route:
            return False
        for edge in navigation_plan.route:
            src = edge.source
            if (src.map_group, src.map_number) != map_key:
                continue
            if edge.kind in ("walk", "bike", "ledge", "forced"):
                continue
            # a door warp leaves THIS map (the step-warp fires into the destination map);
            # an intra-map warp (source and destination on map_key) is mid-corridor, not a
            # door, and keeps the far-tile crossing collapse.
            return edge.kind in ("warp", "fall") and (
                edge.destination.map_group,
                edge.destination.map_number,
            ) != map_key
        return False

    def _planning_caps(self, snapshot) -> frozenset[str]:
        override = getattr(self, "planning_caps", None)
        if override is not None:
            return override
        caps: set[str] = set()
        for obstacle, capability in (
            ("cut", "cut"),
            ("smash", "rock_smash"),
            ("strength", "strength"),
            ("snorlax", "flute"),
        ):
            if field_capability(snapshot, obstacle).available:
                caps.add(capability)
        if surf_capability(snapshot).available:
            caps.add("surf")
        if (
            snapshot.player is not None
            and fly.THUNDER_BADGE in snapshot.player.badges
            and any(mv.move_id == fly.FLY_MOVE_ID for mon in snapshot.party for mv in mon.moves)
        ):
            caps.add("fly")
        flags = snapshot.flags
        vars_table = snapshot.vars
        if flags is not None or vars_table is not None:
            for puzzle in puzzles(allow_empty=True).values():
                name = puzzle.name
                for switch in puzzle.switches:
                    if vars_table is not None and vars_table.get(switch.var) == 100:
                        caps.add(f"boulder_plan:{name}:switch:{switch.tile[0]}:{switch.tile[1]}")
                if flags is not None:
                    for boulder in puzzle.boulders:
                        if boulder.hide_flag is None or not flags.is_set(boulder.hide_flag):
                            continue
                        for hole in puzzle.holes:
                            caps.add(f"boulder_plan:{name}:hole:{hole.tile[0]}:{hole.tile[1]}")
        return frozenset(caps)

    @staticmethod
    def _escape_options(state: MapState, snapshot: StateSnapshot) -> list[Option]:
        options: list[Option] = []
        for move_id, move_name, party_slot in _usable_escape_moves(state, snapshot.party):
            is_dig = move_id == I.MOVE_DIG
            options.append(
                Option(
                    id=f"move:{move_id}:heal",
                    label=(
                        "Use Dig to exit the current area"
                        if is_dig
                        else "Use Teleport to return to the last healing location"
                    ),
                    description=(
                        "Use Dig to leave this area."
                        if is_dig
                        else "Use Teleport to return to the last healing location."
                    ),
                    legality=Legality.LEGAL,
                    facts={
                        "field_action": "dig" if is_dig else "teleport",
                        "move_id": move_id,
                        "move_name": move_name,
                        "pp_available": True,
                        "outcome": (
                            "exits the current area"
                            if is_dig
                            else "returns to the last healing location"
                        ),
                    },
                    executor_ref=USE_DIG_TELEPORT,
                    executor_args={"party_slot": party_slot, "move_id": move_id},
                    postcondition_ref=PC_DIG_TELEPORT,
                    verb="USE_FIELD_MOVE",
                )
            )
        return options

    def _tool_options(
        self,
        ctx: BuildContext,
        state: MapState,
        resolved: ResolvedObjective | None,
        navigation_plan=None,
    ) -> list[Option]:
        """Navigation tools are offered only when the objective makes them useful.

        This is intentionally after ordinary exits are built: tools never replace legal
        navigation facts, and an idle frame never gets a distance-zero toggle.
        """
        snap = ctx.snapshot
        from pokegent.navigation.capabilities import from_snapshot as navigation_capabilities

        out: list[Option] = []
        current_map_key = (
            (state.identity.group, state.identity.number) if hasattr(state, "identity") else None
        )
        semantic = navigation_plan.next_step if navigation_plan is not None else None
        if navigation_plan is not None:
            for edge in navigation_plan.route:
                if edge.kind not in ("walk", "bike", "ledge", "forced"):
                    semantic = edge
                    break
        if (
            semantic is not None
            and semantic.kind == "waterfall"
            and semantic.direction == "N"
            and navigation_capabilities(snap).has("surf")
            and navigation_capabilities(snap).has("waterfall")
        ):
            direction = semantic.direction
            if direction == "N":
                source = semantic.source
                destination = semantic.destination
                out.append(
                    Option(
                        id=semantic.stable_key,
                        label="Climb the waterfall",
                        description=(
                            f"Use Waterfall while surfing from ({source.x},{source.y}) "
                            f"toward the planned waterfall tile ({destination.x},{destination.y}). "
                            "The game asks first; after YES the climb goes to the top."
                        ),
                        legality=Legality.LEGAL,
                        facts={
                            "target": {
                                "kind": "waterfall",
                                "map": [source.map_group, source.map_number],
                                "source": [source.x, source.y],
                                "destination": [destination.x, destination.y],
                                "direction": direction,
                            },
                            "field_move": "waterfall",
                            "move_id": I.MOVE_WATERFALL,
                            "next_route_step": True,
                            "on_route": True,
                            "serves_goal": True,
                            "route_cost": navigation_plan.cost,
                        },
                        executor_ref=USE_WATERFALL,
                        executor_args={
                            "source_x": source.x,
                            "source_y": source.y,
                            "direction": direction,
                            "destination_x": destination.x,
                            "destination_y": destination.y,
                        },
                        # It opens the game's question; the YES owns the arrival.
                        postcondition_ref=PC_INTERACTION,
                        verb="USE_WATERFALL",
                    )
                )
        dest = None
        cost = None
        tail = 0
        route_selected = False
        fly_forbidden = bool(
            (resolved is not None and "fly" in resolved.objective.forbid)
            or _recent_fly_failures(ctx) >= self.ledger.limit
        )
        if semantic is not None and semantic.kind == "fly" and not fly_forbidden:
            dest_key = semantic.target_dict().get("dest")
            dest = fly.DESTINATIONS_BY_KEY.get(tuple(dest_key)) if dest_key is not None else None
            if dest is not None and navigation_plan is not None:
                cost = navigation_plan.cost
                tail = cost - semantic.cost if cost is not None else 0
            route_selected = dest is not None
        elif (
            not fly_forbidden
            and resolved is not None
            and resolved.target.map_key is not None
        ):
            # An explicit Fly destination is itself an executable objective, even when the
            # shortest graph plan currently prefers walking or has no verified route tail.
            requested = fly.DESTINATIONS_BY_KEY.get(resolved.target.map_key)
            if (
                requested is not None
                and (current_map_key is None or requested.map_key != current_map_key)
                and fly.capability(snap, state)["available"]
                and (not hasattr(state, "identity") or fly.can_launch(state))
                and any(row.map_key == requested.map_key for row in fly.visited(snap))
            ):
                dest = requested
                cost = fly.FLY_OVERHEAD
                route_selected = True
        # Lightweight builder unit doubles predate the typed map identity; live snapshots must
        # pass the same launch-cell proof used by the executor.
        if (
            dest is not None
            and not fly_forbidden
            and (current_map_key is None or dest.map_key != current_map_key)
            and (not hasattr(state, "identity") or fly.can_launch(state))
        ):
            out.append(
                Option(
                    id=f"fly:{dest.name}",
                    label=f"Fly to {T.pretty_map_name(dest.name)}",
                    description=(
                        f"Fly to the visited {T.pretty_map_name(dest.name)} heal location. "
                        f"Estimated cost {cost}; walking costs {cost + fly.FLY_MIN_SAVING} or more."
                    ),
                    legality=Legality.LEGAL,
                    facts={
                        "destination": dest.name,
                        "landing": dest.landing,
                        "fly_cost": cost,
                        "after_cost": tail,
                        "serves_goal": True,
                        "visited": True,
                        "target": {"kind": "fly", "dest": list(dest.map_key)},
                    },
                    executor_ref=USE_FLY,
                    executor_args={
                        "mapsec": dest.mapsec,
                        "destination_group": dest.map_key[0],
                        "destination_number": dest.map_key[1],
                        "party_slot": fly.carrier_slots(snap)[0],
                    },
                    risk=Risk.NORMAL,
                    postcondition_ref=PC_FLY,
                    verb="FLY_TO",
                    expected_postcondition=f"Arrive at {T.pretty_map_name(dest.name)}.",
                )
            )
        if (
            not route_selected
            and not fly_forbidden
            and hasattr(state, "identity")
            and fly.can_launch(state)
        ):
            # No planner edge or explicit objective selected Fly, but the scene is otherwise
            # ready. Expose every visited destination as a general travel choice. They are
            # never marked as serving the objective because no route proves that; the executor
            # still proves the live cursor before input, and an indoor or unverified map still
            # refuses above. A provably unvisited known destination gets a typed diagnostic so
            # its absence is explainable instead of looking like a missing option (issue #664).
            for destination in fly.offered_destinations(snap, state):
                out.append(
                    Option(
                        id=f"fly:{destination.name}",
                        label=f"Fly to {T.pretty_map_name(destination.name)}",
                        description=(
                            f"Fly to the visited {T.pretty_map_name(destination.name)} heal "
                            "location. This is a general travel choice; the current plan does "
                            "not prove it serves the objective or saves walking."
                        ),
                        legality=Legality.LEGAL,
                        facts={
                            "destination": destination.name,
                            "landing": destination.landing,
                            "fly_cost": fly.FLY_OVERHEAD,
                            "serves_goal": False,
                            "visited": True,
                            "target": {
                                "kind": "fly",
                                "dest": list(destination.map_key),
                            },
                        },
                        executor_ref=USE_FLY,
                        executor_args={
                            "mapsec": destination.mapsec,
                            "destination_group": destination.map_key[0],
                            "destination_number": destination.map_key[1],
                            "party_slot": fly.carrier_slots(snap)[0],
                        },
                        risk=Risk.NORMAL,
                        postcondition_ref=PC_FLY,
                        verb="FLY_TO",
                        expected_postcondition=(
                            f"Arrive at {T.pretty_map_name(destination.name)}."
                        ),
                    )
                )
            for destination, reason in fly.unavailable_destinations(snap, state):
                out.append(
                    self._diagnostic(
                        f"fly:{destination.name}",
                        f"Fly to {T.pretty_map_name(destination.name)}",
                        Legality.UNAVAILABLE,
                        reason,
                    )
                )
        return out

    # -- one target -> one option ------------------------------------------------------------------

    def _menu_allowed(self, resolved: ResolvedObjective | None) -> bool:
        """Non-teaching party-menu items require the process switch or a team-prep goal."""
        if self.field_menu:
            return True
        if resolved is None:
            return False
        return resolved.objective.kind == "team-prep"

    def _authorized_item_options(self, options: list[Option], objective: Objective) -> list[Option]:
        """Expose every legal field item, with goal-serving items ranked first.

        Goal relevance is a ranking signal, not a policy gate. Game-rule diagnostics and the
        explicit objective ``forbid`` policy remain the only reasons an item is unavailable.
        """
        dex_targets = {
            probe.species for probe in probe_leaves(objective.success_probes)
            if objective.set_by == "fallback:dex" and probe.kind == "dex_owned"
        }
        serving: list[Option] = []
        other: list[Option] = []
        for option in options:
            if not option.chooseable:
                continue
            facts = dict(option.facts)
            if objective.kind == "heal" and set(facts.get("effect_classes", ())) & {
                "heal_hp",
                "revive",
                "cure_status",
            }:
                facts["serves_goal"] = True
                option = option.model_copy(update={"facts": facts})
            evolved = facts.get("target_species")
            if dex_targets and facts.get("evolution") and isinstance(evolved, int):
                if evolved > 151 and self.tables is not None:
                    evolved = self.tables.national_dex(evolved)
                if evolved in dex_targets:
                    facts["serves_goal"] = True
                    option = option.model_copy(update={"facts": facts})
            if option.facts.get("serves_goal") is True:
                serving.append(option)
            else:
                other.append(option)
        return serving + other

    def _option(
        self,
        ctx: BuildContext,
        state: MapState,
        target: T.Target,
        nav: N.Navigator,
        search: N.Search,
        relaxed: _Relaxed,
        signature: str,
        objective: Objective | None,
        resolved: ResolvedObjective | None,
    ) -> Option:
        ident = state.identity
        map_key = (ident.group, ident.number)
        facts = self._target_facts(state, target)
        if (
            target.kind == "warp"
            and self.navigation is not None
            and target.info.get("dest") is not None
        ):
            scripted_arrival = self.navigation.graph.scripted_warp_arrival(
                tuple(target.info["dest"]),
                int(target.info["dest_warp"]),
                tuple(ctx.snapshot.vars.nonzero) if ctx.snapshot.vars is not None else (),
            )
            if scripted_arrival is not None:
                facts["scripted_arrival"] = list(scripted_arrival)
        label = target.label
        if target.kind == "sign" and self.world is not None:
            is_sign_text = self.world.bg_event_is_sign_text(target.info.get("script_ptr"))
            if is_sign_text is False:
                label = "Examine/use: scripted interaction"
        if target.kind == "sign" and objective is not None:
            sign_is_target = self._sign_is_target(target, map_key, resolved)
            if (
                self.ledger.sign_was_read(target.option_id, map_key, ctx.goal_id)
                and not sign_is_target
            ):
                facts.update(
                    {
                        "already_read": True,
                        "no_new_information": True,
                        "serves_goal": False,
                        "history_hint": "history: this sign was already read in this run",
                    }
                )
            if sign_is_target:
                facts["serves_goal"] = True
        if target.kind == "obstacle":
            obstacle_kind = kind_for_role(target.info["role"])
            capability_kind = obstacle_kind.capability_kind if obstacle_kind is not None else None
            capability = (
                field_capability(ctx.snapshot, capability_kind) if capability_kind else None
            )
            if capability is not None:
                requirement = (
                    {
                        "kind": "key_item",
                        "name": capability.name,
                        "item_id": capability.item_id,
                    }
                    if obstacle_kind is not None and obstacle_kind.requirement_kind == "key_item"
                    else {
                        "kind": "field_move",
                        "move": capability.name,
                        "badge": capability.badge_name,
                    }
                )
                facts.update(
                    {
                        "requirement": requirement,
                        "carrier": list(capability.carrier_species),
                        "capability_known": capability.known,
                        "capability": "ready" if capability.available else "missing",
                    }
                )
                if requirement["kind"] == "field_move":
                    facts["needs"] = {
                        "move": capability.name,
                        "badge": capability.badge_name,
                    }
                if not capability.known:
                    target = replace(target, unavailable="capability_unknown")
                elif not capability.available:
                    target = replace(target, unavailable="missing_capability")
                elif capability_kind == "strength" and state.strength_active is True \
                        and target.info.get("completion") == "strength_active":
                    # Found live (Victory Road 3F): 'Arm Strength ... you are already there' was the
                    # nearest option and the decider armed it again and again instead of pushing.
                    # Only suppress when the move *is* arming the obstacle's completion; a pushable
                    # boulder still needs to be pushed even though Strength is already armed.
                    target = replace(target, unavailable="strength_already_active")
            if target.info["role"] == "cut_tree" and self.ledger.field_move_was_declined(
                target.option_id, map_key, ctx.goal_id
            ):
                facts.update(
                    {
                        "history_hint": "history: Cut was declined at this obstacle earlier in this run",  # noqa: E501
                    }
                )
            if target.info["role"] == "fossil":
                facts.update(
                    {
                        "obstacle": "fossil",
                        "unlocks": T.pretty_map_name(state.identity.name),
                        "irreversible": True,
                    }
                )
            else:
                facts.update(
                    {
                        "obstacle": target.info["role"],
                        "unlocks": T.pretty_map_name(state.identity.name),
                        "unblock_requirement": target.info.get("requirement_key"),
                        "completion": target.info.get("completion"),
                        "hide_flag": target.info.get("hide_flag"),
                    }
                )
                if target.info.get("irreversible"):
                    facts.update(
                        {
                            "irreversible": True,
                            "consequence": "wakes a battle",
                        }
                    )
        elif target.kind == "grass":
            patch = target.info["patch"]
            facts.update(
                {
                    "patch": target.option_id.split(":", 1)[1],
                    "patch_size": len(patch),
                    "bound_steps": 120,
                    "encounter_table": None,
                    "surface": target.info.get("surface", "grass"),
                }
            )
        if target.unsupported:
            return self._unavailable(target, facts, Legality.UNSUPPORTED, target.unsupported)
        if target.unavailable:
            return self._unavailable(target, facts, Legality.UNAVAILABLE, target.unavailable)
        key = self.ledger.key(target.option_id, map_key, signature)
        attempt = self.ledger.entries.get(key)
        recent_failures = sum(
            1
            for failure in ctx.recent_failed
            if failure.get("scene_id") == "field.free"
            and failure.get("option_id") == target.option_id
            and _failure_counts_toward_demotion(failure)
        )
        # Special-family field interactions do not share the field macro's ledger.  The runner's
        # bounded recent-failure window is the common demotion source for those options and for
        # field macros whose generator was stopped before its finally block recorded a ledger row.
        retry = self._is_interrupted_approach_retry(target.option_id)
        repeated_failure = (
            self.ledger.hidden(key) or recent_failures >= self.ledger.limit
        ) and not retry
        if retry:
            facts["battle_interrupted_retry"] = True
        elif (
            self._approach_retry is not None
            and self._approach_retry[0] == target.option_id
            and self._approach_retry[1] is not None
        ):
            facts["battle_interrupted_blocked"] = self._approach_retry[1]
        if attempt is not None and attempt.total:
            facts["history_hint"] = (
                f"history: tried this target {attempt.total} time(s) without a verified completion"
            )
            if attempt.last_reason:
                facts["history_hint"] += f"; last result {attempt.last_reason}"
        if repeated_failure:
            failed_attempts = attempt.total if attempt is not None else recent_failures
            facts["history_hint"] = (
                f"history: tried this target {failed_attempts} time(s) without a verified completion"  # noqa: E501
            )
            facts["selection_reason"] = "repeated_failure"

        plan = T.plan_target(nav, search, target)
        # Keep the existing contract that a repeated target remains chooseable, but let route
        # annotation treat it as a demoted candidate.  This preserves manual recovery while
        # preventing a failed field macro from becoming the planner's next step forever.
        legality = Legality.LEGAL
        if plan is None:
            # Forced movement is executable in the current world, so test it before diagnostic
            # relaxations remove static NPCs or obstacles and describe a counterfactual route.
            forced_nav = N.Navigator(state, N.Constraints(forced=True))
            plan = T.plan_target(forced_nav, forced_nav.search(), target)
            if plan is not None:
                facts["forced_movement"] = True
                facts["forced_landing"] = plan.forced_landing
            else:
                reason, relaxed_plan = relaxed.explain(target)
                if reason == "blocked_by_npc" and relaxed_plan is not None:
                    plan = relaxed_plan
                    legality = Legality.CONDITIONAL
                    facts["blocked_by_npc"] = True
                elif reason == "forced_blocked_by_static" and relaxed_plan is not None:
                    # Run opens once the static object on it is gone: name it, so the verdict reads
                    # "collect item ball N first" instead of a bare forced_movement.
                    blocker = N.first_static_blocker(
                        state,
                        _forced_run_tiles(relaxed_plan),
                        elevation=state.player.elevation if state.player is not None else None,
                    )
                    if blocker is not None:
                        facts["static_blocker"] = {
                            "role": blocker.role,
                            "local_id": blocker.local_id,
                            "tile": (blocker.x, blocker.y),
                        }
                        facts["static_blocker_hint"] = (
                            "collect or clear this object first: the forced route opens afterwards"
                        )
            if plan is None:
                kind = (
                    Legality.UNSUPPORTED
                    if reason
                    in (
                        "needs_field_move",
                        "needs_surf",
                        "forced_movement",
                        "forced_blocked_by_static",
                        "forced_needs_field_move",
                        "forced_movement_with_relaxations",
                    )
                    else Legality.UNAVAILABLE
                )
                return self._unavailable(target, facts, kind, reason)

        if target.at is not None and target.kind in ("npc", "item", "sign"):
            p = state.player
            facts["bearing"] = _bearing(target.at[0] - p.x, target.at[1] - p.y)
        if target.info.get("untested"):
            facts["trigger_untested"] = True
            legality = Legality.CONDITIONAL
        facts["steps"] = plan.length
        facts["approach_tile"] = plan.approach.stand
        facts["grass_tiles"] = plan.grass_tiles
        facts["encounter_tiles"] = plan.encounter_tiles
        facts["ledges"] = plan.ledges
        facts["one_way"] = plan.ledges > 0
        facts["script_tiles"] = plan.script_tiles
        facts["forced_tiles"] = plan.forced_tiles
        if plan.forced_landing is not None:
            facts["forced_landing"] = plan.forced_landing
        dest = facts["target"].get("dest")
        if dest is not None:
            facts["already_visited"] = tuple(dest) in self.visited
        if (
            self.graph is not None
            and self.graph.regions is not None
            and target.kind in ("warp", "edge")
        ):
            rg = self.graph.regions
            player = state.player
            if target.kind == "warp":
                # The route starts where the avatar stands, not on the destination
                # warp tile (which may be outside the static region grid).
                source_region = rg.region_at(map_key, player.x, player.y)
                destinations = (
                    rg.warp_destinations(tuple(dest), int(target.info["dest_warp"])) if dest else ()
                )
            else:
                source_region = rg.region_at(
                    map_key, *(plan.moves[-1].src if plan.moves else (player.x, player.y))
                )
                destinations = (
                    rg.connection_destinations(map_key, source_region, tuple(dest), target.edge)
                    if dest and source_region is not None
                    else ()
                )
            if source_region is not None:
                facts["source_region"] = source_region
                facts["destination_regions"] = list(destinations)
                goal_map = resolved.target.map_key if resolved is not None else None
                if goal_map is not None and destinations:
                    route = self.graph.regions.route(
                        (map_key[0], map_key[1], source_region),
                        goal_map,
                        self._planning_caps(ctx.snapshot),
                    )
                    if route is None:
                        missing = self.graph.regions.missing_for(
                            (map_key[0], map_key[1], source_region),
                            goal_map,
                            self._planning_caps(ctx.snapshot),
                        )
                        if missing:
                            facts["route_needs"] = list(missing)
        serves = serves_goal(
            facts,
            resolved or objective,
            state,
            graph=self.graph,
            caps=self._planning_caps(ctx.snapshot),
        )
        if target.kind == "sign" and self._sign_is_target(target, map_key, resolved):
            serves = True
        if serves is not None:
            facts["serves_goal"] = serves
        if objective is None and resolved is None and target.kind == "tile":
            # A goal-less local walk serves nothing and has no route relation; say so rather
            # than leaving a gap the later composer could read as unproven relevance.
            facts["serves_goal"] = False
            facts.pop("route_step", None)
            facts.pop("on_route", None)
        if serves is True and target.kind not in {"warp", "edge", "fly", "grass"}:
            facts["satisfies_objective"] = True

        executor_ref, args = self._executor(target)
        irreversible = target.kind == "obstacle" and (
            target.info["role"] == "fossil" or bool(target.info.get("irreversible"))
        )
        training_target = bool(
            (resolved is not None and resolved.objective.kind == "train")
            or (
                resolved is not None
                and resolved.objective.kind in {"collect", "dex"}
                and map_key in resolved.navigation_map_keys
                and bool({"land", "water"} & dict(resolved.navigation_map_methods).get(
                    map_key, frozenset(),
                ))
            )
            or (resolved is None and objective is not None and objective.kind == "train")
        )
        option = Option(
            id=target.option_id,
            label=label,
            description=_describe(target, facts, plan.length, label=label),
            legality=legality,
            facts=facts,
            executor_ref=executor_ref,
            executor_args=args,
            risk=Risk.HIGH if irreversible else Risk.NORMAL,
            postcondition_ref=self._postcondition(target),
            verb=target.info.get("verb", VERBS[target.kind]),
            expected_postcondition=_expected(target),
            action_contract=(
                ActionContract(
                    expected_outcome_scenes=(
                        "battle.entering",
                        "battle.animation",
                        "battle.message",
                        "battle.action",
                    )
                )
                if (
                    target.kind == "obstacle"
                    and target.info.get("completion") == "object_gone_or_battle"
                )
                else ActionContract(
                    expected=(
                        ExpectedState(
                            kind="map_changed",
                            map_group=target.info["dest"][0],
                            map_number=target.info["dest"][1],
                        ),
                    ),
                    expected_outcome_scenes=(
                        "battle.entering",
                        "battle.animation",
                        "battle.message",
                        "battle.action",
                    ),
                )
                if target.kind == "warp" and target.info.get("dest") is not None
                else (
                    ActionContract(expected_outcome_scenes=("battle.message",))
                    if target.kind == "grass" and training_target
                    else (
                        ActionContract(
                            expected_outcome_scenes=(
                                "dialog.printing",
                                "dialog.advance",
                                "dialog.end",
                                "battle.entering",
                                "battle.animation",
                                "battle.message",
                                "battle.action",
                            )
                        )
                        if (
                            target.kind == "npc"
                            and not facts.get("trainer_unbattleable")
                            and (
                                facts.get("npc_interaction") == "trainer"
                                or (
                                    resolved is not None
                                    and resolved.objective.kind == "fight"
                                    and target.info.get("local_id") == resolved.target.npc
                                )
                            )
                        )
                        else None
                    )
                )
            ),
            semantic_prompt=(
                "Use the Poke Flute and wake this Snorlax into a battle?"
                if target.info.get("completion") == "object_gone_or_battle"
                else "Choose this fossil?"
                if irreversible
                else None
            ),
            effect_description=(
                "The blocker is removed; waking Snorlax irreversibly starts a battle."
                if target.info.get("completion") == "object_gone_or_battle"
                else "The other fossil is gone."
                if irreversible
                else None
            ),
            irreversible=irreversible,
        )
        return option

    @staticmethod
    def _sign_is_target(
        target: T.Target, map_key: tuple[int, int], resolved: ResolvedObjective | None
    ) -> bool:
        """A coordinate reach objective may explicitly ask to stand at the sign."""
        if resolved is None or resolved.objective.kind != "reach":
            return False
        goal = resolved.target
        return goal.map_key == map_key and (goal.x, goal.y) == target.at

    # -- facts / ids -------------------------------------------------------------------------------

    def _target_facts(self, state: MapState, target: T.Target) -> dict[str, Any]:
        ident = state.identity
        here = [ident.group, ident.number]
        info = target.info
        t: dict[str, Any] = {"kind": target.kind, "map": here}
        facts: dict[str, Any] = {}
        if target.kind == "warp":
            t.update(
                index=info["warp"],
                dest=info["dest"],
                dest_warp=info["dest_warp"],
                dynamic=info["dest"] is None,
            )
            facts["destination"] = info["dest_name"]
            facts["trigger"] = info["trigger"]
        elif target.kind == "edge":
            t.update(direction=info["direction"], dest=info["dest"])
            # Same-heading distinct exits (Six Island Water Path: three west edges)
            # must stay distinguishable in FACTS, not only in executor args (#501):
            # downstream consumers key same-direction edges by exact seam coords.
            if isinstance(info.get("seam_x"), int) and isinstance(info.get("seam_y"), int):
                t.update(seam_x=info["seam_x"], seam_y=info["seam_y"])
            facts["destination"] = info["dest_name"]
        elif target.kind in ("npc", "item"):
            obj = state.object_by_local_id(info["local_id"])
            t.update(local_id=info["local_id"])
            facts["trainer"] = bool(info["trainer"])
            if obj is not None and obj.graphics_id == K.OBJ_EVENT_GFX_NURSE:
                facts["role"] = "nurse"
            elif obj is not None and obj.graphics_id == K.OBJ_EVENT_GFX_CLERK:
                facts["role"] = "clerk"
        elif target.kind == "sign":
            t.update(bg=info["bg"])
        elif target.kind == "pc":
            t.update(x=info["x"], y=info["y"], role="pc")
        elif target.kind == "tile":
            t.update(x=info["x"], y=info["y"])
        elif target.kind == "obstacle":
            t.update(local_id=info["local_id"], role=info["role"], at=target.at)
        elif target.kind == "grass":
            t.update(patch=target.option_id.split(":", 1)[1])
        facts["target"] = t
        return facts

    @staticmethod
    def _executor(target: T.Target) -> tuple[str, dict[str, Any]]:
        info = target.info
        if target.kind == "warp":
            dest = info["dest"] or (-1, -1)
            return ENTER_WARP, {
                "warp": info["warp"],
                "dest_group": dest[0],
                "dest_number": dest[1],
                "dest_warp": info["dest_warp"],
            }
        if target.kind == "edge":
            args = {
                "heading": info["direction"],
                "dest_group": info["dest"][0],
                "dest_number": info["dest"][1],
            }
            seam_x = info.get("seam_x")
            seam_y = info.get("seam_y")
            # Multiple same-direction connections (Six Island Water Path: three west
            # edges) collide unless the exact seam is carried so travel_edge walks
            # off the correct ring tile (#501).  Without the seam the walk leaves via
            # the nearest same-direction edge and lands on the wrong map.
            if isinstance(seam_x, int) and isinstance(seam_y, int):
                args["seam_x"] = seam_x
                args["seam_y"] = seam_y
            return TRAVEL_EDGE, args
        if target.kind == "npc":
            return TALK_TO, {"local_id": info["local_id"]}
        if target.kind == "item":
            return PICK_UP, {"local_id": info["local_id"]}
        if target.kind == "sign":
            return INTERACT_WITH, {"bg": info["bg"]}
        if target.kind == "pc":
            return USE_PC, {"x": info["x"], "y": info["y"]}
        if target.kind == "obstacle":
            return TALK_TO, {"local_id": info["local_id"]}
        if target.kind == "grass":
            first, last = info["endpoints"]
            return WALK_IN_GRASS, {
                "start_x": first[0],
                "start_y": first[1],
                "end_x": last[0],
                "end_y": last[1],
                "max_steps": 120,
            }
        if target.kind == "tile":
            args: dict[str, object] = {"x": info["x"], "y": info["y"]}
            if target.final == "step" and info.get("dest") is not None:
                # The objective's destination tile IS a step warp (Lorelei cave door): walking
                # onto it fires the warp, so the executor must land ON the tile and the reach
                # completes via warp_done, not at_tile (the map changes on the step).
                dest = info["dest"]
                args.update(
                    warp_step=True,
                    dest_group=dest[0],
                    dest_number=dest[1],
                )
            return WALK_TO, args
        return WALK_TO, {"x": info["x"], "y": info["y"]}

    @staticmethod
    def _postcondition(target: T.Target) -> str | None:
        if target.kind == "tile":
            # A reach onto a step-warp destination tile completes by warping out (the map
            # changes), so bind warp_done where the tile carries a step warp; plain tile
            # reaches keep at_tile.
            if target.final == "step" and target.info.get("dest") is not None:
                return PC_WARP
            return PC_AT_TILE
        return {
            "warp": PC_WARP,
            "edge": PC_EDGE,
            "npc": PC_INTERACTION,
            "item": PC_INTERACTION,
            "sign": PC_INTERACTION,
            "pc": PC_INTERACTION,
            "obstacle": "field.obstacle_cleared",
            "grass": None,
            "tile": PC_AT_TILE,
        }[target.kind]

    # -- diagnostics -------------------------------------------------------------------------------

    def _unavailable(
        self, target: T.Target, facts: dict[str, Any], legality: Legality, reason: str
    ) -> Option:
        facts = {**facts, "reason": reason}
        return Option(
            id=target.option_id,
            label=target.label,
            description=(
                f"{target.label}. "
                + (
                    "Already read in this objective and map; it contains no new information. "
                    "It does not serve the current objective."
                    if reason == "already_read"
                    else (
                        "Prerequisites are not met. "
                        if facts.get("capability") == "missing"
                        else ""
                    )
                    + f"{render_facts(facts)}. Not possible now: {reason.replace('_', ' ')}."
                )
            )[:600],
            legality=legality,
            facts=facts,
            verb=target.info.get("verb", VERBS[target.kind]),
        )

    @staticmethod
    def _diagnostic(option_id: str, label: str, legality: Legality, reason: str) -> Option:
        return Option(
            id=f"diag:{option_id}",
            label=label,
            description=label,
            legality=legality,
            facts={"reason": reason},
        )

    # -- face options ------------------------------------------------------------------------------

    @staticmethod
    def _face_options(state: MapState) -> list[Option]:
        p = state.player
        assert p is not None
        out = []
        for d in N.DIRECTIONS:
            if d == p.facing:
                continue
            pred = predict_step(state, d)
            if pred.outcome != "blocked":
                continue  # a press toward a free tile walks; only blocked sides can be faced
            tile = state.tile(*pred.to_xy)
            useful = bool(
                tile.interactive or tile.surfable or tile.ledge or tile.warp_trigger
                or tile.warp_index is not None or pred.connection
                or any((e.x, e.y) == pred.to_xy for e in state.bg_events)
                or any(
                    (o.x, o.y) == pred.to_xy and o.hidden_flag_set is not True
                    and (o.live is None or not o.live.invisible)
                    for o in state.objects
                )
            )
            out.append(
                Option(
                    id=f"face:{d}",
                    label=f"Turn to face {_COMPASS[d]}",
                    description=(
                        f"Turn to face {_COMPASS[d]} without moving (something blocks that way)."
                    ),
                    legality=Legality.LEGAL if useful else Legality.UNAVAILABLE,
                    facts={"target": {"kind": "face", "direction": d}, "steps": 0,
                           **({} if useful else {"reason": "no_effect: nothing to face"})},
                    executor_ref=FACE if useful else None,
                    executor_args={"turn_to": d},
                    risk=Risk.LOW,
                    postcondition_ref=PC_FACING if useful else None,
                    verb=VERBS["face"],
                )
            )
        return out


# -- helpers ---------------------------------------------------------------------------------------


def _order_key(option: Option) -> tuple[int, str]:
    steps = option.facts.get("steps")
    is_face = option.id.startswith("face:")
    return (10_000 if is_face else int(steps) if steps is not None else 9_999, option.id)


def _bearing(dx: int, dy: int) -> str:
    """English bearing of something ``dx`` east / ``dy`` south of the player."""
    parts = []
    if dy:
        parts.append(
            f"{abs(dy)} tile{'s' if abs(dy) != 1 else ''} {'south' if dy > 0 else 'north'}"
        )
    if dx:
        parts.append(f"{abs(dx)} tile{'s' if abs(dx) != 1 else ''} {'east' if dx > 0 else 'west'}")
    return " and ".join(parts) if parts else "right here"


def _steps_phrase(steps: int) -> str:
    return "You are already there" if steps == 0 else f"{steps} step{'s' if steps != 1 else ''}"


def _describe(
    target: T.Target, facts: dict[str, Any], steps: int, *, label: str | None = None
) -> str:
    parts = [(label or target.label).rstrip(".") + "."]
    if facts.get("bearing") and facts["bearing"] != "right here":
        parts.append(f"It is {facts['bearing']} from you.")
    parts.append(_steps_phrase(steps) + ".")
    grass = facts.get("grass_tiles", 0)
    if grass:
        surface = "cave floor" if facts.get("surface") == "cave" else "tall grass"
        parts.append(f"Crosses {grass} {surface} tile{'s' if grass != 1 else ''} (wild Pokemon).")
    encounter_tiles = facts.get("encounter_tiles", 0)
    if encounter_tiles > grass:
        parts.append(
            f"Crosses {encounter_tiles} encounter-risk tile"
            f"{'s' if encounter_tiles != 1 else ''} (wild Pokemon)."
        )
    if facts.get("ledges"):
        parts.append("Includes a one-way ledge jump: you cannot come back this way.")
    if facts.get("script_tiles"):
        parts.append("Crosses a spot that starts an event.")
    if facts.get("trigger_untested"):
        parts.append("Whether walking in triggers it is not certain.")
    if facts.get("blocked_by_npc"):
        parts.append("Someone is in the way right now; this waits for them to move.")
    if facts.get("trainer"):
        parts.append("This is a trainer: talking may start a battle.")
    if facts.get("already_visited"):
        parts.append("You have been there before.")
    if facts.get("serves_goal"):
        parts.append("This leads toward the current objective.")
    elif facts.get("serves_goal") is False:
        parts.append("This does not serve the current objective.")
    if facts.get("bounce_count"):
        count = facts["bounce_count"]
        parts.append(
            f"You have tried this person {count} time{'s' if count != 1 else ''} without progress."
        )
    if facts.get("edge_bounced"):
        parts.append(f"You have crossed here {facts['edge_bounced']} times without getting closer.")
    if facts.get("route_needs"):
        parts.append(
            "The route is blocked by " + " and ".join(route_blockers(facts["route_needs"])) + "."
        )
    if facts.get("capability") == "ready":
        if facts.get("requirement", {}).get("kind") == "key_item":
            parts.append(f"Prerequisite is met: {facts['requirement']['name']} is in the Bag.")
        else:
            parts.append(
                "Prerequisites are met: a Pokemon knows the move and the required badge is present."
            )
    if facts.get("last_failure"):
        parts.append(f"The last attempt failed: {facts['last_failure'].replace('_', ' ')}.")
    if facts.get("history_hint"):
        parts.append(str(facts["history_hint"]))
    rendered = render_facts(
        {
            key: facts[key]
            for key in (
                "obstacle",
                "needs",
                "requirement",
                "carrier",
                "unlocks",
                "irreversible",
                "declined_before",
                "patch_size",
                "bound_steps",
                "encounter_table",
                "encounters",
                "forced_tiles",
                "forced_landing",
            )
            if key in facts
        }
    )
    if rendered:
        parts.append(rendered.rstrip(".") + ".")
    return " ".join(parts)[:600]


def _unreachable_objective_tile(
    resolved: Any, options: list[Option], map_key: Any
) -> dict[str, str] | None:
    """Name a same-map objective tile the planner proved unreachable.

    Live-1133 (27.12.): with a ``reach`` objective whose target tile is ``no_path`` the frame
    offered zero chooseable ``tile:*`` options -- the target (and every other tile) sat in
    ``diagnostics`` -- so the agent had only ``ctl:walk``/``face`` and bounced for minutes
    (Mt Moon B1F (10,10); Route 4 (45,4) behind one-way ledges).  Surface the dead end in the
    context so the agent re-aims the objective instead of walking into the wall.
    """
    if resolved is None or tuple(resolved.target.map_key or ()) != tuple(map_key or ()):
        return None
    # Only a ``reach`` objective with an explicitly ``no_path`` tile: a recoverable
    # capability gap (needs_surf, needs_field_move, ...), a temporary policy block
    # (repeated_failure) or another objective kind must not be told to give up (#1010 QA).
    if getattr(getattr(resolved, "objective", None), "kind", None) != "reach":
        return None
    x = getattr(resolved.target, "x", None)
    y = getattr(resolved.target, "y", None)
    if x is None or y is None:
        return None
    blocked = next(
        (
            option
            for option in options
            if option.id == f"tile:{x}:{y}"
            and not option.chooseable
            and getattr(option, "legality", None) is Legality.UNAVAILABLE
            and option.facts.get("reason") == "no_path"
        ),
        None,
    )
    if blocked is None:
        return None
    reason = str(blocked.facts["reason"]).replace("_", " ")
    return {
        "target": f"tile ({x}, {y})",
        "reason": reason,
        "advice": (
            "This tile cannot be reached on foot from here. Stop walking toward it with "
            "control moves; set a new objective this map can reach, or take an exit the "
            "frame offers."
        ),
    }


def _expected(target: T.Target) -> str:
    return {
        "warp": "the player stands in the destination map",
        "edge": "the player stands in the connected map",
        "npc": "a dialog or a battle starts",
        "item": "a dialog starts (the item message)",
        "sign": "a dialog starts (the sign text)",
        "pc": "the PC menu opens",
        "obstacle": "the obstacle is gone or its field-move state changed",
        "grass": "the grass walk reaches its step bound or a battle takes over",
        "tile": "the player stands on the tile",
    }[target.kind]


class _Relaxed:
    """The cumulative relaxations, built lazily and shared by every unreachable target."""

    def __init__(self, state: MapState) -> None:
        self._state = state
        self._cache: dict[str, tuple[N.Navigator, N.Search]] = {}

    def _level(self, reason: str, constraints: N.Constraints) -> tuple[N.Navigator, N.Search]:
        if reason not in self._cache:
            nav = N.Navigator(self._state, constraints)
            self._cache[reason] = (nav, nav.search())
        return self._cache[reason]

    def explain(self, target: T.Target) -> tuple[str, T.Plan | None]:
        """(reason, plan on the relaxed world). ``no_path`` has no plan."""
        for reason, constraints in N.relaxation_levels():
            nav, search = self._level(reason, constraints)
            plan = T.plan_target(nav, search, target)
            if plan is not None:
                return reason, plan
        return "no_path", None
