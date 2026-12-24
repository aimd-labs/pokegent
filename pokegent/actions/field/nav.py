"""Local navigation on a :class:`MapState`: the game's collision rules as a graph, and Dijkstra/A*.

``Navigator`` is a fast re-statement of
:func:`pokegent.games.gen3.firered.maps.map_motion.predict_step` for
planning (one call there costs far too much for a flood fill over a whole map), plus the three
things a planner needs and a single step prediction does not:

* the player's **elevation travels with the node** (bridges, cave floors): a node is ``(x, y,
  elevation)``;
* **object blockers** are classified (wandering NPC, static NPC/item ball, cut tree / smash rock /
  boulder / Snorlax) so a path can say *why* a target is not reachable;
* tiles that start something are **terminal**: a warp event tile ends the path (stepping on it
warps),
  forced-movement tiles (ice, slide, current, conveyor, spinner) and water are not walked.

Historical local validation compared this module with ``predict_step`` over real maps:
whenever this module said a step moved, ``predict_step`` agreed.

Costs are heuristics (distance, encounter risk, script tiles) and exchangeable; nothing here decides
strategy.
"""

from __future__ import annotations

import heapq
import threading
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass, field

from pokegent.actions.field.surf import nav as surf_nav
from pokegent.games.gen3.firered.maps import map_constants as K
from pokegent.games.gen3.firered.maps.map_behaviors import BehaviorInfo, behavior_info, blocks_side
from pokegent.games.gen3.firered.maps.map_motion import _walk_into_signpost, traverse_forced
from pokegent.games.gen3.firered.maps.map_schema import Facing, MapObject, MapState, WarpInfo
from pokegent.games.gen3.firered.maps.map_surf import LAND_ELEVATION
from pokegent.games.gen3.firered.maps.obstacles import KINDS, ROLES

DIRECTIONS: tuple[Facing, ...] = ("N", "S", "W", "E")
VECTOR = K.VECTOR
OPPOSITE = K.OPPOSITE

# Encounter rolls can seize control of a route macro for a whole battle.  Make a safe detour
# preferable to every practical same-map shortcut, while still allowing the route when the risky
# terrain is the only way through.  The ROM attribute covers both land and water encounters.
ENCOUNTER_COST = 10_000
GRASS_COST = ENCOUNTER_COST  # compatibility name for callers/tests that describe land encounters
SCRIPT_TILE_COST = 12  # an active coordinate event takes the controls
SIGN_COST = 4  # a detour this long is better than a sign box nobody asked for
LEDGE_COST = 2

#: movement types of objects that walk (their tile changes); everything else stays where it is
MOBILE_MOVEMENT = frozenset(
    {
        "wander_around",
        "wander_up_and_down",
        "wander_down_and_up",
        "wander_left_and_right",
        "wander_right_and_left",
        "walk_up_and_down",
        "walk_down_and_up",
        "walk_left_and_right",
        "walk_right_and_left",
        "copy_player",
    }
)
OBSTACLE_ROLES = ROLES
#: obstacle role -> the field capability that would clear it (reported, never exercised here)
OBSTACLE_CAPABILITY = {role: kind.requirement_key for role, kind in KINDS.items()}


def is_mobile(obj: MapObject) -> bool:
    """An object that may leave its tile (wandering/walking NPC)."""
    if obj.movement_type_name in MOBILE_MOVEMENT:
        return True
    return obj.movement_type_name is None and (obj.range_x > 0 or obj.range_y > 0)


def first_static_blocker(
    state: MapState,
    tiles: Iterable[tuple[int, int]],
    *,
    elevation: int | None = None,
) -> MapObject | None:
    """The first static object (item ball / standing NPC) standing on ``tiles``.

    Names the prerequisite behind a ``forced_blocked_by_static`` verdict — the object a forced run
    stops on, which the player has to collect or wait out before the route opens.

    ``elevation`` is the mover's elevation. An object the mover cannot reach from there (an item
    ball on another elevation) does not stop the run, so it must not be named as the prerequisite:
    the navigator gates on elevation compatibility and this report has to agree with it.
    """
    blockers = state.blocker_positions()
    for tile in tiles:
        for obj in blockers.get(tile, ()):
            if obj.role in OBSTACLE_ROLES or is_mobile(obj):
                continue
            if elevation is not None and not _compatible(
                elevation, obj.live.elevation if obj.live is not None else obj.elevation
            ):
                continue
            return obj
    return None


