"""Issue live-0644 (boulder-gated cross-map door still drops the step-warp): RED.

The avatar is in Six Island Ruin Valley, objective ``reach SixIsland_DottedHole_1F``.
The Dotted Hole entrance is an OPEN step-warp door reached only after a SHORT Strength
boulder maze in the current map.  #591's ``_open_corridor_crossing`` extends the full
available budget to an open corridor crossing, but only when the crossing is a CLEAN open
door: when the last-mile includes bounds of ``boulder_push`` (Strength) edges, the probe's
``unmet`` predicate made it return False, so the cross-map reserve-cap trimmed the available
search and the frame dropped both the boulder-push steps and the door warp, reporting
``available route search truncated to keep the frontier reserve``.

A boulder maze the player pushes with Strength is NOT a corridor gate (no frontier reserve is
owed): it is a bounded last-mile footstep to an otherwise-open door.  This asserts
``_open_corridor_crossing`` treats PROBE a bounded-Strength-boulder maze to a cross-map
step-warp door (self.strength:7..13, live ids) as open, and the reach objective surfaces the
walk+boulder_push+step-warp instead of a truncation fact.
"""

from types import SimpleNamespace

from test_e4_pc_door_frontier_reserve import _snapshot as _e4_snapshot
from test_planner_fossil_step import _FakeGraph

from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.adapter import NavigationAdapter
from pokegent.navigation.models import (
    CapabilityState,
    NavigationEdge,
    NavigationNode,
    NavigationRequirement,
    NavigationTarget,
)
from pokegent.navigation.planner import objective_frame_budget

# Six Island Ruin Valley = map (3, 61); DottedHole 1F = (3, 67).
RUIN_VALLEY = NavigationNode(3, 61, 30, 8)   # the player's stand tile
DOTTED_HOLE = NavigationNode(3, 67, 5, 5)    # target map
BUDGET = 130

STRENGTH_REQ = NavigationRequirement("strength", "Strength and Rainbow Badge", met=True,
                                     source="party")


def _resolved() -> ResolvedObjective:
    return ResolvedObjective(
        objective=Objective(
            objective_id="reach_dotted_hole", revision=1, kind="reach",
            target=Target(map="SixIsland_DottedHole_1F"),
        ),
        target=ResolvedTarget(group=3, number=67, map_name="SixIsland_DottedHole_1F"),
        probes=(),
    )


def _snapshot():
    # Six Island Dotted Hole is reached from Ruin Valley (3,61); the player has Strength users.
    snap = _e4_snapshot(x=30, y=8)
    snap.map.identity = SimpleNamespace(group=3, number=61, name="SixIsland_RuinValley")
    snap.player.avatar_x = 30
    snap.player.avatar_y = 8
    snap.party = (SimpleNamespace(species=6, moves=(SimpleNamespace(move_id=70),)),)
    return snap


def _graph(*, boulder_ids=(7, 8), strength_met=True):
    """A short Strength boulder maze to the Dotted Hole door, then the step-warp to (3,67).

    Mirrors live-0644: boulders 'strength:7'.. are pushed in Ruin Valley to open the maze, the
    avatar walks onto the door tile and step-warps through ``warp:3:61:0`` into Dotted Hole.
    """
    req = (STRENGTH_REQ if strength_met
           else NavigationRequirement("strength", "Strength and Rainbow Badge",
                                      met=False, source="party"))
    edges = []
    prev = RUIN_VALLEY
    for i, bid in enumerate(boulder_ids):
        stand = NavigationNode(3, 61, 30 - i * 2, 8)
        edges.append(NavigationEdge(f"walk:toward:{bid}", prev, stand, "walk", 2))
        pushed = NavigationNode(3, 61, 29 - i * 2, 8)
        edges.append(
            NavigationEdge(
                f"strength:{bid}", stand, pushed, "boulder_push", 6, (req,),
                executor_target=(("kind", "boulder_plan"), ("goal_kind", 1),
                                 ("x", 1), ("y", bid)),
            )
        )
        prev = pushed
    door_tile = NavigationNode(3, 61, 20 - len(boulder_ids) * 2, 8)
    edges.append(NavigationEdge("walk:door", prev, door_tile, "walk", 2))
    edges.append(NavigationEdge("warp:3:61:0", door_tile, DOTTED_HOLE, "warp", 2))
    # A large AVAILABLE decoy region inside the same map (ruin grass, other ruins) drains the
    # corridor probe and the reserve-capped available search the way live Ruin Valley does.
    region = [NavigationNode(3, 61, 1, 1)] + [
        NavigationNode(3, 61, 1, index) for index in range(2, 2 + 300)
    ]
    edges.append(NavigationEdge("decoy:east", RUIN_VALLEY, region[0], "connection", 1))
    edges += [
        NavigationEdge(f"step:{i}", region[i], region[i + 1], "walk", 1)
        for i in range(len(region) - 1)
    ]
    return _FakeGraph(
        edges,
        names={(3, 61): "SixIsland_RuinValley", (3, 67): "SixIsland_DottedHole_1F"},
    )


def _adapter(*, strength_met=True):
    return NavigationAdapter(_graph(strength_met=strength_met))


def test_boulder_gated_door_is_an_open_crossing_for_the_budget_probe():
    """RED before the fix: a Strength boulder leaves the probe's last edge unmet, so
    ``_open_corridor_crossing`` treated the bounded maze as a closed gate and denied it the
    full available budget (#591 restored the budget only for a CLEAN open door)."""
    adapter = _adapter(strength_met=False)
    events = adapter.planner.events
    with objective_frame_budget(events, BUDGET):
        open_door = adapter.planner._open_corridor_crossing(
            RUIN_VALLEY, NavigationTarget(3, 67), CapabilityState(), remaining=BUDGET
        )
    assert open_door is True  # a bounded Strength boulder maze to an open door is not a gate


def test_boulder_gated_door_emits_push_walk_and_step_warp_not_a_truncation_fact():
    """A cross-map Dotted Hole door behind a short boulder maze must keep the last-mile."""
    plan = _adapter().plan(_snapshot(), _resolved(), objective_budget=BUDGET)

    assert plan is not None
    assert plan.route, plan.blocked_route_fact
    keys = [edge.stable_key for edge in plan.route]
    assert any(k.startswith("strength:") for k in keys), (keys, plan.blocked_route_fact)
    assert any(e.kind == "boulder_push" for e in plan.route)
    assert "truncated" not in (plan.blocked_route_fact or ""), (
        keys, plan.blocked_route_fact
    )
