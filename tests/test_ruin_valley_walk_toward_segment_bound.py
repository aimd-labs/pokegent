"""REGRESSION (PR #658 review): the door-forward step must be bounded by the executor.

``cut_door.walk_toward()`` exists so a truncated-frontier Dotted Hole frame still offers the
child one concrete forward step.  The first version picked the reachable tile with the smallest
Manhattan distance to the braille door and used the path cost only as a tie-breaker, so a tile
that is *geometrically* close but reachable only along a long winding detour won -- and that
detour is what the bounded ``field.walk_to`` executor (500 inputs / 9000 frames) turns into a
``frame_limit`` refusal (the very live-0681 failure the option was meant to avoid).

The segment must therefore be a genuinely bounded legal prefix: the route cost is the primary
constraint, the bound is derived from the executor's real walk budget, and the step has to make
net progress toward the door.  These controls run ``walk_toward`` against invented search trees,
so the winding route is exact rather than a property of a synthetic map.

Only invented data: no ROM layout, save, capture or generated game data is read.
"""

import test_ruin_valley_cut_door as rv
from test_planner_fossil_step import _FakeGraph

from pokegent.actions.field import cut_door
from pokegent.actions.field import nav as N
from pokegent.actions.field.builder import WALK_TO, FieldBuilder
from pokegent.actions.field.macros import FieldMacros
from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.adapter import NavigationAdapter
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult

OBJECTIVE_ID = "reach_dottedhole_sapphire"
DOTTED_HOLE = (1, 115)
ELEVATION = 3
START = (20, 30, ELEVATION)


def _walk_spec():
    specs = [spec for spec in FieldMacros().specs() if spec.ref == WALK_TO]
    assert len(specs) == 1, [spec.ref for spec in FieldMacros().specs()]
    return specs[0]


def _search(start, nodes):
    """One invented Dijkstra result: ``{node: cost}`` with an explicit route cost per tile."""
    cost = {start: 0}
    parent = {start: None}
    for node, parent_node, step_cost in nodes:
        cost[node] = step_cost
        parent[node] = (parent_node, None)
    return N.Search(start=start, cost=cost, parent=parent)


def _frame(state_objects=()):
    state = rv._state(objects=state_objects)
    return state, rv._snapshot(state=state)


def _toward(state, snap, search):
    return cut_door.walk_toward(snap, state, N.Navigator(state), search)


def _target_of(option):
    at = option.facts["target"]["at"]
    return (at[0], at[1], ELEVATION)


# -- the segment is bounded by route cost, not by geometric distance --------------------------


def test_a_short_step_never_wins_over_cost_by_being_geometrically_close():
    """A tile one tile from the door but 400 steps away along a winding detour is not a step."""
    state, snap = _frame()
    winding = (24, 26, ELEVATION)  # reaches the door in one more tile, but only after 400 steps
    direct = (23, 30, ELEVATION)  # six tiles out, three steps away
    search = _search(START, [(winding, START, 400), (direct, START, 3)])

    option = _toward(state, snap, search)

    assert option is not None, "a bounded forward step exists, so one must be offered"
    assert _target_of(option) == direct, "the long detour must not be offered as the next step"
    assert search.cost[_target_of(option)] * 2 <= _walk_spec().max_inputs


def test_no_forward_step_when_only_the_winding_detour_gets_closer():
    """If every tile closer to the door needs more than the budget, offer nothing at all."""
    state, snap = _frame()
    winding = (24, 26, ELEVATION)
    farther = (20, 31, ELEVATION)
    search = _search(START, [(winding, START, 400), (farther, START, 1)])

    assert _toward(state, snap, search) is None


def test_no_forward_step_without_net_progress():
    """Tiles within the budget that do not reduce the distance are not a forward step."""
    state, snap = _frame()
    search = _search(
        START,
        [
            ((19, 30, ELEVATION), START, 1),  # 10 tiles out: away from the door
            ((24, 34, ELEVATION), START, 2),  # 9 tiles out: exactly the same distance
        ],
    )

    assert _toward(state, snap, search) is None


def test_the_bounded_step_is_chosen_by_total_route_progress():
    """Positive control: the cheapest *total* progress wins, not the smallest straight gap."""
    state, snap = _frame()
    sideways = (20, 28, ELEVATION)  # one step away, seven tiles still to cover: 1 + 7
    straight = (23, 30, ELEVATION)  # three steps away, six tiles still to cover: 3 + 6
    search = _search(START, [(sideways, START, 1), (straight, START, 3)])

    option = _toward(state, snap, search)

    assert option is not None
    assert _target_of(option) == sideways
    assert option.facts["path_cost"] == 1
    assert option.facts["segment_bound"] == cut_door.WALK_SEGMENT_MAX_STEPS
    assert option.executor_ref == WALK_TO
    assert option.executor_args == {"x": sideways[0], "y": sideways[1]}


def test_the_segment_bound_is_derived_from_the_real_walk_budget():
    """The bound must be half the executor's input budget at most, so a prefix cannot exhaust it."""
    spec = _walk_spec()

    assert isinstance(spec.max_inputs, int), spec.max_inputs
    assert cut_door.WALK_SEGMENT_MAX_STEPS >= 1
    assert cut_door.WALK_SEGMENT_MAX_STEPS * 2 <= spec.max_inputs


# -- the extra step is not added when the full door route already exists ---------------------


def _resolved():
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


def _build_frame(objects):
    state = rv._state(objects=objects)
    snap = rv._snapshot(state=state)
    resolved = _resolved()
    graph = _FakeGraph(
        names={(3, 61): "SixIsland_RuinValley", DOTTED_HOLE: "SixIsland_DottedHole_1F"}
    )
    graph.scripted_warp_arrival = lambda *_a, **_k: None
    builder = FieldBuilder(field_menu=False, objectives=lambda _: resolved,
                           navigation=NavigationAdapter(graph))
    return builder.build(
        BuildContext(
            snapshot=snap,
            scene=SceneResult(scene_id="field.free", confidence=1, detector="invented"),
            goal_id=OBJECTIVE_ID,
        )
    )


def test_the_full_door_route_is_not_decorated_with_a_second_forward_step():
    """When ``cut_door.offer()`` already produces the full Cut route, no walk-toward is added."""
    draft = _build_frame(())
    ids = [option.id for option in draft.options]
    doors = [option for option in draft.options if option.id.startswith("cut_door:")]

    assert doors, ids
    assert doors[0].executor_ref == cut_door.USE_CUT_DOOR, doors[0].executor_ref
    extra = [option.id for option in draft.options if option.facts.get("walk_toward_door")]
    assert extra == [], ids
