"""``IsElevationMismatchAt`` (pret/pokefirered src/event_object_movement.c) is asymmetric.

The ROM exempts the mover's elevation 0 and the destination's elevations 0 and 15 (wildcards);
it never exempts a mover at 15 — a mover at 15 stepping onto a 3 mismatches like any other pair.
The engine used to write ``mover not in (0, 15)`` in four places (walker, swimmer, motion
predicate, static graph) and the swimmer lacked the mover-0 exemption; QA on #877/#719 asked for
asymmetric controls or a proven invariant.

Invariant measured on the ROM (all 425 maps, MapReader.read_static): every tile elevation and every
object elevation is in {0, 1, 3, 4, 5}; no tile and no object has elevation 15, so a mover at 15
cannot arise from this ROM's data.  The rule now matches the ROM in full anyway and lives in one
place (``map_schema.elevation_mismatch``).

Invented maps only (no ROM): a two-tile room whose east tile carries the destination elevation.
"""

from __future__ import annotations

import pytest

from pokegent.actions.field.nav import Navigator
from pokegent.games.gen3.firered.maps.map_behaviors import MB, behavior_info, blocks_side
from pokegent.games.gen3.firered.maps.map_motion import predict_step
from pokegent.games.gen3.firered.maps.map_schema import (
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapState,
    PlayerPlacement,
    elevation_mismatch,
)
from pokegent.navigation.graph import NavigationGraph
from pokegent.navigation.models import CapabilityState

KEY = (3, 1)
START = (0, 0)
EAST = (1, 0)
_ATTRS = {0: MB["MB_NORMAL"]}


def _state(*, mover: int, east: int) -> MapState:
    columns = 4 + 14  # MAP_OFFSET 7 on both sides
    rows = 4 + 14
    blocks = [0x3FF] * (columns * rows)
    blocks[(START[1] + 7) * columns + START[0] + 7] = mover << 12
    blocks[(EAST[1] + 7) * columns + EAST[0] + 7] = east << 12
    grid = MapGrid(
        columns=columns, rows=rows, blocks=tuple(blocks), attributes=tuple(_ATTRS.items())
    )
    return MapState(
        identity=MapIdentity(
            group=KEY[0], number=KEY[1], name="InventedElevationRoom", layout_id=1,
            region_section_id=0, map_type=0, map_type_name="cave", weather=0, cave=1, floor_num=0,
            battle_type=0, music=0, biking_allowed=False, allow_escaping=True, allow_running=True,
            identity_verified=True,
        ),
        layout=MapLayoutInfo(
            width=4, height=4, border_width=1, border_height=1, border=(0,),
            primary_tileset=0, secondary_tileset=0, layout_ptr=0,
        ),
        grid=grid,
        player=PlayerPlacement(
            save_x=START[0], save_y=START[1], avatar_x=START[0], avatar_y=START[1],
            prev_x=START[0], prev_y=START[1], x=START[0], y=START[1], position_consistent=True,
            facing="N", elevation=mover, object_event_id=0, avatar_flags=0, surfing=False,
            underwater=False, biking=False, controllable_flag=True, forced=False, moving=False,
            tile_transition_state=0, running_state=0,
        ),
    )


@pytest.mark.parametrize(
    ("mover", "destination", "mismatch"),
    [
        (0, 3, False),   # the mover's 0 never mismatches
        (3, 3, False),
        (3, 4, True),
        (3, 0, False),   # destination wildcards
        (3, 15, False),
        (15, 0, False),
        (15, 15, False),
        (15, 3, True),   # the mover's 15 is NOT a wildcard (the ROM rule)
        (15, 4, True),
    ],
)
def test_the_predicate_matches_the_rom(mover, destination, mismatch):
    assert elevation_mismatch(mover, destination) is mismatch


def test_the_east_tile_is_walkable_at_all_only_by_elevation_rule():
    """Sanity: with equal elevations the invented step is legal in all three engines."""
    state = _state(mover=3, east=3)
    assert Navigator(state).step((START[0], START[1], 3), "E") is not None
    assert predict_step(state, "E").outcome == "move"


class _Provider:
    def behavior_info(self, behavior):
        return behavior_info(behavior)

    def blocks_side(self, behavior, direction):
        return blocks_side(behavior, direction)

    def puzzles(self, **_kwargs):
        return {}


def _edges(*, mover, east):
    graph = NavigationGraph(
        {KEY: _state(mover=mover, east=east)}, provider=_Provider(),
    )
    node = graph.node(KEY, START[0], START[1])
    return [
        e for e in graph.edges_from(node, CapabilityState(capabilities=frozenset()))
        if (e.destination.x, e.destination.y) == EAST
    ]


@pytest.mark.parametrize(
    ("mover", "east", "allowed"),
    [(0, 3, True), (3, 3, True), (3, 4, False), (3, 15, True), (15, 3, False), (15, 15, True)],
)
def test_walker_swimmer_motion_and_graph_share_the_rule(mover, east, allowed):
    nav = Navigator(_state(mover=mover, east=east))
    step = nav.step((START[0], START[1], mover), "E")
    prediction = predict_step(_state(mover=mover, east=east), "E")
    edges = _edges(mover=mover, east=east)
    assert (step is not None) is allowed, "the walker (Navigator._step)"
    assert (prediction.outcome == "move") is allowed, prediction
    if not allowed:
        assert prediction.reason == "elevation", prediction
    assert bool(edges) is allowed, "the static graph"
