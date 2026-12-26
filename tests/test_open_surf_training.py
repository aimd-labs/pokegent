"""Surf training in the open mode: the run on open water, with or without a named map (#945).

The whole open frame of a synthetic pond runs through the real builder, targets and executor lookup.
"""

from dataclasses import replace

import pytest
from test_open_objectives_movement import room
from test_open_training_run import ELSEWHERE, HERE, NOWHERE_NAMED, frame

from pokegent.actions.field import macros
from pokegent.actions.field import targets as T
from pokegent.actions.field.nav import Navigator
from pokegent.navigation.serving import serves_goal

WATER, SHORE = 0, 1
OCEAN = 0x15 | (2 << 24)  # behavior: ocean water, encounter field: water
POND = ((WATER, WATER, WATER, WATER), (SHORE, SHORE, SHORE, WATER))


def pond(rows=POND, *, surfing=True):
    """A pond at water elevation; ``SHORE`` cannot be entered."""
    state = room(*rows, at=(0, 0))
    blocks = list(state.grid.blocks)
    for y, row in enumerate(rows):
        for x, kind in enumerate(row):
            blocks[(y + 7) * state.grid.columns + x + 7] = 0x1000 if kind == WATER else 0x400
    return state.model_copy(update={
        "grid": state.grid.model_copy(update={
            "blocks": tuple(blocks), "attributes": ((WATER, OCEAN), (SHORE, 0))}),
        "player": state.player.model_copy(update={"surfing": surfing, "elevation": 1}),
    })  # fmt: skip


def runs(options):
    return [key for key, one in options.items()
            if one.chooseable and one.facts.get("target", {}).get("kind") == "grass"]  # fmt: skip


@pytest.mark.parametrize("target", [HERE, NOWHERE_NAMED], ids=["this map", "no map"])
def test_a_surfer_is_offered_the_water_run_as_the_next_step(target):
    options, route, goal = frame(pond(), target)
    [run] = runs(options)
    assert route["option"] == run
    assert options[run].executor_ref == "field.walk_in_grass"
    assert serves_goal(options[run].facts, goal) is True


def test_the_executor_swims_the_offered_run_and_stays_on_the_water():
    state = pond()
    options, route, _ = frame(state, NOWHERE_NAMED)
    target = macros._find(state, Navigator(state), route["option"])
    assert target.info["surface"] == "water"
    for approach in target.approaches:
        nav = Navigator(state)
        plan = T.plan_target(nav, nav.search(), replace(target, approaches=(approach,)))
        assert all(state.tile(*move.dst).surfable for move in plan.moves)


@pytest.mark.parametrize("state,target,kind", [
    (pond(surfing=False), HERE, "train"),
    (pond(), ELSEWHERE, "train"),
    (pond(), HERE, "reach"),
], ids=["not surfing", "another map", "another goal"])  # fmt: skip
def test_no_water_run_otherwise(state, target, kind):
    options, route, _ = frame(state, target, kind)
    assert runs(options) == [] and "option" not in route
