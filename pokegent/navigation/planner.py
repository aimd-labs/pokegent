"""A*/Dijkstra planner over :mod:`pokegent.navigation.graph`."""

from __future__ import annotations

import gc
import heapq
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from itertools import count
from typing import Any, TypeVar

from pokegent.actions.field.fly import FLY_OVERHEAD
from pokegent.events import EventSink, EventType
from pokegent.games.gen3.firered.maps.map_behaviors import behavior_info
from pokegent.games.gen3.firered.maps.map_constants import MAPGRID_UNDEFINED
from pokegent.games.gen3.firered.maps.map_schema import MapState
from pokegent.navigation.capabilities import requirement
from pokegent.navigation.graph import Flight, NavigationGraph
from pokegent.navigation.models import (
    CHOICE_REQUIREMENTS,
    CapabilityState,
    NavigationEdge,
    NavigationNode,
    NavigationPlan,
    NavigationTarget,
)

OBJECTIVE_FRAME_PLAN_BUDGET = 75_000
OBJECTIVE_FRAME_BUDGET_FACT = "objective route search budget exhausted"
TARGET_NOT_WALKABLE_FACT = "target_not_walkable"
OBJECTIVE_FRONTIER_RESERVE_DIVISOR = 15
# The penalised blocked search may use at most this share of the objective budget; live
# (Kindle Road -> Ruby Path, 2026-12-01) a 1/15 reserve was too small for the frontier search.
OBJECTIVE_BLOCKED_SHARE_DIVISOR = 3
# The optional door proof (plan_to_door_step + its landing-continuation probes) may use at most
# this share of the OBJECTIVE frame allowance, shared across the door walk AND every candidate
# landing probe.  A reservation from the total (not the near-spent remaining) lets the door run
# even after the available/corridor-frontier searches have consumed the shared counter, while
# still bounding total graph work by the advertised frame allowance instead of an unbounded
# per-warp sublimit.
DOOR_RESERVE_DIVISOR = 3
# A cross-map step-warp door reached through a SHORT Strength boulder maze is still an open
# crossing: bound the number of pushable boulders accepted before a corridor is left to the
# frontier reserve (live-0644 Six Island Ruin Valley -> Dotted Hole, #591 extended).
_BOULDER_GATE_MAX_PUSHES = 8
BLOCKED_SEARCH_TRUNCATED_FACT = "blocked route search truncated to keep the frontier reserve"
AVAILABLE_SEARCH_TRUNCATED_FACT = (
    "available route search truncated to keep the frontier reserve"
)
_objective_work: ContextVar[list[int] | None] = ContextVar("objective_work", default=None)


@contextmanager
def objective_frame_budget(events, limit):
    work = [0, 0, limit]  # expansions used, exhausted, allowance
    token = _objective_work.set(work)
    try:
        yield work
    finally:
        _objective_work.reset(token)


@contextmanager
def _without_gc() -> Iterator[None]:
    """A search only adds objects without cycles; collecting while it runs finds nothing."""
    enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if enabled:
            gc.enable()


def _take_objective_expansion(events, phase: str) -> bool:
    work = _objective_work.get()
    if work is None:
        return True
    if work[0] >= work[2]:
        if not work[1]:
            work[1] = 1
            if events is not None:
                events.emit(EventType.PLAN_BUDGET_EXCEEDED, public_visibility=True,
                            details={"scope": "objective", "explored": work[0],
                                     "limit": work[2],
                                     "phase": phase,
                                     "reason": "expansion_limit"})
        return False
    work[0] += 1
    return True


def objective_frame_budget_state():
    return _objective_work.get()


def objective_frame_budget_exhausted() -> bool:
    work = _objective_work.get()
    return work is not None and bool(work[1])


def _choice_step(route: tuple[NavigationEdge, ...]) -> str | None:
    """Stable key of the first edge on ``route`` that only a decision can unblock.

    A fossil choice is not a missing capability: no bag item, badge or flag makes the edge
    available, so the edge is a route step the agent must take instead of an unreachable
    barrier. The whole route must qualify: a route that still needs a capability (a fossil
    followed by a Cut tree) stays capability-blocked.
    """
    unmet = [(edge, row) for edge in route for row in edge.requirements if not row.met]
    if unmet and all(row.key in CHOICE_REQUIREMENTS for edge, row in unmet):
        return unmet[0][0].stable_key
    return None


def _choice_edge(edge: NavigationEdge) -> bool:
    """Whether every unmet requirement of this edge is a decision requirement."""
    unmet = [row for row in edge.requirements if not row.met]
    return bool(unmet) and all(row.key in CHOICE_REQUIREMENTS for row in unmet)


def _pushable_strength_gate(edge: NavigationEdge) -> bool:
    """True for a last-mile obstacle the player clears by pushing Strength boulders.

    A Strength ``boulder_push`` whose unmet requirements are all ``strength`` is a routing
    capability (#579), not a corridor gate: the agent can push it once in position, so the
    corridor-frontier reserve owes it nothing.  A closed gate (unmet banner/warp/var/story
    flag to the next map) is never pushable.
    """
    if edge.kind not in ("boulder_push", "field_move"):
        return False
    if not edge.unmet:
        return False
    return all(req.key == "strength" for req in edge.requirements if not req.met)


@dataclass(frozen=True)
class _SearchResult:
    route: tuple[NavigationEdge, ...] | None
    cost: int | None
    explored: int
    exhausted: bool = False
    last: NavigationNode | None = None


_State = TypeVar("_State")
#: Room for the flag sets of one search; there is one per combination of map switches.
_VARIANT_BITS = 24
_VARIANT_MASK = (1 << _VARIANT_BITS) - 1


_Row = tuple[tuple[NavigationEdge, ...], tuple[int, ...], tuple[int, ...]]
#: A flight or an edge, the number of its destination, and the cost of the step
_Flown = tuple[tuple[Flight, int, int], ...]