@dataclass(frozen=True)
class Constraints:
    """Which obstacles stop a path. The default is the world as it is right now."""

    wanderers: bool = True  # walking NPCs block (at their current and previous tile)
    leaving: bool = True  # so does the tile a walking NPC is just stepping off
    statics: bool = True  # standing NPCs / item balls block (they never leave their tile)
    obstacles: bool = True  # cut trees, smash rocks, boulders, Snorlax block
    water: bool = False  # surfable water / waterfall tiles are walkable (never true in reality)
    forced: bool = False  # ice, slide, current, conveyor, spinner tiles are walkable


@dataclass(frozen=True)
class Move:
    direction: Facing
    src: tuple[int, int]
    dst: tuple[int, int]  # where the player stands after (the landing tile of a ledge jump)
    kind: str  # "walk" | "ledge" | "forced"
    cost: int
    grass: bool = False
    encounter_tiles: int = 0
    script: bool = False  # an active coordinate event sits on the destination
    connection: str | None = None  # the destination is in the ring of this connection (N/S/W/E)
    warp_index: int | None = None  # the destination tile carries this warp event
    behavior_name: str = ""
    forced_tiles: tuple[tuple[int, int], ...] = ()
    forced_landing: tuple[int, int] | None = None


Node = tuple[int, int, int]  # x, y, elevation
_UNREACHED = 1 << 30


@dataclass
class Search:
    """Result of one Dijkstra run from the player."""

    start: Node
    cost: dict[Node, int] = field(default_factory=dict)
    parent: dict[Node, tuple[Node, Move] | None] = field(default_factory=dict)
    terminal: set[Node] = field(default_factory=set)

    def _index(self) -> dict[tuple[int, int], list[Node]]:
        index = self.__dict__.get("_by_xy")
        if index is None or self.__dict__.get("_indexed") != len(self.cost):
            index = {}
            for node in self.cost:
                index.setdefault((node[0], node[1]), []).append(node)
            self.__dict__["_by_xy"] = index
            self.__dict__["_indexed"] = len(self.cost)
        return index

    def nodes_at(self, x: int, y: int) -> list[Node]:
        return self._index().get((x, y), [])

    def best_at(self, x: int, y: int) -> Node | None:
        nodes = self.nodes_at(x, y)
        return min(nodes, key=lambda n: self.cost[n]) if nodes else None

    def path_to(self, node: Node) -> tuple[Move, ...]:
        moves: list[Move] = []
        cur: Node | None = node
        while cur is not None:
            entry = self.parent.get(cur)
            if entry is None:
                break
            cur, move = entry
            moves.append(move)
        moves.reverse()
        return tuple(moves)


def _compatible(a: int, b: int) -> bool:
    return a == 0 or b == 0 or a == b


@dataclass(frozen=True, slots=True)
class _TileFacts:
    """Everything one step needs to know about a tile, resolved once per navigator."""

    outside: bool
    collision: int
    elevation: int
    info: BehaviorInfo
    risk: int  # 1 on encounter-risk terrain
    water: bool  # surfable or waterfall
    swims: bool  # a node here is a swimmer unless it stands at the land elevation
    forced: bool
    connection: str | None
    script: bool
    warps: tuple[WarpInfo, ...]
    blocked: bool  # some object stands here (its category still depends on the elevation)


class SearchCache:
    """Finished searches by map *content*, so an unchanged world is flooded only once.

    The runner builds a frame, and the executor builds it again from a fresh snapshot right before
    the input. The key is :attr:`MapState.digest` of that fresh snapshot, never object identity or
    age: any relevant change (player, object, warp, script tile, grid) is a different key, so a hit
    returns exactly what a new search would. A :class:`Search` is read-only once returned.
    """

    def __init__(self, size: int = 16) -> None:
        self.size = size
        self.hits = self.misses = 0
        self._entries: OrderedDict[tuple, Search] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: tuple) -> Search | None:
        with self._lock:
            found = self._entries.get(key)
            if found is None:
                self.misses += 1
                return None
            self.hits += 1
            self._entries.move_to_end(key)
            return found

    def put(self, key: tuple, search: Search) -> None:
        with self._lock:
            self._entries[key] = search
            self._entries.move_to_end(key)
            while len(self._entries) > self.size:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self.hits = self.misses = 0


