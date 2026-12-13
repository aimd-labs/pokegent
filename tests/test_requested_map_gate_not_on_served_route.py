"""RED (closed #686): a gated *alternate* map must not become a requirement of the served route.

``plan_to_maps`` serves the nearest reachable requested map and then probes the others for a
missing-capability gate.  That probe used to append the alternate's requirement to the served
plan's ``unmet``, so a plan with a real cost and a real route reported ``reachable is False``
and every downstream consumer (``blocked_route``, ``route_needs``, ``blocked: needs ...``)
described the route the player is actually taking as blocked on Surf.  The gate is still worth
naming -- the review asks for that -- but it belongs in the fact about the *other* map, not in
the served route's requirements.

The no-route half of the same review (the fallback naming only ``min(map_keys)``) sits on
``main`` too and is fixed there, not here.

Harness: the existing synthetic RockTunnel/CeruleanCave graph in
``test_wild_capability_gate_surface`` (no ROM, no save, no capture data).
"""

from test_wild_capability_gate_surface import (
    CAVE_KEY,
    ROCK_TUNNEL_KEY,
    START,
    SURF_LABEL,
    _GateGraph,
)

from pokegent.navigation.models import CapabilityState
from pokegent.navigation.planner import NavigationPlanner


def _served_plan():
    planner = NavigationPlanner(_GateGraph())
    plan = planner.plan_to_maps(
        START,
        frozenset({ROCK_TUNNEL_KEY, CAVE_KEY}),
        CapabilityState(),  # the party has no Surf.
    )
    assert plan is not None
    return plan


def test_the_served_route_does_not_inherit_the_gated_maps_requirement():
    plan = _served_plan()

    # The served map is the reachable one and it really is a route...
    assert plan.target.map_key == ROCK_TUNNEL_KEY
    assert plan.cost is not None
    assert plan.route
    # ...so nothing it needs is missing: the Surf gate belongs to the cave, not to this route.
    assert plan.unmet == ()
    assert plan.reachable is True


def test_the_gated_map_is_still_named_in_the_fact():
    """Narrowness control: dropping the requirement must not drop the advisory."""
    plan = _served_plan()
    fact = plan.blocked_route_fact or ""
    assert "surf" in fact.lower()
    assert "CeruleanCave_1F" in fact
    assert SURF_LABEL not in plan.unmet
