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
``warp`` edge whose landing map is on the corridor toward the objective, so the frame keeps
surfacing the door approach instead of only the truncated/dropped fact.

Only invented map data: no ROM layout, save, capture or generated game data is read.
"""

from test_planner_available_budget_fallback import BUDGET
from test_planner_fossil_step import _FakeGraph, _snapshot

from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.adapter import NavigationAdapter
from pokegent.navigation.models import NavigationEdge, NavigationNode

START = NavigationNode(1, 59, 10, 10)
DOOR_APPROACH = NavigationNode(1, 59, 11, 8)
WATER_DEST = NavigationNode(3, 60, 0, 0)      # the open water-path exit on the corridor (rank+1)
DOOR_DEST = NavigationNode(1, 70, 5, 5)       # SixIsland_DottedHole_1F (rank+2 on the corridor)

# Corridor from Ruin Valley to the cave objective: Ruin Valley -> Water Path -> 1F -> deeper.
CORRIDOR = ((1, 59), (3, 60), (1, 70), (1, 71))


class RuinValleyGraph(_FakeGraph):
    def map_route(self, start, target):
        s, t = tuple(start), tuple(target)
        if s == (1, 59) and t == (1, 71):
            return CORRIDOR
        return (s, t)


def _graph():
    decoy = [NavigationNode(1, 80, 1, i) for i in range(500)]
    edges = [
        # The cave-mouth door is reachable on the current map with a short in-map walk prefix.
        # Its landing map (1,70) is rank+2 from Ruin Valley, so the corridor-frontier (which
        # keeps only rank+1 crossings) cannot name it and instead names the rank+1 water path.
        NavigationEdge("walk:door:0", START, DOOR_APPROACH, "walk", 2),
        NavigationEdge("dotted:70", DOOR_APPROACH, DOOR_DEST, "warp", 5),
        # The OPEN banner-corridor water-path crossing the corridor-frontier names first.
        NavigationEdge("water:60", START, WATER_DEST, "connection", 1),
        # A large off-corridor region drains the available search so it reserve-truncates empty.
        NavigationEdge("decoy:80", START, decoy[0], "connection", 1),
    ]
    edges += [
        NavigationEdge(f"step:{i}", decoy[i], decoy[i + 1], "walk", 1)
        for i in range(len(decoy) - 1)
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
    # The frame must surface the door approach, not just the cheaper water-path open crossing.
    assert [edge.stable_key for edge in plan.route][-1] == "dotted:70"
    assert any(edge.kind == "warp" for edge in plan.route)
    assert "truncated" not in (plan.blocked_route_fact or "")
