"""Dynamic-flagged warps with a fixed game destination must stay in the map-transition graph.

FireRed writes the MAP_DYNAMIC sentinel (dest group/number 127) for a few fixed cave mouths
(for example the Mt Ember Exterior mouth that leads into the Ruby Path post-game cave).  The
navigation graph's transition overapprox only connected non-dynamic warps, so such an entrance
left the whole destination map invisible to router corridors (#488/#499) and the Ruby Path
district was unreachable.  This codifies the override resolution contract.

Invented map data only: no ROM tables, names or captured snapshots.  The shipped override
entry itself is exercised by name with invented ``MapState`` bodies.
"""

from pokegent.games.gen3.firered.maps.map_behaviors import MB
from pokegent.games.gen3.firered.maps.map_schema import (
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapState,
    PlayerPlacement,
    WarpInfo,
)
from pokegent.navigation.capabilities import CapabilityState
from pokegent.navigation.graph import _DYNAMIC_WARP_TARGETS, NavigationGraph, NavigationNode

# Invented map keys for the mechanism tests.
SOURCE = (90, 1)
DEST = (90, 2)
RUBY_PATH = (1, 103)  # real dest of the shipped Mt Ember override, invented body below.
MT_EMBER_EXTERIOR = (1, 97)  # real source of the shipped Mt Ember override, invented body.
# Real source/dest of the shipped Cerulean Cave override, invented bodies below.
CERULEAN_CITY = (3, 3)
CERULEAN_CAVE_1F = (1, 72)

# The shipped fixed-destination override (Mt Ember Exterior cave mouth -> Ruby Path B1F).
WARP_XY = (42, 39)
assert (MT_EMBER_EXTERIOR, WARP_XY) in {
    (key, xy) for key, rows in _DYNAMIC_WARP_TARGETS.items() for xy in rows
}
assert _DYNAMIC_WARP_TARGETS[MT_EMBER_EXTERIOR][WARP_XY] == RUBY_PATH
# The shipped Cerulean Cave override: Cerulean City cave mouth -> CeruleanCave_1F.
CERULEAN_CAVE_WARP_XY = (1, 12)
assert (CERULEAN_CITY, CERULEAN_CAVE_WARP_XY) in {
    (key, xy) for key, rows in _DYNAMIC_WARP_TARGETS.items() for xy in rows
}
assert _DYNAMIC_WARP_TARGETS[CERULEAN_CITY][CERULEAN_CAVE_WARP_XY] == CERULEAN_CAVE_1F


class _Provider:
    def behavior_info(self, behavior):
        from pokegent.games.gen3.firered.maps.map_behaviors import behavior_info

        return behavior_info(behavior)

    def blocks_side(self, behavior, direction):
        from pokegent.games.gen3.firered.maps.map_behaviors import blocks_side

        return blocks_side(behavior, direction)


def _identity(group, number):
    return MapIdentity(
        group=group,
        number=number,
        name="InventedMap",
        layout_id=1,
        region_section_id=0,
        map_type=0,
        map_type_name="underground",
        weather=0,
        cave=0,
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
        width=5,
        height=5,
        border_width=1,
        border_height=1,
        border=(0,),
        primary_tileset=0,
        secondary_tileset=0,
        layout_ptr=0,
    )


def _player():
    return PlayerPlacement(
        save_x=2,
        save_y=2,
        avatar_x=2,
        avatar_y=2,
        prev_x=2,
        prev_y=2,
        x=2,
        y=2,
        position_consistent=True,
        facing="S",
        elevation=0,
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
    )


def _state(warps, identity):
    blocks = [0x3FF] * (19 * 19)
    for y in range(5):
        for x in range(5):
            blocks[(y + 7) * 19 + x + 7] = 1
    return MapState(
        identity=_identity(*identity),
        layout=_layout(),
        grid=MapGrid(
            columns=19,
            rows=19,
            blocks=tuple(blocks),
            attributes=tuple({1: MB["MB_NORMAL"]}.items()),
        ),
        player=_player(),
        warps=tuple(warps),
    )


def _warp(index, x, y, *, dynamic, dest_warp=1, dest=(90, 2)):
    return WarpInfo(
        index=index,
        x=x,
        y=y,
        elevation=0,
        dest_group=dest[0],
        dest_number=dest[1],
        dest_name="InventedB1F",
        dest_warp_id=dest_warp,
        dynamic=dynamic,
        tile_behavior=MB["MB_CAVE"],
        tile_kind="cave",
        trigger="step",
        trigger_direction=None,
    )


