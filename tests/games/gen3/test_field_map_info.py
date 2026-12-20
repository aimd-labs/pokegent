"""#827: ``map_info`` observation scope in ``field.free`` frames.

Uses real :class:`MapState`/:class:`WorldView` objects (not duck-typed mocks) so the
observed/technical knowledge policy, the live-object slots and the item script
rules from the schema act as the arbiter of what the frame payload may contain.

Scope rules (review acceptance 2026-12-20 + coach observation policy, #690 thread):
- Warps only when their tile is observed (in view / already seen); unseen warps
  must not appear, and a visible entry exposes only its footprint (index/x/y):
  no destination name, since no destination-discovery capability exists yet.
- NPCs only when spawned and not invisible/off-screen (``live`` slot present and
  visible); unspawned, off-screen or flag-hidden NPCs must not appear.
- Item spots only for spawned, visible, uncollected item balls; a visible ball
  does not reveal its contents, so the payload carries the spot, not the item.
- Tile facts are static terrain knowledge (``terrain_walkable``), never legal
  movement authority; blocked/undefined tiles are not reported as a legal step.
"""

import json
from typing import Literal

from pokegent.actions.field.builder import map_info_observation
from pokegent.games.gen3.firered.maps.map_constants import MAPGRID_UNDEFINED
from pokegent.games.gen3.firered.maps.map_schema import (
    Knowledge,
    LiveObject,
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapObject,
    MapState,
    ObjectRole,
    PlayerPlacement,
    ViewWindow,
    WarpInfo,
)
from pokegent.games.gen3.firered.maps.world import DexFacts, ItemOpportunity, WorldView

WIDTH, HEIGHT = 20, 20


def _identity():
    return MapIdentity(
        group=3,
        number=38,
        name="Route20",
        layout_id=1,
        region_section_id=0,
        map_type=0,
        map_type_name="route",
        weather=0,
        cave=0,
        floor_num=0,
        battle_type=0,
        music=0,
        biking_allowed=True,
        allow_escaping=True,
        allow_running=True,
        identity_verified=True,
    )


def _layout():
    return MapLayoutInfo(
        width=WIDTH,
        height=HEIGHT,
        border_width=6,
        border_height=6,
        border=(0,) * 36,
        primary_tileset=0,
        secondary_tileset=0,
        layout_ptr=0,
    )


def _player(x=7, y=7):
    return PlayerPlacement(
        save_x=x,
        save_y=y,
        avatar_x=x,
        avatar_y=y,
        prev_x=x,
        prev_y=y,
        x=x,
        y=y,
        position_consistent=True,
        facing="W",
        elevation=0,
        object_event_id=0,
        avatar_flags=0,
        surfing=False,
        underwater=False,
        biking=False,
        controllable_flag=True,
        forced=False,
        moving=False,
        tile_transition_state=0,
        running_state=0,
    )


def _live(local_id, x, y, *, invisible=False, off_screen=False):
    return LiveObject(
        slot=local_id,
        local_id=local_id,
        x=x,
        y=y,
        prev_x=x,
        prev_y=y,
        initial_x=x,
        initial_y=y,
        facing="S",
        elevation=0,
        invisible=invisible,
        off_screen=off_screen,
        moving=False,
        range_x=0,
        range_y=0,
        map_group=3,
        map_number=38,
        graphics_id=0,
        movement_type=0,
    )


def _obj(
    local_id,
    x,
    y,
    *,
    role: ObjectRole = "npc",
    live=None,
    hidden_flag_id=0,
    hidden_flag_set=None,
    knowledge: Knowledge = "technical",
):
    return MapObject(
        local_id=local_id,
        graphics_id=0,
        role=role,
        x=x,
        y=y,
        elevation=0,
        movement_type=0,
        movement_type_name=None,
        range_x=0,
        range_y=0,
        trainer_type=0,
        trainer_range=0,
        script_ptr=None,
        hidden_flag_id=hidden_flag_id,
        hidden_flag_set=hidden_flag_set,
        source="template+live" if live is not None else "template",
        live=live,
        blocks_tile=live is not None,
        clone_of=None,
        knowledge=knowledge,
    )


def _warp(index, x, y, *, dest_name="SeafoamIslands_1F", knowledge: Knowledge = "technical"):
    return WarpInfo(
        index=index,
        x=x,
        y=y,
        elevation=0,
        dest_group=3,
        dest_number=57,
        dest_name=dest_name,
        dest_warp_id=0,
        dynamic=False,
        tile_behavior=None,
        tile_kind=None,
        trigger=None,
        trigger_direction=None,
        knowledge=knowledge,
    )


def _state(objects=(), warps=(), player=None, *, blocked_cell=None):
    rows = cols = HEIGHT + 14
    blocks = [0] * (rows * cols)
    if blocked_cell is not None:
        x, y = blocked_cell
        blocks[(y + 7) * cols + (x + 7)] = MAPGRID_UNDEFINED
    return MapState(
        identity=_identity(),
        layout=_layout(),
        grid=MapGrid(columns=cols, rows=rows, blocks=tuple(blocks), attributes=((0, 0),)),
        player=player if player is not None else _player(),
        warps=warps,
        objects=objects,
        view=ViewWindow(),
    )


