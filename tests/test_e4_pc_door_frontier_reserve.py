"""Issue live-0642 (frontier truncation drops the door step-warp): RED reproduction.

The avatar is in Indigo Plateau Pokemon Center 1F tile (9,9), objective
``reach PokemonLeague_LoreleisRoom``.  The Lorelei door is a cross-map reach:
walking north-west ~8 tiles to the door then step-warping into the target map.

planner.plan() reserve-caps the AVAILABLE search for ANY cross-map target to
``remaining - reserve`` (a ~1/15 reserve kept for the corridor-frontier fallback).
When the available world on the current map is large (nurse, mart, PCs, other
doors), that capped budget can run out BEFORE the short walk onto the step-warp
door, so the available search returns route=None and the frame reports
``available route search truncated to keep the frontier reserve`` with NO walk
tiles and NO step-warp.  The player cannot start the Elite Four.

The reserve exists to protect the corridor-frontier fallback for a CLOSED gate
(#488/#489).  When the objective is an OPEN step-warp door reachable by a short
available walk, there is no gate to protect: the available search must be allowed
enough budget to walk onto the door and take the step-warp.  This asserts the
cross-map reserve must NOT drop that last-mile walk+step-warp.
"""

from types import SimpleNamespace

from test_planner_fossil_step import _FakeGraph

from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.adapter import NavigationAdapter
from pokegent.navigation.models import NavigationEdge, NavigationNode

# Indigo Plateau Pokemon Center 1F = map (3, 0); LoreleisRoom = (1, 75).
PC_START = NavigationNode(3, 0, 9, 9)  # the player's tile
LORELIE = NavigationNode(1, 75, 2, 0)  # target map
CORRIDOR_N = 60
DECOY_MAP = (3, 40)  # off-corridor: the frontier fallback must skip it (#488-style)


def _resolved() -> ResolvedObjective:
    return ResolvedObjective(
        objective=Objective(
            objective_id="reach_lorelei",
            revision=1,
            kind="reach",
            target=Target(map="PokemonLeague_LoreleisRoom"),
        ),
        target=ResolvedTarget(group=1, number=75, map_name="PokemonLeague_LoreleisRoom"),
        probes=(),
    )


def _snapshot(*, x=9, y=9):
    player = SimpleNamespace(
        avatar_x=x, avatar_y=y, facing="N", surfing=False, biking=True, badges=(6, 7, 8)
    )
    state = SimpleNamespace(
        identity=SimpleNamespace(group=3, number=0, name="IndigoPlateau_PokemonCenter_1F"),
        player=player,
        objects=(),
        strength_active=False,
    )
    return SimpleNamespace(
        map=state,
        player=player,
        party=(),
        bag=(),
        flags=SimpleNamespace(set_ids=()),
        vars=SimpleNamespace(nonzero=()),
        ui=None,
        dynamic_warp=None,
        usable=True,
    )


def _graph(*, corridor_n: int = CORRIDOR_N, decoy_size: int = 400):
    # a straight north corridor of C walk-tiles from the player to the door approach,
    # a short east step onto the door tile, then the step-warp to LoreleisRoom.
    edges = []
    prev = PC_START
    last = PC_START
    for i in range(corridor_n):
        nxt = NavigationNode(3, 0, 9, 9 - (i + 1))
        edges.append(NavigationEdge(f"walk:{i:03d}", prev, nxt, "walk", 1))
        prev = nxt
        last = nxt
    door_tile = NavigationNode(3, 0, 8, last.y)
    edges.append(NavigationEdge("walk:door", last, door_tile, "walk", 1))
    edges.append(NavigationEdge("door:13:0:1", door_tile, LORELIE, "warp", 2))
    # A large AVAILABLE decoy region OFF the corridor (nurse/mart/PCs/other doors): it drains
    # the available search's budget before it walks north to the door, but the corridor-frontier
    # fallback ignores off-corridor maps (as in #488) so the discriminator stays cheap.
    region = [NavigationNode(*DECOY_MAP, 1, i) for i in range(3, 3 + decoy_size)]
    edges.append(NavigationEdge("decoy:70", PC_START, region[0], "warp", 1))
    edges += [
        NavigationEdge(f"step:{i}", region[i], region[i + 1], "walk", 1)
        for i in range(len(region) - 1)
    ]
    return _FakeGraph(
        edges,
        names={(3, 0): "IndigoPlateau_PokemonCenter_1F", (1, 75): "PokemonLeague_LoreleisRoom"},
    )


def test_cross_map_step_warp_door_emits_walk_and_warp_not_a_truncation_fact():
    """RED: a cross-map step-warp door must NOT be lost to the frontier reserve.

    The corridor-first edge is an OPEN door that the available search can walk to and
    step-warp through; the ~1/15 reserve must not truncate that last-mile walk.
    """
    adapter = NavigationAdapter(_graph())
    plan = adapter.plan(_snapshot(), _resolved(), objective_budget=BUDGET)

    assert plan is not None
    assert plan.route, plan.blocked_route_fact
    keys = [edge.stable_key for edge in plan.route]
    assert keys[-1] == "door:13:0:1", (keys, plan.blocked_route_fact)
    assert any(k.startswith("walk:") for k in keys), (keys, plan.blocked_route_fact)
    assert "truncated" not in (plan.blocked_route_fact or "")


BUDGET = CORRIDOR_N * 2 + 10  # 130: the ~1/15 reserve (8) drops available_limit to 122, leaving
# the available search short of the cn=60 door (125 expansions); the full 130 reaches it.
