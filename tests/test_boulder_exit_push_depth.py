"""Regression: an exit behind a boulder that needs more than three pushes is still planned.

Live Mt Ember Exterior (live-0374): the way to the Summit Path warp needed six pushes along two
boulders; the blind exit search was capped at three, so every ``boulder_plan:*`` was reported
``unsolvable`` and the player was never offered the push.

Only invented map data: no ROM layout, save, capture or generated game data is read.
"""

from types import SimpleNamespace

from pokegent.actions.field.boulder_options import BoulderPlans, boulder_options
from pokegent.actions.field.boulders import Goal, Plan
from pokegent.games.gen3.firered.maps.map_behaviors import MB
from pokegent.games.gen3.firered.maps.map_schema import (
    LiveObject,
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapObject,
    MapState,
    PlayerPlacement,
    WarpInfo,
)
from pokegent.options.models import Legality, Option

W = H = 16
FLOOR = 1
Y = 5  # the corridor row
# corridor x=1..11 on row Y; a side pocket row Y+1 under x=1..6 lets the player pass a boulder
# parked at x=5 only after the fifth push (boulder start x=10: pushes to 9, 8, 7, 6, 5).
FLOORS = {(x, Y) for x in range(1, 12)} | {(x, Y + 1) for x in range(1, 7)}
EXIT = (1, Y)


def _boulder(x, y):
    live = LiveObject(
        slot=1, local_id=1, x=x, y=y, prev_x=x, prev_y=y, initial_x=x, initial_y=y,
        facing=None, elevation=3, invisible=False, off_screen=False, moving=False, range_x=0,
        range_y=0, map_group=1, map_number=1, graphics_id=97, movement_type=0,
    )  # fmt: skip
    return MapObject(
        local_id=1, graphics_id=97, role="boulder", x=x, y=y, elevation=3, movement_type=0,
        movement_type_name="none", range_x=0, range_y=0, trainer_type=0, trainer_range=0,
        script_ptr=None, hidden_flag_id=0, hidden_flag_set=None, source="template+live",
        live=live, blocks_tile=True,
    )  # fmt: skip


def _state():
    blocks = [0x3FF] * ((W + 14) * (H + 14))
    for y in range(H):
        for x in range(W):
            blocks[(y + 7) * (W + 14) + x + 7] = (
                (FLOOR | (3 << 12)) if (x, y) in FLOORS else (FLOOR | (1 << 10) | (3 << 12))
            )
    px, py = 11, Y
    return MapState(
        identity=MapIdentity(
            group=1, number=1, name="InventedPushDepth", layout_id=1, region_section_id=0,
            map_type=0, map_type_name="cave", weather=0, cave=0, floor_num=0, battle_type=0,
            music=0, biking_allowed=False, allow_escaping=False, allow_running=True,
            identity_verified=True,
        ),  # fmt: skip
        layout=MapLayoutInfo(
            width=W, height=H, border_width=1, border_height=1, border=(0,),
            primary_tileset=0, secondary_tileset=0, layout_ptr=0,
        ),  # fmt: skip
        grid=MapGrid(
            columns=W + 14, rows=H + 14, blocks=tuple(blocks),
            attributes=((FLOOR, MB["MB_NORMAL"]),),
        ),  # fmt: skip
        player=PlayerPlacement(
            save_x=px, save_y=py, avatar_x=px, avatar_y=py, prev_x=px, prev_y=py, x=px, y=py,
            position_consistent=True, facing="W", elevation=3, object_event_id=0,
            avatar_flags=0, surfing=False, underwater=False, biking=False, controllable_flag=True,
            forced=False, moving=False, tile_transition_state=0, running_state=0,
        ),  # fmt: skip
        objects=(_boulder(10, Y),),
        warps=(
            WarpInfo(
                index=0, x=EXIT[0], y=EXIT[1], elevation=3, dest_group=1, dest_number=2,
                dest_name="InventedNext", dest_warp_id=0, dynamic=False,
                tile_behavior=MB["MB_NORMAL"], tile_kind="cave_door", trigger="step",
                trigger_direction=None,
            ),
        ),
        strength_active=True,
    )


def test_exit_behind_a_five_push_boulder_is_planned():
    state = _state()
    plans = BoulderPlans()
    result = plans.plans(state, plans.world(state), (Goal("warp", (0,)),))[Goal("warp", (0,))]
    assert isinstance(result, Plan), result
    assert len(result.pushes) >= 4


