"""Issue (live 2026-12-10): a Sevii reach objective gets routed to random Kanto towns.

A reach toward the Sevii ferry islands (e.g. SixIsland_DottedHole_1F) from Kanto was offered a
planner route / served fly step naming arbitrary Kanto towns (PalletTown, CeruleanCity), and at
Vermilion City the frame surfaced no southward route to the port/ferry. Root cause: the region
graph that ``serves_goal`` and ``RegionGraph.route`` rely on is built only from the ROM static
warp/connection/transition tables, and the Seagallop ferry (a script) is not among them, so Kanto
and the Sevii archipelago are two disconnected components. From Kanto there is then NO route to
any Sevii island and ``serves`` returns False for every candidate - including the correct port
approach - so the frame degenerates into arbitrary Kanto travel (surface the wrong-route ping-pong).

The ferry stops are stable game facts; the graph must bridge them so a Kanto reach to a Sevii
island is route-provable through the port and a Kanto-interior fly is provably not serving that
reach.
"""

from pokegent.navigation.regions import RegionGraph

# The stable Seagallop ferry stops, keyed by their ROM map key (pret map index).
KANTO_PORT = (3, 5)          # Vermilion City - the Kanto harbour the Seagallop boards at
ONE_ISLAND = (3, 12)
TWO_ISLAND = (3, 13)
THREE_ISLAND = (3, 14)
FOUR_ISLAND = (3, 15)
FIVE_ISLAND = (3, 16)
SIX_ISLAND = (3, 18)
SEVEN_ISLAND = (3, 17)
KANTO_INTERIOR_ORIGIN = (3, 3)     # Cerulean City
KANTO_INTERIOR_OTHER = (3, 0)      # Pallet Town - unrelated to the Sevii ferry
SEVII_TARGET = (1, 115)            # SixIsland_DottedHole_1F

STOP_MAPS = {
    KANTO_PORT, ONE_ISLAND, TWO_ISLAND, THREE_ISLAND, FOUR_ISLAND,
    FIVE_ISLAND, SIX_ISLAND, SEVEN_ISLAND, SEVII_TARGET,
}


def _graph():
    def blank(key):
        return {"grid": ["0000", "0000"], "connections": [], "warps": [], "trans": []}

    all_keys = (STOP_MAPS
                | {KANTO_INTERIOR_ORIGIN, KANTO_INTERIOR_OTHER})
    data = {"version": 1, "maps": {f"{k[0]}:{k[1]}": blank(k) for k in all_keys}}

    def connect(src, dst):
        data["maps"][f"{src[0]}:{src[1]}"]["connections"].append(
            {
                "dest": f"{dst[0]}:{dst[1]}",
                "direction": "S",
                "pairs": [{"from": 0, "to": 0}],
            }
        )

    # Kanto internal connectivity (note: there is deliberately NO Kanto<->Sevii edge here - the
    # ferry gap that must be bridged by the Seagallop ferry edges under test).
    connect(KANTO_INTERIOR_ORIGIN, KANTO_INTERIOR_OTHER)
    connect(KANTO_INTERIOR_ORIGIN, KANTO_PORT)
    # Sevii internal connectivity so the chain reaches the quest target.
    connect(SIX_ISLAND, SEVII_TARGET)
    return RegionGraph(data)


def test_kanto_reach_to_a_sevii_island_is_route_provable_through_the_port():
    """From Cerulean the region route to SixIsland_DottedHole_1F must exist once the graph knows
    the Seagallop ferry (today the ferry bridge is missing and ``route`` is None)."""
    graph = _graph()
    node = (KANTO_INTERIOR_ORIGIN[0], KANTO_INTERIOR_ORIGIN[1],
            graph.region_at(KANTO_INTERIOR_ORIGIN, 0, 0) or 0)
    assert graph.route(node, SEVII_TARGET) is not None


def test_sevii_reach_serves_the_port_approach_not_an_unrelated_kanto_town():
    """Facing a Sevii reach, walking/flying to the Vermilion port (which actually reaches the
    ferry) must be marked serving, while a Kanto-interior town (PalletTown) must NOT be."""
    graph = _graph()
    origin = (KANTO_INTERIOR_ORIGIN[0], KANTO_INTERIOR_ORIGIN[1],
              graph.region_at(KANTO_INTERIOR_ORIGIN, 0, 0) or 0)
    port = (KANTO_PORT[0], KANTO_PORT[1], graph.region_at(KANTO_PORT, 0, 0) or 0)
    unrelated = (KANTO_INTERIOR_OTHER[0], KANTO_INTERIOR_OTHER[1],
                 graph.region_at(KANTO_INTERIOR_OTHER, 0, 0) or 0)
    # the route to the Sevii target is now provable, so the serving comparison has meaning
    assert graph.route(origin, SEVII_TARGET) is not None
    assert graph.serves(origin, unrelated, SEVII_TARGET) is False
    assert graph.serves(origin, port, SEVII_TARGET) is True
