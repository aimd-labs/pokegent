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


# --- P1 (Franky review, #662): prefer the OPEN objective door over a nearer sealed one ---

NEAR_DOOR = NavigationNode(1, 59, 8, 8)
FAR_DOOR = NavigationNode(1, 59, 6, 6)


def _two_door_graph(*, near_is_open: bool):
    """Two warps to the same objective map: a near SEALED door and a farther OPEN door.

    Both land on valid corridor-advancing tiles. ``plan_to_door_step`` must prefer the OPEN door
    (a usable step) over the nearer sealed one wherever the search encounters them first.
    ``near_is_open`` flips which physical door is open so the preference is order-independent.
    """
    near_warp = NavigationEdge(
        "warp:3:61:0", NEAR_DOOR, DOOR_DEST, "warp", 2, (SEALED_DOOR,),
        executor_target=((("kind", "warp"), ("warp", 0), ("dest", (1, 70)))),
    )
    far_warp = NavigationEdge(
        "warp:open", FAR_DOOR, DOOR_DEST, "warp", 4, (),
        executor_target=((("kind", "warp"), ("warp", 1), ("dest", (1, 70)))),
    )
    if near_is_open:
        near_warp = NavigationEdge(
            "warp:open", NEAR_DOOR, DOOR_DEST, "warp", 2, (),
            executor_target=((("kind", "warp"), ("warp", 0), ("dest", (1, 70)))),
        )
        far_warp = NavigationEdge(
            "warp:3:61:0", FAR_DOOR, DOOR_DEST, "warp", 4, (SEALED_DOOR,),
            executor_target=((("kind", "warp"), ("warp", 1), ("dest", (1, 70)))),
        )
    edges = [
        NavigationEdge("walk:sealed", START, NEAR_DOOR, "walk", 2),
        NavigationEdge("walk:open", START, FAR_DOOR, "walk", 3),
        near_warp, far_warp,
        NavigationEdge("water:60", START, WATER_DEST, "connection", 1),
        *_decoy_edges(),
    ]
    return _SealedDoorGraph(edges, names={
        (1, 59): "SixIsland_RuinValley",
        (3, 60): "SixIsland_WaterPath",
        (1, 70): "SixIsland_DottedHole_1F",
    })


def _two_door_door(adapter):
    return adapter.planner.plan_to_door_step(START, _resolved().target, live=_snapshot().map)


def test_open_objective_door_preferred_over_nearer_sealed_door():
    """P1: the OPEN door to the objective wins over a nearer SEALED door (both valid landings)."""
    adapter = NavigationAdapter(_two_door_graph(near_is_open=False))

    door = _two_door_door(adapter)

    assert door is not None
    keys = [edge.stable_key for edge in door.route]
    assert "warp:open" in keys, keys
    assert "warp:3:61:0" not in keys, keys
    assert door.unmet == (), door.unmet


def test_open_objective_door_preferred_order_independent():
    """Order-independent: the OPEN door wins whether it is the near or far candidate, so a sealed
    door encountered first in the bounded search never hides a usable open door (#662)."""
    adapter = NavigationAdapter(_two_door_graph(near_is_open=True))

    door = _two_door_door(adapter)

    assert door is not None
    keys = [edge.stable_key for edge in door.route]
    assert "warp:open" in keys, keys
    assert "warp:3:61:0" not in keys, keys
    assert door.unmet == (), door.unmet


# --- P1 follow-up (Franky review, #662): a sealed INTERMEDIATE landing's proof probe must not
# --- eat the shared reserve before the open search reaches an open final-map door.

# corridor to the final objective map: (3,60) is an INTERMEDIATE corridor map whose landing needs
# a bounded onward proof; (1,70) is the final map whose landing needs none.
INT_CORRIDOR = ((1, 59), (3, 60), (1, 70))
_CHAIN_LEN = 10