class _Successors:
    """Nodes by number, and each edge tuple with its destination numbers and step costs.

    The graph returns the same tuple object while the facts behind it hold, so what the search
    loop needs from a tuple is worked out once.
    """

    LIMIT = 200_000

    def __init__(self) -> None:
        self.nodes: list[NavigationNode] = []
        self._numbers: dict[NavigationNode, int] = {}
        # The row keeps its edge tuple alive, so an id in this table is never reused.
        self._rows: dict[int, _Row] = {}
        # Most tiles cost the same to leave; one tuple serves them all.
        self._costs: dict[tuple[int, ...], tuple[int, ...]] = {}
        self._flown: dict[int, tuple[tuple[Flight, ...], _Flown]] = {}

    def number(self, node: NavigationNode) -> int:
        number = self._numbers.get(node)
        if number is None:
            number = self._numbers[node] = len(self.nodes)
            self.nodes.append(node)
        return number

    def of(self, edges: tuple[NavigationEdge, ...], include_unmet: bool) -> _Row:
        key = id(edges) * 2 + include_unmet
        row = self._rows.get(key)
        if row is None:
            costs = (
                tuple(edge.cost + 10_000 * len(edge.unmet) for edge in edges)
                if include_unmet
                else tuple(edge.cost for edge in edges)
            )
            row = (
                edges,
                tuple(self.number(edge.destination) for edge in edges),
                self._costs.setdefault(costs, costs),
            )
            if type(edges) is tuple:
                if len(self._rows) >= self.LIMIT:
                    self._rows.clear()
                self._rows[key] = row
        return row

    def flights(self, flights: tuple[Flight, ...]) -> _Flown:
        known = self._flown.get(id(flights))
        if known is None:
            if len(self._flown) >= 1024:
                self._flown.clear()
            known = self._flown[id(flights)] = flights, tuple(
                (flight, self.number(flight.destination), FLY_OVERHEAD) for flight in flights
            )
        return known[1]


