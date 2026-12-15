"""A forced run reports only the tiles it actually travels.

A forced run (ice, slide, spinner, conveyor, current) stops at the first thing the game puts on
it: a static object (item ball, standing NPC) or a warp tile. ``Navigator.step`` truncates the
landing for that, but the move's executed-path metadata was still built from the *untruncated*
``ForcedTraversal.tiles``: ``forced_tiles``, ``cost``, ``grass`` and ``encounter_tiles`` all
claimed tiles past the blocker, so the planner paid for steps the player never takes and the
verifier saw a path the run did not follow.

The fix is one actual prefix, used by the endpoint and by every executed-path field.

Invented maps only (no ROM): the corridor of slide tiles is two tiles long, the blocker sits on
the second one. Control cases in the same file: a clear corridor (full run, full cost) and the
same item ball spawned as a *live* object (``traverse_forced`` already stops there, so the
metadata was consistent by accident and must stay so).
"""

from __future__ import annotations

from pokegent.actions.field import nav as N
from pokegent.games.gen3.firered.maps.map_behaviors import MB
from pokegent.games.gen3.firered.maps.map_schema import (
    LiveObject,
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapObject,
    MapState,
    ObjectRole,
    PlayerPlacement,
    WarpInfo,
)

KEY = (0, 0)
START = (0, 2)
SLIDE_TILES = ((1, 2), (2, 2))
LANDING = (3, 2)
BALL_TILE = (2, 2)  # the second slide tile: the run stops on the tile before it

_WALKABLE = 1
_SLIDE = 2
_ATTRS = {_WALKABLE: MB["MB_NORMAL"], _SLIDE: MB["MB_SLIDE_EAST"]}


def _identity() -> MapIdentity:
    return MapIdentity(
        group=KEY[0], number=KEY[1], name="InventedForcedRun", layout_id=1,
        region_section_id=0, map_type=0, map_type_name="cave", weather=0, cave=1,
        floor_num=0, battle_type=0, music=0, biking_allowed=False, allow_escaping=True,
        allow_running=True, identity_verified=True,
    )


def _layout() -> MapLayoutInfo:
    return MapLayoutInfo(
        width=8, height=5, border_width=1, border_height=1, border=(0,), primary_tileset=0,
        secondary_tileset=0, layout_ptr=0,
    )


def _grid() -> MapGrid:
    blocks = [0x3FF] * (19 * 19)
    tiles = {START: _WALKABLE, LANDING: _WALKABLE, **{t: _SLIDE for t in SLIDE_TILES}}
    for (x, y), block in tiles.items():
        blocks[(y + 7) * 19 + x + 7] = block
    return MapGrid(columns=19, rows=19, blocks=tuple(blocks), attributes=tuple(_ATTRS.items()))


def _object(
    role: ObjectRole,
    tile: tuple[int, int],
    *,
    local_id: int = 4,
    elevation: int = 0,
    live: bool = False,
) -> MapObject:
    live_slot = (
        LiveObject(
            slot=1, local_id=local_id, x=tile[0], y=tile[1], prev_x=tile[0], prev_y=tile[1],
            initial_x=tile[0], initial_y=tile[1], facing="S", elevation=elevation,
            invisible=False, off_screen=False, moving=False, range_x=0, range_y=0,
            map_group=KEY[0], map_number=KEY[1], graphics_id=1, movement_type=0,
        )
        if live
        else None
    )
    return MapObject(
        local_id=local_id, graphics_id=1, role=role, x=tile[0], y=tile[1],
        elevation=elevation, movement_type=0, movement_type_name=None, range_x=0, range_y=0,
        trainer_type=0, trainer_range=0, script_ptr=1, hidden_flag_id=0,
        hidden_flag_set=False, source="template+live" if live else "template",
        live=live_slot, blocks_tile=True,
    )


def _warp(tile: tuple[int, int], *, index: int = 1, elevation: int = 0) -> WarpInfo:
    return WarpInfo(
        index=index, x=tile[0], y=tile[1], elevation=elevation, dest_group=0, dest_number=1,
        dest_name="InventedForcedRun", dest_warp_id=0, dynamic=False, tile_behavior=None,
        tile_kind=None, trigger=None, trigger_direction=None,
    )


