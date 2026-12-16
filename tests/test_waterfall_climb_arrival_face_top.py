"""RED (waterfall climb arrival): FireRed's Waterfall climbs the WHOLE vertical face in one
action and settles the avatar on the FACE-TOP tile, north of the navigation graph's single
+1-tile waterfall edge destination.

Live route into FourIsland_IcefallCave_Back (1,113): the graph emits 7 consecutive single-tile
kind="waterfall" edges up the 1:110 face (15,21)->(15,20)->...->(15,14). The builder serves only
the first (source row y=21, predicted dest (15,20)), but the actual game action settles the
avatar at the face top (15,14). verify.py:97 insists the avatar land exactly on the predicted
(15,20) -> waterfall_arrival_mismatch -> field.waterfall_done unmet -> misfire -> auto-warp out
(RUN_CHURN on live runs 0721/0722/0723). This test guards the fix that accepts arrival ascended
strictly north of the source row (only direction-N climbs exist).
"""
from types import SimpleNamespace

from pokegent.actions._exec.registry import VerifyContext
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

FACE = (15, 21)  # 1:110 Icefall face: source row y=21
GRAPH_DEST = (15, 20)  # nav graph's single +1 edge destination (mid-face)
FACE_TOP = (15, 14)  # actual whole-face landing FireRed applies


def _snapshot(avatar: tuple[int, int]) -> StateSnapshot:
    group, number = 1, 110
    identity = MapIdentity(
        group=group, number=number, name="OneIsland...", layout_id=1,
        region_section_id=0, map_type=0, map_type_name="indoor", weather=0,
        cave=1, floor_num=0, battle_type=0, music=0, biking_allowed=False,
        allow_escaping=True, allow_running=True, identity_verified=True,
    )
    layout = MapLayoutInfo(
        width=21, height=22, border_width=1, border_height=1, border=(0,),
        primary_tileset=0, secondary_tileset=0, layout_ptr=0,
    )
    ax, ay = avatar
    player = PlayerPlacement(
        save_x=ax, save_y=ay, avatar_x=ax, avatar_y=ay, prev_x=ax, prev_y=ay,
        x=ax, y=ay, position_consistent=True, facing="N", elevation=0,
        object_event_id=0, avatar_flags=0, surfing=False, underwater=False,
        biking=False, controllable_flag=True, forced=False, moving=False,
        tile_transition_state=0, running_state=0,
    )
    map_state = MapState(
        identity=identity,
        layout=layout,
        grid=MapGrid(
            columns=layout.width + 15, rows=layout.height + 14,
            blocks=tuple([0] * ((layout.width + 15) * (layout.height + 14))),
            attributes=((0, 0),),
        ),
        player=player,
        warps=(),
    )
    p = Player(name="Hermes", gender="male", tid=0, sid=0,
               map_group=group, map_num=number, map_layout_id=1,
               x=ax, y=ay, money=0, coins=0)
    return StateSnapshot.create(
        rom_profile="synthetic", snapshot_seq=1, emulator_frame=0,
        player=p, health=Health(valid=True, read_errors=()),
        flags=FlagSet(set_ids=()), vars=VarTable(nonzero=()), map=map_state,
    )


def _ctx(after: StateSnapshot) -> VerifyContext:
    return VerifyContext(
        before=_snapshot(FACE),
        after=after,
        scene=SimpleNamespace(scene_id="field.overworld", confidence=1,
                              detector="synthetic"),
        option=SimpleNamespace(id="waterfall", facts={}),
        frame=None,
        args={
            "source_x": FACE[0],
            "source_y": FACE[1],
            "destination_x": GRAPH_DEST[0],
            "destination_y": GRAPH_DEST[1],
        },
    )


def test_waterfall_climb_settling_on_face_top_verifies():
    """The whole-face climb settles the avatar at FACE_TOP(15,14), not the graph's (15,20).
    It must verify as field.waterfall_done True."""
    ctx = _ctx(_snapshot(FACE_TOP))
    assert FV.waterfall_failure_reason(ctx) is None, FV.waterfall_failure_reason(ctx)
    assert FV.waterfall_done(ctx) is True


def test_waterfall_climb_no_ascent_still_mismatches():
    """A mismatched landing that is NOT north of the source row must still fail the
    verification (preserve the old guard against non-climbs)."""
    # avatar still at source row (no ascent)
    ctx = _ctx(_snapshot(FACE))
    assert FV.waterfall_done(ctx) is False


def test_waterfall_climb_exact_dest_still_verifies():
    """The exact predicted-tile landing remains accepted (fallback must not regress)."""
    ctx = _ctx(_snapshot(GRAPH_DEST))
    assert FV.waterfall_done(ctx) is True
