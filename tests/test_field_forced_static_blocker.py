"""A forced route whose only blocker is a static object says so, instead of "forced_movement".

Rocket Hideout B2F (issue #688): the elevator's forced route looked like an unsupported
``forced_movement``, while the real precondition was an item ball standing on the maze path —
collect it and the forced route opens. The cumulative relaxation ladder ended in a level that
relaxed statics *and* obstacles *and* enabled forced movement at once, so the label could not say
which of the three the route needed, and the reported reason hid a removable prerequisite.

The ladder now isolates the blockers of forced movement: forced tiles alone (``forced_movement``),
forced + statics relaxed (``forced_blocked_by_static``: an NPC/item ball on the route),
forced + obstacles relaxed (``forced_needs_field_move``), and only then the cumulative catch-all.
Legality is unchanged: every one of those reasons classifies the target UNSUPPORTED, so nothing
here becomes chooseable — the win is the diagnosis and the named blocker.

Invented maps only (no ROM): a one-tile corridor of slide tiles west of the target tile.
"""

from __future__ import annotations

from pokegent.actions.field import nav as N
from pokegent.actions.field import targets as T
from pokegent.games.gen3.firered.maps.map_behaviors import MB
from pokegent.games.gen3.firered.maps.map_schema import (
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapObject,
    MapState,
    ObjectRole,
    PlayerPlacement,
)

KEY = (0, 0)
START = (0, 2)
SLIDE_TILES = ((1, 2), (2, 2))
LANDING = (3, 2)
TARGET_TILE = (3, 2)  # the first ordinary tile after the slide run
BALL_TILE = (2, 2)
ALCOVE_TILE = (0, 1)  # off the route: reaching it never needs the slide

_WALKABLE = 1
_SLIDE = 2
_ATTRS = {_WALKABLE: MB["MB_NORMAL"], _SLIDE: MB["MB_SLIDE_EAST"]}


def _identity() -> MapIdentity:
    return MapIdentity(
        group=KEY[0], number=KEY[1], name="InventedForcedCorridor", layout_id=1,
        region_section_id=0, map_type=0, map_type_name="cave", weather=0, cave=1,
        floor_num=0, battle_type=0, music=0, biking_allowed=False, allow_escaping=True,
        allow_running=True, identity_verified=True,
    )


def _layout() -> MapLayoutInfo:
    return MapLayoutInfo(
        width=8, height=5, border_width=1, border_height=1, border=(0,), primary_tileset=0,
        secondary_tileset=0, layout_ptr=0,
    )


def _grid(*, end_wall: bool) -> MapGrid:
    blocks = [0x3FF] * (19 * 19)
    tiles = {START: _WALKABLE, LANDING: _WALKABLE, TARGET_TILE: _WALKABLE,
             ALCOVE_TILE: _WALKABLE, **{t: _SLIDE for t in SLIDE_TILES}}
    if end_wall:  # the slide runs into a wall: no forced traversal exists at any relaxation
        tiles[LANDING] = 1 | (1 << 10)  # collision bit
        tiles[TARGET_TILE] = 1 | (1 << 10)
    for (x, y), block in tiles.items():
        blocks[(y + 7) * 19 + x + 7] = block
    return MapGrid(columns=19, rows=19, blocks=tuple(blocks), attributes=tuple(_ATTRS.items()))


def _object(role: ObjectRole, tile: tuple[int, int], local_id: int = 2) -> MapObject:
    return MapObject(
        local_id=local_id, graphics_id=1, role=role, x=tile[0], y=tile[1],
        elevation=0, movement_type=0, movement_type_name=None, range_x=0, range_y=0,
        trainer_type=0, trainer_range=0, script_ptr=1, hidden_flag_id=0,
        hidden_flag_set=False, source="template", blocks_tile=True,
    )


