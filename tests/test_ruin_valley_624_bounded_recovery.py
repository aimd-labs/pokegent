"""Synthetic controls for unproven reloads after unsolvable boulder plans."""

import pytest
from test_boulder_plan_cache_geometry import SWITCH
from test_summit_strength_boulder import _armed_snapshot

from pokegent.actions.field.boulder_options import BoulderPlans, boulder_options
from pokegent.actions.field.boulders import Goal, NoPlan
from pokegent.games.gen3.firered.maps import map_boulders
from pokegent.options.models import Legality, Option


@pytest.mark.parametrize(
    "legality,one_way",
    [
        pytest.param(Legality.CONDITIONAL, False, id="conditional-exit"),
        pytest.param(Legality.UNAVAILABLE, False, id="unavailable-exit"),
        pytest.param(Legality.LEGAL, True, id="one-way-exit"),
    ],
)
@pytest.mark.parametrize("goal_count", [1, 2], ids=["single-goal", "multiple-goals"])
def test_unsolvable_displaced_goals_stay_diagnostic_with_unproven_exit(
    monkeypatch, legality, one_way, goal_count,
):
    snap = _armed_snapshot()
    state = snap.map
    puzzle = map_boulders.PuzzleData(
        name=state.identity.name,
        group=91,
        number=7,
        boulders=(map_boulders.BoulderTemplate(1, (5, 10), 3, None, None),),
        switches=(),
        holes=(),
    )
    monkeypatch.setattr(map_boulders, "puzzle_for", lambda _: puzzle)
    goals = (Goal("switch", SWITCH), Goal("warp", (0,)))[:goal_count]
    plans = BoulderPlans()
    monkeypatch.setattr(plans, "plans", lambda *_: {
        goal: NoPlan(goal=goal, reason="unsolvable") for goal in goals
    })
    exit_option = Option(
        id="warp:91:7:0",
        label="Leave the cave",
        legality=legality,
        facts={"target": {"kind": "warp", "index": 0, "x": 1, "y": 10}, "one_way": one_way},
        executor_ref="field.warp",
        executor_args={"index": 0},
    )

    options = boulder_options(
        plans, snapshot=snap, state=state, options=[exit_option], objective=None, graph=None,
    )

    assert [option.id for option in options] == [
        "boulder_plan:InventedBoulder2F:switch:6:10",
        "boulder_plan:InventedBoulder2F:warp:0",
    ][:goal_count]
    for option in options:
        assert option.legality is Legality.UNAVAILABLE
        assert option.facts["reason"] == "unsolvable"
        assert option.executor_ref is None
        assert option.executor_args == {}
