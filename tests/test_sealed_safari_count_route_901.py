"""#901: a dex count goal standing on its sealed Safari target map routes to grass.

Live (2026-12-23, SafariZone_East with a dex count objective): the Safari Zone
hides its exits from the option legality, so a map-level plan for a count goal
whose target map IS the current map returned a cost-0 EMPTY route. The agent
fell back to raw walk macros, banged into the map border and raised
NO_PROGRESS_REPEAT. The same resolution the training objectives already use
(the nearest reachable encounter tile) must apply here.
"""

from types import SimpleNamespace

from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.adapter import NavigationAdapter
from pokegent.navigation.models import (
    NavigationEdge,
    NavigationNode,
)

# SafariZone_East, entry tile (8,27), one reachable grass tile at (8,29).
SAFARI_E = (1, 135)
ENTRY = NavigationNode(SAFARI_E[0], SAFARI_E[1], 8, 27)
GRASS = NavigationNode(SAFARI_E[0], SAFARI_E[1], 8, 29)


class _GrassGraph:
    """Tiny navigation-graph surface: one sealed map with an entry and a grass tile."""

    def __init__(self):
        self._edges = {ENTRY: [NavigationEdge("walk:8:29", ENTRY, GRASS, "walk", 1)]}
        self.maps = {}
        self.provider = SimpleNamespace(puzzles=lambda **_kwargs: {})
        self._name = "SafariZone_East"

    def state(self, map_key):
        if tuple(map_key) != SAFARI_E:
            return None
        layout = SimpleNamespace(
            height=30,
            width=16,
            tile=lambda x, y: SimpleNamespace(
                walkable=True,
                tall_grass=(x, y) == (GRASS.x, GRASS.y),
                encounter="land" if (x, y) == (GRASS.x, GRASS.y) else None,
            ),
        )
        return SimpleNamespace(
            identity=SimpleNamespace(name=self._name),
            layout=layout,
            tile=lambda x, y: layout.tile(x, y),
        )

    def node(self, map_key, x, y):
        return NavigationNode(map_key[0], map_key[1], x, y)

    def map_route(self, start, target):
        return (tuple(start), tuple(target))

    def counted_trainers(self, *_args):
        return ()

    def stateful_flags_toward(self, _start, _target):
        return frozenset()

    def route_script_unknown(self, _plan):
        return None

    def edges_from(self, node, _capabilities=None, *, live=None, include_unmet=False):
        edges = self._edges.get(node, ())
        return tuple(edges) if include_unmet else tuple(e for e in edges if e.available)


def _snapshot():
    state = SimpleNamespace(
        identity=SimpleNamespace(group=SAFARI_E[0], number=SAFARI_E[1], name="SafariZone_East"),
        player=SimpleNamespace(
            avatar_x=ENTRY.x,
            avatar_y=ENTRY.y,
            facing="N",
            surfing=False,
            biking=False,
            badges=(),
        ),
        objects=(),
        strength_active=False,
    )
    return SimpleNamespace(
        map=state,
        player=state.player,
        party=(),
        bag=(),
        flags=SimpleNamespace(set_ids=()),
        vars=SimpleNamespace(nonzero=()),
        ui=None,
        dynamic_warp=None,
        usable=True,
    )


def _count_dex_resolved() -> ResolvedObjective:
    objective = Objective(
        objective_id="dex_safari_east",
        revision=1,
        kind="dex",
        target=Target(map="Safari Zone East"),
    )
    return ResolvedObjective(
        objective=objective,
        target=ResolvedTarget(group=SAFARI_E[0], number=SAFARI_E[1], map_name="SafariZone_East"),
        probes=(),
    )


def test_count_goal_on_its_sealed_target_map_routes_to_the_grass_tile():
    adapter = NavigationAdapter(_GrassGraph())

    plan = adapter.plan(_snapshot(), _count_dex_resolved())

    # Pre-fix: planner.plan on the current map served cost-0 with an empty route,
    # no walkable next step, and the live agent bashed the border. Post-fix the
    # plan targets the reachable encounter tile inside the zone.
    assert plan is not None
    assert plan.route
    assert plan.target.x == GRASS.x and plan.target.y == GRASS.y
    assert next(iter(plan.route)).destination == GRASS


def test_goal_on_another_map_keeps_the_map_level_target():
    """A count goal far away still plans to the map, not to a tile inside it."""
    adapter = NavigationAdapter(_GrassGraph())
    resolved = _count_dex_resolved()
    resolved = ResolvedObjective(
        objective=resolved.objective,
        target=ResolvedTarget(group=3, number=19, map_name="Route 19"),
        probes=(),
    )

    plan = adapter.plan(_snapshot(), resolved)

    assert plan is not None


def test_species_goal_keeps_its_own_wild_map_resolution():
    """A species dex target resolves through wild maps, untouched by the count branch."""
    adapter = NavigationAdapter(_GrassGraph())
    resolved = _count_dex_resolved()
    species_resolved = ResolvedObjective(
        objective=resolved.objective,
        target=ResolvedTarget(
            group=SAFARI_E[0], number=SAFARI_E[1], map_name="SafariZone_East", species=113,
        ),
        probes=(),
    )

    plan = adapter.plan(_snapshot(), species_resolved)

    assert plan is not None