def _state(*, objects: tuple[MapObject, ...] = (), end_wall: bool = False) -> MapState:
    return MapState(
        identity=_identity(),
        layout=_layout(),
        grid=_grid(end_wall=end_wall),
        player=PlayerPlacement(
            save_x=START[0], save_y=START[1], avatar_x=START[0], avatar_y=START[1],
            prev_x=START[0], prev_y=START[1], x=START[0], y=START[1],
            position_consistent=True, facing="E", elevation=0, object_event_id=0,
            avatar_flags=0, surfing=False, underwater=False, biking=False,
            controllable_flag=True, forced=False, moving=False, tile_transition_state=0,
            running_state=0,
        ),
        warps=(),
        objects=objects,
    )


def _target() -> T.Target:
    return T.Target(
        option_id="tile_3_2", kind="tile", final="step", label="the far side of the ice",
        approaches=(T.Approach(stand=TARGET_TILE),), at=TARGET_TILE,
    )


def _base_navigator(state: MapState) -> N.Navigator:
    nav = N.Navigator(state)
    plan = T.plan_target(nav, nav.search(), _target())
    assert plan is None, "the base route must need forced movement"
    return nav


def test_a_ball_on_the_forced_route_is_named_as_the_blocker():
    state = _state(objects=(_object("item_ball", BALL_TILE),))
    base = _base_navigator(state)
    # forced tiles alone are not enough: the ball stands mid-slide
    forced = N.Navigator(state, N.Constraints(forced=True))
    assert T.plan_target(forced, forced.search(), _target()) is None
    assert T.unreachable_reason(state, _target(), base) == "forced_blocked_by_static"


def test_forced_only_stays_forced_movement():
    state = _state()
    base = _base_navigator(state)
    forced = N.Navigator(state, N.Constraints(forced=True))
    assert T.plan_target(forced, forced.search(), _target()) is not None
    assert T.unreachable_reason(state, _target(), base) == "forced_movement"


def test_an_unrelated_item_does_not_become_the_reason():
    state = _state(objects=(_object("item_ball", ALCOVE_TILE),))
    base = _base_navigator(state)
    assert T.unreachable_reason(state, _target(), base) == "forced_movement"


def test_a_cut_tree_on_the_forced_route_names_the_field_move():
    state = _state(objects=(_object("cut_tree", BALL_TILE),))
    base = _base_navigator(state)
    assert T.unreachable_reason(state, _target(), base) == "forced_needs_field_move"


def test_a_forced_route_into_a_wall_is_no_path():
    state = _state(end_wall=True)
    base = _base_navigator(state)
    assert T.unreachable_reason(state, _target(), base) == "no_path"


def test_catch_all_keeps_its_own_name_and_stays_last():
    levels = N.relaxation_levels()
    reasons = [reason for reason, _ in levels]
    assert reasons[-1] == "forced_movement_with_relaxations"
    assert reasons.count("forced_movement") == 1
    assert levels[-1][1] == N.Constraints(
        wanderers=False, statics=False, obstacles=False, water=True, forced=True
    )


def test_the_blocker_object_is_named_for_the_fact():
    ball = _object("item_ball", BALL_TILE, local_id=4)
    state = _state(objects=(ball,))
    found = N.first_static_blocker(state, (START, BALL_TILE))
    assert found is ball


def test_an_obstacle_role_is_not_reported_as_a_static_blocker():
    state = _state(objects=(_object("cut_tree", BALL_TILE),))
    assert N.first_static_blocker(state, (BALL_TILE,)) is None


def test_issue_688_the_reported_reason_names_the_ball_not_the_slide():
    """#688: Rocket Hideout B2F reported ``forced_movement`` while two item balls sat on the route.

    The ladder must exhaust the static relaxation before it blames forced tiles, so the reason
    names what the player has to do (collect the ball), not the slide the plan already handles.
    """
    state = _state(objects=(_object("item_ball", BALL_TILE, local_id=4),))
    nav = N.Navigator(state)
    assert T.unreachable_reason(state, _target(), nav) == "forced_blocked_by_static"


def test_a_forced_route_with_nothing_on_it_is_still_just_forced_movement():
    state = _state()
    nav = N.Navigator(state)
    assert T.unreachable_reason(state, _target(), nav) == "forced_movement"
