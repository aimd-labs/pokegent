"""Regression: boulder push into a water-current tile is blocked (engine behavior).

Seafoam Islands: the exit requires a Strength boulder push, but the engine refuses
to push a boulder onto a water-current tile. The model must match the engine.
Only invented map data: no ROM layout, save, capture or generated game data is read.
"""

from pokegent.games.gen3.firered.maps.map_behaviors import MB
from pokegent.games.gen3.firered.maps.map_motion import boulder_push_check
from pokegent.games.gen3.firered.maps.map_schema import (
    LiveObject,
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapObject,
    MapState,
    PlayerPlacement,
)

W = H = 16
FLOOR = 1
CURRENT = 2

FLOOR_TILES = {(5, 5)}
CURRENT_TILES = {(6, 5)}


def _boulder(x, y):
    live = LiveObject(
        slot=1, local_id=1, x=x, y=y, prev_x=x, prev_y=y, initial_x=x, initial_y=y,
        facing=None, elevation=3, invisible=False, off_screen=False, moving=False, range_x=0,
        range_y=0, map_group=1, map_number=1, graphics_id=97, movement_type=0,
    )  # fmt: skip
    return MapObject(
        local_id=1, graphics_id=97, role="boulder", x=x, y=y, elevation=3,
        movement_type=0, movement_type_name="none", range_x=0, range_y=0,
        trainer_type=0, trainer_range=0, script_ptr=None, hidden_flag_id=0,
        hidden_flag_set=None, source="template+live", live=live, blocks_tile=True,
    )  # fmt: skip


def _state():
    blocks = [0x3FF] * ((W + 14) * (H + 14))
    for y in range(H):
        for x in range(W):
            if (x, y) in CURRENT_TILES:
                mid = CURRENT
            elif (x, y) in FLOOR_TILES:
                mid = FLOOR
            else:
                mid = FLOOR  # wall tiles keep metatile FLOOR but collision=1
            block = mid | (3 << 12)  # collision=0, elevation=3
            if (x, y) not in FLOOR_TILES and (x, y) not in CURRENT_TILES:
                block = mid | (1 << 10) | (3 << 12)  # collision=1 (wall)
            blocks[(y + 7) * (W + 14) + x + 7] = block
    return MapState(
        identity=MapIdentity(
            group=1, number=1, name="InventedCurrentPush",
            layout_id=1, region_section_id=0, map_type=0, map_type_name="cave",
            weather=0, cave=0, floor_num=0, battle_type=0, music=0,
            biking_allowed=False, allow_escaping=False, allow_running=True,
            identity_verified=True,
        ),  # fmt: skip
        layout=MapLayoutInfo(
            width=W, height=H, border_width=1, border_height=1, border=(0,),
            primary_tileset=0, secondary_tileset=0, layout_ptr=0,
        ),  # fmt: skip
        grid=MapGrid(
            columns=W + 14, rows=H + 14, blocks=tuple(blocks),
            attributes=(
                (FLOOR, MB["MB_NORMAL"]),
                (CURRENT, MB["MB_SOUTHWARD_CURRENT"]),
            ),
        ),  # fmt: skip
        player=PlayerPlacement(
            save_x=5, save_y=5, avatar_x=5, avatar_y=5,
            prev_x=5, prev_y=5, x=5, y=5, position_consistent=True,
            facing="E", elevation=3, object_event_id=0, avatar_flags=0,
            surfing=False, underwater=False, biking=False, controllable_flag=True,
            forced=False, moving=False, tile_transition_state=0, running_state=0,
        ),  # fmt: skip
        objects=(_boulder(5, 5),),
        strength_active=True,
    )


def test_boulder_push_into_water_current_is_blocked():
    state = _state()
    outcome, reason = boulder_push_check(state, 5, 5, 3, "E")
    assert outcome == "blocked", f"expected blocked, got {outcome!r} (reason={reason!r})"
    assert reason == "current", f"expected reason 'current', got {reason!r}"
