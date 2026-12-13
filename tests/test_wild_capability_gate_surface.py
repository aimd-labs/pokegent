"""A dex objective whose intended source map is gated by a missing capability must
surface the gap instead of silently serving a lower-odds reachable alternate.

DIAG route24-ceruleancave: ``plan_to_maps`` on the full Graveler rock_smash source set
(which includes CeruleanCave_1F 30%/5% AND RockTunnel_B1F 4%/1%) serves the first
reachable map in ascending cost. When the party lacks Surf the cave mouth is genuinely
unreachable (cost=None), so the planner silently picks RockTunnel_B1F and the live stream
chased fly-to-Route10 -> RockTunnel for hours. The graph and the Surf capability math are
correct; the gap is that the serving path never names the missing capability.

This regression guards fix B: when a requested map is unreachable under the live capability
state but becomes reachable once a missing capability is granted, the served plan must carry
a ``blocked_route_fact`` naming that capability and the unreachable intended map, and put the
capability in ``unmet`` -- rather than a silent lower-odds alternate.
"""

from types import SimpleNamespace

from pokegent.navigation.models import (
    CapabilityState,
    NavigationEdge,
    NavigationNode,
    NavigationPlan,
    NavigationRequirement,
)
from pokegent.navigation.planner import NavigationPlanner

START = NavigationNode(1, 59, 10, 10)
ROCK_TUNNEL = NavigationNode(1, 82, 5, 5)  # reachable land path, low Graveler odds.
CAVE = NavigationNode(1, 72, 1, 12)  # CeruleanCave_1F mouth, only reachable by Surf.
ROCK_TUNNEL_KEY = (1, 82)
CAVE_KEY = (1, 72)

SURF_LABEL = "Surf and Soul Badge"

NAMES = {ROCK_TUNNEL_KEY: "RockTunnel_B1F", CAVE_KEY: "CeruleanCave_1F"}


class _GateGraph:
    """Tiny graph: RockTunnel reachable by walking; the cave only across a Surf edge."""

    def __init__(self):
        self.maps = {}

    def node(self, map_key, x, y):
        return NavigationNode(map_key[0], map_key[1], x, y)

    def state(self, map_key):
        name = NAMES.get(tuple(map_key))
        if name is None:
            return None
        return SimpleNamespace(identity=SimpleNamespace(name=name))

    def stateful_flags_toward(self, _start, _target):
        return frozenset()

    @staticmethod
    def _surf_edge(capabilities):
        return NavigationEdge(
            "surf:1:10:10:S",
            START,
            CAVE,
            "surf",
            2,
            (NavigationRequirement("surf", SURF_LABEL, capabilities.has("surf"), "party"),),
        )

    def edges_from(self, node, capabilities=None, *, live=None, include_unmet=False):
        caps = capabilities or CapabilityState()
        if node != START:
            return ()
        walk = NavigationEdge(
            "walk:1:10:10:E", START, ROCK_TUNNEL, "walk", 1,
        )
        surf = self._surf_edge(caps)
        edges = (walk, surf)
        if include_unmet:
            return edges
        return tuple(edge for edge in edges if edge.available)


def _assert_surfaces() -> NavigationPlan:
    planner = NavigationPlanner(_GateGraph())
    plan = planner.plan_to_maps(
        START,
        frozenset({ROCK_TUNNEL_KEY, CAVE_KEY}),
        CapabilityState(),  # no Surf.
    )
    assert plan is not None
    return plan


def test_plan_to_maps_surfaces_missing_capability_gate() -> None:
    plan = _assert_surfaces()

    # A reachable map is still served (the player always has a plan), but it is no
    # longer silent about the intended-but-unreachable higher-odds cave.
    assert plan is not None
    assert plan.target.map_key == ROCK_TUNNEL_KEY
    assert plan.route

    # The gate is surfaced in the fact, which names the unreachable intended map and the
    # missing capability in plain words.  It stays out of ``unmet``: this route does not need
    # Surf, so a served plan must not read as unreachable or as "blocked: needs Surf"
    # (closed #686 review; the other half is pinned by
    # test_requested_map_gate_not_on_served_route.py).
    fact = plan.blocked_route_fact or ""
    assert "surf" in fact.lower()
    assert "CeruleanCave_1F" in fact
    assert plan.unmet == ()
    assert plan.reachable is True
