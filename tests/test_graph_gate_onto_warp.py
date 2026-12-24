"""A scripted gate whose far side is a warp tile ends where that warp leads.

Route 22's north entrance: the guard's trigger tile lies right before the door to Route 23. Nobody
ever stands on the door tile, so an edge that ended there cut Victory Road off. Invented maps only.
"""

from pokegent.games.gen3.firered.maps.map_behaviors import MB
from pokegent.games.gen3.firered.maps.map_schema import WarpInfo
from pokegent.games.gen3.firered.maps.obstacles import script_gate
from pokegent.navigation.graph import NavigationGraph
from pokegent.navigation.models import CapabilityState
from tests.test_graph_surf_mount_elevation import KEY, STAND, _Provider, _state

BEYOND = (3, 9)
OPEN = CapabilityState(flags=frozenset({0x820}))


def _warp(x, y, dest):
    return WarpInfo(index=0, x=x, y=y, elevation=0, dest_group=dest[0], dest_number=dest[1],
                    dest_name=None, dest_warp_id=0, dynamic=False,
                    tile_behavior=MB["MB_NORMAL"], tile_kind=None, trigger="step",
                    trigger_direction=None)


def _graph():
    x, y = STAND
    here = _state(stand_block=3 << 12)
    blocks = list(here.grid.blocks)
    for row in (y - 1, y - 2):
        blocks[(row + 7) * 40 + x + 7] = 3 << 12
    here = here.model_copy(update={
        "grid": here.grid.model_copy(update={"blocks": tuple(blocks)}),
        "warps": (_warp(x, y - 2, BEYOND),),
    })
    there = _state(stand_block=3 << 12)
    there = there.model_copy(update={
        "identity": there.identity.model_copy(update={"group": 3, "number": 9}),
        "warps": (_warp(x, y, KEY),),
    })
    graph = NavigationGraph({KEY: here, BEYOND: there}, provider=_Provider())
    gate = script_gate(x=x, y=y - 1, requirement_key="flag:2080", name="the guard")
    graph._script_obstacles = {KEY: (gate,)}
    return graph


def _north(capabilities):
    graph = _graph()
    return [edge for edge in graph.edges_from(graph.node(KEY, *STAND), capabilities,
                                              include_unmet=True)
            if edge.direction == "N"]


def test_a_gate_before_a_door_leads_through_the_door():
    (closed,) = _north(CapabilityState())
    assert closed.kind == "gate" and closed.destination.map_key == BEYOND
    assert [need.met for need in closed.requirements] == [False]
    (opened,) = _north(OPEN)
    assert opened.kind == "warp" and opened.destination.map_key == BEYOND
