"""A mover at elevation 0 may step onto any elevation (ROM rule, corrected).

``IsElevationMismatchAt`` returns FALSE when the mover's ``currentElevation`` is 0
(``src/event_object_movement.c:8346-8351``) and ``ObjectEventUpdateElevation`` sets
``currentElevation`` from the tile, including 0 (ibid.:8400-8411). Elevation-0 tiles are
the game's conduit between elevation regions, so this file asserts the ROM rule.

History: the file originally asserted the opposite ("elevation 0 -> any non-wildcard map
elevation is blocked") and cited ``MapGridGetElevationAt`` /
``CheckForPlayerAvatarCollision``, which do not contain that rule. That premise made the
west half of Cerulean Cave 1F unreachable in the planner. Nonzero-elevation cliffs are
still blocked; ``tests/test_elevation_zero_mover_wildcard.py`` keeps that guard.

Invented maps only (no ROM): a one-tile step north onto an elevation-1 tile.
"""

from __future__ import annotations

from pokegent.actions.field import nav as N
from pokegent.games.gen3.firered.maps.map_behaviors import MB
from pokegent.games.gen3.firered.maps.map_schema import (
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapState,
    PlayerPlacement,
)

KEY = (0, 0)
START = (15, 15)         # player stands here (elevation 0), well inside the grid
CLIFF_NORTH = (15, 14)   # destination: elevation 1 cliff face
LEVEL_SOUTH = (15, 16)   # elevation 0 walkable tile south of start

_WALKABLE_E0 = 0                        # metatile 0, collision 0, elevation 0
# block = metatile_id(10b) | collision(2b << 10) | elevation(4b << 12)
_WALKABLE_E1 = 1 << 12                  # metatile 0, collision 0, elevation 1
_ATTRS = {_WALKABLE_E0: MB["MB_NORMAL"], _WALKABLE_E1: MB["MB_NORMAL"]}


def _identity() -> MapIdentity:
    return MapIdentity(
        group=KEY[0], number=KEY[1], name="InventedCliffStep", layout_id=1,
        region_section_id=0, map_type=0, map_type_name="cave", weather=0, cave=1,
        floor_num=0, battle_type=0, music=0, biking_allowed=False, allow_escaping=True,
        allow_running=True, identity_verified=True,
    )


def _layout() -> MapLayoutInfo:
    return MapLayoutInfo(
        width=40, height=40, border_width=1, border_height=1, border=(0,), primary_tileset=0,
        secondary_tileset=0, layout_ptr=0,
    )


def _grid() -> MapGrid:
    blocks = [0x3FF] * (40 * 40)        # 0x3FF = undefined (border)
    blocks[(START[1] + 7) * 40 + START[0] + 7] = _WALKABLE_E0
    blocks[(CLIFF_NORTH[1] + 7) * 40 + CLIFF_NORTH[0] + 7] = _WALKABLE_E1
    blocks[(LEVEL_SOUTH[1] + 7) * 40 + LEVEL_SOUTH[0] + 7] = _WALKABLE_E0
    return MapGrid(columns=40, rows=40, blocks=tuple(blocks), attributes=tuple(_ATTRS.items()))


def _state() -> MapState:
    return MapState(
        identity=_identity(),
        layout=_layout(),
        grid=_grid(),
        player=PlayerPlacement(
            save_x=START[0], save_y=START[1], avatar_x=START[0], avatar_y=START[1],
            prev_x=START[0], prev_y=START[1], x=START[0], y=START[1],
            position_consistent=True, facing="S", elevation=0, object_event_id=0,
            avatar_flags=0, surfing=False, underwater=False, biking=False,
            controllable_flag=True, forced=False, moving=False, tile_transition_state=0,
            running_state=0,
        ),
        warps=(),
        objects=(),
    )


def test_walk_onto_elevation_1_from_elevation_zero_is_allowed():
    state = _state()
    nav = N.Navigator(state)
    start = (START[0], START[1], 0)
    stepped = nav.step(start, "N")
    assert stepped is not None, (
        "a mover at elevation 0 has no elevation mismatch (IsElevationMismatchAt), so it "
        "must be able to walk north onto the elevation-1 tile"
    )


def test_walk_level_tiles_still_allowed():
    state = _state()
    nav = N.Navigator(state)
    start = (START[0], START[1], 0)
    # south back onto another elevation-0 tile: must still be walkable
    stepped = nav.step(start, "S")
    assert stepped is not None, "elevation-0 -> elevation-0 must stay walkable"
