"""Training in the open mode where no grass shows: cave floors, with or without a named map (#945).

The whole open frame of a synthetic room runs through the real builder, targets and executor lookup.
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_no_objective_local_movement import _context
from test_open_objectives_movement import room

from pokegent.actions.field import macros, targets
from pokegent.actions.field.builder import FieldBuilder
from pokegent.actions.field.nav import Navigator
from pokegent.games.gen3.firered.maps.map_schema import WarpInfo
from pokegent.goals.models import Objective
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.serving import serves_goal

HERE, ELSEWHERE = ResolvedTarget(group=0, number=0), ResolvedTarget(group=1, number=39)
NOWHERE_NAMED = ResolvedTarget()
FLOOR, WALL = 0, 1
LAND = 1 << 24  # the encounter field of a metatile attribute: land
CAVE = ((FLOOR, FLOOR, FLOOR, FLOOR), (WALL, WALL, WALL, FLOOR))
POCKET = ((FLOOR, WALL, FLOOR, FLOOR), (FLOOR, WALL, WALL, WALL))


def cave(rows=CAVE, *, encounters=True, at=(0, 0)):
    state = room(*rows, at=at)
    floor = LAND if encounters else 0
    return state.model_copy(update={"grid": state.grid.model_copy(
        update={"attributes": ((FLOOR, floor), (WALL, 0))})})  # fmt: skip


def frame(state, target, kind="train"):
    goal = ResolvedObjective(
        Objective(objective_id="goal", revision=1, kind=kind), target, ())  # fmt: skip
    builder = FieldBuilder(
        field_menu=False, open_field=True, objectives=lambda _goal: goal,
        navigation=SimpleNamespace(graph=None, guide=None))  # fmt: skip
    builder.route.plan = lambda *_args: None  # no other map is known: only the last action is left
    draft = builder.build(_context(state, goal_id="goal"))
    return {option.id: option for option in draft.options}, draft.context.get("route") or {}, goal


def runs(options):
    return [key for key, one in options.items() if key.startswith("train:") and one.chooseable]


# -- the run is offered and is the next step ----------------------------------------------------


@pytest.mark.parametrize("target", [HERE, NOWHERE_NAMED], ids=["this map", "no map"])
def test_a_cave_floor_is_trained_on_by_the_bounded_run(target):
    options, route, goal = frame(cave(), target)
    [run] = runs(options)
    assert route["option"] == run and "encounter" in route["next"]
    assert options[run].facts["next_route_step"] is True
    assert options[run].executor_ref == "field.walk_in_grass"
    # the frame and the planner's rule for it say the same
    assert serves_goal(options[run].facts, goal) is True


def test_the_offered_run_is_the_one_the_executor_walks():
    state = cave()
    options, route, _ = frame(state, NOWHERE_NAMED)
    target = macros._find(state, Navigator(state), route["option"])
    first, last = target.info["endpoints"]
    assert abs(first[0] - last[0]) + abs(first[1] - last[1]) == 1
    assert all(state.tile(*end).encounter == "land" for end in (first, last))


# -- and only then ------------------------------------------------------------------------------


def test_a_goal_on_another_floor_does_not_train_here():
    options, route, _ = frame(cave(), ELSEWHERE)
    assert runs(options) == [] and "option" not in route


def test_a_floor_without_encounters_has_no_run():
    options, route, _ = frame(cave(encounters=False), HERE)
    assert runs(options) == [] and "option" not in route


def test_the_run_is_never_behind_a_wall():
    options, _, _ = frame(cave(POCKET), HERE)
    assert runs(options) == ["train:0:0"]


def test_a_single_reachable_tile_is_no_run():
    options, route, _ = frame(cave(((FLOOR, WALL, FLOOR, FLOOR),)), HERE)
    assert runs(options) == [] and "option" not in route


@pytest.mark.parametrize("kind", ["reach", "heal"])
def test_other_goals_do_not_get_the_run(kind):
    options, _, _ = frame(cave(), HERE, kind)
    assert runs(options) == []


def test_the_other_choices_stay_open():
    trained, _, _ = frame(cave(), HERE)
    plain, _, _ = frame(cave(), ELSEWHERE)
    assert set(plain) <= set(trained)


# -- the run never ends on a tile that leaves the map --------------------------------------

STAIRS = WarpInfo(
    index=1, x=1, y=0, elevation=0, dest_group=3, dest_number=42, dest_name=None,
    dest_warp_id=0, dynamic=False, tile_behavior=0x44, tile_kind=None, trigger=None,
    trigger_direction=None, knowledge="technical",
)  # fmt: skip


@pytest.mark.parametrize("at", [(0, 0), (1, 0)], ids=["beside the stairs", "on the stairs"])
def test_a_warp_tile_is_never_an_endpoint_of_the_run(at):
    """A stairs tile carries the land encounter attribute but ends the path (Victory Road 1F,
    train:10:20 next to the 11:20 stairs): the builder must not offer it as a run endpoint,
    including when the player stands on it and it is the search start (live-1104 00:15:03Z)."""
    room_rows = ((FLOOR, FLOOR, FLOOR, FLOOR), (FLOOR, WALL, WALL, FLOOR))
    state = cave(room_rows, at=at).model_copy(update={"warps": (STAIRS,)})
    nav = Navigator(state)
    search = nav.search()
    offered = targets.cave_training_targets(state, nav)
    assert len(offered) == 1, "the rest of the floor is still a run: the loop below is not vacuous"
    ends = offered[0].info["endpoints"]
    assert len(ends) == 2 and set(ends) <= {(0, 0), (1, 0), (2, 0), (3, 0), (3, 1), (0, 1)}
    assert (1, 0) not in ends
    for target in offered:
        for approach in target.approaches:
            assert approach.stand != (1, 0)
            plan = targets.plan_target(nav, search, replace(target, approaches=(approach,)))
            assert plan is not None
