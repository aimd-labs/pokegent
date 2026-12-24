"""The planner's tables and shortcuts give the plan a plain search over the edges would."""

import heapq
import random
from dataclasses import replace
from itertools import count
from types import SimpleNamespace

import pytest

from pokegent.navigation.graph import Flight, NavigationGraph
from pokegent.navigation.models import (
    CapabilityState,
    NavigationEdge,
    NavigationNode,
    NavigationRequirement,
    NavigationTarget,
)
from pokegent.navigation.planner import NavigationPlanner

NODES = [NavigationNode(3, m, x, 0) for m in range(4) for x in range(12)]
FLY = CapabilityState(capabilities=frozenset({"fly"}))


class _Graph(NavigationGraph):
    """Random edges, and Fly from every tile to the first tile of each other map."""

    def __init__(self, seed):
        rnd = random.Random(seed)
        self.maps = {}
        self.table = {}
        self.splits = {}
        for node in NODES:
            rows = []
            for index in range(rnd.randrange(4)):
                near = [n for n in NODES if n.map_key == node.map_key]
                there = rnd.choice(near if rnd.random() < 0.8 else NODES)
                met = rnd.random() < 0.85
                needs = () if met else (NavigationRequirement("k", "k", False, "flag"),)
                rows.append(
                    NavigationEdge(
                        f"{node.map_number}:{node.x}:{index}",
                        node,
                        there,
                        "walk",
                        rnd.choice((1, 1, 2, 30)),
                        needs,
                    )
                )
            self.table[node] = tuple(rows)
            self.splits[node] = rnd.randrange(len(rows) + 1)

    def search_edges(self, node, capabilities, *, live, include_unmet):
        every, split = self.table[node], self.splits[node]
        edges = every if include_unmet else tuple(e for e in every if e.available)
        if not include_unmet:
            split = sum(e.available for e in every[:split])
        flights = ()
        if "fly" in capabilities.capabilities:
            # One tuple per map, as the real graph shares them.
            flights = self.__dict__.setdefault("flights", {}).setdefault(
                node.map_key,
                tuple(
                    Flight(f"m{m}", (3, m), NavigationNode(3, m, 0, 0))
                    for m in range(4)
                    if m != node.map_number
                ),
            )
        return edges, split, flights

    def _fly_edges(self, node, state, capabilities):
        flights = self.search_edges(node, capabilities, live=None, include_unmet=True)[2]
        needs = (NavigationRequirement("fly", "fly", True, "party"),)
        return tuple(self.flight_edge(node, flight, needs) for flight in flights)

    state = lambda self, *_args: None  # noqa: E731
    stateful_flags_toward = lambda self, *_args: frozenset()  # noqa: E731


def _naive(graph, start, target, capabilities, include_unmet):
    """Dijkstra/A* over ``edges_from`` alone: the meaning the planner must keep."""

    def estimate(node):
        if node.map_key != target.map_key or target.x is None:
            return 0
        return abs(node.x - target.x) + abs(node.y - target.y)

    order = count()
    heap = [(estimate(start), 0, next(order), start)]
    distance, parent = {start: 0}, {}
    while heap:
        _score, cost, _order, node = heapq.heappop(heap)
        if cost != distance[node]:
            continue
        if node.map_key == target.map_key and target.x in (None, node.x):
            route = []
            while node in parent:
                node, edge = parent[node]
                route.append(edge)
            return tuple(reversed(route)), cost
        for edge in graph.edges_from(node, capabilities, include_unmet=include_unmet):
            new = cost + edge.cost + 10_000 * len(edge.unmet)
            there = edge.destination
            if new < distance.get(there, new + 1):
                distance[there] = new
                parent[there] = node, edge
                heapq.heappush(heap, (new + estimate(there), new, next(order), there))
    return None, None


@pytest.mark.parametrize("capabilities", [CapabilityState(), FLY], ids=["walk", "fly"])
def test_plans_match_a_plain_search(capabilities, monkeypatch):
    monkeypatch.setattr(
        "pokegent.navigation.planner.requirement",
        lambda *_args: NavigationRequirement("fly", "fly", True, "party"),
    )
    reached = 0
    for seed in range(40):
        graph = _Graph(seed)
        planner = NavigationPlanner(graph)
        rnd = random.Random(1000 + seed)
        for _ in range(6):
            start, goal = rnd.choice(NODES), rnd.choice(NODES)
            target = NavigationTarget(*goal.map_key)
            if rnd.random() < 0.5:
                target = replace(target, x=goal.x, y=goal.y)
            plan = planner.plan(start, target, capabilities)
            route, cost = _naive(graph, start, target, capabilities, False)
            if route is None:
                route, cost = _naive(graph, start, target, capabilities, True)
            assert (plan.route, plan.cost) == (route or (), cost)
            reached += route is not None
    assert reached > 80


def test_a_replaced_edges_from_is_still_the_one_searched():
    graph = _Graph(1)
    calls = SimpleNamespace(count=0)

    def none(*_args, **_kwargs):
        calls.count += 1
        return ()

    graph.edges_from = none
    plan = NavigationPlanner(graph).plan(NODES[0], NavigationTarget(3, 3), FLY)
    assert plan.cost is None and calls.count
