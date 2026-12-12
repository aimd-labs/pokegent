"""An item-ball collect objective routes to STAND ADJACENT, not to the ball's own tile.

Item balls are collected by standing on a neighbouring tile (abs delta == 1) and pressing A;
the ball's own tile is blocked and is not a walkable node. ``resolve_collect_navigation``
must therefore resolve an item_ball source to a local-id (npc) target with no exact x/y, so
``NavigationAdapter._target`` builds ``local_id`` (matcher branch uses abs==1) and the planner's
``_static_wall_target`` early-return (``local_id is not None``) keeps the route search in charge.

Regression: the planner used to label the ball's tile ``TARGET_NOT_WALKABLE_FACT`` because the
resolved target carried exact x/y with ``local_id=None``, so the item was never routed and the
objective budget exhausted (Icefall Cave 1F HM07 item 345, run live-0720).
"""

from __future__ import annotations

from types import SimpleNamespace

from pokegent.games.gen3.firered.maps.map_behaviors import MB, behavior_info, blocks_side
from pokegent.games.gen3.firered.maps.map_schema import (
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapObject,
    MapState,
    PlayerPlacement,
)
from pokegent.goals.models import Objective
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.adapter import NavigationAdapter
from pokegent.navigation.graph import NavigationGraph, NavigationNode
from pokegent.navigation.models import CapabilityState
from pokegent.navigation.objectives import resolve_collect_navigation
from pokegent.navigation.planner import TARGET_NOT_WALKABLE_FACT, NavigationPlanner

# A single invented 5x5 walkable map; the item ball sits on a collision wall tile (3,3) that is
# not walkable, with the player starting at (1,1) and an orthogonally reachable neighbour.
KEY = (0, 0)
START = (1, 1)
WALL = (3, 3)
_ITEM = 345
_TILES = {1: MB["MB_NORMAL"]}


class _Provider:
    def behavior_info(self, behavior):
        return behavior_info(behavior)

    def blocks_side(self, behavior, direction):
        return blocks_side(behavior, direction)

    def puzzles(self, **_kwargs):
        return {}


def _identity():
    return MapIdentity(
        group=KEY[0], number=KEY[1], name="InventedRoute", layout_id=1,
        region_section_id=0, map_type=0, map_type_name="route", weather=0, cave=0,
        floor_num=0, battle_type=0, music=0, biking_allowed=False, allow_escaping=True,
        allow_running=True, identity_verified=True,
    )


def _layout():
    return MapLayoutInfo(
        width=5, height=5, border_width=1, border_height=1, border=(0,), primary_tileset=0,
        secondary_tileset=0, layout_ptr=0,
    )


def _item_ball_object(local_id: int = 2) -> MapObject:
    return MapObject(
        local_id=local_id, graphics_id=1, role="item_ball", x=WALL[0], y=WALL[1],
        elevation=0, movement_type=0, movement_type_name=None, range_x=0, range_y=0,
        trainer_type=0, trainer_range=0, script_ptr=1, hidden_flag_id=0,
        hidden_flag_set=False, source="template", blocks_tile=True,
    )


def _grid(*, object_on_grid):
    blocks = [0x3FF] * (19 * 19)
    for y in range(5):
        for x in range(5):
            blocks[(y + 7) * 19 + x + 7] = 1
    if object_on_grid:  # the ball's own tile is a non-walkable wall (collision bit + MB_NORMAL)
        blocks[(WALL[1] + 7) * 19 + WALL[0] + 7] = 1 | (1 << 10)
    return MapGrid(columns=19, rows=19, blocks=tuple(blocks), attributes=tuple(_TILES.items()))


def _state(*, object_on_grid) -> MapState:
    return MapState(
        identity=_identity(),
        layout=_layout(),
        grid=_grid(object_on_grid=object_on_grid),
        player=PlayerPlacement(
            save_x=START[0], save_y=START[1], avatar_x=START[0], avatar_y=START[1],
            prev_x=START[0], prev_y=START[1], x=START[0], y=START[1],
            position_consistent=True, facing="S", elevation=0, object_event_id=0,
            avatar_flags=0, surfing=False, underwater=False, biking=False,
            controllable_flag=True, forced=False, moving=False, tile_transition_state=0,
            running_state=0,
        ),
        warps=(),
        objects=(_item_ball_object(),),
    )


def _graph():
    return NavigationGraph({KEY: _state(object_on_grid=True)}, provider=_Provider())


def _resolved_objective() -> ResolvedObjective:
    objective = Objective(
        objective_id="collect_hm07", revision=1, kind="collect",
        target={"map": "InventedRoute", "item": _ITEM, "x": WALL[0], "y": WALL[1]},
    )
    return ResolvedObjective(
        objective=objective,
        target=ResolvedTarget(group=KEY[0], number=KEY[1], map_name="InventedRoute",
                              item=_ITEM, x=WALL[0], y=WALL[1]),
        probes=(),
    )


def _world() -> SimpleNamespace:
    source = SimpleNamespace(
        map_key=KEY, map_name="InventedRoute", object_id=2, kind="item_ball",
        x=WALL[0], y=WALL[1], item_id=_ITEM, flag_id=497, status="available",
        spawned_by=None, taken_flag_id=497, spawner_map_key=None, spawner_map_name=None,
    )
    return SimpleNamespace(collect_sources=lambda snapshot, item: (source,))


def test_item_ball_routes_to_stand_adjacent_not_wall_fact():
    snapshot = _state(object_on_grid=True)
    resolved, _sources = resolve_collect_navigation(snapshot, _resolved_objective(), _world())

    # The item_ball source must resolve to a local-id (npc) target with NO exact x/y, so the
    # adapter builds local_id and the planner routes to an adjacent tile instead of labelling
    # the ball's own tile a static wall.
    assert resolved.navigation_target is not None
    assert resolved.navigation_target.npc == 2
    assert resolved.navigation_target.x is None
    assert resolved.navigation_target.y is None

    # End-to-end: adapter -> planner must produce a non-empty route to a tile whose manhattan
    # distance from the ball's tile is exactly 1, and must NOT short-circuit to a wall fact.
    nav = NavigationAdapter._target(resolved)
    plan = NavigationPlanner(_graph()).plan(NavigationNode(*KEY, *START, 0), nav, CapabilityState())
    assert plan.blocked_route_fact != TARGET_NOT_WALKABLE_FACT
    assert plan.route  # a real walkable route to an adjacent tile
    end = plan.route[-1].destination
    assert abs(end.x - WALL[0]) + abs(end.y - WALL[1]) == 1
