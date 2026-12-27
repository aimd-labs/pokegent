"""Seafoam B4F layout swap (#1014): a flag-guarded ``setmaplayoutindex`` picks another layout.

The graph reads the header layout only; the ROM script (ON_TRANSITION) swaps Seafoam B4F to
its current-stopped layout once FLAG_STOPPED_SEAFOAM_B4F_CURRENT is set.  Without that swap
the Articuno island is a sealed component (only reachable through the calm-water layout).
"""

from types import SimpleNamespace as NS

from pokegent.games.gen3.firered.maps.map_schema import (
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapState,
)
from pokegent.navigation.graph import NavigationGraph
from pokegent.navigation.models import CapabilityState

KEY = (1, 87)
FLAG = 723
LAYOUT = 279
WIDTH = HEIGHT = 5
COLUMNS = WIDTH + 2 * 2


def _state(layout_id, *, blocked=()):
    identity = MapIdentity(
        group=KEY[0],
        number=KEY[1],
        name="InventedSwapMap",
        layout_id=layout_id,
        region_section_id=0,
        map_type=0,
        map_type_name="cave",
        weather=0,
        cave=0,
        floor_num=0,
        battle_type=0,
        music=0,
        biking_allowed=False,
        allow_escaping=False,
        allow_running=True,
        identity_verified=True,
    )
    layout = MapLayoutInfo(
        width=WIDTH,
        height=HEIGHT,
        border_width=1,
        border_height=1,
        border=(0,),
        primary_tileset=0,
        secondary_tileset=0,
        layout_ptr=0,
    )
    blocks = [0] * (COLUMNS * COLUMNS)
    for x, y in blocked:
        blocks[(y + 2) * COLUMNS + x + 2] = 0x0003
    return MapState(
        identity=identity,
        layout=layout,
        grid=MapGrid(
            columns=COLUMNS, rows=COLUMNS, blocks=tuple(blocks), attributes=((0, 0),)
        ),
        objects=(),
    )


class _LayoutProvider:
    def __init__(self, swapped):
        self._swapped = swapped
        self.asked = []

    def read_static_layout(self, rom, profile, group, number, layout_id):
        self.asked.append((group, number, layout_id))
        return NS(usable=True, state=self._swapped)


def _graph(swapped=None):
    base = _state(1)
    graph = NavigationGraph.__new__(NavigationGraph)
    graph.provider = _LayoutProvider(swapped if swapped is not None else _state(LAYOUT))
    graph.rom = b""
    graph._profile = object()
    graph.maps = {KEY: base}
    graph._on_load_metatiles = {}
    graph._on_load_layouts = {KEY: (((FLAG,), LAYOUT),)}
    return graph, base


def test_the_swapped_layout_is_used_when_its_flag_is_set():
    graph, base = _graph()
    plain = graph._state_for(KEY, CapabilityState(flags=frozenset()))
    assert plain.identity.layout_id == 1
    swapped = graph._state_for(KEY, CapabilityState(flags=frozenset({FLAG})))
    assert swapped.identity.layout_id == LAYOUT
    # The alternate layout is read once and reused.
    graph._state_for(KEY, CapabilityState(flags=frozenset({FLAG})))
    assert graph.provider.asked == [(KEY[0], KEY[1], LAYOUT)]


def test_an_unreadable_swapped_layout_keeps_the_header_layout():
    graph, _base = _graph()
    graph.provider = _LayoutProvider(None)
    graph.provider.read_static_layout = (  # type: ignore[method-assign]
        lambda *_a: NS(usable=False, state=None)
    )
    out = graph._state_for(KEY, CapabilityState(flags=frozenset({FLAG})))
    assert out.identity.layout_id == 1


def test_unknown_flag_state_keeps_the_header_layout():
    graph, base = _graph()
    unknown = CapabilityState(flags=frozenset({FLAG}), flags_known=False)
    assert graph._state_for(KEY, unknown) is base