class NavigationPlanner:
    def __init__(self, graph: NavigationGraph, *, events: EventSink | None = None) -> None:
        self.graph = graph
        self.events = events
        self._successors = _Successors()
        self._state_capabilities: dict[
            frozenset[int], tuple[CapabilityState, frozenset[int], CapabilityState]
        ] = {}

    def plan(
        self,
        start: NavigationNode,
        target: NavigationTarget,
        capabilities: CapabilityState = CapabilityState(),
        *,
        live: MapState | None = None,
        limit: int = 250_000,
    ) -> NavigationPlan:
        if self._static_wall_target(start, target, live):
            return NavigationPlan(
                start, target, None, blocked_route_fact=TARGET_NOT_WALKABLE_FACT
            )
        work = _objective_work.get()
        available_limit = limit
        if work is not None and target.map_key != start.map_key:
            # The available search alone can drain the whole objective allowance on a large
            # available world while the target sits behind one closed map-corridor gate
            # (live-0463: 37 frames at 75k expansions, no route hint).  Keep the same 1/15
            # frontier reserve the blocked phase keeps (#488), so the adapter's
            # corridor-frontier fallback still runs.  A same-map target has no corridor
            # transition to fall back on, and an allowance too small to split keeps the
            # available search's larger share.
            remaining = work[2] - work[0]
            reserve = max(1, remaining // OBJECTIVE_FRONTIER_RESERVE_DIVISOR)
            if reserve * 2 < remaining:
                # The reserve protects a CLOSED corridor gate.  When the corridor crossing into
                # the target map is an OPEN step-warp door reached by a short last-mile available
                # walk (#574/#577, live-0642 Elite Four; Seafoam B3F -> Articuno), reserving a
                # budget slice can truncate the available search just short of the door and drop
                # BOTH the walk tiles and the door warp.  Probe the corridor cheaply: an OPEN
                # crossing (no unmet edge) means no gate needs protecting, so give the available
                # search the full remaining budget instead of the reserve-capped slice.
                open_door = self._open_corridor_crossing(
                    start, target, capabilities, live=live, remaining=remaining
                )
                if not open_door:
                    available_limit = max(1, min(limit, remaining - reserve))
        available = self._search(
            start, target, capabilities, live=live, include_unmet=False,
            limit=available_limit,
        )
        if available.route is not None:
            return NavigationPlan(
                start,
                target,
                available.cost,
                available.route,
                explored=available.explored,
            )
        if work is not None and (available.exhausted or work[1]):
            # A reserve-capped available search that stopped before the allowance was spent is
            # a truncation, not exhaustion: the reserve still belongs to the frontier fallback.
            fact = (
                AVAILABLE_SEARCH_TRUNCATED_FACT
                if available_limit < limit and not work[1]
                else OBJECTIVE_FRAME_BUDGET_FACT
            )
            return NavigationPlan(start, target, None, explored=work[0],
                                  blocked_route_fact=fact)
        # The penalised blocked search expands everything cheaper than the closed gate, which can
        # be the whole world (Kindle Road -> Ruby Path drained 75k expansions on 352 maps).
        # Keep a reserve so the cheap corridor-frontier search in the adapter still runs.
        if work is not None:
            reserve = max(1, work[2] // OBJECTIVE_FRONTIER_RESERVE_DIVISOR)
            limit = max(
                1,
                min(
                    limit,
                    work[2] - work[0] - reserve,
                    work[2] // OBJECTIVE_BLOCKED_SHARE_DIVISOR,
                ),
            )
        blocked = self._search(
            start, target, capabilities, live=live, include_unmet=True, limit=limit
        )
        if work is not None and blocked.exhausted and not work[1] and blocked.route is None:
            return NavigationPlan(start, target, None, explored=work[0],
                                  blocked_route_fact=BLOCKED_SEARCH_TRUNCATED_FACT)
        exhausted = available if available.exhausted else blocked if blocked.exhausted else None
        if _objective_work.get() is not None and exhausted is not None:
            return NavigationPlan(start, target, None, explored=_objective_work.get()[0],
                                  blocked_route_fact=OBJECTIVE_FRAME_BUDGET_FACT)
        budget_fact = self._budget_fact(exhausted, limit) if exhausted is not None else None
        if blocked.route is None:
            choice = self._choice_frontier(
                start, target, capabilities, live=live, limit=limit
            )
            if choice is not None:
                return choice
            return NavigationPlan(
                start,
                target,
                None,
                explored=max(available.explored, blocked.explored),
                blocked_route_fact=budget_fact,
            )
        unmet = tuple(dict.fromkeys(label for edge in blocked.route for label in edge.unmet))
        return NavigationPlan(
            start,
            target,
            blocked.cost,
            blocked.route,
            unmet=unmet,
            explored=blocked.explored,
            # A capped available-edge proof cannot honestly relabel a guarded
            # route as the only route.  Keep the route for executor context but
            # surface the incomplete proof in the frame.
            blocked_route_fact=budget_fact if unmet else None,
            blocked_choice_step=_choice_step(blocked.route),
        )

    def _static_wall_target(
        self,
        start: NavigationNode,
        target: NavigationTarget,
        live: MapState | None,
    ) -> bool:
        """Whether the explicit target tile is positively static, non-landable wall.

        Only readable, verified, in-bounds, known normal land geometry with collision
        bits set and no modeled way to arrive on it qualifies.  Missing attributes,
        warp tiles, objects, script gates, coord events and stateful overlays stay with
        the ordinary search: a current colliding tile is not proof of no future script.
        """
        if (
            target.x is None
            or target.y is None
            or target.warp_index is not None
            or target.local_id is not None
        ):
            return False
        key = target.map_key
        state = (
            live
            if live is not None and (live.identity.group, live.identity.number) == key
            else self.graph.state(key)
        )
        layout = getattr(state, "layout", None)
        if state is None or layout is None or not callable(getattr(state, "tile", None)):
            return False
        x, y = target.x, target.y
        if not (0 <= x < layout.width and 0 <= y < layout.height):
            return False
        if start.map_key == key and (start.x, start.y) == (x, y):
            return False
        tile = state.tile(x, y)
        grid = getattr(state, "grid", None)
        if (
            not getattr(getattr(state, "identity", None), "identity_verified", False)
            or not callable(getattr(state, "in_grid", None))
            or not state.in_grid(x, y)
            or grid is None
            or tile.metatile_id not in grid.attribute_map
            or tile.metatile_id == MAPGRID_UNDEFINED
            or tile.undefined
            or tile.kind != "normal"
            or tile.collision == 0
            or tile.warp_trigger is not None
            or tile.surfable
            or tile.interactive is not None
        ):
            return False
        graph = self.graph
        if (key, (x, y)) in getattr(graph, "_script_unknown_sites", {}):
            return False
        exempt = (
            {(warp.x, warp.y) for warp in getattr(state, "warps", ())}
            | {(obj.x, obj.y) for obj in getattr(state, "objects", ())}
            | {(event.x, event.y) for event in getattr(state, "coord_events", ())}
            | {(row.x, row.y) for row in getattr(graph, "_script_obstacles", {}).get(key, ())}
            | {(row.x, row.y) for row in getattr(graph, "_script_toggles", {}).get(key, ())}
            | {(row[0], row[1]) for row in getattr(graph, "_gates", {}).get(key, ())}
            | set(getattr(graph, "_on_load_barriers", {}).get(key, ()))
        )
        if (
            (x, y) in exempt
            or getattr(graph, "_on_load_metatiles", {}).get(key)
            or getattr(graph, "_on_frame_landings", {}).get(key)
        ):
            return False
        return not any(
            floor_key == key and (x, y) == (floor_x, floor_y)
            for rows in getattr(graph, "_elevators", {}).values()
            for _panel_x, _panel_y, _panel, _entry, floor_key, floor_x, floor_y, *_rest in rows
        )

    def plan_next_decision(
        self,
        start: NavigationNode,
        target: NavigationTarget,
        capabilities: CapabilityState = CapabilityState(),
        *,
        live: MapState | None = None,
        limit: int = 250_000,
    ) -> NavigationPlan | None:
        """Expose the bounded current-map decision search for the no-route case.

        ``plan`` runs this fallback automatically when a search proves there is no route
        (the Mt Moon fossil shape).  Wild- and training-target entry points
        (``plan_to_maps`` / ``plan_to_tiles``) return no-route plans directly, and the
        adapter calls this to give the agent the next decision step instead of an empty
        frame when nothing on the way is reachable yet.
        """
        return self._choice_frontier(start, target, capabilities, live=live, limit=limit)

    def _choice_frontier(
        self,
        start: NavigationNode,
        target: NavigationTarget,
        capabilities: CapabilityState,
        *,
        live: MapState | None,
        limit: int,
    ) -> NavigationPlan | None:
        """The next decision step when no route could be found at all.

        The Mt Moon fossil choice sits on the only path out of B2F. When the searches cannot
        produce a route (the world search can exceed its budget with unmet edges, and a target
        tile behind the fossils is unreachable until the choice is made), the frame is empty
        and the agent has nothing to follow. A bounded search over the current map still finds
        the decision that has to be made: the nearest edge whose unmet requirements are all
        decision requirements. The plan keeps no route (none is known) and names that step.
        """
        sequence = count()
        distance: dict[NavigationNode, int] = {start: 0}
        heap: list[tuple[int, int, NavigationNode]] = [(0, next(sequence), start)]
        explored = 0
        while heap and explored < limit:
            cost, _order, node = heapq.heappop(heap)
            if cost != distance.get(node):
                continue
            if not _take_objective_expansion(self.events, "choice_frontier"):
                return None
            explored += 1
            for edge in self.graph.edges_from(
                node,
                capabilities,
                live=live if node.map_key == start.map_key else None,
                include_unmet=True,
            ):
                if edge.unmet:
                    if not _choice_edge(edge):
                        continue
                    labels = tuple(dict.fromkeys(edge.unmet))
                    return NavigationPlan(
                        start,
                        target,
                        None,
                        unmet=labels,
                        explored=explored,
                        blocked_route_fact=(
                            f"no route known to {self._map_name(target.map_key)}; "
                            f"next decision: {labels[0]} at "
                            f"{self._map_name(edge.destination.map_key)} "
                            f"({edge.destination.x},{edge.destination.y})"
                        ),
                        blocked_choice_step=edge.stable_key,
                    )
                if edge.destination.map_key != start.map_key:
                    # The step is the decision on the current map, never a guess about a
                    # route through another map whose gates were not searched.
                    continue
                new_cost = cost + edge.cost
                if new_cost >= distance.get(edge.destination, 1 << 60):
                    continue
                distance[edge.destination] = new_cost
                heapq.heappush(heap, (new_cost, next(sequence), edge.destination))
        return None

    def _map_name(self, map_key: tuple[int, int]) -> str:
        state = self.graph.state(map_key)
        name = getattr(getattr(state, "identity", None), "name", None)
        return name or str(map_key)

    def _budget_fact(self, result: _SearchResult, limit: int) -> str:
        node = result.last
        state = self.graph.state(node.map_key) if node is not None else None
        name = (
            state.identity.name if state is not None else str(node.map_key if node else "unknown")
        )
        return (
            f"search budget exhausted after {min(result.explored, limit)} states; "
            f"last reachable map: {name}"
        )

    def plan_to_maps(
        self,
        start: NavigationNode,
        map_keys: frozenset[tuple[int, int]],
        capabilities: CapabilityState = CapabilityState(),
        *,
        live: MapState | None = None,
        limit: int = 250_000,
        exclude_kinds: frozenset[str] = frozenset(),
    ) -> NavigationPlan | None:
        """Find the nearest reachable map in one Dijkstra search.

        Training areas are sets of maps. Searching each floor independently repeats almost the
        entire world traversal; this matcher stops the first time Dijkstra reaches any suitable
        floor and preserves that floor as the selected target.
        """
        if not map_keys:
            return None
        for node, cost, parent, explored in self.reachable_nodes(
            start, capabilities, live=live, limit=limit, exclude_kinds=exclude_kinds, phase="maps",
        ):
            if node.map_key in map_keys:
                return NavigationPlan(
                    start, NavigationTarget(*node.map_key), cost,
                    self._route(parent, node), explored=explored,
                )
        return None

    def plan_to_tiles(
        self,
        start: NavigationNode,
        map_key: tuple[int, int],
        tiles: frozenset[tuple[int, int]],
        capabilities: CapabilityState = CapabilityState(),
        *,
        live: MapState | None = None,
        limit: int = 250_000,
    ) -> NavigationPlan | None:
        """Find the nearest reachable tile in one Dijkstra search."""
        if not tiles:
            return None
        for node, cost, parent, explored in self.reachable_nodes(
            start, capabilities, live=live, limit=limit, phase="tiles",
        ):
            if node.map_key == map_key and (node.x, node.y) in tiles:
                return NavigationPlan(
                    start, NavigationTarget(*map_key, x=node.x, y=node.y), cost,
                    self._route(parent, node), explored=explored,
                )
        return None

    def reachable_nodes(
        self,
        start: NavigationNode,
        capabilities: CapabilityState,
        *,
        live: MapState | None,
        limit: int = 250_000,
        exclude_kinds: frozenset[str] = frozenset(),
        phase: str = "dex",
    ) -> Iterator[tuple[NavigationNode, int, dict[NavigationNode, tuple], int]]:
        """Yield proven reachable positions in ascending travel cost."""
        distance: dict[NavigationNode, int] = {start: 0}
        parent: dict[NavigationNode, tuple[NavigationNode, NavigationEdge]] = {}
        heap: list[tuple[int, NavigationNode]] = [(0, start)]
        explored = 0
        while heap and explored < limit:
            cost, node = heapq.heappop(heap)
            if cost != distance.get(node):
                continue
            if not _take_objective_expansion(self.events, phase):
                return
            explored += 1
            yield node, cost, parent, explored
            for edge in self.graph.edges_from(
                node, capabilities, live=live if node.map_key == start.map_key else None,
            ):
                if edge.kind in exclude_kinds:
                    continue
                new_cost = cost + edge.cost
                if new_cost >= distance.get(edge.destination, 1 << 60):
                    continue
                distance[edge.destination] = new_cost
                parent[edge.destination] = node, edge
                heapq.heappush(heap, (new_cost, edge.destination))

    def plan_to_corridor_frontier(
        self,
        start: NavigationNode,
        target: NavigationTarget,
        corridor: tuple[tuple[int, int], ...],
        capabilities: CapabilityState = CapabilityState(),
        *,
        live: MapState | None = None,
        limit: int = 250_000,
    ) -> NavigationPlan | None:
        """Find the deepest closed transition on a map corridor in one search.

        Available edges are explored normally. Unmet edges are considered only when they cross
        to the next map on ``corridor`` and are never enqueued, so the returned route cannot
        contain steps beyond its first closed gate.
        """
        rank = {map_key: index for index, map_key in enumerate(corridor)}
        if len(rank) < 2:
            return None
        tracked_flags = self.graph.stateful_flags_toward(start.map_key, target.map_key)
        initial_flags = frozenset(flag for flag in tracked_flags if flag in capabilities.flags)
        start_state = (start, initial_flags)
        distance: dict[tuple[NavigationNode, frozenset[int]], int] = {start_state: 0}
        parent: dict[
            tuple[NavigationNode, frozenset[int]],
            tuple[tuple[NavigationNode, frozenset[int]], NavigationEdge],
        ] = {}
        sequence = count()
        heap: list[tuple[int, int, tuple[NavigationNode, frozenset[int]]]] = [
            (0, next(sequence), start_state)
        ]
        explored = 0
        frontier: (
            tuple[
                int,
                int,
                tuple[NavigationNode, frozenset[int]],
                NavigationEdge,
            ]
            | None
        ) = None
        # Deepest OPEN forward crossing on the corridor reached while expanding through it.  Used
        # as the frontier tip only when the search ends with no unmet (closed) crossing to name.
        available_frontier: (
            tuple[
                int,
                int,
                tuple[NavigationNode, frozenset[int]],
                NavigationEdge,
            ]
            | None
        ) = None
        while heap and explored < limit:
            cost, _order, search_state = heapq.heappop(heap)
            node, stateful_flags = search_state
            if cost != distance.get(search_state):
                continue
            if not _take_objective_expansion(self.events, "corridor"):
                return None
            explored += 1
            effective = self._capabilities_for_state(capabilities, stateful_flags, tracked_flags)
            for edge in self.graph.edges_from(
                node,
                effective,
                live=live if node.map_key == start.map_key else None,
                include_unmet=True,
            ):
                if edge.destination.map_key not in rank:
                    # Only a corridor transition is a frontier this fallback can name: a branch
                    # off the map corridor can be the whole available world (live-0463 spent 75k
                    # expansions there) and would eat the reserve before the corridor gate.
                    continue
                source_rank = rank.get(node.map_key)
                destination_rank = rank.get(edge.destination.map_key)
                if edge.unmet:
                    if _pushable_strength_gate(edge):
                        # Strength boulder maze: a capability, not a gate. Expand through it
                        # so the probe can reach the OPEN step-warp door beyond (#591 ext,
                        # live-0644 Ruin Valley -> Dotted Hole).
                        pass
                    elif (
                        source_rank is not None
                        and destination_rank is not None
                        and destination_rank == source_rank + 1
                        and (
                            frontier is None
                            or destination_rank > frontier[0]
                            or (destination_rank == frontier[0] and cost + edge.cost < frontier[1])
                        )
                    ):
                        frontier = destination_rank, cost + edge.cost, search_state, edge
                        continue
                    else:
                        continue
                # An available forward crossing that advances to the next map on the corridor is
                # the deepest OPEN transition reached so far. Keep expanding through it (a deeper
                # closed transition may still exist), but remember it as the fallback tip: when the
                # whole open corridor does not end in an unmet crossing yet the allowance runs out
                # (live Route 23 -> Victory Road, badge-guard crossing is available), the caller
                # must still get a named walk up to it instead of a bare "truncated" fact.
                if (
                    destination_rank is not None
                    and source_rank is not None
                    and destination_rank == source_rank + 1
                    and (
                        available_frontier is None
                        or destination_rank > available_frontier[0]
                        or (
                            destination_rank == available_frontier[0]
                            and cost + edge.cost < available_frontier[1]
                        )
                    )
                ):
                    available_frontier = (
                        destination_rank,
                        cost + edge.cost,
                        search_state,
                        edge,
                    )
                new_cost = cost + edge.cost
                next_flags = self._next_stateful_flags(stateful_flags, edge, tracked_flags)
                next_state = edge.destination, next_flags
                if new_cost >= distance.get(next_state, 1 << 60):
                    continue
                distance[next_state] = new_cost
                parent[next_state] = search_state, edge
                heapq.heappush(heap, (new_cost, next(sequence), next_state))
        if frontier is None:
            frontier = available_frontier
        if frontier is None:
            return None
        _, cost, search_state, edge = frontier
        route = self._route_stateful(parent, search_state) + (edge,)
        unmet = tuple(dict.fromkeys(label for row in route for label in row.unmet))
        return NavigationPlan(
            start,
            target,
            cost,
            route,
            unmet=unmet,
            explored=explored,
        )

    def _open_corridor_crossing(
        self,
        start: NavigationNode,
        target: NavigationTarget,
        capabilities: CapabilityState,
        *,
        live: MapState | None = None,
        remaining: int = 0,
    ) -> bool:
        """True iff the corridor crossing into ``target.map_key`` is an OPEN step-warp door.

        The cross-map reserve exists to protect the corridor-frontier fallback for a CLOSED
        gate (#488/#489).  When the current-map corridor ends in an OPEN step-warp door that the
        available search can walk onto and step-warp through (#574/#577, live-0642 Elite Four /
        Seafoam B3F -> Articuno), reserving a budget slice truncates the available search just
        short of the door and drops BOTH the walk tiles and the door warp.  Probe the corridor
        cheaply (the frontier fallback skips off-corridor available world, see #488's decoy) and
        yield: an open crossing means no gate needs protecting, so give the available search the
        full remaining budget.
        """
        corridor = self.graph.map_route(start.map_key, target.map_key)
        if corridor is None or len(corridor) < 2:
            return False
        work = _objective_work.get()
        saved = (work[0], work[1]) if work is not None else None
        try:
            probe = self.plan_to_corridor_frontier(
                start, target, corridor, capabilities, live=live,
                limit=max(1, remaining),
            )
        finally:
            # The probe is a budget-free discriminator: it must not consume the available
            # search's remaining allowance.
            if saved is not None and work is not None:
                work[0], work[1] = saved
        if probe is None or probe.route is None:
            return False
        if probe.route[-1].destination.map_key != target.map_key:
            return False
        # The no-reserve fast path is only for a door/step-warp that carries the player the
        # LAST mile directly into the target map: once the walk ends on the door, the warp is
        # the final crossing (E4 PC 1F -> Lorelie's Room, Seafoam B3F -> Articuno, #574/#577).
        # A target deeper than one corridor hop (Dotted Hole B1F, three maps past Ruin Valley)
        # is not a last-mile step-warp: the available walk onto the distant door would still
        # need onward corridor progress the reserve is there to protect, so keep the reserve and
        # let plan_to_door_step name the advancing door instead.
        start_rank = None
        for idx, map_key in enumerate(corridor):
            if map_key == start.map_key:
                start_rank = idx
                break
        if start_rank is None or start_rank + 1 >= len(corridor):
            return False
        if target.map_key != corridor[start_rank + 1]:
            return False
        if not probe.unmet:
            return True
        # An OPEN step-warp door reached through a SHORT Strength boulder maze is still an
        # open crossing: the player pushes the bounded boulders with Strength (a last-mile
        # footstep kind, never a corridor gate), so no frontier reserve is owed (#591 extended,
        # live-0644 Six Island Ruin Valley -> Dotted Hole).  A true CLOSED corridor gate (an
        # unmet banner/warp/var crossing to the next map) must keep the reserve (#488/#489).
        pushes = 0
        for row in probe.route:
            if not row.unmet:
                continue
            if not _pushable_strength_gate(row):
                return False  # an unmet non-boulder corridor gate: keep the frontier reserve
            pushes += 1
        return pushes <= _BOULDER_GATE_MAX_PUSHES

    def plan_to_boulder_push(
        self,
        start: NavigationNode,
        target: NavigationTarget,
        capabilities: CapabilityState = CapabilityState(),
        *,
        live: MapState | None = None,
        limit: int = 250_000,
    ) -> NavigationPlan | None:
        """Prove a boulder_push step toward ``target`` even when the descent is puzzle-gated.

        The available search prunes edges whose capability requirement is unmet, but a
        boulder_push with a satisfied 'strength' capability is traversable: the edge crosses
        the flooded chamber so the world search can prove direction, while the blocked warp
        that follows carries the still-unset ``var:flood`` flag.  In a normal plan() that
        descent is pruned (live Seafoam B3F -> B4F): the cross-map reserve truncates the
        available search before the flood-gated warp, so it emits AVAILABLE_SEARCH_TRUNCATED
        with an empty route and no boulder step.  A blocked search, which keeps unmet edges
        as cost-penalised crossings, still proves the boulder_push walk.  Return the route
        up to that first reachable push so the adapter stages it rather than reporting a bare
        truncation fact (mirrors #577 keeping the walk prefix to a gated door).
        """
        work = _objective_work.get()
        if work is not None:
            remaining = work[2] - work[0]
            limit = max(1, min(limit, remaining))
        tracked_flags = self.graph.stateful_flags_toward(start.map_key, target.map_key)
        initial_flags = frozenset(flag for flag in tracked_flags if flag in capabilities.flags)
        start_state = (start, initial_flags)
        distance: dict[tuple[NavigationNode, frozenset[int]], int] = {start_state: 0}
        parent: dict[
            tuple[NavigationNode, frozenset[int]],
            tuple[tuple[NavigationNode, frozenset[int]], NavigationEdge],
        ] = {}
        sequence = count()
        heap: list[tuple[int, int, int, tuple[NavigationNode, frozenset[int]]]] = [
            (0, 0, next(sequence), start_state)
        ]
        explored = 0
        while heap:
            cost, _order, _index, search_state = heapq.heappop(heap)
            node, stateful_flags = search_state
            if cost != distance.get(search_state):
                continue
            if explored >= limit or not _take_objective_expansion(self.events, "blocked"):
                return None
            explored += 1
            effective = self._capabilities_for_state(capabilities, stateful_flags, tracked_flags)
            for edge in self.graph.edges_from(
                node,
                effective,
                live=live if node.map_key == start.map_key else None,
                include_unmet=False,
            ):
                if edge.kind == "boulder_push" and not edge.unmet:
                    route = self._route_stateful(parent, search_state)
                    if any(row.kind == "boulder_push" for row in route):
                        # a later push is already staged; the first stand-tile reaches it
                        continue
                    route = route + (edge,)
                    return NavigationPlan(
                        start,
                        target,
                        sum(row.cost for row in route),
                        route,
                        unmet=(),
                        explored=explored,
                    )
                new_cost = cost + edge.cost
                next_flags = self._next_stateful_flags(stateful_flags, edge, tracked_flags)
                next_state = edge.destination, next_flags
                if new_cost >= distance.get(next_state, 1 << 60):
                    continue
                distance[next_state] = new_cost
                parent[next_state] = search_state, edge
                heapq.heappush(heap, (new_cost, next(sequence), 0, next_state))
        return None

    def _take_door_expansion(self, charged: list[int]) -> bool:
        """Spend one expansion of the shared door-search budget, if any remains."""
        if charged[0] <= 0:
            return False
        charged[0] -= 1
        return True

    def plan_to_door_step(
        self,
        start: NavigationNode,
        target: NavigationTarget,
        capabilities: CapabilityState = CapabilityState(),
        *,
        live: MapState | None = None,
        sublimit: int = 8_000,
    ) -> NavigationPlan | None:
        """Prefer an in-map door/step warp toward ``target`` over an OPEN corridor crossing.

        The available search prunes edges whose capability requirement is unmet but keeps a
        plain door/step warp traversal when its destination is on (or toward) the objective map
        path.  In a normal plan() a reserve-capped available search can still be truncated before
        it reaches that door (live Dotted Hole on Six Island Ruin Valley -> Dotted Hole 1F, issue
        #590): a tall-grass wild snaps the player back and the corridor-frontier fallback names a
        cheaper banner-corridor exit instead, dropping the door warp.  Walk the current map and
        return the prefix up to the first door/step warp whose landing is a *verified* advance on
        the map corridor toward the objective, so the frame keeps surfacing the door approach
        instead of only the truncated fact (mirrors #577 keeping the walk prefix to a gated door).

        This optional search is deliberately bounded and harmless to the already-proven advancing
        frontier the adapter holds:
          * exploration is restricted to ``start``'s own map -- only the selected terminal warp
            may cross a map boundary, so a cheap off-corridor decoy can never run away with the
            frame;
          * it draws from its own charged ``sublimit`` and never touches the shared objective-frame
            budget, so a long in-map walk returns ``None`` without exhausting (and thereby
            discarding via ``_abandon``) the usable frontier;
          * a forward map rank alone is not accepted as a continuation -- a warp can land in an
            isolated component of the destination map with no way onward.  ``_landing_continuation``
            boundedly re-walks the landing map and confirms a corridor-forward edge before the door
            is preferred, preserving the known advancing frontier as the negative control.

        A sealed objective door is still the door to approach.  When the terminal warp carries an
        unmet requirement (Ruin Valley's strength/Cut-sealed Dotted Hole door, #661), return the
        same walk prefix with the warp's labels as ``unmet`` instead of dropping it for the cheaper
        open corridor crossing.  Unmet edges are only expanded so this terminal warp can be found;
        every other unmet edge is skipped, so the prefix never walks through a closed gate while the
        caller still sees why the step is blocked and the boulder maze and walk in front of it stay
        on the served route.
        """
        # Reserve one bounded, shared charged budget for ALL of this optional search -- the door
        # walk AND every landing-continuation probe charge the same counter, computed as a share
        # of the frame's total allowance (not its near-spent remainder) so the proof still runs
        # after the available/corridor-frontier searches exhausted the shared counter, while the
        # optional work stays bounded by the advertised frame allowance.  The shared counter never
        # mutates the frame's own work[0]/work[1], so a drowned door cannot discard the frontier.
        work = _objective_work.get()
        shared_budget = (
            min(sublimit, max(1, work[2] // DOOR_RESERVE_DIVISOR))
            if work is not None
            else sublimit
        )
        charged: list[int] = [shared_budget]
        corridor = self.graph.map_route(start.map_key, target.map_key)
        rank = {map_key: index for index, map_key in enumerate(corridor)}
        start_rank = rank.get(start.map_key)
        if start_rank is None:
            return None
        tracked_flags = self.graph.stateful_flags_toward(start.map_key, target.map_key)
        initial_flags = frozenset(flag for flag in tracked_flags if flag in capabilities.flags)
        start_state = (start, initial_flags)
        distance: dict[tuple[NavigationNode, frozenset[int]], int] = {start_state: 0}
        parent: dict[
            tuple[NavigationNode, frozenset[int]],
            tuple[tuple[NavigationNode, frozenset[int]], NavigationEdge],
        ] = {}
        sequence = count()
        heap: list[tuple[int, int, int, tuple[NavigationNode, frozenset[int]]]] = [
            (0, 0, next(sequence), start_state)
        ]
        explored = 0
        # A sealed (edge.unmet) terminal warp is only a bounded fallback, and its landing proof is
        # DEFERRED until the open search completes so it cannot burn the shared reserve the open
        # search needs to reach a farther OPEN door to the same objective (P1 #662).  Only the
        # cheapest sealed candidate survives and is verified with whatever shared budget remains
        # after the open door had its chance.  The prefix is never walked through a closed gate.
        sealed_candidate: tuple[NavigationPlan, NavigationNode] | None = None
        while heap:
            cost, _order, _index, search_state = heapq.heappop(heap)
            node, stateful_flags = search_state
            if cost != distance.get(search_state):
                continue
            if not self._take_door_expansion(charged):
                # The open search spent its share of the hard bound without reaching a usable OPEN
                # door; bail out and give the deferred sealed candidate whatever budget is left.
                break
            explored += 1
            effective = self._capabilities_for_state(capabilities, stateful_flags, tracked_flags)
            for edge in self.graph.edges_from(
                node,
                effective,
                live=live if node.map_key == start.map_key else None,
                include_unmet=True,
            ):
                dest_rank = rank.get(edge.destination.map_key)
                if edge.kind == "warp" and dest_rank is not None and dest_rank > start_rank:
                    route = self._route_stateful(parent, search_state) + (edge,)
                    plan = NavigationPlan(
                        start,
                        target,
                        sum(row.cost for row in route),
                        route,
                        unmet=tuple(dict.fromkeys(edge.unmet)),
                        explored=explored,
                    )
                    if edge.unmet:
                        # Defer: keep searching for an OPEN door and record only the cheaper sealed
                        # candidate; no landing-proof budget is charged for it yet.
                        if sealed_candidate is None or plan.cost < sealed_candidate[0].cost:
                            sealed_candidate = (plan, edge.destination)
                        continue
                    if self._landing_continuation(
                        edge.destination, corridor, rank, capabilities, charged
                    ):
                        # The OPEN door is a usable step: prefer it over any sealed candidate.
                        return plan
                    # Else this open warp's landing is not a verified advance; it falls through to
                    # the cross-map skip below and is not served.
                if edge.unmet:
                    # Only the terminal warp may be unmet: it is the blocked step the frame must
                    # name.  Never walk the prefix through a closed gate.
                    continue
                # Current-map only: never expand through an edge that leaves ``start``'s map. The
                # terminal warp handled above is the only transition allowed across a boundary.
                if edge.destination.map_key != start.map_key:
                    continue
                new_cost = cost + edge.cost
                next_flags = self._next_stateful_flags(stateful_flags, edge, tracked_flags)
                next_state = edge.destination, next_flags
                if new_cost >= distance.get(next_state, 1 << 60):
                    continue
                distance[next_state] = new_cost
                parent[next_state] = search_state, edge
                heapq.heappush(heap, (new_cost, next(sequence), 0, next_state))
        # The open search completed (heap drained or its direct share of the hard bound spent)
        # without a usable OPEN door.  Verify the best deferred sealed candidate against whatever
        # shared budget remains; a spent reserve just returns False and leaves the known advancing
        # frontier intact, and an unverifiable landing is never served (#590/#661).
        if sealed_candidate is not None:
            sealed_plan, landing = sealed_candidate
            if self._landing_continuation(landing, corridor, rank, capabilities, charged):
                return sealed_plan
        return None

    def _landing_continuation(
        self,
        landing: NavigationNode,
        corridor: tuple[tuple[int, int], ...],
        rank: dict[tuple[int, int], int],
        capabilities: CapabilityState,
        charged: list[int],
    ) -> bool:
        """Whether the warp landing is a *verified* advance along the corridor toward the target.

        A warp to a later corridor map is not by itself a usable step: the entry tile can sit in
        an isolated component of the destination map with no way onward (issue #590 negative
        control), while NavigationPlan.reachable is derived from cost and unmet alone.  Boundedly
        re-walk the landing map from the entry tile and confirm a corridor-forward edge (a map
        strictly deeper on the corridor) is reachable, so only target-directed evidence prefers the
        door; otherwise the adapter keeps the known advancing frontier.  Landing on the final
        corridor map is arrival and needs no onward proof.  Charges the SAME shared ``charged``
        counter as the door walk, so every candidate landing probe consumes the one reserved
        budget instead of each starting fresh; a spent probe just returns False and leaves the
        known frontier intact.
        """
        landing_rank = rank.get(landing.map_key)
        if landing_rank is None:
            return False
        if landing_rank >= len(corridor) - 1:
            return True
        tracked = self.graph.stateful_flags_toward(landing.map_key, corridor[landing_rank + 1])
        initial_flags = frozenset(flag for flag in tracked if flag in capabilities.flags)
        start_state = (landing, initial_flags)
        seen = {start_state}
        queue: list[tuple[NavigationNode, frozenset[int]]] = [start_state]
        explored = 0
        head = 0
        while head < len(queue):
            node, flags = queue[head]
            head += 1
            if not self._take_door_expansion(charged):
                return False
            explored += 1
            effective = self._capabilities_for_state(capabilities, flags, tracked)
            for edge in self.graph.edges_from(node, effective, live=None, include_unmet=False):
                onward_rank = rank.get(edge.destination.map_key)
                if onward_rank is not None and onward_rank > landing_rank:
                    return True
                if edge.destination.map_key != landing.map_key:
                    continue
                next_flags = self._next_stateful_flags(flags, edge, tracked)
                next_state = edge.destination, next_flags
                if next_state in seen:
                    continue
                seen.add(next_state)
                queue.append(next_state)
        return False

    def _search(
        self,
        start: NavigationNode,
        target: NavigationTarget,
        capabilities: CapabilityState,
        *,
        live: MapState | None,
        include_unmet: bool,
        limit: int,
    ) -> _SearchResult:
        with _without_gc():
            return self._expand(
                start, target, capabilities, live=live, include_unmet=include_unmet, limit=limit
            )

    def _expand(
        self,
        start: NavigationNode,
        target: NavigationTarget,
        capabilities: CapabilityState,
        *,
        live: MapState | None,
        include_unmet: bool,
        limit: int,
    ) -> _SearchResult:
        matches = self._matcher(target)
        tracked_flags = self.graph.stateful_flags_toward(start.map_key, target.map_key)
        initial_flags = frozenset(flag for flag in tracked_flags if flag in capabilities.flags)
        # A search state is one integer: the numbers of its node and of its flag set. This loop
        # runs for every tile between here and the target, on every decision.
        successors = self._successors
        nodes = successors.nodes
        variants = {initial_flags: 0}
        variant_flags = [initial_flags]
        effective = [self._capabilities_for_state(capabilities, initial_flags, tracked_flags)]
        search_edges = self._search_edges()

        # Once flown from two maps, every destination is known at this cost or less.
        flown: dict[int, tuple[tuple[int, int], int]] = {}
        all_flown: dict[int, int] = {}
        start_key, target_key = start.map_key, target.map_key
        pinned = target.x is not None and target.y is not None
        start_state = successors.number(start) << _VARIANT_BITS
        distance: dict[int, int] = {start_state: 0}
        parent: dict[int, tuple[int, NavigationEdge]] = {}
        order = 0
        heap: list[tuple[int, int, int, int]] = [
            (self._heuristic(start, target), 0, order, start_state)
        ]
        heappop, heappush = heapq.heappop, heapq.heappush
        explored = 0
        last = start
        while heap:
            _score, cost, _order, search_state = heappop(heap)
            if cost != distance[search_state]:
                continue
            node = nodes[search_state >> _VARIANT_BITS]
            variant = search_state & _VARIANT_MASK
            if explored >= limit or not _take_objective_expansion(
                self.events, "blocked" if include_unmet else "available"
            ):
                if self.events is not None:
                    if _objective_work.get() is None:
                        self.events.emit(
                        EventType.PLAN_BUDGET_EXCEEDED,
                        public_visibility=True,
                        details={
                            "limit": limit,
                            "expanded": explored,
                            "phase": "blocked" if include_unmet else "available",
                            "reason": "expansion_limit",
                        },
                        )
                return _SearchResult(None, None, explored, exhausted=True, last=node)
            explored += 1
            last = node
            map_key = node.map_key
            if map_key == target_key and matches(node):
                return _SearchResult(self._route_stateful(parent, search_state), cost, explored)
            edges, split, flights = search_edges(
                node,
                effective[variant],
                live=live if map_key == start_key else None,
                include_unmet=include_unmet,
            )
            steps = zip(*successors.of(edges, include_unmet), strict=True)
            needs = None
            if flights and cost < all_flown.get(variant, cost + 1):
                steps = [*steps]
                steps[split:split] = successors.flights(flights)
                first = flown.setdefault(variant, (map_key, cost))
                if first[0] != map_key:
                    all_flown[variant] = max(first[1], cost)
                needs = (requirement("fly", effective[variant]),)
            for edge, number, step in steps:
                new_cost = cost + step
                next_state = number << _VARIANT_BITS | variant
                if edge.kind == "toggle":
                    flags = self._next_stateful_flags(variant_flags[variant], edge, tracked_flags)
                    changed = variants.get(flags)
                    if changed is None:
                        changed = variants[flags] = len(variant_flags)
                        variant_flags.append(flags)
                        effective.append(
                            self._capabilities_for_state(capabilities, flags, tracked_flags)
                        )
                    next_state = number << _VARIANT_BITS | changed
                known = distance.get(next_state)
                if known is not None and new_cost >= known:
                    continue
                distance[next_state] = new_cost
                if needs is not None and type(edge) is Flight:
                    edge = self.graph.flight_edge(node, edge, needs)
                parent[next_state] = search_state, edge
                order += 1
                score = new_cost
                if pinned:
                    score += self._heuristic(edge.destination, target)
                heappush(heap, (score, new_cost, order, next_state))
        return _SearchResult(None, None, explored, last=last)

    def _search_edges(self) -> Callable[..., tuple]:
        """``graph.search_edges``, or the plain ``edges_from`` of a graph which replaces it."""
        edges_from = self.graph.edges_from
        if getattr(edges_from, "__func__", None) is NavigationGraph.edges_from:
            return self.graph.search_edges

        def whole(node, capabilities, **options):
            return edges_from(node, capabilities, **options), 0, ()

        return whole

    def _capabilities_for_state(
        self,
        capabilities: CapabilityState,
        stateful_flags: frozenset[int],
        tracked_flags: frozenset[int],
    ) -> CapabilityState:
        # One object per flag set and search: the graph recognises it by identity.
        cached = self._state_capabilities.get(stateful_flags)
        if cached is not None and cached[0] is capabilities and cached[1] == tracked_flags:
            return cached[2]
        flags = (capabilities.flags - tracked_flags) | stateful_flags
        effective = (
            capabilities
            if flags == capabilities.flags
            else replace(capabilities, flags=frozenset(flags))
        )
        if len(self._state_capabilities) >= 64:
            self._state_capabilities.clear()
        self._state_capabilities[stateful_flags] = capabilities, tracked_flags, effective
        return effective

    def _next_stateful_flags(
        self,
        stateful_flags: frozenset[int],
        edge: NavigationEdge,
        tracked_flags: frozenset[int],
    ) -> frozenset[int]:
        if edge.kind != "toggle":
            return stateful_flags
        flag = edge.target_dict().get("flag")
        if not isinstance(flag, int) or flag not in tracked_flags:
            return stateful_flags
        next_flags = set(stateful_flags)
        if edge.target_dict().get("toggle_to") is True:
            next_flags.add(flag)
        else:
            next_flags.discard(flag)
        return frozenset(next_flags)

    @staticmethod
    def _route_stateful(
        parent: dict[_State, tuple[_State, NavigationEdge]], state: _State
    ) -> tuple[NavigationEdge, ...]:
        edges: list[NavigationEdge] = []
        while state in parent:
            state, edge = parent[state]
            edges.append(edge)
        edges.reverse()
        return tuple(edges)

    def _matcher(self, target: NavigationTarget) -> Callable[[NavigationNode], bool]:
        state = self.graph.maps.get(target.map_key)
        warp = None
        obj = None
        if state is not None and target.warp_index is not None:
            warp = next((row for row in state.warps if row.index == target.warp_index), None)
        if state is not None and target.local_id is not None:
            obj = state.object_by_local_id(target.local_id)
        beside = self._beside(state, obj) if obj is not None else frozenset()

        def matches(node: NavigationNode) -> bool:
            if node.map_key != target.map_key:
                return False
            if target.x is not None and target.y is not None:
                return (node.x, node.y) == (target.x, target.y)
            if warp is not None:
                return (node.x, node.y) == (warp.x, warp.y)
            if obj is not None:
                return (node.x, node.y) in beside
            return True

        return matches

    @staticmethod
    def _beside(state: Any, obj: Any) -> frozenset[tuple[int, int]]:
        """Where one stands to talk to somebody: next to them, or across the counter."""
        tiles = set()
        for dx, dy in ((0, 1), (0, -1), (1, 0), (-1, 0)):
            x, y = obj.x + dx, obj.y + dy
            far = 2 if behavior_info(state.behavior(x, y)).kind == "counter" else 1
            tiles.add((obj.x + far * dx, obj.y + far * dy))
        return frozenset(tiles)

    @staticmethod
    def _heuristic(node: NavigationNode, target: NavigationTarget) -> int:
        if node.map_key != target.map_key or target.x is None or target.y is None:
            return 0
        return abs(node.x - target.x) + abs(node.y - target.y)

    @staticmethod
    def _route(
        parent: dict[NavigationNode, tuple[NavigationNode, NavigationEdge]],
        node: NavigationNode,
    ) -> tuple[NavigationEdge, ...]:
        edges: list[NavigationEdge] = []
        while node in parent:
            previous, edge = parent[node]
            edges.append(edge)
            node = previous
        edges.reverse()
        return tuple(edges)


def next_semantic_edge(plan: NavigationPlan) -> NavigationEdge | None:
    """First executor-sized action, after any ordinary walking prefix.

    A target option already contains the walk to it, so the builder relates an option to the
    first warp/connection/field move/forced segment rather than exposing individual buttons.
    """
    for edge in plan.route:
        if edge.kind not in ("walk", "bike", "ledge", "forced"):
            return edge
    return plan.next_step
