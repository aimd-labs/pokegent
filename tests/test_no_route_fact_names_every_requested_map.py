"""RED (closed #686): a no-route wild fact must name every requested map.

When none of the requested encounter maps is reachable, the adapter picks ``min(map_keys)``
(map-key order -- not a preference) and builds the plan around it.  The fact named only that
one map, so every other requested map disappeared from the frame and the single named blocker
read as the blocker of the whole set.  Nothing about the search is wrong here: only the one
candidate is decision-searched.  The fact has to say both things instead of implying the set
was searched and every map is blocked for the same reason.

Harness: the existing synthetic Mt Moon graph in ``test_wild_match_decision_fallback`` (no ROM,
no save, no capture data).
"""

from dataclasses import replace

from test_wild_match_decision_fallback import (
    _FakeGraph,
    _snapshot,
    _wild_resolved,
)

from pokegent.goals.validate import ResolvedTarget
from pokegent.navigation.adapter import NavigationAdapter


def test_the_no_route_fact_names_every_requested_map():
    names = {
        (1, 59): "MtMoon_B2F",
        (1, 60): "MtMoon_B1F",
        (1, 61): "RockTunnel_B1F",
    }
    graph = _FakeGraph((), names=names)  # no edges at all: nothing is reachable
    resolved = replace(
        _wild_resolved(), navigation_map_keys=frozenset({(1, 60), (1, 61)})
    )

    plan = NavigationAdapter(graph).plan(_snapshot(), resolved)

    assert plan is not None
    assert plan.cost is None
    fact = plan.blocked_route_fact or ""
    assert "MtMoon_B1F" in fact
    assert "RockTunnel_B1F" in fact
    # The fact says which candidate the blocker belongs to, so it cannot be read as the
    # blocker of every requested map.
    assert "lowest-key" in fact


def test_a_single_requested_map_keeps_the_short_fact():
    """Narrowness control: the one-map wording stays as the operators already read it."""
    names = {(1, 59): "MtMoon_B2F", (1, 61): "RockTunnel_B1F"}
    graph = _FakeGraph((), names=names)
    resolved = replace(
        _wild_resolved(), navigation_map_keys=frozenset({(1, 61)})
    )

    plan = NavigationAdapter(graph).plan(_snapshot(), resolved)

    assert plan is not None
    assert plan.blocked_route_fact == (
        "no reachable ROM wild encounter map for the target; candidate map: RockTunnel_B1F"
    )


def test_the_person_an_objective_ends_at_wins_over_the_maps():
    """On the shop floor the way leads to the clerk, not to "you are on the right map"."""
    resolved = replace(
        _wild_resolved(), navigation_map_keys=frozenset({(1, 59), (1, 61)}),
        navigation_target=ResolvedTarget(1, 59, "MtMoon_B2F", npc=3))  # fmt: skip

    plan = NavigationAdapter(_FakeGraph((), names={(1, 59): "MtMoon_B2F"})).plan(
        _snapshot(), resolved)

    assert (plan.target.map_key, plan.target.local_id) == ((1, 59), 3)
