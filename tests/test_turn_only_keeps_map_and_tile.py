"""Issue #723 (facing/standstill path): a turn is proved only where the turn stayed.

``field.facing`` used to be one byte: if the avatar faces the requested direction, the turn is
proven.  A tap on a door tile, in front of a trainer, next to a sign can start a warp, a vision
check or a script, and the facing byte can still end up matching (the game turns the avatar, or
the tap turned it before the takeover).  The action was then credited with an outcome the game
gave it, and the runner resumed from a scene it no longer owned.

The contract exercised here (synthetic frames only: nothing here is native evidence):

* same map, same stand tile, facing changed, still in a movement scene -> proven;
* the map changed (a warp answered the tap)                        -> not proven;
* the stand tile changed (the tap stepped, not turned)             -> not proven;
* the scene left the movement set (script/vision/menu/battle)      -> not proven;
* the map is unreadable after the tap                              -> not proven.

Both halves of the queue note are the same defect: "verify map/tile unchanged for a turn-only
action" and "release/interrupt on leaving a verified movement scene".
"""

from __future__ import annotations

import types

from pokegent.actions._exec.registry import VerifyContext
from pokegent.actions.field import builder as B
from pokegent.actions.field import verify as FV
from pokegent.games.gen3.firered.maps.map_schema import (
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapState,
    PlayerPlacement,
)
from pokegent.games.gen3.firered.reader.schemas import (
    FlagSet,
    Health,
    Player,
    StateSnapshot,
    VarTable,
)
from pokegent.state.scenes import SceneResult

SOURCE = (3, 19)  # Route 3
OTHER = (3, 20)  # anything the tap did not ask for
FREE = "field.free"
SCRIPT = "field.script"


def _map(key: tuple[int, int], x: int = 5, y: int = 8, facing: str = "N") -> MapState:
    w = h = 8
    columns = rows = w + 14
    identity = MapIdentity(
        group=key[0], number=key[1], name=f"Route{key[1]}", layout_id=1, region_section_id=0,
        map_type=0, map_type_name="outdoor", weather=0, cave=0, floor_num=0,
        battle_type=0, music=0, biking_allowed=True, allow_escaping=True,
        allow_running=True, identity_verified=True,
    )
    layout = MapLayoutInfo(
        width=w, height=h, border_width=1, border_height=1, border=(0,),
        primary_tileset=0, secondary_tileset=0, layout_ptr=0,
    )
    player = PlayerPlacement(
        save_x=x, save_y=y, avatar_x=x, avatar_y=y, prev_x=x, prev_y=y, x=x, y=y,
        position_consistent=True, facing=facing,
        elevation=0, object_event_id=0,
        avatar_flags=0, surfing=False, underwater=False, biking=False,
        controllable_flag=True, forced=False, moving=False, tile_transition_state=0,
        running_state=0,
    )
    return MapState(
        identity=identity,
        layout=layout,
        grid=MapGrid(
            columns=columns, rows=rows,
            blocks=tuple([0] * (columns * rows)), attributes=((0, 0),),
        ),
        player=player,
        warps=(),
    )


def _snapshot(map_state: MapState) -> StateSnapshot:
    p = Player(
        name="Hermes", gender="male", tid=0, sid=0,
        map_group=map_state.identity.group, map_num=map_state.identity.number,
        map_layout_id=1, x=5, y=8, money=0, coins=0,
    )
    return StateSnapshot.create(
        rom_profile="synthetic", snapshot_seq=1, emulator_frame=0,
        player=p,
        health=Health(valid=True, read_errors=()),
        flags=FlagSet(set_ids=()),
        vars=VarTable(nonzero=()),
        map=map_state,
    )


def _scene(scene_id: str = FREE) -> SceneResult:
    return SceneResult(scene_id=scene_id, confidence=1, detector="synthetic")


def _facing_spec():
    by_ref = {spec.ref: spec for spec in FV.verifier_specs()}
    assert B.PC_FACING in by_ref
    return by_ref[B.PC_FACING]


def _proven(after: StateSnapshot, *, scene: str = FREE, turn_to: str = "W") -> bool:
    """Evaluate the registered verifier exactly as the executor does."""
    before = _snapshot(_map(SOURCE))
    ctx = VerifyContext(
        before=before,
        after=after,
        scene=_scene(scene),
        option=types.SimpleNamespace(id="ctl:face", facts={}),  # type: ignore[arg-type]
        frame=None,  # type: ignore[arg-type]
        args={"turn_to": turn_to},
    )
    try:
        return bool(_facing_spec().predicate(ctx))
    except Exception:  # a crashing predicate is "not verified", never a passed test
        return False


def test_a_turn_in_the_same_scene_on_the_same_tile_is_proven():
    after = _snapshot(_map(SOURCE, facing="W"))
    assert _proven(after) is True


def test_a_darkness_turn_is_proven_like_a_free_field_turn():
    after = _snapshot(_map(SOURCE, facing="W"))
    assert _proven(after, scene="field.darkness") is True


def test_a_tap_that_warped_is_not_a_proven_turn():
    """The facing byte may match on the destination map; the turn did not put us there."""
    after = _snapshot(_map(OTHER, facing="W"))
    assert _proven(after) is False


def test_a_tap_that_stepped_is_not_a_proven_turn():
    """A turn does not move the avatar: a changed stand tile is a different outcome."""
    after = _snapshot(_map(SOURCE, x=6, facing="W"))
    assert _proven(after) is False


def test_a_turn_into_a_script_is_not_proven_where_the_script_took_over():
    """Leaving the movement scene releases the turn: the game, not the turn, owns that frame."""
    after = _snapshot(_map(SOURCE, facing="W"))
    assert _proven(after, scene=SCRIPT) is False


def test_a_turn_into_a_trainer_vision_is_not_proven():
    after = _snapshot(_map(SOURCE, facing="W"))
    assert _proven(after, scene="field.trainer_vision") is False


def test_an_unreadable_map_after_the_tap_is_not_proven():
    unreadable = _snapshot(_map(SOURCE)).model_copy(update={"map": None})
    assert _proven(unreadable) is False


def test_the_wrong_direction_is_not_proven():
    after = _snapshot(_map(SOURCE, facing="E"))
    assert _proven(after) is False


def _reason(after: StateSnapshot, *, scene: str = FREE) -> str | None:
    ctx = VerifyContext(
        before=_snapshot(_map(SOURCE)),
        after=after,
        scene=_scene(scene),
        option=types.SimpleNamespace(id="ctl:face", facts={}),  # type: ignore[arg-type]
        frame=None,  # type: ignore[arg-type]
        args={"turn_to": "W"},
    )
    return _facing_spec().failure_reason(ctx)


def test_the_refusal_names_the_reason_the_turn_was_not_proved():
    """Operators read the refusal; it must say which fact broke the proof, not just 'no'."""
    assert _reason(_snapshot(_map(OTHER, facing="W"))) == "map_changed:3.19->3.20"
    assert _reason(_snapshot(_map(SOURCE, x=6, facing="W"))) == "stand_tile_moved:(5,8)->(6,8)"
    assert _reason(_snapshot(_map(SOURCE, facing="W")), scene=SCRIPT) == (
        "left_movement_scene:field.script"
    )
    assert _reason(_snapshot(_map(SOURCE, facing="E"))) == "wrong_facing"