SEARCH_CACHE = SearchCache()


class Navigator:
    """Passability and shortest paths for one map state under :class:`Constraints`."""

    def __init__(self, state: MapState, constraints: Constraints | None = None) -> None:
        if state.player is None:
            raise ValueError("navigation needs a live map state (a player placement)")
        self.state = state
        self.constraints = constraints or Constraints()
        self._blockers = self._classify_blockers(state)
        self._warps: dict[tuple[int, int], list[WarpInfo]] = {}
        for warp in state.warps:
            self._warps.setdefault((warp.x, warp.y), []).append(warp)
        self._script_tiles = {(c.x, c.y) for c in state.coord_events if c.active}
        self._tile_cache: dict[tuple[int, int], tuple] = {}
        self._facts_cache: dict[tuple[int, int], _TileFacts] = {}

    # -- static per-tile facts (cached) ---------------------------------------------------------

    def _tile(self, x: int, y: int) -> tuple:
        cached = self._tile_cache.get((x, y))
        if cached is None:
            st = self.state
            undefined = st.raw_block(x, y) == K.MAPGRID_UNDEFINED
            outside = undefined or st.border_id(x, y) == -1
            beh = st.behavior(x, y)
            cached = (outside, st.collision(x, y), st.elevation(x, y), behavior_info(beh))
            self._tile_cache[(x, y)] = cached
        return cached

    def _facts(self, x: int, y: int) -> _TileFacts:
        facts = self._facts_cache.get((x, y))
        if facts is None:
            outside, collision, elevation, info = self._tile(x, y)
            facts = self._facts_cache[(x, y)] = _TileFacts(
                outside=outside,
                collision=collision,
                elevation=elevation,
                info=info,
                risk=int(self.encounter_risk_at(x, y)),
                water=info.surfable or info.waterfall,
                swims=info.surfable and not info.waterfall,
                forced=info.forced is not None
                or info.ice
                or info.kind in ("slide", "spin", "conveyor"),
                connection=self._connection_of(x, y),
                script=(x, y) in self._script_tiles,
                warps=tuple(self._warps.get((x, y), ())),
                blocked=(x, y) in self._blockers,
            )
        return facts

    def encounter_at(self, x: int, y: int) -> bool:
        """Whether the ROM marks this tile for a land or water encounter roll."""
        attrs = self.state.attributes(x, y)
        value = (attrs & K.ATTR_ENCOUNTER_MASK) >> K.ATTR_ENCOUNTER_SHIFT
        return value in K.ENCOUNTER_NAMES and K.ENCOUNTER_NAMES[value] != "none"

    def encounter_risk_at(self, x: int, y: int) -> bool:
        """Encounter-risk terrain, retaining tall grass as a conservative fallback."""
        return self.encounter_at(x, y) or self._tile(x, y)[3].tall_grass

    def _classify_blockers(self, state: MapState) -> dict[tuple[int, int], list[tuple[str, int]]]:
        """tile -> [(category, elevation)] with category ``npc`` / ``wanderer`` / ``obstacle``."""
        out: dict[tuple[int, int], list[tuple[str, int]]] = {}
        for tile, objs in state.blocker_positions().items():
            for obj in objs:
                if obj.role in OBSTACLE_ROLES:
                    category = "obstacle"
                elif is_mobile(obj):
                    category = "wanderer" if tile == (obj.x, obj.y) else "leaving"
                else:
                    category = "npc"
                elevation = obj.live.elevation if obj.live is not None else obj.elevation
                out.setdefault(tile, []).append((category, elevation))
        return out

    def blocker_category(self, x: int, y: int, elevation: int) -> str | None:
        """Why an object stops a mover of ``elevation`` on this tile (``None``: free)."""
        for category, obj_elevation in self._blockers.get((x, y), ()):
            if not _compatible(elevation, obj_elevation):
                continue
            if category == "obstacle" and not self.constraints.obstacles:
                continue
            if category == "npc" and not self.constraints.statics:
                continue
            if category == "wanderer" and not self.constraints.wanderers:
                continue
            if category == "leaving" and not (
                    self.constraints.leaving and self.constraints.wanderers):
                continue
            return category
        return None

    def _static_blocker_at(self, tile: tuple[int, int], e: int) -> bool:
        """Whether a static object stops a forced run on ``tile`` for a mover at elevation ``e``."""
        tile_elevation = self.state.elevation(*tile)
        return (
            self.blocker_category(*tile, e if tile_elevation == 15 else tile_elevation)
            is not None
        )

    def warp_at(self, x: int, y: int, elevation: int) -> WarpInfo | None:
        for warp in self._warps.get((x, y), ()):
            if warp.elevation in (0, elevation):
                return warp
        return None

    # -- one step -------------------------------------------------------------------------------

    def step(self, node: Node, d: Facing) -> tuple[Node, Move] | None:
        """The move from ``node`` in direction ``d``, or ``None`` if the player cannot make it."""
        return self._step(node, d, 0, None)

    def _step(
        self, node: Node, d: Facing, spent: int, best: dict[Node, int] | None
    ) -> tuple[Node, Move] | None:
        """:meth:`step`; with ``best`` a plain walk that cannot improve on it is dropped early.

        The search and every single-step caller share these rules. ``spent`` is the cost of
        reaching ``node``; the early drop only saves building a :class:`Move` the search would
        throw away.
        """
        x, y, e = node
        here = self._facts(x, y)
        if here.swims and e != LAND_ELEVATION:  # the surf rules (actions/field/surf/nav.py)
            return surf_nav.surf_step(self, node, d)
        vx, vy = VECTOR[d]
        nx, ny = x + vx, y + vy
        there = self._facts(nx, ny)
        if there.outside:
            return None
        info = there.info
        if (
            self.constraints.water
            and info.surfable
            and (mounted := surf_nav.mount_step(self, node, d))
        ):
            return mounted  # relaxation only: "Surf would unlock this" (never an executable move)
        if info.ledge == d:
            return self._ledge(node, d, (nx, ny))
        warp = None
        for candidate in there.warps:
            if candidate.elevation in (0, e):
                warp = candidate
                break
        if d == "N" and info.kind == "door" and warp is not None:
            return None  # TryDoorWarp: the press warps, it never walks onto the door tile
        if info.kind == "sign" and _walk_into_signpost(self.state, (nx, ny), d):
            return None  # TrySetUpWalkIntoSignpostScript runs before a north/south walk
        if there.collision:
            return None
        if d in here.info.blocked_sides or OPPOSITE[d] in info.blocked_sides:
            return None
        map_elev = there.elevation
        # IsElevationMismatchAt (src/event_object_movement.c:8346-8351) returns FALSE when
        # the mover's currentElevation is 0, and 15 is the wildcard/elevator level: neither
        # has an elevation mismatch. Elevation-0 tiles (rock stairs, cave floors, bridges)
        # are the game's conduit between elevation regions, so a mover standing on one may
        # step onto any elevation.
        if e not in (0, 15) and map_elev not in (0, 15) and map_elev != e:
            return None
        if there.blocked and self.blocker_category(nx, ny, e) is not None:
            return None
        if there.water and not self.constraints.water:
            return None
        if there.forced:
            return self._forced_step(node, d, info) if self.constraints.forced else None
        nxt = (nx, ny, e if map_elev == 15 else map_elev)
        cost = 1 + ENCOUNTER_COST * there.risk + (SCRIPT_TILE_COST if there.script else 0)
        beyond = nx, ny + K.VECTOR[d][1]
        if self._facts(*beyond).info.kind == "sign" and _walk_into_signpost(
            self.state, beyond, d
        ):
            cost += SIGN_COST  # a step north or south that ends before a sign opens it by itself
        if best is not None and spent + cost >= best.get(nxt, _UNREACHED):
            return None
        return nxt, Move(
            direction=d,
            src=(x, y),
            dst=(nx, ny),
            kind="walk",
            cost=cost,
            grass=info.tall_grass,
            encounter_tiles=there.risk,
            script=there.script,
            connection=there.connection,
            warp_index=warp.index if warp is not None else None,
            behavior_name=info.name,
        )

    def _forced_step(self, node: Node, d: Facing, info: BehaviorInfo) -> tuple[Node, Move] | None:
        """A step onto ice, a slide, a spinner or a conveyor: one move to where the ride ends."""
        x, y, e = node
        traversal = traverse_forced(self.state, d, from_xy=(x, y))
        if traversal is None or traversal.loop:
            return None
        # A forced run does not pass through what blocks it. ``traverse_forced`` only knows live
        # objects, so a static blocker (item ball, standing NPC) or a warp tile inside the run would
        # otherwise be slid over: the plan would stall on the first slide. Stop the run at the first
        # such tile, as the game does, and refuse a run that never leaves its own start tile (that
        # is not progress).
        #
        # The landing and every executed-path field (tiles, cost, encounter risk, grass) come from
        # this one prefix. Reading the untruncated run next to a truncated landing paid for steps
        # the player never takes and described a path the run does not follow.
        stop = next(
            (
                index
                for index, tile in enumerate(traversal.tiles)
                if self.warp_at(*tile, e) is not None or self._static_blocker_at(tile, e)
            ),
            len(traversal.tiles),
        )
        run = traversal.tiles[:stop]
        if not run:
            return None
        destination = run[-1]
        map_elev = self.state.elevation(*destination)
        warp = self.warp_at(*destination, e)
        encounter_tiles = sum(self.encounter_risk_at(*tile) for tile in run)
        script = destination in self._script_tiles
        move = Move(
            direction=d,
            src=(x, y),
            dst=destination,
            kind="forced",
            cost=len(run)
            + ENCOUNTER_COST * encounter_tiles
            + (SCRIPT_TILE_COST if script else 0),
            grass=info.tall_grass
            or any(self._tile(*tile)[3].tall_grass for tile in run),
            encounter_tiles=encounter_tiles,
            script=script,
            connection=self._connection_of(*destination),
            warp_index=warp.index if warp is not None else None,
            behavior_name=info.name,
            forced_tiles=run,
            forced_landing=destination,
        )
        return (destination[0], destination[1], e if map_elev == 15 else map_elev), move

    def _ledge(self, node: Node, d: Facing, over: tuple[int, int]) -> tuple[Node, Move] | None:
        x, y, e = node
        vx, vy = VECTOR[d]
        lx, ly = over[0] + vx, over[1] + vy
        outside, collision, map_elev, info = self._tile(lx, ly)
        if outside or collision or info.surfable or info.waterfall:
            return None
        if self.blocker_category(lx, ly, e) is not None or self.warp_at(lx, ly, e) is not None:
            return None
        if self.blocker_category(over[0], over[1], e) is not None:
            return None
        ne = e if map_elev == 15 else map_elev
        move = Move(
            direction=d,
            src=(x, y),
            dst=(lx, ly),
            kind="ledge",
            cost=LEDGE_COST,
            grass=info.tall_grass,
            behavior_name=self._tile(*over)[3].name,
        )
        return (lx, ly, ne), move

    def _edge_blocked(self, sx: int, sy: int, dx: int, dy: int, d: Facing) -> bool:
        st = self.state
        return blocks_side(st.behavior(sx, sy), d) or blocks_side(st.behavior(dx, dy), OPPOSITE[d])

    def _connection_of(self, x: int, y: int) -> str | None:
        lay = self.state.layout
        if 0 <= x < lay.width and 0 <= y < lay.height:
            return None
        return {1: "S", 2: "N", 3: "W", 4: "E"}.get(self.state.border_id(x, y))

    # -- search ---------------------------------------------------------------------------------

    def start_node(self) -> Node:
        p = self.state.player
        assert p is not None
        return (p.avatar_x, p.avatar_y, p.elevation)

    def ordinary_land_move(self, move: Move) -> bool:
        """Conservative goal-less walk edge, including its destination tile."""
        outside, _collision, _elevation, info = self._tile(*move.dst)
        return (
            move.kind == "walk"
            and move.warp_index is None
            and move.connection is None
            and not move.script
            and not outside
            and info.kind != "unknown"
            and not (info.surfable or info.waterfall or info.ice)
            and info.warp_trigger is None
            and info.ledge is None
            and info.forced is None
        )

    def search(self, *, limit: int = 20000, ordinary_land: bool = False) -> Search:
        """Dijkstra from the player. Terminal nodes (a warp tile, a connection ring tile) are
        recorded with their cost but not expanded. The result is shared: treat it as read-only."""
        key = (self.state.digest, self.constraints, limit, ordinary_land)
        found = SEARCH_CACHE.get(key)
        if found is None:
            found = self._search(limit, ordinary_land)
            SEARCH_CACHE.put(key, found)
        return found

    def _search(self, limit: int, ordinary_land: bool) -> Search:
        start = self.start_node()
        result = Search(start=start)
        result.cost[start] = 0
        result.parent[start] = None
        heap: list[tuple[int, int, Node]] = [(0, 0, start)]
        counter = 0
        done: set[Node] = set()
        while heap and len(done) < limit:
            cost, _, node = heapq.heappop(heap)
            if node in done:
                continue
            done.add(node)
            if node in result.terminal:
                continue
            for d in DIRECTIONS:
                stepped = self._step(node, d, cost, result.cost)
                if stepped is None:
                    continue
                nxt, move = stepped
                if ordinary_land and not self.ordinary_land_move(move):
                    continue
                new_cost = cost + move.cost
                if new_cost < result.cost.get(nxt, _UNREACHED):
                    result.cost[nxt] = new_cost
                    result.parent[nxt] = (node, move)
                    if move.warp_index is not None or move.connection is not None:
                        result.terminal.add(nxt)
                    counter += 1
                    heapq.heappush(heap, (new_cost, counter, nxt))
        return result

    # -- interaction geometry ---------------------------------------------------------------------

    def is_counter(self, x: int, y: int) -> bool:
        return self._tile(x, y)[3].kind == "counter"

    def interaction_approaches(
        self, tile: tuple[int, int], *, face_only: Facing | None = None, counter_ok: bool = True
    ) -> list[tuple[tuple[int, int], Facing]]:
        """Standing tiles from which pressing A talks to / reads the thing on ``tile``.

        ``(stand, facing)`` pairs: the neighbour tile facing the object, and (``counter_ok``) the
        tile behind a counter between the player and the object (the game looks one tile further
        over a counter: the nurse, the clerk). ``face_only`` restricts the facing (signs).
        """
        out: list[tuple[tuple[int, int], Facing]] = []
        for d in DIRECTIONS:
            if face_only is not None and d != face_only:
                continue
            vx, vy = VECTOR[d]
            near = (tile[0] - vx, tile[1] - vy)
            out.append((near, d))
            if counter_ok and self.is_counter(*near):
                out.append(((tile[0] - 2 * vx, tile[1] - 2 * vy), d))
        return out