def _cave_mouth_warp(dest, dynamic=True):
    """The one dynamic-flagged cave mouth on ``SOURCE`` at (1, 2)."""
    return _warp(1, 1, 2, dynamic=dynamic, dest=dest)


def _landing_warp():
    return _warp(1, 2, 1, dynamic=False, dest=(90, 2))


def _ruby_graph(dynamic_warp_targets=None):
    return NavigationGraph(
        {
            SOURCE: _state((_cave_mouth_warp(DEST),), SOURCE),
            DEST: _state((_landing_warp(),), DEST),
        },
        provider=_Provider(),
        dynamic_warp_targets=dynamic_warp_targets,
    )


def test_override_injects_the_dynamic_warp_into_the_overapprox():
    graph = _ruby_graph(dynamic_warp_targets={SOURCE: {(1, 2): DEST}})
    overapprox = graph._map_transition_overapprox()
    # RED: on unpatched code the override cannot be injected and the dynamic warp is dropped,
    # so DEST is absent from SOURCE's neighbours and router corridor search finds no route.
    assert DEST in overapprox[SOURCE]
    assert SOURCE in overapprox[DEST]
    assert graph.map_route(SOURCE, DEST) == (SOURCE, DEST)


def test_unoverridden_dynamic_warp_stays_dropped():
    # A dynamic warp with no fixed-destination override must stay out of the graph (safe).
    graph = _ruby_graph(dynamic_warp_targets={})
    overapprox = graph._map_transition_overapprox()
    assert DEST not in overapprox[SOURCE]


def test_warp_destination_resolves_an_overridden_dynamic_warp_landing():
    graph = _ruby_graph(dynamic_warp_targets={SOURCE: {(1, 2): DEST}})
    landing = graph.warp_destination(SOURCE, 1)
    assert landing is not None
    assert landing.map_key == DEST


def test_step_edge_crosses_the_fixed_dest_dynamic_warp():
    graph = _ruby_graph(dynamic_warp_targets={SOURCE: {(1, 2): DEST}})
    edge = graph._step_edge(
        graph.maps[SOURCE],
        NavigationNode(*SOURCE, 1, 3, 0),
        "N",
        CapabilityState(),
        live=None,
    )
    assert edge is not None and edge.kind == "warp"
    assert edge.destination.map_key == DEST


def test_shipped_mt_ember_override_connects_ruby_path():
    # Exercises the real shipped override (invented map bodies) end to end.
    graph = NavigationGraph(
        {
            MT_EMBER_EXTERIOR: _state(
                (_warp(0, WARP_XY[0], WARP_XY[1], dynamic=True, dest=RUBY_PATH),),
                MT_EMBER_EXTERIOR,
            ),
            RUBY_PATH: _state((_landing_warp(),), RUBY_PATH),
        },
        provider=_Provider(),
    )
    overapprox = graph._map_transition_overapprox()
    assert RUBY_PATH in overapprox[MT_EMBER_EXTERIOR]
    assert graph.map_route(MT_EMBER_EXTERIOR, RUBY_PATH) == (MT_EMBER_EXTERIOR, RUBY_PATH)


def test_shipped_cerulean_cave_override_connects_the_cave():
    # Exercises the real shipped Cerulean Cave override (invented map bodies) end to end:
    # the dynamic-flagged Cerulean City mouth must surface a reach into CeruleanCave_1F.
    graph = NavigationGraph(
        {
            CERULEAN_CITY: _state(
                (
                    _warp(
                        0,
                        CERULEAN_CAVE_WARP_XY[0],
                        CERULEAN_CAVE_WARP_XY[1],
                        dynamic=True,
                        dest=CERULEAN_CAVE_1F,
                    ),
                ),
                CERULEAN_CITY,
            ),
            CERULEAN_CAVE_1F: _state((_landing_warp(),), CERULEAN_CAVE_1F),
        },
        provider=_Provider(),
    )
    overapprox = graph._map_transition_overapprox()
    assert CERULEAN_CAVE_1F in overapprox[CERULEAN_CITY]
    assert graph.map_route(CERULEAN_CITY, CERULEAN_CAVE_1F) == (
        CERULEAN_CITY,
        CERULEAN_CAVE_1F,
    )