def _state(
    *,
    objects: tuple[MapObject, ...] = (),
    warps: tuple[WarpInfo, ...] = (),
    player_elevation: int = 0,
) -> MapState:
    return MapState(
        identity=_identity(),
        layout=_layout(),
        grid=_grid(),
        player=PlayerPlacement(
            save_x=START[0], save_y=START[1], avatar_x=START[0], avatar_y=START[1],
            prev_x=START[0], prev_y=START[1], x=START[0], y=START[1],
            position_consistent=True, facing="E", elevation=player_elevation, object_event_id=0,
            avatar_flags=0, surfing=False, underwater=False, biking=False,
            controllable_flag=True, forced=False, moving=False, tile_transition_state=0,
            running_state=0,
        ),
        warps=warps,
        objects=objects,
    )


def _first_step(state: MapState) -> tuple[N.Node, N.Move]:
    """The east press from ``START`` onto the slide corridor, under forced movement."""
    nav = N.Navigator(state, N.Constraints(forced=True))
    step = nav.step((START[0], START[1], 0), "E")
    assert step is not None, "the press onto the slide corridor must be executable"
    return step


def test_a_static_blocker_truncates_the_executed_path_metadata():
    """The ball on the second slide tile: the run ends one tile in, and says so everywhere."""
    node, move = _first_step(_state(objects=(_object("item_ball", BALL_TILE),)))
    assert move.dst == (1, 2)
    assert move.forced_landing == (1, 2)
    assert move.forced_tiles == ((1, 2),)  # never the two tiles past the ball
    assert move.cost == 1  # one step actually taken (no encounter, no script tile)
    assert move.encounter_tiles == 0
    assert node[:2] == (1, 2)


def test_a_clear_corridor_still_reports_the_whole_run():
    """Control: with nothing on it the run really does travel the whole corridor."""
    node, move = _first_step(_state())
    assert move.dst == LANDING
    assert move.forced_landing == LANDING
    assert move.forced_tiles == SLIDE_TILES + (LANDING,)
    assert move.cost == 3  # three steps
    assert node[:2] == LANDING


def test_a_live_ball_on_the_run_keeps_its_metadata_consistent():
    """Control: ``traverse_forced`` already stops at a live object; the prefix must agree."""
    node, move = _first_step(_state(objects=(_object("item_ball", BALL_TILE, live=True),)))
    assert move.dst == (1, 2)
    assert move.forced_tiles == ((1, 2),)
    assert move.cost == 1
    assert node[:2] == (1, 2)


def test_a_warp_inside_the_run_is_not_reported_as_travelled():
    """A warp tile in the corridor ends the run before it; the metadata stops with it."""
    state = _state(warps=(_warp(BALL_TILE),))
    step = N.Navigator(state, N.Constraints(forced=True)).step((START[0], START[1], 0), "E")
    assert step is not None
    node, move = step
    warp_tile = BALL_TILE
    assert warp_tile not in move.forced_tiles
    assert move.dst == (1, 2)
    assert node[:2] == (1, 2)


def test_the_truncated_landing_is_a_legal_continuation_point():
    """The stop is not a dead end: the plan continues from it with an ordinary walk."""
    state = _state(objects=(_object("item_ball", BALL_TILE),))
    node, _ = _first_step(state)
    nav = N.Navigator(state, N.Constraints(forced=True))
    away = nav.step(node, "W")
    assert away is not None, "the landing must have somewhere legal to go"
    nxt, move = away
    assert move.kind == "walk"
    assert move.forced_tiles == ()
    assert nxt[:2] == (0, 2)


def test_a_named_static_blocker_must_be_reachable_at_the_mover_elevation():
    """A different-elevation object does not stop a mover, so it is not the blocker to name."""
    ball = _object("item_ball", BALL_TILE, elevation=3)
    state = _state(objects=(ball,), player_elevation=2)
    assert N.first_static_blocker(state, (BALL_TILE,), elevation=2) is None
    assert N.first_static_blocker(state, (BALL_TILE,), elevation=3) is ball


def test_a_ground_level_mover_still_names_a_blocker_on_another_elevation():
    """Control: elevation 0 is the wildcard both in ``_compatible`` and in the report."""
    ball = _object("item_ball", BALL_TILE, elevation=2)
    state = _state(objects=(ball,), player_elevation=0)
    assert N.first_static_blocker(state, (BALL_TILE,), elevation=0) is ball


def test_a_compatible_static_blocker_is_still_named():
    ball = _object("item_ball", BALL_TILE, elevation=0)
    state = _state(objects=(ball,))
    assert N.first_static_blocker(state, (BALL_TILE,), elevation=0) is ball
    assert N.first_static_blocker(state, (BALL_TILE,)) is ball  # no claim about the mover