def _intermediate_sealed_graph(*, no_open=False, isolated=False):
    """A sealed door to an intermediate landing on (3,60) and an open door to the final (1,70).

    The sealed landing sits at the head of a ``_CHAIN_LEN``-node walk that must be explored before
    a corridor-forward edge to (1,70) is found, so its ``_landing_continuation`` proof charges the
    shared door-search reserve.  ``no_open`` drops the open warp; ``isolated`` removes the entire
    onward chain so the sealed landing has no corridor-forward proof at all.
    """
    appr_sealed = NavigationNode(1, 59, 4, 4)
    appr_open = NavigationNode(1, 59, 5, 5)
    landing = [NavigationNode(3, 60, index, 0) for index in range(_CHAIN_LEN)]
    final_node = NavigationNode(1, 70, 7, 7)
    edges = [
        NavigationEdge("walk:sealed", START, appr_sealed, "walk", 2),
        NavigationEdge(
            "warp:sealed", appr_sealed, landing[0], "warp", 2, (SEALED_DOOR,),
            executor_target=((("kind", "warp"), ("warp", 0), ("dest", (3, 60)))),
        ),
    ]
    if not no_open:
        edges += [
            NavigationEdge("walk:open", START, appr_open, "walk", 3),
            NavigationEdge(
                "warp:open", appr_open, final_node, "warp", 4, (),
                executor_target=((("kind", "warp"), ("warp", 1), ("dest", (1, 70)))),
            ),
        ]
    if not isolated:
        edges += [
            NavigationEdge(f"chain:{index}", landing[index], landing[index + 1], "walk", 1)
            for index in range(_CHAIN_LEN - 1)
        ]
        edges.append(NavigationEdge("chain:end", landing[-1], final_node, "warp", 1))
    return _SealedDoorGraph(edges, corridor=INT_CORRIDOR, names={
        (1, 59): "SixIsland_RuinValley",
        (3, 60): "SixIsland_WaterPath",
        (1, 70): "SixIsland_DottedHole_1F",
    })


def _door_with_sublimit(adapter, *, sublimit):
    return adapter.planner.plan_to_door_step(
        START, _resolved().target, live=_snapshot().map, sublimit=sublimit,
    )


def test_open_final_door_not_starved_by_a_sealed_intermediate_probe():
    """RED before the fix: the sealed intermediate landing's proof burnt the shared reserve, so the
    search returned ``sealed_landing`` before ever reaching the open final-map door."""
    # The shared bound covers the two current-map expansions (START, sealed approach) plus the
    # ten-node sealed-landing proof -- exactly enough for the OLD eager probe to exhaust it right
    # before the open door is explored.  Deferring the probe leaves room to name the OPEN door.
    adapter = NavigationAdapter(_intermediate_sealed_graph())

    door = _door_with_sublimit(adapter, sublimit=_CHAIN_LEN + 2)

    assert door is not None
    keys = [edge.stable_key for edge in door.route]
    assert "warp:open" in keys, keys
    assert "warp:sealed" not in keys, keys
    assert door.unmet == (), door.unmet


def test_sealed_intermediate_landing_still_rejected_when_isolated():
    """Control: an intermediate sealed landing with NO onward proof stays rejected after deferral --
    the reserved fallback is never preferred merely because it advances a map rank (#590/#661)."""
    adapter = NavigationAdapter(_intermediate_sealed_graph(no_open=True, isolated=True))

    door = _door_with_sublimit(adapter, sublimit=_CHAIN_LEN + 2)

    assert door is None


def test_sealed_final_door_still_returned_when_no_open_door_exists():
    """Control: with only a sealed door present, the served door keeps the sealed walk prefix
    (#661 stays open); only a truly verified landing is preferred as the fallback step."""
    adapter = NavigationAdapter(_intermediate_sealed_graph(no_open=True))

    door = _door_with_sublimit(adapter, sublimit=_CHAIN_LEN + 2)

    assert door is not None
    keys = [edge.stable_key for edge in door.route]
    assert keys == ["walk:sealed", "warp:sealed"], keys
    assert door.unmet == ("flag 0x2E3",)


def test_bound_exhausted_before_any_door_is_usable_returns_nothing():
    """Control: a hard bound smaller than even START + one approach burns out with no usable
    door, so an unverified sealed fallback is not served -- the known frontier survives instead."""
    adapter = NavigationAdapter(_intermediate_sealed_graph())

    door = _door_with_sublimit(adapter, sublimit=2)

    assert door is None
