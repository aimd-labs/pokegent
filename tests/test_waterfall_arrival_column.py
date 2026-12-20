"""RED (waterfall arrival column): a northward move on the WRONG face must not verify.

The face-top allowance added for #712 accepts an arrival "strictly north of the source row"
and never looks at the column, so any northern tile on any other face of the same map
verifies ``field.waterfall_done``.  FireRed's climb cannot change the column: the navigation
graph emits waterfall edges with direction "N" only (``graph.py:1202`` gates ``info.waterfall``
to N), so the expected column is the column of the verified source/destination geometry.
Derive it there and fail closed when that geometry is unreadable, instead of treating a
missing key as an ascent.

The map here is synthetic (invented identity/layout/player); nothing reads a ROM or a save.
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
from pokegent.navigation import graph

GROUP, NUMBER = 1, 110
FACE = (15, 21)  # source tile at the bottom of the 1:110 waterfall face
GRAPH_DEST = (15, 20)  # the single +1-tile waterfall edge destination
FACE_TOP = (15, 14)  # where the whole-face climb actually settles
OTHER_FACE_TOP = (16, 14)  # north of the source row, but on the neighbouring column


def _snapshot(avatar: tuple[int, int]) -> StateSnapshot:
    identity = MapIdentity(
        group=GROUP, number=NUMBER, name="OneIsland_IcefallCave_Back", layout_id=1,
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
               map_group=GROUP, map_num=NUMBER, map_layout_id=1,
               x=ax, y=ay, money=0, coins=0)
    return StateSnapshot.create(
        rom_profile="synthetic", snapshot_seq=1, emulator_frame=0,
        player=p, health=Health(valid=True, read_errors=()),
        flags=FlagSet(set_ids=()), vars=VarTable(nonzero=()), map=map_state,
    )


def _ctx(after: tuple[int, int], *, args: dict | None = None, facts: dict | None = None):
    return VerifyContext(
        before=_snapshot(FACE),
        after=_snapshot(after),
        scene=SimpleNamespace(scene_id="field.overworld", confidence=1,
                              detector="synthetic"),
        option=SimpleNamespace(id="waterfall", facts=dict(facts or {})),
        frame=None,
        args=(
            {
                "source_x": FACE[0],
                "source_y": FACE[1],
                "destination_x": GRAPH_DEST[0],
                "destination_y": GRAPH_DEST[1],
            }
            if args is None
            else args
        ),
    )


def test_the_graph_only_emits_direction_n_waterfall_edges():
    """The premise of the column rule, read off the live graph code, not assumed."""
    import inspect

    source = inspect.getsource(graph)
    assert 'if info.waterfall and direction != "N":' in source


def test_a_northward_move_on_another_column_is_not_an_arrival():
    ctx = _ctx(OTHER_FACE_TOP)
    assert FV.waterfall_failure_reason(ctx) == "waterfall_arrival_mismatch"
    assert FV.waterfall_done(ctx) is False


def test_a_westward_offset_on_the_same_row_is_not_an_arrival():
    """Neither column nor row: a sideways tile must not verify either."""
    ctx = _ctx((FACE_TOP[0] - 1, FACE_TOP[1]))
    assert FV.waterfall_failure_reason(ctx) == "waterfall_arrival_mismatch"


def test_the_face_top_on_the_source_column_still_verifies():
    """Narrowness control: the #712 fix keeps working for a real whole-face climb."""
    ctx = _ctx(FACE_TOP)
    assert FV.waterfall_failure_reason(ctx) is None
    assert FV.waterfall_done(ctx) is True


def test_the_predicted_destination_tile_still_verifies():
    """Narrowness control: the graph's single +1 edge destination remains accepted."""
    ctx = _ctx(GRAPH_DEST)
    assert FV.waterfall_failure_reason(ctx) is None


def test_unreadable_geometry_fails_closed():
    """No destination and no source column: refuse to call any tile an arrival."""
    ctx = _ctx(FACE_TOP, args={})
    assert FV.waterfall_failure_reason(ctx) == "waterfall_arrival_unreadable"
    assert FV.waterfall_done(ctx) is False


def test_a_missing_source_row_is_not_an_ascent():
    """Destination known but the source row unreadable: only the exact tile is provable."""
    ctx = _ctx(FACE_TOP, args={"destination_x": GRAPH_DEST[0], "destination_y": GRAPH_DEST[1]})
    assert FV.waterfall_failure_reason(ctx) == "waterfall_arrival_mismatch"
    exact = _ctx(
        GRAPH_DEST, args={"destination_x": GRAPH_DEST[0], "destination_y": GRAPH_DEST[1]}
    )
    assert FV.waterfall_failure_reason(exact) is None