def _unsupported_tile(x, y):
    return Option(
        id=f"tile:{x}:{y}", label="Walk to the objective tile", description="invented",
        legality=Legality.UNSUPPORTED,
        facts={"target": {"kind": "tile", "map": [1, 1], "x": x, "y": y},
               "reason": "needs_field_move"},
    )  # fmt: skip


def test_a_tile_behind_boulders_gets_a_reach_plan():
    """Live Mt Ember Summit: the objective tile was cut off by boulders and no plan was offered."""
    state = _state()
    plans = BoulderPlans()
    goal = Goal("reach", (2, Y))
    result = plans.plans(state, plans.world(state), (goal,))[goal]
    assert isinstance(result, Plan), result


def _offered(options, objective):
    state = _state()
    snapshot = SimpleNamespace(usable=True, player=None, party=(), map=state, bag=())
    out = boulder_options(
        BoulderPlans(), snapshot=snapshot, state=state, options=options,
        objective=objective, graph=None,
    )  # fmt: skip
    return [o for o in out if ":reach:" in o.id]


def _objective(x, y):
    return SimpleNamespace(target=SimpleNamespace(map_key=(1, 1), x=x, y=y, npc=None))


def test_boulder_options_offers_a_reach_plan_for_the_objective_tile():
    got = _offered([_unsupported_tile(2, Y)], _objective(2, Y))
    assert len(got) == 1


def test_reach_plan_is_not_offered_for_unrelated_targets_or_without_objective():
    # Three unrelated NPC-like tiles must not crowd out or fake service of the objective.
    others = [_unsupported_tile(2, Y), _unsupported_tile(3, Y), _unsupported_tile(4, Y)]
    assert _offered(others, _objective(9, 9)) == []
    assert _offered(others, None) == []


def test_objective_tile_is_planned_even_behind_many_unrelated_targets():
    others = [_unsupported_tile(x, Y) for x in (3, 4, 5, 6)] + [_unsupported_tile(2, Y)]
    assert len(_offered(others, _objective(2, Y))) == 1


def test_reach_plan_uses_the_resolved_navigation_target():
    """Live Moltres: a collect-species objective names no tile; the resolver supplies it."""
    resolved = SimpleNamespace(
        target=SimpleNamespace(map_key=None, x=None, y=None, npc=None),
        navigation_target=_objective(2, Y).target,
    )
    assert len(_offered([_unsupported_tile(2, Y)], resolved)) == 1


def _item_ball(x, y, local_id=4):
    return MapObject(
        local_id=local_id, graphics_id=0, role="item_ball", x=x, y=y, elevation=3,
        movement_type=0, movement_type_name="none", range_x=0, range_y=0, trainer_type=0,
        trainer_range=0, script_ptr=None, hidden_flag_id=0, hidden_flag_set=False,
        source="template", live=None, blocks_tile=False,
    )  # fmt: skip


def _unsupported_item(local_id):
    return Option(
        id=f"item:{local_id}", label="Pick up the item", description="invented",
        legality=Legality.UNSUPPORTED,
        facts={"target": {"kind": "item", "map": [1, 1], "local_id": local_id},
               "reason": "needs_field_move"},
    )  # fmt: skip


def _with_item(x, y, local_id=4):
    state = _state()
    return state.model_copy(update={"objects": state.objects + (_item_ball(x, y, local_id),)})


def test_item_ball_behind_boulders_gets_a_reach_plan():
    """Live VictoryRoad_1F item:4 TM02: item:4 stayed needs_field_move with no plan (#1004)."""
    state = _with_item(2, Y)
    snapshot = SimpleNamespace(usable=True, player=None, party=(), map=state, bag=())
    out = boulder_options(
        BoulderPlans(), snapshot=snapshot, state=state, options=[_unsupported_item(4)],
        objective=None, graph=None,
    )  # fmt: skip
    reach = [o for o in out if o.id.endswith(":reach:2:5")]
    assert len(reach) == 1
    # The synthetic snapshot carries no party, so the capability is unknown; the plan itself is
    # the point: five pushes reach the item ball's tile.
    assert reach[0].facts["pushes"] == 5
    assert reach[0].facts["target"]["kind"] == "boulder_plan"


def test_item_ball_already_reachable_gets_no_plan():
    state = _with_item(11, Y)
    snapshot = SimpleNamespace(usable=True, player=None, party=(), map=state, bag=())
    out = boulder_options(
        BoulderPlans(), snapshot=snapshot, state=state, options=[_unsupported_item(4)],
        objective=None, graph=None,
    )  # fmt: skip
    assert [o for o in out if ":reach:" in o.id] == []
