"""Elevation blocking in the NavigationGraph must apply at any player elevation.

Regression: ``NavigationGraph.edges_from`` let an elevation-0 player walk *up*
a cliff face (destination elevation 1) because ``_step_edge`` gated the
elevation-cliff check on ``node.elevation not in (0, 15)`` — the same guard
commit 1321892 removed from ``Navigator.step`` and ``map_motion._collision``,
but missed here. Matches the game's own rule (MapGridGetElevationAt /
CheckForPlayerAvatarCollision): elevation 0 -> any non-wildcard map elevation
is blocked, so the planner must never emit a ``walk north`` step onto an
elevation-cliff tile from elevation 0.

Invented maps only (no ROM): a one-tile step north onto an elevation-1 cliff.
"""

from __future__ import annotations

from pokegent.games.gen3.firered.maps.map_behaviors import MB, behavior_info, blocks_side
from pokegent.games.gen3.firered.maps.map_schema import (
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapState,
    PlayerPlacement,
)
from pokegent.navigation.graph import NavigationGraph, NavigationNode
from pokegent.navigation.models import CapabilityState

KEY = (0, 0)
START = (15, 15)          # player stands here (elevation 0), well inside the grid
CLIFF_NORTH = (15, 14)    # destination: elevation 1 cliff face
LEVEL_SOUTH = (15, 16)    # elevation 0 walkable tile south of start

_WALKABLE_E0 = 0                              # metatile 0, collision 0, elevation 0
# block = metatile_id(10b) | collision(2b << 10) | elevation(4b << 12)
_WALKABLE_E1 = 1 << 12                        # metatile 0, collision 0, elevation 1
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


class _Provider:
    def behavior_info(self, behavior):
        return behavior_info(behavior)

    def blocks_side(self, behavior, direction):
        return blocks_side(behavior, direction)

    def puzzles(self, **_kwargs):
        return {}


def _graph() -> NavigationGraph:
    return NavigationGraph({KEY: _state()}, provider=_Provider())


def test_graph_blocks_walk_onto_elevation_cliff_from_elevation_zero():
    state = _state()
    node = NavigationNode(KEY[0], KEY[1], START[0], START[1], 0)
    edges = _graph().edges_from(node, CapabilityState(), live=state)
    cliff_edges = [
        e for e in edges
        if e.destination.map_key == KEY
        and (e.destination.x, e.destination.y) == CLIFF_NORTH
    ]
    assert not cliff_edges, (
        "an elevation-0 player must not get a walk edge onto an elevation-1 cliff tile"
    )


def test_graph_still_allows_level_tiles():
    state = _state()
    node = NavigationNode(KEY[0], KEY[1], START[0], START[1], 0)
    edges = _graph().edges_from(node, CapabilityState(), live=state)
    level_edges = [
        e for e in edges
        if e.destination.map_key == KEY
        and (e.destination.x, e.destination.y) == LEVEL_SOUTH
    ]
    assert level_edges, "elevation-0 -> elevation-0 must stay walkable"
