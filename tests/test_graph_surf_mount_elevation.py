"""_step_edge must not emit a surf mount from a non-LAND_ELEVATION standing tile.

Cerulean Cave 1F (1:72) row 8: the standing tile (34,8) is elevation 4 and its north
neighbour (34,7) is MB_OCEAN_WATER at elevation 1.  start_surf refuses that mount
with not_standing_on_land (map_surf.py: standing elevation must be exactly
LAND_ELEVATION == 3 and the player must stand on land), and the engine answers the
step with elevation every time (BLOCKED-STEP x3, dev-queue 462).  _step_edge
bypasses the elevation mismatch whenever the destination is surfable and the party has
Surf, so the planner emits a surf edge the executor cannot run and re-routes the
player into the blocked step.

Invented maps only (no ROM): a cave where (15,15) is elevation-4 land and (15,14) is
elevation-1 ocean water, plus the elevation-3 control map where the mount is legal.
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
from pokegent.navigation.graph import NavigationGraph
from pokegent.navigation.models import CapabilityState

KEY = (1, 72)
STAND = (15, 15)
WATER_NORTH = (15, 14)

_E4 = 4 << 12
_E3 = 3 << 12
_WATER_E1 = 1 | (1 << 12)
_ATTRS = {0: MB["MB_NORMAL"], 1: MB["MB_OCEAN_WATER"]}

CAP_SURF = CapabilityState(capabilities=frozenset({"surf"}))


def _identity():
    return MapIdentity(
        group=KEY[0],
        number=KEY[1],
        name="CeruleanCave1FSurfLedge",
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


def _layout():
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


def _state(*, stand_block):
    blocks = [0x3FF] * (40 * 40)
    blocks[(STAND[1] + 7) * 40 + STAND[0] + 7] = stand_block
    blocks[(WATER_NORTH[1] + 7) * 40 + WATER_NORTH[0] + 7] = _WATER_E1
    grid = MapGrid(
        columns=40, rows=40, blocks=tuple(blocks), attributes=tuple(_ATTRS.items())
    )
    return MapState(
        identity=_identity(),
        layout=_layout(),
        grid=grid,
        player=PlayerPlacement(
            save_x=STAND[0],
            save_y=STAND[1],
            avatar_x=STAND[0],
            avatar_y=STAND[1],
            prev_x=STAND[0],
            prev_y=STAND[1],
            x=STAND[0],
            y=STAND[1],
            position_consistent=True,
            facing="N",
            elevation=stand_block >> 12,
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
    )


class _Provider:
    def behavior_info(self, behavior):
        return behavior_info(behavior)

    def blocks_side(self, behavior, direction):
        return blocks_side(behavior, direction)

    def puzzles(self, **_kwargs):
        return {}


def _north_edges(*, stand_block):
    graph = NavigationGraph({KEY: _state(stand_block=stand_block)}, provider=_Provider())
    edges = graph.edges_from(graph.node(KEY, STAND[0], STAND[1]), CAP_SURF)
    return [e for e in edges if (e.destination.x, e.destination.y) == WATER_NORTH]


def test_elevation_4_land_gets_no_surf_edge_onto_elevation_1_water():
    edges = _north_edges(stand_block=_E4)
    assert not edges, (
        "start_surf refuses a mount from standing elevation 4 (not_standing_on_land), "
        "so the graph must not emit the surf edge the engine blocks"
    )


def test_elevation_3_land_still_gets_the_surf_mount_edge():
    edges = _north_edges(stand_block=_E3)
    assert edges, (
        "from standing elevation 3 the surf mount onto elevation-1 water is legal "
        "and the graph must keep emitting it"
    )
    assert [e.kind for e in edges] == ["surf"]


def test_water_without_surf_stays_a_way_that_names_what_is_missing():
    """Dropping the edge sent "reach Cinnabar Island" to another island's warehouse."""
    graph = NavigationGraph({KEY: _state(stand_block=_E3)}, provider=_Provider())
    node = graph.node(KEY, *STAND)
    assert not [e for e in graph.edges_from(node, CapabilityState()) if e.kind == "surf"]
    (edge,) = [e for e in graph.edges_from(node, CapabilityState(), include_unmet=True)
               if e.kind == "surf"]
    assert [(need.key, need.met) for need in edge.requirements] == [("surf", False)]
