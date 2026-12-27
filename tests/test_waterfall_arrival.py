"""Waterfall lifts the player up the whole face; above it, in the same column, is the arrival.

The route plans a face one tile at a time and the arrival was compared with its next tile, so every
climb of more than one tile was reported as ``waterfall_arrival_mismatch`` after half a minute of
waiting (live-0721..0723, Icefall Cave). Invented map only: a face of three tiles in column 2.
"""

from types import SimpleNamespace as NS

import pytest
from test_field_planned_prefix import blocked_point_frame
from test_field_targets_hidden_flags import _state

from pokegent.actions.field import builder as B
from pokegent.actions.field import verify as V
from pokegent.games.gen3.firered.maps import map_constants as K
from pokegent.navigation import capabilities
from pokegent.navigation.models import (
    NavigationEdge,
    NavigationNode,
    NavigationPlan,
    NavigationTarget,
)

FACE = 7  # the invented metatile of the waterfall
FOOT, MIDDLE, TOP = (2, 4), (2, 3), (2, 0)  # the face covers rows 3, 2 and 1


def _at(x, y, **player):
    state = _state(())
    blocks = list(state.grid.blocks)
    for row in (1, 2, 3):
        blocks[(row + K.MAP_OFFSET) * state.grid.columns + 2 + K.MAP_OFFSET] = FACE
    grid = state.grid.model_copy(update={
        "blocks": tuple(blocks),
        "attributes": (*state.grid.attributes, (FACE, K.MB["MB_WATERFALL"])),
    })
    who = state.player.model_copy(update={"avatar_x": x, "avatar_y": y, "x": x, "y": y, **player})
    return state.model_copy(update={"grid": grid, "player": who})


def _verdict(after, *, planned=MIDDLE):
    option = NS(facts={"waterfall_destination": list(planned)})
    return V.waterfall_failure_reason(
        NS(before=NS(map=_at(*FOOT)), after=NS(map=after), option=option, args={"entry": 0})
    )


def test_the_top_of_the_face_is_the_arrival():
    assert _verdict(_at(*TOP)) is None


@pytest.mark.parametrize("where", [FOOT, (3, 0), (1, 0), (2, 5)])
def test_no_climb_or_another_column_is_not(where):
    assert _verdict(_at(*where)) == "waterfall_arrival_mismatch"


def test_the_player_is_still_climbing_on_the_face_and_in_the_last_step():
    assert _verdict(_at(*MIDDLE)) == "waterfall_still_climbing"
    assert _verdict(_at(*TOP, moving=True)) == "waterfall_still_climbing"


def test_unreadable_or_another_map_is_not_an_arrival():
    assert _verdict(None) == "waterfall_arrival_unreadable"
    after = _at(*TOP)
    other = after.model_copy(update={"identity": after.identity.model_copy(update={"number": 99})})
    assert _verdict(other) == "waterfall_arrival_map_changed"


def test_the_field_option_only_opens_the_question(monkeypatch):
    """The game asks before the climb: the option is done with the question, the YES climbs."""
    builder, ctx, state, _ = blocked_point_frame()
    monkeypatch.setattr(
        capabilities, "from_snapshot",
        lambda *_a, **_k: capabilities.CapabilityState(frozenset({"surf", "waterfall"})),
    )
    foot, middle = NavigationNode(0, 0, *FOOT), NavigationNode(0, 0, *MIDDLE)
    edge = NavigationEdge("waterfall:2:4", foot, middle, "waterfall", 1, direction="N")
    plan = NavigationPlan(foot, NavigationTarget(0, 0, x=2, y=0), 1, (edge,))
    options = builder._tool_options(ctx, state, builder.objectives(ctx.goal_id), plan)
    climb = next(o for o in options if o.executor_ref == B.USE_WATERFALL)
    assert climb.postcondition_ref == B.PC_INTERACTION
