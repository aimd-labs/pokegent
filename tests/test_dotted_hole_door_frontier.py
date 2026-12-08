"""Issue #590: a door/step warp toward the objective must not drop from the served frontier.

Six Island Ruin Valley -> SixIsland_DottedHole (objective deeper in the cave than the
cave-mouth door): the available search is reserve-truncated (AVAILABLE_SEARCH_TRUNCATED_FACT,
empty route) after a tall-grass wild snaps the player back, and the corridor-frontier fallback
names the OPEN banner-corridor water-path crossing (rank+1 from Ruin Valley) instead of the
cave-mouth door.

The corridor-frontier keeps only rank+1 banner-corridor crossings, so it cannot name a door whose
landing map advances the corridor by more than one hop (the Dotted Hole 1F door is rank+2 ahead):
it returns the cheaper open water-path connection and the door warp drops off the served frontier.
plan_to_door_step re-walks the current map and returns the in-map prefix to the first reachable
``warp`` edge whose landing is a *verified* advance on the corridor toward the objective, so the
frame keeps surfacing the door approach instead of only the truncated/dropped fact.

Reviewer hardening (P1a/P1b):
* The optional door walk is restricted to the current map and draws from its own sublimit, never
  exhausting the shared objective-frame budget -- a long in-map walk (or a cheap off-corridor
  decoy) can only make it return None, never make the outer adapter abandon the proven frontier.
* A forward map rank alone is not accepted as a verification: a warp whose landing sits in an
  isolated component of the destination map (no onward corridor exit reachable) is rejected and
  the known advancing frontier is retained.

The onward cave path below is deliberately expensive so the cost-ordered available search drains
on the cheap off-corridor decoy and reserve-truncates before reaching the objective (exactly the
live symptom), while plan_to_door_step's cost-agnostic bounded re-walk still verifies the landing
advances to the objective.

Only invented map data: no ROM layout, save, capture or generated game data is read.
"""

from test_planner_available_budget_fallback import BUDGET
from test_planner_fossil_step import _FakeGraph, _snapshot

from pokegent.events import EventType, MemoryEventLog
from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.adapter import NavigationAdapter
from pokegent.navigation.models import NavigationEdge, NavigationNode

START = NavigationNode(1, 59, 10, 10)
DOOR_APPROACH = NavigationNode(1, 59, 11, 8)
WATER_DEST = NavigationNode(3, 60, 0, 0)      # the open water-path exit on the corridor (rank+1)
DOOR_DEST = NavigationNode(1, 70, 5, 5)       # SixIsland_DottedHole_1F (rank+2 on the corridor)
CAVE_DEEP = NavigationNode(1, 71, 1, 1)       # SixIsland_DottedHole_B1F corridor onward

# Corridor from Ruin Valley to the cave objective: Ruin Valley -> Water Path -> 1F -> deeper.
CORRIDOR = ((1, 59), (3, 60), (1, 70), (1, 71))

# Expensive onward steps keep the cave just out of reach of the reserve-capped available search.
_CAVE_COST = 100_000


class RuinValleyGraph(_FakeGraph):
    def map_route(self, start, target):
        s, t = tuple(start), tuple(target)
        if s == (1, 59) and t == (1, 71):
            return CORRIDOR
        return (s, t)


def _decoy_edges():
    """An off-corridor region that drains the available search so it reserve-truncates empty."""
    decoy = [NavigationNode(1, 80, 1, i) for i in range(500)]
    edges = [NavigationEdge("decoy:80", START, decoy[0], "connection", 1)]
    edges += [
        NavigationEdge(f"step:{i}", decoy[i], decoy[i + 1], "walk", 1)
        for i in range(len(decoy) - 1)
    ]
    return edges


def _water_path_edge():
    return NavigationEdge("water:60", START, WATER_DEST, "connection", 1)


def _onward_cave_chain():
    """A short but expensive in-map onward path on 1F to the objective cave (B1F)."""
    chain = [NavigationNode(1, 70, 10 + i, 5) for i in range(10)]
    edges = [NavigationEdge("onward:0", DOOR_DEST, chain[0], "walk", 1)]
    edges += [
        NavigationEdge(f"onward:{i}", chain[i], chain[i + 1], "walk", _CAVE_COST)
        for i in range(len(chain) - 1)
    ]
    edges.append(NavigationEdge("cave:71", chain[-1], CAVE_DEEP, "connection", _CAVE_COST))
    return edges


def _graph():
    edges = [
        # The cave-mouth door is reachable on the current map with a short in-map walk prefix.
        # Its landing map (1,70) is rank+2 from Ruin Valley, so the corridor-frontier (which
        # keeps only rank+1 crossings) cannot name it and instead names the rank+1 water path.
        NavigationEdge("walk:door:0", START, DOOR_APPROACH, "walk", 2),
        NavigationEdge("dotted:70", DOOR_APPROACH, DOOR_DEST, "warp", 5),
        # The landing is a *verified* advance: from 1F the cave onward (B1F, the objective) is
        # reachable, so the door is a target-directed step rather than a dead entry tile.
        *_onward_cave_chain(),
        # The OPEN banner-corridor water-path crossing the corridor-frontier names first.
        _water_path_edge(),
        # A large off-corridor region drains the available search so it reserve-truncates empty.
        *_decoy_edges(),
    ]
    return RuinValleyGraph(
        edges,
        names={(1, 59): "SixIsland_RuinValley", (1, 70): "SixIsland_DottedHole_1F"},
    )


