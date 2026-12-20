"""Unit tests for the field.free ``map_info`` observation (issue #827)."""

import json

from pokegent.actions.field.builder import (
    _MAP_INFO_ITEM_LIMIT,
    _MAP_INFO_WARP_LIMIT,
    map_info_observation,
)


class _Tile:
    def __init__(self, *, walkable=True, terrain="grass", ledge=None):
        self.walkable = walkable
        self.surfable = False
        self.terrain = terrain
        self.behavior_name = "generic"
        self.ledge = ledge
        self.forced_move = None
        self.tall_grass = False
        self.ice = False
        self.interactive = None
        self.warp_index = None


class _Warp:
    def __init__(self, index, x, y, dest_name=None, dest_group=9, dest_number=6, dynamic=False):
        self.index = index
        self.x = x
        self.y = y
        self.dest_name = dest_name
        self.dest_group = dest_group
        self.dest_number = dest_number
        self.dynamic = dynamic


class _Object:
    def __init__(self, local_id, x, y, role="npc"):
        self.local_id = local_id
        self.x = x
        self.y = y
        self.role = role


class _Item:
    def __init__(self, x, y, name, source, collected=False):
        self.x = x
        self.y = y
        self.item_name = name
        self.source = source
        self.collected = collected


class _Player:
    x = 5
    y = 5


class _State:
    """Minimal duck-typed live MapState."""

    def __init__(self, tiles=None, warps=(), objects=()):
        self._tiles = tiles or {}
        self.warps = list(warps)
        self.objects = list(objects)

    def in_grid(self, x, y):
        return 0 <= x <= 10 and 0 <= y <= 10

    def tile(self, x, y):
        return self._tiles.get((x, y), _Tile())


class _World:
    def __init__(self, items=()):
        self.items = list(items)


def test_avatar_and_tile_facts():
    state = _State(tiles={(5, 5): _Tile(terrain="water")})
    info = map_info_observation(state, _Player(), _World())

    assert info["avatar"] == {"x": 5, "y": 5}
    assert info["tile"]["terrain"] == "water"
    assert info["tile"]["warp"] is False
    assert info["tile"]["walkable"] is True
    # the four orthogonally adjacent tiles are all present and summarised
    assert set(info["neighbours"]) == {"+1,0", "-1,0", "0,+1", "0,-1"}
    assert info["neighbours"]["+1,0"]["terrain"] == "grass"


def test_warps_are_bounded_and_dest_falls_back():
    state = _State(
        warps=[
            _Warp(i, x=2 + i, y=3, dest_name="Cinnabar Island" if i == 0 else None)
            for i in range(_MAP_INFO_WARP_LIMIT + 4)
        ]
    )
    info = map_info_observation(state, _Player(), _World())

    assert len(info["warps"]) == _MAP_INFO_WARP_LIMIT
    assert info["warps"][0]["dest"] == "Cinnabar Island"
    assert info["warps"][1]["dest"] == "map 9/6"
    assert {"index", "x", "y", "dest", "dynamic"} <= set(info["warps"][0])


def test_npcs_are_sorted_by_distance_and_scenery_is_dropped():
    state = _State(
        objects=[
            _Object(3, 9, 9, role="item_ball"),  # scenery: must never appear
            _Object(1, 8, 8, role="trainer"),
            _Object(2, 5, 6, role="npc"),
        ]
    )
    info = map_info_observation(state, _Player(), _World())

    assert [p["id"] for p in info["npcs"]] == [2, 1]
    assert info["npcs"][0] == {"id": 2, "x": 5, "y": 6, "role": "npc"}


def test_item_spots_are_visible_balls_only_and_capped():
    items = [_Item(1, 1, "Potion", "object", collected=True)]
    items += [_Item(2, 2, "Hidden thing", "hidden")]
    items += [_Item(3 + i, 3, f"Ball {i}", "object") for i in range(_MAP_INFO_ITEM_LIMIT)]
    info = map_info_observation(_State(), _Player(), _World(items=items))

    assert len(info["item_spots"]) == _MAP_INFO_ITEM_LIMIT
    assert all(spot["item"] != "Hidden thing" for spot in info["item_spots"])
    assert info["item_spots"][0]["collected"] is True


def test_sparse_map_omits_empty_keys():
    info = map_info_observation(_State(), _Player(), None)
    assert set(info) == {"avatar", "tile", "neighbours"}
    assert "warps" not in info
    assert "npcs" not in info
    assert "item_spots" not in info


def test_map_info_contains_no_internal_tokens():
    info = map_info_observation(
        _State(objects=[_Object(1, 5, 6)]),
        _Player(),
        _World(items=[_Item(1, 1, "Potion", "object")]),
    )
    text = json.dumps(info)
    internal_tokens = ("executor_ref", "executor_args", "postcondition_ref", "source_task")
    for internal in internal_tokens:
        assert internal not in text
    assert "0x" not in text
