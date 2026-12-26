"""A land-to-water step is a Surf MOUNT, so it obeys start_surf's water allowlist (#953).

Seafoam Islands B3F, player at (28,16) in region 4: the tile graph emitted surf edges onto
MB_FAST_WATER (25,11)/(28,11) and would emit forced/current entries the executor refuses
(start_surf: current_too_fast / not_surfable).  The planner then re-picked a Surf option the
engine answered field_move_refused, and the player looped for 24+ decisions.

Only invented map data here: the real-GeoAR check lives in the triage comment for #953.
"""

from __future__ import annotations

from pokegent.games.gen3.firered.maps.map_behaviors import MB, behavior_info, blocks_side
from pokegent.games.gen3.firered.maps.map_schema import (
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapState,
)
from pokegent.navigation.graph import NavigationGraph
from pokegent.navigation.models import CapabilityState

KEY = (1, 86)
STAND = (15, 15)
NORTH = (15, 14)

_E3 = 3 << 12
_WATER_E1 = 1 | (1 << 12)
_CAP_SURF = CapabilityState(capabilities=frozenset({"surf"}))


class _Provider:
    def behavior_info(self, behavior):
        return behavior_info(behavior)

    def blocks_side(self, behavior, direction):
        return blocks_side(behavior, direction)

    def puzzles(self, **_kwargs):
        return {}


def _identity():
    return MapIdentity(
        group=KEY[0],
        number=KEY[1],
        name="SeafoamB3FSurfStartContract",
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
        width=32,
        height=32,
        border_width=1,
        border_height=1,
        border=(0,),
        primary_tileset=0,
        secondary_tileset=0,
        layout_ptr=0,
    )


def _state(water_behavior: int):
    blocks = [0x3FF] * (32 * 32)
    blocks[(STAND[1] + 7) * 32 + STAND[0] + 7] = _E3
    blocks[(NORTH[1] + 7) * 32 + NORTH[0] + 7] = _WATER_E1
    grid = MapGrid(
        columns=32,
        rows=32,
        blocks=tuple(blocks),
        attributes=((0, MB["MB_NORMAL"]), (1, water_behavior)),
    )
    return MapState(identity=_identity(), layout=_layout(), grid=grid)


def _north_edges(water_behavior: int):
    state = _state(water_behavior)
    graph = NavigationGraph({KEY: state}, provider=_Provider())
    return graph.edges_from(graph.node(KEY, *STAND), _CAP_SURF)


def test_ocean_water_keeps_the_surf_mount_edge():
    edges = _north_edges(MB["MB_OCEAN_WATER"])
    assert [e.kind for e in edges] == ["surf"]


def test_fast_water_gets_no_surf_edge():
    # start_surf answers current_too_fast ("The current is much too fast!"), so the graph
    # must not offer a mount the executor refuses.
    assert not _north_edges(MB["MB_FAST_WATER"])


def test_directional_current_gets_no_land_mount_edge():
    assert not _north_edges(MB["MB_EASTWARD_CURRENT"])


def test_real_geoart_rule_agrees():
    from pokegent.games.gen3.firered.maps.map_surf import start_surf_at

    ocean = start_surf_at(_state(MB["MB_OCEAN_WATER"]), STAND, "N", elevation=3)
    assert ocean.ok
    fast = start_surf_at(_state(MB["MB_FAST_WATER"]), STAND, "N", elevation=3)
    assert (fast.ok, fast.reason) == (False, "current_too_fast")
    current = start_surf_at(_state(MB["MB_EASTWARD_CURRENT"]), STAND, "N", elevation=3)
    assert (current.ok, current.reason) == (False, "not_surfable")