def _graph_isolated_door():
    """A door warp to a later corridor map whose landing is an isolated, dead component."""
    isolated = NavigationNode(1, 70, 20, 20)  # entry tile on 1F but with NO onward exit
    dead = [NavigationNode(1, 70, 1, i) for i in range(8)]  # a dead pocket on the same map
    edges = [
        NavigationEdge("walk:door:0", START, DOOR_APPROACH, "walk", 2),
        # Landing is rank+2 on the corridor, but its component cannot reach B1F.
        NavigationEdge("dotted-iso:70", DOOR_APPROACH, isolated, "warp", 5),
        NavigationEdge("dead:70", isolated, dead[0], "walk", 1),
        _water_path_edge(),
        *_decoy_edges(),
    ]
    edges += [
        NavigationEdge(f"deadstep:{i}", dead[i], dead[i + 1], "walk", 1)
        for i in range(len(dead) - 1)
    ]
    return RuinValleyGraph(
        edges,
        names={(1, 59): "SixIsland_RuinValley", (1, 70): "SixIsland_DottedHole_1F"},
    )


def _graph_no_qualifying_door():
    """No qualifying door at all: only the water-path crossing and a large off-corridor decoy.

    The optional door walk is current-map-only and uses its own sublimit, so under the hardening it
    returns None and the proven frontier survives without exhausting the shared objective budget.
    Pre-hardening, the unbounded door walk swept the off-corridor decoy and discarded the frontier.
    """
    edges = [
        # No warp toward the objective at all.
        _water_path_edge(),
        *_decoy_edges(),
    ]
    return RuinValleyGraph(
        edges,
        names={(1, 59): "SixIsland_RuinValley", (1, 70): "SixIsland_DottedHole_1F"},
    )


def _resolved():
    return ResolvedObjective(
        objective=Objective(
            objective_id="enter_dotted_hole",
            revision=1,
            kind="reach",
            target=Target(map="SixIsland_DottedHole_B1F"),
        ),
        target=ResolvedTarget(group=1, number=71, map_name="SixIsland_DottedHole_B1F"),
        probes=(),
    )


def test_door_warp_toward_objective_is_not_dropped_from_the_frontier():
    """RED before the fix: the served frontier kept only the cheaper water-path crossing, so the
    frame dropped the Dotted Hole cave-mouth door after the available search truncated."""
    adapter = NavigationAdapter(_graph())

    plan = adapter.plan(_snapshot(), _resolved(), objective_budget=BUDGET)

    assert plan is not None
    assert plan.route, plan.blocked_route_fact
    # The frame must surface the door approach, not the cheaper water-path open crossing.
    assert [edge.stable_key for edge in plan.route][-1] == "dotted:70"
    assert any(edge.kind == "warp" for edge in plan.route)
    assert "truncated" not in (plan.blocked_route_fact or "")


def test_isolated_door_landing_does_not_override_the_known_frontier():
    """P1b negative control: a warp to a later corridor map that lands in an isolated component
    (no onward exit reachable) must NOT be preferred over the known advancing frontier.  The
    water-path crossing survives and the isolated door stays off the served route."""
    adapter = NavigationAdapter(_graph_isolated_door())

    plan = adapter.plan(_snapshot(), _resolved(), objective_budget=BUDGET)

    assert plan is not None
    assert plan.route, plan.blocked_route_fact
    # No isolated-component door warp may be trusted: only the OPEN advancing crossing remains.
    assert all(edge.stable_key != "dotted-iso:70" for edge in plan.route)
    assert [edge.stable_key for edge in plan.route][-1] == "water:60"
    # The door never becomes a (false) target proof: partial-route truth is preserved.
    assert not any(edge.stable_key == "dotted-iso:70" for edge in plan.route)


def test_no_qualifying_door_keeps_frontier_within_the_objective_budget():
    """P1a: the optional door walk is current-map-only and uses its own sublimit, so a decoy
    cannot exhaust the objective budget nor discard the proven frontier.  The served plan is still
    the water-path frontier and no PLAN_BUDGET_EXCEEDED event is emitted."""
    events = MemoryEventLog("synthetic")
    adapter = NavigationAdapter(_graph_no_qualifying_door(), events=events)

    lookup = adapter.plan_result(_snapshot(), _resolved(), objective_budget=BUDGET)

    # The frame is not budget-abandoned: the frontier survives with its water-path advance.
    assert lookup.unknown_reason is None
    plan = lookup.plan
    assert plan is not None and plan.route
    assert [edge.stable_key for edge in plan.route][-1] == "water:60"
    assert not events.of_type(EventType.PLAN_BUDGET_EXCEEDED)
