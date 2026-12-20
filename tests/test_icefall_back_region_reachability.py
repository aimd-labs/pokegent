"""Icefall Cave Back reachability: a one-way ledge must be enterable in route search.

Root cause (incidents/ICECAVE_BACK_ROUTE_DIAG.md, confirmed): Icefall 1F (1:111) region 2
holds the Back warp (index 5 at tile (3,6)) -> 1:113. Region 2 links to the rest of 1F
(region 1) only through a ONE-WAY LEDGE DROP (regiongen writes a single directed ledge trans
2 -> 1). The static region graph therefore lists no edge that enters region 2, so the region
holding the Back warp is excluded from the reachable set and the route 1F -> Back truncates
with no edge served. A ledge physically CAN be descended onto, so the drop must count as
enterable-in-search: the reverse (1 -> 2) direction must be routable so the Back warp is served.
"""

from pokegent.navigation.regions import RegionGraph


def _icefall_graph() -> RegionGraph:
    """Static region structure exactly mirroring the Icefall Cave 1F <-> Back data.

    Mirrors the ROM-cache regions for 1:111 / 1:113: only the ledge trans (region 2 -> 1,
    one-way) connects the elevated Back-warp region to the rest of 1F, and the warp out of
    region 2 is the only edge into 1:113.
    """
    return RegionGraph(
        {
            "maps": {
                # 1F: region 1 is the main floor; region 2 is the elevated icy pool holding
                # the Back warp. The ONLY link between them is the one-way ledge drop 2->1
                # (no 1->2 ascent edge is recorded by regiongen).
                "1:111": {
                    "trans": [
                        {"from": 2, "to": 1, "kind": "ledge", "needs": [], "cost": 1},
                    ],
                    "warps": [
                        # index 5 at (3,6) region 2 -> Icefall Cave Back (1:113), landing region 13.
                        {
                            "index": 5,
                            "region": 2,
                            "dest": "1:113",
                            "dest_warp": 0,
                            "x": 3,
                            "y": 6,
                            "dynamic": False,
                            "exit": True,
                        },
                    ],
                },
                # Back: landing region 13 on the far bank; connected back to 1F by the matching
                # warp (index 0 -> 1:111, dest warp 5 lands in region 2).
                "1:113": {
                    "warps": [
                        {
                            "index": 0,
                            "region": 13,
                            "dest": "1:111",
                            "dest_warp": 5,
                            "x": 12,
                            "y": 23,
                            "dynamic": False,
                            "exit": True,
                        },
                    ],
                },
            }
        }
    )


def test_icefall_1f_to_back_route_is_served_despite_one_way_ledge() -> None:
    graph = _icefall_graph()

    # A route out of the elevated region itself is trivially served (it already holds the warp).
    assert graph.route((1, 111, 2), (1, 113)) is not None

    # The regression: from the reachable main floor (region 1) the one-way ledge must still be
    # ENTERABLE for route search, so the region holding the Back warp (region 2) is reachable and
    # 1F -> Back is served. The planner must not drop region 2 purely because re-ascending the
    # ledge is impossible.
    route = graph.route((1, 111, 1), (1, 113))
    assert route is not None
    assert (1, 111, 2) in route.nodes  # the elevated Back-warp region was entered.
    assert route.first == (1, 111, 2)
