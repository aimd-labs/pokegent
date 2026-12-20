"""A mover standing on a map-elevation-0 tile may step onto any elevation (ROM rule).

``IsElevationMismatchAt`` returns FALSE when the mover's ``currentElevation`` is 0
(``src/event_object_movement.c:8346-8351``), and ``ObjectEventUpdateElevation`` sets
``currentElevation`` to the tile's map elevation unconditionally, including 0
(ibid.:8400-8411; only ``previousElevation`` skips 0).  Elevation-0 tiles are the
game's "no elevation" conduit: rock stairs, cave floors and bridges.  Cerulean Cave 1F
links its elevation-4 east half to its elevation-3 west half only over such tiles, and
the only Surf shores on that map sit in the west half.

Regression: commit 1321892 removed the ``elevation != 0`` guard from
``Navigator.step`` / ``map_motion._collision`` and commit 0e68578 completed the removal
in ``NavigationGraph._step_edge``, so every layer now blocks an elevation-0 mover onto
elevation 3/4 and the west half of the map is unreachable in the model while the live
engine walks it.

Invented maps only (no ROM): a 4 -> 0 -> 3 corridor, plus an elevation-4 -> 3 step that
must stay blocked.
"""

from __future__ import annotations

from pokegent.actions.field import nav as N
from pokegent.games.gen3.firered.maps.map_behaviors import MB, behavior_info, blocks_side
from pokegent.games.gen3.firered.maps.map_motion import predict_step
from pokegent.games.gen3.firered.maps.map_schema import (
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapState,
    PlayerPlacement,
)
from pokegent.navigation.graph import NavigationGraph

KEY = (0, 0)
EAST = (15, 15)  # elevation-4 platform tile
STAIR = (15, 16)  # elevation-0 connector tile (rock-stair style)
WEST = (15, 17)  # elevation-3 platform tile
CLIFF_TOP = (17, 15)  # elevation-4 tile with a direct elevation-3 step south
CLIFF_FACE = (17, 16)  # elevation-3 tile below it: a real cliff, must stay blocked

_E0 = 0
# block = metatile_id(10b) | collision(2b << 10) | elevation(4b << 12)
_E3 = 3 << 12
_E4 = 4 << 12
_ATTRS = {_E0: MB["MB_ROCK_STAIRS"], _E3: MB["MB_NORMAL"], _E4: MB["MB_NORMAL"]}


def _identity() -> MapIdentity:
    return MapIdentity(
        group=KEY[0],
        number=KEY[1],
        name="InventedStairConduit",
        layout_id=1,
        region_section_id=0,
        map_type=0,
        map_type_name="cave",
        weather=0,
        cave=1,
        floor_num=0,
        battle_type=0,
        music=0,
        biking_allowed=False,
        allow_escaping=True,
        allow_running=True,
        identity_verified=True,
    )


def _layout() -> MapLayoutInfo:
    return MapLayoutInfo(
        width=40,
        height=40,
        border_width=1,
        border_height=1,
        border=(0,),
        primary_tileset=0,
        secondary_tileset=0,
        layout_ptr=0,
    )


def _grid() -> MapGrid:
    blocks = [0x3FF] * (40 * 40)  # 0x3FF = undefined (border)
    for (x, y), block in ((EAST, _E4), (STAIR, _E0), (WEST, _E3),
                          (CLIFF_TOP, _E4), (CLIFF_FACE, _E3)):
        blocks[(y + 7) * 40 + x + 7] = block
    return MapGrid(columns=40, rows=40, blocks=tuple(blocks), attributes=tuple(_ATTRS.items()))


def _state(*, x: int, y: int, elevation: int) -> MapState:
    return MapState(
        identity=_identity(),
        layout=_layout(),
        grid=_grid(),
        player=PlayerPlacement(
            save_x=x,
            save_y=y,
            avatar_x=x,
            avatar_y=y,
            prev_x=x,
            prev_y=y,
            x=x,
            y=y,
            position_consistent=True,
            facing="S",
            elevation=elevation,
            object_event_id=0,
            avatar_flags=0,
            surfing=False,
            underwater=False,
            biking=False,
            controllable_flag=True,
            forced=False,
            moving=False,
            tile_transition_state=0,
            running_state=0,
        ),
        warps=(),
        objects=(),
    )


class _Provider:
    def behavior_info(self, behavior):
        return behavior_info(behavior)

    def blocks_side(self, behavior, direction):
        return blocks_side(behavior, direction)

    def puzzles(self, **_kwargs):
        return {}


def test_navigator_allows_elevation_zero_mover_onto_elevation_3():
    stepped = N.Navigator(_state(x=STAIR[0], y=STAIR[1], elevation=0)).step(
        (STAIR[0], STAIR[1], 0), "S"
    )
    assert stepped is not None, (
        "ROM IsElevationMismatchAt returns FALSE for a mover at elevation 0, so the "
        "elevation-0 stair tile must step south onto the elevation-3 platform"
    )


def test_graph_emits_edge_from_elevation_zero_mover_onto_elevation_3():
    graph = NavigationGraph(
        {KEY: _state(x=STAIR[0], y=STAIR[1], elevation=0)},
        provider=_Provider(),
    )
    edges = graph.edges_from(graph.node(KEY, STAIR[0], STAIR[1]))
    south = [e for e in edges if (e.destination.x, e.destination.y) == WEST]
    assert south, (
        "the elevation-0 stair tile must emit a walk edge onto the elevation-3 platform; "
        "without it the planner cannot reach the shores that only that platform serves"
    )


def test_predict_step_allows_elevation_zero_mover_onto_elevation_3():
    prediction = predict_step(
        _state(x=STAIR[0], y=STAIR[1], elevation=0), "S", from_xy=STAIR
    )
    assert prediction.reason != "elevation", (
        "GetCollisionAtCoords uses currentElevation, which is 0 on this tile, and "
        "IsElevationMismatchAt then reports no mismatch"
    )
    assert prediction.outcome == "move", prediction


def test_elevation_4_mover_still_blocked_on_elevation_3_cliff():
    stepped = N.Navigator(_state(x=CLIFF_TOP[0], y=CLIFF_TOP[1], elevation=4)).step(
        (CLIFF_TOP[0], CLIFF_TOP[1], 4), "S"
    )
    assert stepped is None, "a genuine elevation-4 -> elevation-3 cliff must stay blocked"