def _item(
    local_id,
    x,
    y,
    *,
    item_name="Potion",
    source: Literal["object", "hidden"] = "object",
    collected=None,
):
    return ItemOpportunity(
        source=source,
        ref=local_id,
        x=x,
        y=y,
        item_id=0,
        item_name=item_name,
        quantity=1,
        flag_id=0,
        collected=collected,
        knowledge="technical",
        owned=0,
        new=False,
        useful="no",
    )


def _world(items=()):
    return WorldView(
        items=items,
        npcs=(),
        marts=(),
        dex=DexFacts(seen_count=106, caught_count=80, encounters=()),
        party_need=(),
    )


def test_sparse_map_omits_empty_keys():
    info = map_info_observation(_state(), _player(), None)
    assert set(info) == {"avatar", "tile", "neighbours"}
    assert "warps" not in info
    assert "npcs" not in info
    assert "item_spots" not in info
    assert info["tile"]["terrain_walkable"] is True


def test_blocked_tile_is_static_terrain_fact_not_legal_step():
    player = _player(x=7, y=7)
    state = _state(player=player, blocked_cell=(8, 7))
    info = map_info_observation(state, player, None)
    east = info["neighbours"]["+1,0"]
    assert east["terrain_walkable"] is False
    # Static terrain knowledge must never pretend to be a legal step.
    text = json.dumps(info)
    for banned in ('"walkable"', '"legal', '"moveable"', '"movable"'):
        assert banned not in text


def test_observed_warp_footprint_only_unseen_warp_stays_hidden():
    player = _player(x=7, y=7)
    state = _state(
        player=player,
        warps=(
            _warp(0, 8, 7, dest_name="SeafoamIslands_1F"),  # in view window
            _warp(1, 15, 15, dest_name="CinnabarIsland"),  # far outside view
        ),
    )
    info = map_info_observation(state, player, None)
    assert info["warps"] == [{"index": 0, "x": 8, "y": 7}]
    # A visible entry must not leak ROM-technical destination knowledge.
    text = json.dumps(info)
    assert "SeafoamIslands_1F" not in text
    assert "CinnabarIsland" not in text
    assert "dest" not in text
    assert "dynamic" not in text


def test_npcs_only_when_spawned_and_visible():
    player = _player(x=7, y=7)
    state = _state(
        player=player,
        objects=(
            _obj(1, 8, 7, role="trainer", live=_live(1, 8, 7), knowledge="observed"),
            _obj(2, 9, 7, role="npc"),  # unspawned ROM template
            _obj(3, 10, 7, role="npc", live=_live(3, 10, 7, invisible=True)),
            _obj(4, 15, 15, role="npc", live=_live(4, 15, 15, off_screen=True)),
            _obj(5, 8, 8, role="npc", hidden_flag_id=1, hidden_flag_set=True),
        ),
    )
    info = map_info_observation(state, player, None)
    assert info["npcs"] == [
        {"id": 1, "x": 8, "y": 7, "role": "trainer", "knowledge": "observed"}
    ]


def test_item_spots_only_spawned_visible_uncollected_and_without_contents():
    player = _player(x=7, y=7)
    ball_visible = _obj(
        1, 8, 8, role="item_ball", live=_live(1, 8, 8), knowledge="observed"
    )
    ball_collected = _obj(2, 9, 8, role="item_ball", hidden_flag_id=2, hidden_flag_set=True)
    ball_unspawned = _obj(3, 10, 8, role="item_ball")
    state = _state(
        player=player,
        objects=(ball_visible, ball_collected, ball_unspawned),
    )
    world = _world(
        items=(
            _item(1, 8, 8, item_name="Ultra Ball"),
            _item(2, 9, 8, item_name="Potion", collected=True),
            _item(3, 10, 8, item_name="Potion"),
            _item(4, 11, 8, item_name="Hidden Ball", source="hidden"),
        )
    )
    info = map_info_observation(state, player, world)
    assert info["item_spots"] == [{"x": 8, "y": 8, "kind": "item_ball"}]
    # The ball spot must not reveal its contents before pickup.
    assert "item" not in info["item_spots"][0]
    assert "Ultra Ball" not in json.dumps(info)
    assert "Hidden Ball" not in json.dumps(info)


def test_map_info_contains_no_internal_tokens():
    player = _player(x=7, y=7)
    state = _state(
        player=player,
        warps=(_warp(0, 8, 7),),
        objects=(_obj(1, 8, 8, role="trainer", live=_live(1, 8, 8)),),
    )
    world = _world(items=(_item(2, 9, 8),))
    info = map_info_observation(state, player, world)
    text = json.dumps(info)
    internal_tokens = ("executor_ref", "executor_args", "postcondition_ref", "source_task")
    for internal in internal_tokens:
        assert internal not in text
    assert "0x" not in text
