"""Targets of the current map and the plan to each of them.

A *target* is something the player can go to and do something about: a warp, a connection edge, an
NPC, a sign, an item ball, a coordinate the active objective names. It carries the standing tiles
(``approaches``) from which the final action works and the kind of final action:

=========  ============================================================================
final      what happens at the end of the walk
=========  ============================================================================
``step``   walk onto the warp tile (mat, ladder, cave door, stairs of the "step" kind)
``door``   stand south of a warp door, face north, press north
``hold``   stand on an arrow/stairs warp tile and hold its direction
``edge``   step off the map edge into the connection ring
``talk``   face the object, press A (NPC, sign, item ball)
``none``   arrive (coordinate target or grass patch)
=========  ============================================================================

Ids are stable and semantic (``warp:<group>:<number>:<idx>``, ``edge:<dir>:<group>:<number>``,
``talk:<local_id>``, ``sign:<bg_index>``, ``item:<local_id>``, ``tile:<x>:<y>``) and never contain a
position of something that moves.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pokegent.actions.field import nav as N
from pokegent.games.gen3.firered.maps import map_constants as K
from pokegent.games.gen3.firered.maps.map_behaviors import behavior_info
from pokegent.games.gen3.firered.maps.map_names import map_label, map_name
from pokegent.games.gen3.firered.maps.map_schema import Facing, MapObject, MapState, WarpInfo
from pokegent.games.gen3.firered.maps.obstacles import ROLES, from_object

# -- naming ---------------------------------------------------------------------------------------

def pretty_map_name(name: str | tuple[int, int] | None) -> str:
    """``PewterCity_PokemonCenter_1F`` -> ``Pewter City, Pokemon Center 1F``."""
    if isinstance(name, tuple):
        name = map_name(*name)
    return map_label(name) if name else "an unknown place"


# -- model ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Approach:
    stand: tuple[int, int]
    face: Facing | None = None  # facing needed at the end (None: any)


@dataclass(frozen=True)
class Target:
    option_id: str
    kind: str  # warp | edge | npc | sign | item | obstacle | grass | tile
    final: str  # step | door | hold | edge | talk | none
    label: str
    approaches: tuple[Approach, ...] = ()
    #: a ring tile direction for ``edge`` targets
    edge: str | None = None
    #: warp tile / object tile / sign tile (the thing itself)
    at: tuple[int, int] | None = None
    #: arrow/stairs: the direction held on the warp tile; door: "N"
    press: Facing | None = None
    unsupported: str | None = None  # a typed reason: recognised but not acted on
    unavailable: str | None = None  # a typed reason: the game's rules make it pointless
    info: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Plan:
    target: Target
    moves: tuple[N.Move, ...]
    approach: Approach
    cost: int
    #: the facing a final turn tap must produce (None: already facing it or any facing is fine)
    needs_turn: Facing | None

    @property
    def length(self) -> int:
        return len(self.moves)

    @property
    def grass_tiles(self) -> int:
        return sum(1 for m in self.moves if m.grass)

    @property
    def encounter_tiles(self) -> int:
        return sum(m.encounter_tiles for m in self.moves)

    @property
    def ledges(self) -> int:
        return sum(1 for m in self.moves if m.kind == "ledge")

    @property
    def script_tiles(self) -> int:
        return sum(1 for m in self.moves if m.script)

    @property
    def forced_tiles(self) -> int:
        return sum(len(m.forced_tiles) for m in self.moves)

    @property
    def forced_landing(self) -> tuple[int, int] | None:
        for move in reversed(self.moves):
            if move.kind == "forced":
                return move.dst
        return None


# -- enumeration ----------------------------------------------------------------------------------


def _object_label(obj: MapObject) -> str:
    if obj.graphics_id == K.OBJ_EVENT_GFX_NURSE:
        return "the nurse"
    if obj.graphics_id == K.OBJ_EVENT_GFX_CLERK:
        return "the shop clerk"
    if obj.role == "trainer" or obj.trainer_type in (1, 2):
        return "a trainer"
    if obj.role == "item_ball":
        return "an item on the ground"
    if obj.role == "cut_tree":
        return "the Cut tree"
    if obj.role == "rock_smash":
        return "the smashable rock"
    if obj.role == "boulder":
        return "the Strength boulder"
    if obj.role == "snorlax":
        return "the sleeping Snorlax"
    if obj.role == "fossil":
        return "the fossil"
    return "a person"


def warp_target(state: MapState, nav: N.Navigator, warp) -> Target:
    ident = state.identity
    dest = pretty_map_name(warp.dest_name)
    option_id = f"warp:{ident.group}:{ident.number}:{warp.index}"
    trigger = warp.trigger or "step"
    info: dict[str, Any] = {
        "warp": warp.index,
        "at": [warp.x, warp.y],
        "dest": None if warp.dynamic else [warp.dest_group, warp.dest_number],
        "dest_warp": warp.dest_warp_id,
        "dest_name": dest,
        "trigger": trigger,
    }
    label = f"Go through the {_warp_noun(warp)} to {dest}"
    at = (warp.x, warp.y)
    if trigger == "door":
        stand = (warp.x, warp.y + 1)
        return Target(option_id, "warp", "door", label, (Approach(stand, "N"),), at=at,
                      press="N", info=info)  # fmt: skip
    if trigger in ("arrow", "stairs"):
        press = warp.trigger_direction
        # Directional warps are entered from the tile itself, but the ROM checks the
        # avatar's facing before it checks the held direction.  Make that facing part
        # of the approach contract so a final turn never becomes an accidental step
        # off the stair/arrow tile.
        return Target(option_id, "warp", "hold", label, (Approach(at, press),), at=at,
                      press=press, info=info)  # fmt: skip
    if trigger == "none":
        return Target(option_id, "warp", "step", label, (), at=at, info=info,
                      unsupported="script_driven_warp")  # fmt: skip
    if warp.trigger is None:
        # A warp event on a tile whose metatile behavior does not start a warp by itself.
        # FireRed only fires a step warp when ``IsWarpMetatileBehavior`` is true (warp door,
        # ladder, escalator, non-anim door, the Lavaridge pads, warp pad, fall warp, union room;
        # ``IsWarpMetatileBehavior`` in field_control_avatar.c).  A readable behavior that
        # classified without a warp trigger is therefore positively inert: walking onto it
        # cannot transition and would only spend the executor's bounded wait.  Keep the row in
        # diagnostics as unavailable instead of offering an unstartable step.  Only an
        # unreadable tile behavior (or an unclassified id) stays ``untested``, because then
        # the trigger is genuinely unknown rather than disproved.
        if warp.tile_behavior is not None and behavior_info(warp.tile_behavior).kind != "unknown":
            # BUT: a "sign"-kind background event collocated with this warp tile is a
            # SCRIPTED DOOR (e.g. the Rocket Warehouse on Five Island Meadow, whose entrance
            # is a door FireRed opens with a password prompt).  The metatile is "normal" and
            # walking onto it cannot warp, yet the door is genuinely enterable: stand on the
            # tile south of it, face north, and press A to run the door script.  Surfacing
            # only the ambiguous "scripted interaction" sign lets the player cycle at the
            # door forever; offer it as a real door entry instead.
            p = _collocated_door_sign(state, warp)
            if p is not None:
                info["scripted_door_script"] = p
                stand = (warp.x, warp.y + 1)
                return Target(option_id, "warp", "door", label, (Approach(stand, "N"),),
                              at=at, press="N", info=info)  # fmt: skip
            return Target(option_id, "warp", "step", label, (), at=at, info=info,
                          unavailable="not_warp_metatile")  # fmt: skip
        # a lone unclassified warp (a league doorway or a cave row whose behavior is outside
        # the grid) is offered as untested and verified by walking onto it.
        twin = any(
            o.index != warp.index
            and o.trigger in ("door", "step", "arrow", "stairs")
            and (o.dest_group, o.dest_number) == (warp.dest_group, warp.dest_number)
            and max(abs(o.x - warp.x), abs(o.y - warp.y)) <= 2
            for o in state.warps
        )
        info["untested"] = not twin
        if twin:
            return Target(option_id, "warp", "step", label, (), at=at, info=info,
                          unavailable="inert_duplicate")  # fmt: skip
    return Target(
        option_id,
        "warp",
        "step",
        label,
        _step_warp_approaches(state, nav, at),
        at=at,
        info=info,
    )


def _step_warp_approaches(
    state: MapState, nav: N.Navigator, at: tuple[int, int]
) -> tuple[Approach, ...]:
    """Field approaches to a step-trigger warp tile.

    A step warp fires when the avatar steps from an ADJACENT tile ONTO the warp tile
    (TryStartWarpEventScript reads the tile under the player after the step).  When the warp
    tile itself is standable (ladder, warp pad) the avatar can plan straight onto it and the
    step fires on arrival; that single standing-on-the-tile approach is kept first so the
    framing walk surfaces it directly.

    But when the warp tile is impassable (the Lorelei / Ruin Valley cave-door rows: the entry
    tile has collision set, so there is no search node AT it), a stand-on approach has no node
    and plan_target returns None -- the avatar can walk to the ADJACENT tile yet has no
    executable step through the door, so the warp never fires and warp_done fails
    (map_unchanged).  In that case offer the walkable neighbour stands facing the door too:
    plan_target reaches one of them and the runner's last move presses ONTO the door, firing
    the step warp.
    """
    approaches: list[Approach] = [Approach(at, None)]
    if nav.state.collision(*at) != 0:
        standable = {
            (at[0] - vx, at[1] - vy): facing
            for facing, (vx, vy) in (
                ("N", (0, -1)), ("S", (0, 1)), ("W", (-1, 0)), ("E", (1, 0))
            )
        }
        width = state.layout.width
        height = state.layout.height
        for (nx, ny), facing in standable.items():
            if not (0 <= nx < width and 0 <= ny < height):
                continue
            if nav.state.collision(nx, ny) != 0:
                continue
            approaches.append(Approach((nx, ny), facing))
    return tuple(approaches)


def _collocated_door_sign(state: MapState, warp: "WarpInfo") -> int | None:
    """Return the background script ptr of a scripted door collocated with ``warp``.

    A scripted door (Rocket Warehouse on Five Island Meadow, Rocket Hideout lifts,
    Kinokawa/Gold Coast gates, the Celadon casino's hidden wall entries, etc.) is a door the
    ROM opens with a script rather than a warp metatile: the map carries a ``warp`` row to the
    indoor map AND a background ``sign``-kind event on the same tile whose script performs the
    door action (lockall, password prompt, setmetatile, then a step warp / scripted warp).  A
    readable roadside sign never shares its tile with a warp row, so a collocated sign on a warp
    tile is a scripted-door marker.
    """
    for bg in state.bg_events:
        if bg.kind == "sign" and bg.x == warp.x and bg.y == warp.y and bg.script_ptr is not None:
            return bg.script_ptr
    return None


def _warp_noun(warp) -> str:
    return {
        "door": "door",
        "arrow": "exit",
        "stairs": "stairs",
        "step": {"ladder": "ladder", "cave_door": "cave entrance", "hole": "hole"}.get(
            warp.tile_kind or "", "entrance"
        ),
    }.get(warp.trigger or "step", "entrance")


def _edge_seam(state: MapState, conn) -> tuple[int, int]:
    """The source-map tile the avatar must leave from to cross this connection.

    Each ROM connection carries an ``offset`` (the coordinate along the shared edge
    where the destination map abuts). Two same-direction connections on one map can
    overlap in direction but sit at different cumulative offsets -- e.g. Six Island
    Water Path's three west connections at offsets 0 (Green Path), 40 (Six Island)
    and 80 (Ruin Valley).  Walking west off the wrong row lands on the wrong map, so
    an edge option must pin the exact seam it crosses.  The offset is expressed in
    the local grid (0..height-1 for an E/W connection, 0..width-1 for N/S).
    """
    side = conn.direction
    width = state.layout.width
    height = state.layout.height
    # For a N/S connection the offset runs along x; for E/W it runs along y.
    along = conn.offset
    # graph.py _connection_edge (#503) attributes each ring tile to the single same-direction
    # connection whose destination tile lies inside its map; those source spans are disjoint,
    # so the sorted same-direction offsets split the edge into [offset, next_offset).  The
    # vertex the avatar actually leaves from can sit past the header offset -- Six Island Water
    # Path's Ruin Valley west seam is the walkable shore row y=89, not the offset 80 (rows
    # 80..88 map into a Ruin Valley wall).  Pinning the raw offset would put the seam on an
    # un-crossable wall, so plan_target's move.src == seam check fails and the edge option is
    # dropped.  When the avatar already stands on a row of this connection's span, use that row.
    start, end = _edge_span(state, side, conn.offset)
    p = state.player
    if p is not None:
        pave = p.avatar_y if side in ("W", "E") else p.avatar_x
        if start <= pave < end:
            along = pave
    if side == "W":
        return (0, along)
    if side == "E":
        return (width - 1, along)
    if side == "N":
        return (along, 0)
    if side == "S":
        return (along, height - 1)
    return (0, 0)


def _edge_span(state: MapState, side: str, offset: int) -> tuple[int, int]:
    """The half-open along-edge span ``[offset, end)`` this connection owns.

    Same-direction connections are disjoint on one border (graph.py ``_connection_edge``
    attributes each ring tile to the one whose destination tile lies inside its map), so
    the next larger offset starts the neighbour's span and the edge extent closes the
    last.  ``plan_target`` uses this to accept any real crossing of the connection
    instead of only the single pinned seam tile, which can be a rock (#505)."""
    offsets = sorted(
        c.offset for c in state.connections
        if c.direction == side and c.offset > offset
    )
    return offset, (offsets[0] if offsets else _edge_extent(state, side))


def _edge_extent(state: MapState, side: str) -> int:
    """The largest along-edge coordinate a ring tile can occupy, measured in grid tiles so it
    extends past the layout into the connection ring (Six Island Water Path's walkable Ruin
    Valley shore sits at grid row 89, beyond the 13x85 layout height).  The ring runs over the
    whole grid here, not just the layout box, matching how ``border_id`` treats the edge."""
    if side in ("W", "E"):
        return state.grid.rows if state.grid else state.layout.height
    return state.grid.columns if state.grid else state.layout.width


def edge_targets(state: MapState) -> list[Target]:
    out = []
    for conn in state.connections:
        if conn.direction not in ("N", "S", "W", "E"):
            continue  # dive / emerge
        dest = pretty_map_name(conn.dest_name)
        side = {"N": "north", "S": "south", "W": "west", "E": "east"}[conn.direction]
        seam = _edge_seam(state, conn)
        span_start, span_end = _edge_span(state, conn.direction, conn.offset)
        out.append(
            Target(
                f"edge:{conn.direction}:{conn.dest_group}:{conn.dest_number}",
                "edge",
                "edge",
                f"Leave the area to the {side}, toward {dest}",
                (),
                edge=conn.direction,
                at=seam,
                info={
                    "direction": conn.direction,
                    "dest": [conn.dest_group, conn.dest_number],
                    "dest_name": dest,
                    "offset": conn.offset,
                    "span_start": span_start,
                    "span_end": span_end,
                    "seam_x": seam[0],
                    "seam_y": seam[1],
                },
            )
        )
    return out


def object_targets(
    state: MapState,
    nav: N.Navigator,
    *,
    required_npc: int | None = None,
    exempt_required_npc_hidden: bool = False,
    claimable_collect_npcs: frozenset[int] = frozenset(),
) -> list[Target]:
    out = []
    for obj in state.objects:
        # A scripted objective may name a ROM object that has not been materialized in the
        # current runtime object slots yet (for example Oak is removed during the parcel return
        # cutscene until the player approaches him). Keep that target routable; fixed item balls
        # are also targets before they enter the camera spawn window because they block routes.
        # The executor's postcondition verifies that the script actually ran.
        if (
            (obj.live is None and obj.local_id != required_npc and obj.role != "item_ball")
            or (obj.live is not None and obj.live.invisible)
            or obj.script_ptr is None
        ):
            continue  # not spawned, hidden, or nothing to run: nothing to talk to
        # A navigation target may be retained outside the camera only after RAM proves its hide
        # flag clear. A set or unreadable flag means the ROM object has not spawned yet.
        # Item balls invert that: their flag records "already picked up", so a cleared or
        # unreadable flag must NOT hide the ball (an unknown flag on a ball is still findable).
        if obj.role == "item_ball":
            if obj.hidden_flag_set is True:  # ball already taken
                continue
        elif (
            obj.hidden_flag_id
            and obj.hidden_flag_set is not False
            and not (
                exempt_required_npc_hidden
                and (
                    (obj.local_id == required_npc and obj.hidden_flag_set is None)
                    or obj.local_id in claimable_collect_npcs
                )
            )
        ):
            continue
        if obj.role in N.OBSTACLE_ROLES or obj.role == "fossil":
            continue  # field-mechanic targets are emitted by obstacle_targets
        kind, prefix = ("item", "item") if obj.role == "item_ball" else ("npc", "talk")
        approaches = tuple(
            Approach(stand, face) for stand, face in nav.interaction_approaches((obj.x, obj.y))
        )
        trainer = obj.trainer_type in (1, 2)
        out.append(
            Target(
                f"{prefix}:{obj.local_id}",
                kind,
                "talk",
                f"Talk to {_object_label(obj)}" if kind == "npc" else "Pick up the item",
                approaches,
                at=(obj.x, obj.y),
                info={
                    "local_id": obj.local_id,
                    "objective_target": obj.local_id == required_npc,
                    "trainer": trainer,
                    "mobile": N.is_mobile(obj),
                    "role": obj.role,
                },
            )
        )
    return out


def obstacle_targets(state: MapState, nav: N.Navigator) -> list[Target]:
    """Field-mechanic targets whose final A press belongs to the field macro."""
    out: list[Target] = []
    for obj in state.objects:
        if obj.role not in ROLES | {"fossil"}:
            continue
        if obj.hidden_flag_set is True or not (obj.live is not None or obj.blocks_tile):
            continue
        approaches = tuple(
            Approach(stand, face) for stand, face in nav.interaction_approaches((obj.x, obj.y))
        )
        if not approaches:
            continue
        obstacle = from_object(obj)
        if obstacle is not None:
            option_id = obstacle.option_id
            verb = obstacle.kind.verb
            label = obstacle.kind.label
        else:
            option_id, verb, label = f"fossil:{obj.local_id}", "INTERACT_WITH", "Choose this fossil"
        out.append(
            Target(
                option_id,
                "obstacle",
                "talk",
                label,
                approaches,
                at=(obj.x, obj.y),
                info={
                    "local_id": obj.local_id,
                    "role": obj.role,
                    "verb": verb,
                    "map_name": state.identity.name,
                    **(
                        {
                            "requirement_key": obstacle.kind.requirement_key,
                            "requirement_kind": obstacle.kind.requirement_kind,
                            "completion": obstacle.kind.completion,
                            "prompt_key": obstacle.kind.prompt_key,
                            "hide_flag": obstacle.hide_flag,
                            "irreversible": obstacle.kind.irreversible,
                        }
                        if obstacle is not None
                        else {}
                    ),
                },
            )
        )
    return out


def grass_patches(state: MapState) -> list[tuple[tuple[int, int], ...]]:
    """Connected tall-grass components, in stable map-coordinate order."""
    grass = {
        (x, y)
        for y in range(state.layout.height)
        for x in range(state.layout.width)
        if state.tile(x, y).tall_grass
    }
    patches: list[tuple[tuple[int, int], ...]] = []
    while grass:
        start = min(grass)
        grass.remove(start)
        todo = [start]
        patch = [start]
        while todo:
            x, y = todo.pop()
            for nxt in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if nxt in grass:
                    grass.remove(nxt)
                    todo.append(nxt)
                    patch.append(nxt)
        patches.append(tuple(sorted(patch)))
    return patches


def _standable(nav: N.Navigator, search: N.Search, xy: tuple[int, int]) -> bool:
    """Can a training run stop on ``xy``? Reachable, and stepping on it stays in the map.

    ``plan_target`` refuses a terminal node (a warp event or a map-connection ring tile: the
    path ends there because stepping on it leaves the map) as a standing place for a ``none``
    target, while ``nav.step`` still walks onto it.  A run endpoint taken from such a tile is
    offered as executable and then fails ``unreachable:no_path`` at its second hop (Victory Road
    1F, the stairs tile at 11:20: train:10:20, live-1100/live-1103).

    The terminal node test alone is not enough: when the player happens to stand ON the stairs
    tile it is the search start at cost 0 and never marked terminal, so the pair was offered
    again (live-1104 00:15:03Z after the first fix).  Ask the tile itself instead.
    """
    node = search.best_at(*xy)
    if node is None:
        return False
    return nav.warp_at(xy[0], xy[1], node[2]) is None and node not in search.terminal


def grass_targets(
    state: MapState, nav: N.Navigator, *, surf_capable: bool = False
) -> list[Target]:
    """One committed run per reachable tall-grass patch.

    A patch is surfaced when its tiles are reached on foot **or** -- for a Surf-capable player
    -- reachable once Surf unlocks a separating water moat.  Without this, an interior patch
    fenced by surf water (public incident 20261204T225845.524565Z-NAV_GAP, Kindle Road on One
    Island) is silently dropped and a ``train`` objective over it gets NO walk/grass reach at
    all, so the player churns on edge/surf/warp instead of committing to the grind.  Legality
    is not loosened here: the emitted target still goes through ``_option``'s strict plan /
    needs_surf relaxation path, so a surf-fenced patch stays a real ``needs_surf`` diagnostic
    (not a fabricated executable walk) until the player actually crosses.
    """
    out: list[Target] = []
    search = nav.search()
    surf_search = None
    for patch in grass_patches(state):
        on_foot = [xy for xy in patch if _standable(nav, search, xy)]
        if len(on_foot) < 2 and len(patch) >= 2 and surf_capable:
            if surf_search is None:
                surf_search = _surf_reachable_search(nav)
            on_foot = [xy for xy in patch if _standable(nav, surf_search, xy)]
        if len(on_foot) < 2:
            continue
        first, last = on_foot[0], on_foot[-1]
        out.append(
            Target(
                f"grass:{first[0]}:{first[1]}",
                "grass",
                "none",
                "Train in this tall-grass patch",
                (Approach(first), Approach(last)),
                at=first,
                info={"patch": patch, "endpoints": (first, last), "map_name": state.identity.name},
            )
        )
    return out


def _surf_reachable_search(nav: N.Navigator) -> N.Search:
    """The map's reachability when Surf alone is unlocked (a separating water moat becomes
    crossable); live blockers (statics, wanderers, rocks) stay in, so it never invents a path
    through something only a second, unrelated relaxation would remove."""
    return N.Navigator(nav.state, N.Constraints(water=True)).search()


def cave_training_targets(state: MapState, nav: N.Navigator) -> list[Target]:
    """Offer one nearby bounded run on non-grass, land-encounter tiles.

    FireRed's map-header ``cave`` flag means "requires Flash", not "is an underground map";
    Victory Road therefore reports ``cave == 0``.  The tile encounter attribute is the ROM-backed
    fact that matters.  Tall grass is left to :func:`grass_targets`.
    """
    floor = {
        (x, y)
        for y in range(state.layout.height)
        for x in range(state.layout.width)
        if state.tile(x, y).encounter == "land"
        and state.tile(x, y).walkable
        and not state.tile(x, y).tall_grass
    }
    search = nav.search()
    pairs: list[tuple[int, int, tuple[int, int], tuple[int, int]]] = []
    direction = {(1, 0): "E", (0, 1): "S"}
    reverse = {"E": "W", "S": "N"}
    for first in sorted(floor):
        if not _standable(nav, search, first):
            continue
        node = search.best_at(*first)
        for vector, facing in direction.items():
            last = first[0] + vector[0], first[1] + vector[1]
            if last not in floor or not _standable(nav, search, last):
                continue
            forward = nav.step(node, facing)
            if forward is None or forward[0][:2] != last:
                continue
            back = nav.step(forward[0], reverse[facing])
            if back is None or back[0][:2] != first:
                continue
            last_node = search.best_at(*last)
            pairs.append((min(search.cost[node], search.cost[last_node]),
                          max(search.cost[node], search.cost[last_node]), first, last))  # fmt: skip
    if not pairs:
        return []
    _near, _far, first, last = min(pairs)
    return [
        Target(
            f"train:{first[0]}:{first[1]}",
            "grass",
            "none",
            "Train here on the encounter-enabled floor",
            (Approach(first), Approach(last)),
            at=first,
            info={
                "patch": (first, last),
                "endpoints": (first, last),
                "map_name": state.identity.name,
                "surface": "cave",
            },
        )
    ]


def water_training_targets(state: MapState, nav: N.Navigator) -> list[Target]:
    """Offer one committed surf-training run on the reachable open water.

    Public incident 20261205T000340.124428Z-RUN_CHURN / 20261205T010000.000000Z-SINGLE_TILE_NAV:
    a Surf-capable player on a ``train`` objective got only SINGLE-TILE ``tile:`` moves (the
    endpoints of the straight swim lines inside the current patch), so the agent hopped
    14:18/15:18/15:19 forever instead of committing to a run.  Wild encounters trigger on
    open water, so the fix is a dedicated target whose run poles are the two farthest
    reachable water tiles; the ``WALK_IN_GRASS`` executor then loops between them (rolling
    encounter steps) until a battle or its step bound -- a committed multi-step ``reach:``
    rather than a micro-managed one-tile hop.  Surf-only maps (deep ocean between islands)
    report ``grass == 0`` and have no tall grass, so this is the trainer's water analogue of
    ``grass_targets`` / ``cave_training_targets``.
    """
    p = state.player
    if p is None or not p.surfing:
        return []
    from pokegent.actions.field.surf.nav import is_swimmer

    search = nav.search()
    reachable: set[tuple[int, int]] = set()
    for y in range(state.layout.height):
        for x in range(state.layout.width):
            tile = state.tile(x, y)
            if not tile.surfable:
                continue
            node = search.best_at(x, y)
            if (
                node is not None
                and _standable(nav, search, (x, y))  # a warp tile leaves the map: not a pole
                and is_swimmer(nav, node)  # is_swimmer excludes waterfalls
            ):
                reachable.add((x, y))
    if len(reachable) < 2:
        return []
    # The farthest reachable pair is the run pole.  Iterate a coordinate-sorted copy so an
    # equidistant tie resolves to the printable (lexicographically first) pair instead of a
    # hash-order artifact of the ``reachable`` set (PR#542 serves a *deterministic* run).
    first = last = None
    span = -1
    for a in sorted(reachable):
        for b in sorted(reachable):
            dist = abs(a[0] - b[0]) + abs(a[1] - b[1])
            if dist > span:
                span, first, last = dist, a, b
    if first is None or last is None or span < 1:
        return []
    return [
        Target(
            f"reach:{first[0]}:{first[1]}",
            "grass",
            "none",
            "Surf-train on this open water (commit to the run)",
            (Approach(first), Approach(last)),
            at=first,
            info={
                "patch": (first, last),
                "endpoints": (first, last),
                "map_name": state.identity.name,
                "surface": "water",
            },
        )
    ]


def sign_targets(state: MapState, nav: N.Navigator) -> list[Target]:
    out = []
    for bg in state.bg_events:
        if bg.kind != "sign":
            continue  # hidden items / secret bases are not offered (spec 7.1 discovery policy)
        approaches = tuple(
            Approach(stand, face)
            for stand, face in nav.interaction_approaches(
                (bg.x, bg.y), face_only=bg.sign_facing, counter_ok=False
            )
        )
        out.append(
            Target(
                f"sign:{bg.index}",
                "sign",
                "talk",
                "Read the sign",
                approaches,
                at=(bg.x, bg.y),
                info={"bg": bg.index, "script_ptr": bg.script_ptr},
            )
        )
    return out


def pc_targets(state: MapState, nav: N.Navigator) -> list[Target]:
    """Return ROM furniture tiles whose field script opens the Pokemon PC.

    Centers and the player's house expose the PC as a background/object script rather than a
    normal object event.  The metatile behavior is the stable ROM identity, so this deliberately
    scans the map grid instead of guessing a map name or coordinates.
    """
    out: list[Target] = []
    for y in range(state.layout.height):
        for x in range(state.layout.width):
            tile = state.tile(x, y)
            if tile.interactive != "pc":
                continue
            approaches = tuple(
                Approach(stand, face)
                for stand, face in nav.interaction_approaches((x, y), counter_ok=False)
            )
            if approaches:
                out.append(
                    Target(
                        f"use_pc:{x}:{y}",
                        "pc",
                        "talk",
                        "Use the PC",
                        approaches,
                        at=(x, y),
                        info={"x": x, "y": y, "role": "pc"},
                    )
                )
    return out


def tile_target(
    state: MapState, x: int, y: int, *, warp_step: bool = False
) -> Target:
    # A ``reach`` objective onto a step-trigger warp tile (a cave door, ladder or warp pad,
    # e.g. the Lorelei cave door at Indigo Plateau PC 1F tile (4,1)) must surface as a
    # walk/stand ONTO the tile so the step warp fires.  ``final="none"`` (the plain tile
    # default) is refused by :func:`plan_target` on any terminal tile ("a warp tile on the
    # way is a trap, not a standing place"), so from anywhere not already on the tile there
    # was no exposed walk and the step trigger never fired.  The builder marks ONLY the
    # active objective's DESTINATION tile as ``warp_step`` (walk onto that step warp to fire
    # it): a pass-through warp tile on a forward-walk / corridor-frontier path is never a
    # standing place, so it must not surface as a competing route step (route decider #132
    # regression).  Door tiles are entered by standing south and pressing A, never by
    # walking onto them, so they stay ``"none"`` even as a destination. Only an
    # explicitly known, static step trigger can bind a fixed destination here.
    # Directional, scripted, unknown and dynamic warps retain their typed path.
    # Same-map warps also need that path: map-key-only verification cannot prove arrival.
    final = "none"
    step_warp = None
    if warp_step:
        step_warp = next((
            w for w in state.warps
            if w.x == x and w.y == y and w.trigger == "step" and not w.dynamic
            and (w.dest_group, w.dest_number) != (state.identity.group, state.identity.number)
        ), None)
        final = "step" if step_warp is not None else "none"
    info: dict[str, object] = {"x": x, "y": y}
    if step_warp is not None:
        # Expose the step warp's destination so the builder can bind the tile reach to
        # ``field.warp_done``: stepping onto the cave door warps OUT of this map, so the
        # reach only completes once warp_done verifies arrival in the destination map.
        info.update(
            warp_index=step_warp.index,
            dest=(step_warp.dest_group, step_warp.dest_number),
            dest_warp=step_warp.dest_warp_id,
        )
    approaches: tuple[Approach, ...] = (Approach((x, y), None),)
    if step_warp is not None:
        # A coordinate reach onto an impassable cave/door step-warp tile (collision set, so no
        # search node AT the tile) cannot plan a stand on (x, y); the step warp only fires when
        # the avatar steps FROM an adjacent walkable stand ONTO the door.  Reuse exactly the
        # validated adjacent approach ``warp_target`` already returns (``_step_warp_approaches``)
        # so a ``reach``/WALK_TO objective enters the cave/door the same way the typed warp option
        # does, instead of surfacing only the unplannable stand that produced ``map_unchanged``.
        approaches = _step_warp_approaches(state, N.Navigator(state), (x, y))
    return Target(
        f"tile:{x}:{y}",
        "tile",
        final,
        f"Walk to a specific spot of this area ({x}, {y})",
        approaches,
        at=(x, y),
        info=info,
    )


def enumerate_targets(
    state: MapState,
    nav: N.Navigator,
    *,
    tiles: tuple[tuple[int, int], ...] = (),
    warp_step_tiles: frozenset[tuple[int, int]] = frozenset(),
    training: bool = False,
    required_npc: int | None = None,
    exempt_required_npc_hidden: bool = False,
    claimable_collect_npcs: frozenset[int] = frozenset(),
    surf_capable: bool = False,
) -> list[Target]:
    targets = [warp_target(state, nav, w) for w in state.warps]
    targets += edge_targets(state)
    targets += obstacle_targets(state, nav)
    targets += grass_targets(state, nav, surf_capable=surf_capable)
    if training:
        targets += cave_training_targets(state, nav)
        targets += water_training_targets(state, nav)
    targets += object_targets(
        state, nav, required_npc=required_npc,
        exempt_required_npc_hidden=exempt_required_npc_hidden,
        claimable_collect_npcs=claimable_collect_npcs,
    )
    targets += pc_targets(state, nav)
    # Hidden items remain adapter facts, but their walk/face/dialog interaction is not
    # represented by the proven executable target contract yet.
    targets += sign_targets(state, nav)
    targets += [
        tile_target(state, x, y, warp_step=(x, y) in warp_step_tiles)
        for x, y in tiles
    ]
    return targets


# -- planning -------------------------------------------------------------------------------------


def plan_target(nav: N.Navigator, search: N.Search, target: Target) -> Plan | None:
    """Cheapest way to the target on ``search``; ``None`` if no approach is reachable."""
    best: tuple[int, Plan] | None = None
    if target.final == "edge":
        # Prefer the pinned seam tile when a real crossing sits exactly there (it names the
        # one tile _edge_seam resolved for this connection), but never let a rock/unwalkable
        # pinned tile hide the connection: fall back to any crossing inside the connection's
        # half-open span on the same edge (#505).
        pinned: tuple[int, Plan] | None = None
        span_start = target.info.get("span_start")
        span_end = target.info.get("span_end")
        for node, cost in search.cost.items():
            move = (search.parent.get(node) or (None, None))[1]
            if move is None or move.connection != target.edge:
                continue
            if target.at is not None and move.src == target.at:
                moves = search.path_to(node)
                plan = Plan(target, moves, Approach(move.dst, None), cost, None)
                if pinned is None or (cost, len(moves)) < (pinned[0], pinned[1].length):
                    pinned = (cost, plan)
                continue
            if span_start is not None and span_end is not None:
                along = move.src[1] if target.edge in ("W", "E") else move.src[0]
                if not (span_start <= along < span_end):
                    continue
            moves = search.path_to(node)
            plan = Plan(target, moves, Approach(move.dst, None), cost, None)
            if best is None or (cost, len(moves)) < (best[0], best[1].length):
                best = (cost, plan)
        if pinned is not None:
            return pinned[1]
        return best[1] if best else None

    if target.info.get("ride"):
        return _ride_plan(nav, search, target)
    facing_now = nav.state.player.facing if nav.state.player else None
    for approach in target.approaches:
        node = search.best_at(*approach.stand)
        if node is None:
            continue
        if target.final == "step" and approach.stand == target.at and node == search.start:
            # standing ON the warp tile (a mat arrival): stepping on it warps, so step off and back
            replay = _step_off_and_back(nav, search.start)
            if replay is None:
                continue
            moves = replay
            cost = sum(m.cost for m in moves)
            plan = Plan(target, moves, approach, cost, None)
            if best is None or (cost, len(moves)) < (best[0], best[1].length):
                best = (cost, plan)
            continue
        if node in search.terminal and target.final not in ("step", "hold"):
            continue  # a warp tile on the way is a trap, not a standing place
        moves = search.path_to(node)
        last_dir = moves[-1].direction if moves else facing_now
        turn = None
        if approach.face is not None and last_dir != approach.face:
            turn = approach.face
        cost = search.cost[node] + (1 if turn else 0)
        plan = Plan(target, moves, approach, cost, turn)
        key = (cost, len(moves))
        if best is None or key < (best[0], best[1].length):
            best = (cost, plan)
    return best[1] if best else None


def ride_target(x: int, y: int) -> Target:
    """Step onto a tile that carries the player along (spinner, ice, current) and ride it out."""
    return Target(f"tile:{x}:{y}", "tile", "none", f"Step onto {x},{y}", (), at=(x, y),
                  info={"x": x, "y": y, "ride": True})  # fmt: skip


def _ride_plan(nav: N.Navigator, search: N.Search, target: Target) -> Plan | None:
    best: Plan | None = None
    x, y = target.at
    for direction, (vx, vy) in K.VECTOR.items():
        node = search.best_at(x - vx, y - vy)
        step = nav.step(node, direction) if node is not None else None
        if step is None or step[1].forced_tiles[:1] != (target.at,) or node in search.terminal:
            continue
        cost = search.cost[node] + step[1].cost
        if best is None or cost < best.cost:
            best = Plan(target, (*search.path_to(node), step[1]),
                        Approach(step[1].dst, None), cost, None)  # fmt: skip
    return best


def _step_off_and_back(nav: N.Navigator, start: N.Node) -> tuple[N.Move, ...] | None:
    best: tuple[int, tuple[N.Move, ...]] | None = None
    for d in N.DIRECTIONS:
        out = nav.step(start, d)
        if out is None or out[1].warp_index is not None or out[1].connection is not None:
            continue
        node, first = out
        back = nav.step(node, N.OPPOSITE[d])
        if back is None or back[1].dst != (start[0], start[1]) or back[1].warp_index is None:
            continue
        cost = first.cost + back[1].cost
        if best is None or cost < best[0]:
            best = (cost, (first, back[1]))
    return best[1] if best else None


def unreachable_reason(state: MapState, target: Target, base: N.Navigator) -> str:
    """Typed reason a target has no path now: the first cumulative relaxation that creates one.

    The ladder names the narrowest thing missing, ending at ``forced_movement`` (forced tiles are
    all the route needs) / ``forced_blocked_by_static`` (an item ball or standing NPC sits on the
    forced run) / ``forced_needs_field_move``, and only then the cumulative catch-all; a target
    nothing relaxes is ``no_path``.
    """
    for reason, constraints in N.relaxation_levels():
        nav = N.Navigator(state, constraints)
        search = nav.search()
        if plan_target(nav, search, target) is not None:
            return reason
    return "no_path"
