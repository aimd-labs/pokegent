"""Two switches of one door: the script draws the half open door first and the open one over it."""

from types import SimpleNamespace

from pokegent.games.gen3.firered.maps import map_constants as K
from pokegent.games.gen3.firered.rom.script_effects import Effect
from pokegent.navigation.capabilities import CapabilityState
from pokegent.navigation.graph import NavigationGraph

HERE, FIRST, BOTH = (1, 0), 0x01, 0x264


def door(source, flag, collision):
    return (flag,), Effect("setmetatile", source, (), (
        ("x", 0), ("y", 0), ("metatile", 7), ("collision", collision)))  # fmt: skip


def drawn(rows, *flags):
    graph = object.__new__(NavigationGraph)
    base = SimpleNamespace(in_grid=lambda *_: True, raw_block=lambda *_: (
        1 << K.MAPGRID_COLLISION_SHIFT))  # fmt: skip
    graph.maps, graph._on_load_metatiles = {HERE: base}, {HERE: rows}
    graph.state = lambda _key, _live=None: base
    graph._apply_setmetatiles = lambda _state, changes: changes[0, 0][1]
    return graph._state_for(HERE, CapabilityState(flags=frozenset(flags), flags_known=True))


def test_with_both_switches_found_the_door_is_open():
    rows = (door(100, FIRST, 1), door(200, BOTH, 0))
    assert [drawn(rows, *flags) for flags in ((), (FIRST,), (BOTH,), (FIRST, BOTH))] == [1, 1, 0, 0]


def test_the_order_of_the_script_counts_not_the_number_of_the_flag():
    assert drawn((door(200, FIRST, 1), door(100, BOTH, 0)), FIRST, BOTH) == 1