def relaxation_levels() -> tuple[tuple[str, Constraints], ...]:
    """Cumulative relaxations used to explain WHY a target is unreachable (first level that makes
    it reachable names the reason).

    The forced-movement levels are isolated on top of forced-only so the verdict names the one
    thing a forced route still needs: nothing but forced tiles (``forced_movement``), a static
    object off the route (``forced_blocked_by_static``: collect the item ball / wait for the NPC),
    a field move (``forced_needs_field_move``: cut/smash/push), and only then the cumulative
    catch-all. Each level is its own reason so the memoized explain never reuses a neighbour's
    constraints.
    """
    return (
        ("blocked_by_npc", Constraints(wanderers=False)),
        ("blocked_by_static_npc", Constraints(wanderers=False, statics=False)),
        ("needs_field_move", Constraints(wanderers=False, statics=False, obstacles=False)),
        (
            "needs_surf",
            Constraints(wanderers=False, statics=False, obstacles=False, water=True),
        ),
        ("forced_movement", Constraints(forced=True)),
        ("forced_blocked_by_static", Constraints(wanderers=False, statics=False, forced=True)),
        ("forced_needs_field_move", Constraints(wanderers=False, obstacles=False, forced=True)),
        (
            "forced_movement_with_relaxations",
            Constraints(wanderers=False, statics=False, obstacles=False, water=True, forced=True),
        ),
    )
