"""REGRESSION (door-target-step gap, live-0681 / the door-toggle diagnosis).

On a ``field.free`` frame in Six Island Ruin Valley whose objective is ``reach_dottedhole``
(sapphire pickup), a ``route search truncated to keep the frontier reserve`` frame withholds
the deep Dotted Hole goal-warp behind the closed braille Cut door.  When the braille tile is
not reachable right now, ``cut_door.offer()`` fails closed (plan is None) and the builder
previously emitted NO door-forward step at all -- the child had zero concrete options toward
the goal.  The fix must still offer a short bounded ``walk toward the braille door`` step so
the child always has a forward move, even when the corridor-fallback rescue cannot complete
the full route.

Issue #576 context: a single long one-shot warp rows toward frame_limit/map_unchanged, so the
forward step here is a SHORT walk (the closest reachable tile toward the door), never a far
one-shot crossing.

Only invented map data: no ROM layout, save, capture or generated game data is read.
"""

import test_ruin_valley_cut_door as rv
from test_planner_fossil_step import _FakeGraph

from pokegent.actions.field.builder import FieldBuilder
from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.adapter import NavigationAdapter, NavigationLookup
from pokegent.navigation.models import (
    NavigationNode,
    NavigationPlan,
    NavigationTarget,
)
from pokegent.navigation.planner import BLOCKED_SEARCH_TRUNCATED_FACT
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult

OBJECTIVE_ID = "reach_dottedhole_sapphire"
# ROM truth: SixIsland_DottedHole_1F is map group 1 number 115 (Ruin Valley itself is 3:61).
# The builder compares the resolved target's map_key against cut_door.DOTTED_HOLE_MAP.
DOTTED_HOLE = (1, 115)


def _resolved() -> ResolvedObjective:
    return ResolvedObjective(
        objective=Objective(
            objective_id=OBJECTIVE_ID,
            revision=1,
            kind="reach",
            target=Target(map="SixIsland_DottedHole_1F"),
        ),
        target=ResolvedTarget(group=DOTTED_HOLE[0], number=DOTTED_HOLE[1],
                              map_name="SixIsland_DottedHole_1F"),
        probes=(),
    )


def _truncated_plan() -> NavigationPlan:
    # The available route-search hit its frontier reserve: no route, no cost, truncated fact.
    return NavigationPlan(
        start=NavigationNode(3, 61, 20, 30),
        target=NavigationTarget(*DOTTED_HOLE),
        cost=None,
        route=(),
        blocked_route_fact=BLOCKED_SEARCH_TRUNCATED_FACT,
    )


def _build_frame():
    # Ruin Valley map whose braille tile (24,25) is blocked (a boulder gate / unreadable door)
    # right now, so cut_door.offer() finds no plan.  Cut carrier + Cascade badge present.
    state = rv._state(objects=(rv._blocker(),))
    snap = rv._snapshot(state=state)
    resolved = _resolved()
    graph = _FakeGraph(
        names={(3, 61): "SixIsland_RuinValley", DOTTED_HOLE: "SixIsland_DottedHole_1F"}
    )
    graph.scripted_warp_arrival = lambda *_a, **_k: None  # no scripted arrival in the synthetic map
    builder = FieldBuilder(field_menu=False, objectives=lambda _: resolved,
                           navigation=NavigationAdapter(graph))
    builder.navigation.plan_result = lambda *_a, **_k: NavigationLookup(_truncated_plan())
    return builder.build(
        BuildContext(
            snapshot=snap,
            scene=SceneResult(scene_id="field.free", confidence=1, detector="invented"),
            goal_id=OBJECTIVE_ID,
        )
    )


def test_truncated_frontier_still_offers_a_door_forward_step():
    """A truncated frontier frame with a Dotted Hole objective must not drop every forward
    option toward the closed Cut door: at least one cut/walk-toward-door step is offered."""
    draft = _build_frame()
    doors = [
        o for o in draft.options
        if o.id.startswith("cut_door:") or o.facts.get("walk_toward_door")
    ]
    assert doors, [o.id for o in draft.options]
    chosen = doors[0]
    assert chosen.legality.name == "LEGAL"
    assert chosen.executor_ref == "field.walk_to"
