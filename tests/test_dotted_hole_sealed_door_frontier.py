"""Issue #661: a sealed objective door must stay on the truncated frontier.

Six Island Ruin Valley -> SixIsland_DottedHole_1F: the door is a step-warp reached after a
short Strength boulder maze, but the braille door is still sealed (the Cut flag is unset), so
the warp edge carries an unmet requirement.  The available search reserve-truncates on the
large surrounding world and the corridor-frontier fallback names the cheaper OPEN water-path
crossing (rank+1) instead.  ``plan_to_door_step`` used to skip every ``unmet`` warp, so the
door and the boulder/walk prefix in front of it dropped off the served route; the agent saw
only a decoy corridor exit.

The sealed warp is the step the player must approach and open (Cut on the braille tile), so
the door search now returns the reachable walk prefix with the terminal warp's labels as
``unmet`` -- it still never walks through the closed warp.  The negative control keeps the
#590 rule: a warp whose landing sits in an isolated component is not preferred merely because
its map rank advances.

Only invented map data: no ROM layout, save, capture or generated game data is read.
"""

from test_planner_fossil_step import _FakeGraph, _snapshot

from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.adapter import NavigationAdapter
from pokegent.navigation.models import (
    NavigationEdge,
    NavigationNode,
    NavigationRequirement,
)

START = NavigationNode(1, 59, 10, 10)
BOULDER_STAND = NavigationNode(1, 59, 12, 8)
BOULDER_PUSHED = NavigationNode(1, 59, 13, 8)
DOOR_APPROACH = NavigationNode(1, 59, 11, 8)
DOOR_DEST = NavigationNode(1, 70, 5, 5)
WATER_DEST = NavigationNode(3, 60, 0, 0)
ISOLATED_DOOR = NavigationNode(1, 70, 20, 20)
B1F = (1, 71)

# Ruin Valley -> Water Path -> Dotted Hole 1F: the objective door is rank+2 on the corridor.
CORRIDOR = ((1, 59), (3, 60), (1, 70))
# A deeper objective makes 1F an intermediate landing that still needs an onward edge.
DEEP_CORRIDOR = (*CORRIDOR, B1F)
BUDGET = 130

SEALED_DOOR = NavigationRequirement("flag:0x2E3", "flag 0x2E3", False, "flag")
STRENGTH = NavigationRequirement(
    "strength", "Strength and Rainbow Badge", True, "party"
)


class _SealedDoorGraph(_FakeGraph):
    def __init__(self, edges, *, names, corridor=CORRIDOR, target=(1, 70)):
        super().__init__(edges, names=names)
        self._corridor = corridor
        self._target = target

    def map_route(self, start, target):
        source, destination = tuple(start), tuple(target)
        if (source, destination) == ((1, 59), self._target):
            return self._corridor
        return (source, destination)


def _resolved(map_key=(1, 70), name="SixIsland_DottedHole_1F") -> ResolvedObjective:
    return ResolvedObjective(
        objective=Objective(
            objective_id="reach_dotted_hole", revision=1, kind="reach",
            target=Target(map=name),
        ),
        target=ResolvedTarget(group=map_key[0], number=map_key[1], map_name=name),
        probes=(),
    )


def _decoy_edges():
    """An off-corridor region that drains the reserve-capped available search."""
    decoy = [NavigationNode(1, 80, 1, index) for index in range(500)]
    edges = [NavigationEdge("decoy:80", START, decoy[0], "connection", 1)]
    edges += [
        NavigationEdge(f"step:{index}", decoy[index], decoy[index + 1], "walk", 1)
        for index in range(len(decoy) - 1)
    ]
    return edges


def _graph(*, landing: NavigationNode = DOOR_DEST, boulder: bool = True,
           corridor=CORRIDOR, target=(1, 70)):
    edges = [NavigationEdge("walk:stand", START, BOULDER_STAND, "walk", 2)]
    prefix = BOULDER_STAND
    if boulder:
        # A bounded Strength boulder maze the player clears before the door (live Ruin Valley).
        edges.append(
            NavigationEdge("strength:7", BOULDER_STAND, BOULDER_PUSHED, "boulder_push", 6,
                           (STRENGTH,))
        )
        prefix = BOULDER_PUSHED
    edges += [
        NavigationEdge("walk:door", prefix, DOOR_APPROACH, "walk", 2),
        NavigationEdge("warp:3:61:0", DOOR_APPROACH, landing, "warp", 2, (SEALED_DOOR,),
                       executor_target=(("kind", "warp"), ("warp", 0), ("dest", tuple(target)))),
        # The cheaper OPEN rank+1 corridor crossing the frontier names instead of the door.
        NavigationEdge("water:60", START, WATER_DEST, "connection", 1),
        *_decoy_edges(),
    ]
    return _SealedDoorGraph(
        edges,
        corridor=corridor,
        target=target,
        names={
            (1, 59): "SixIsland_RuinValley",
            (3, 60): "SixIsland_WaterPath",
            (1, 70): "SixIsland_DottedHole_1F",
            B1F: "SixIsland_DottedHole_B1F",
        },
    )


def test_sealed_objective_door_is_the_blocked_step_on_the_open_frontier():
    """RED before the fix: the sealed warp was skipped and only ``water:60`` survived."""
    adapter = NavigationAdapter(_graph(boulder=False))

    plan = adapter.plan(_snapshot(), _resolved(), objective_budget=BUDGET)

    assert plan is not None
    keys = [edge.stable_key for edge in plan.route]
    assert keys == ["walk:stand", "walk:door", "warp:3:61:0"], keys
    assert "water:60" not in keys
    assert plan.unmet == ("flag 0x2E3",)
    assert "flag 0x2E3" in (adapter.blocked_route(plan) or "")


def test_sealed_objective_door_keeps_its_boulder_walk_prefix():
    """The boulder maze in front of the sealed door must stay the served next step."""
    adapter = NavigationAdapter(_graph())

    plan = adapter.plan(_snapshot(), _resolved(), objective_budget=BUDGET)

    assert plan is not None
    keys = [edge.stable_key for edge in plan.route]
    # The adapter stages one boulder macro per frame; the sealed door follows it.
    assert keys == ["walk:stand", "strength:7"], keys
    door = adapter.planner.plan_to_door_step(
        plan.start, plan.target, live=_snapshot().map,
    )
    assert door is not None
    assert [edge.stable_key for edge in door.route] == [
        "walk:stand", "strength:7", "walk:door", "warp:3:61:0",
    ]
    assert door.unmet == ("flag 0x2E3",)


def test_sealed_door_landing_must_still_advance_on_the_corridor():
    """Negative control: a sealed door with an isolated intermediate landing is rejected."""
    b1f_name = "SixIsland_DottedHole_B1F"
    adapter = NavigationAdapter(
        _graph(landing=ISOLATED_DOOR, boulder=False, corridor=DEEP_CORRIDOR, target=B1F)
    )

    plan = adapter.plan(
        _snapshot(), _resolved(B1F, b1f_name), objective_budget=BUDGET,
    )

    assert plan is not None
    keys = [edge.stable_key for edge in plan.route]
    assert "warp:3:61:0" not in keys
    assert keys == ["water:60"], keys
