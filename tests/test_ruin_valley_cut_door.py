"""Ruin Valley Dotted Hole door: Cut on the braille tile (24,25) facing north.

pret facts (src/fldeff_cut.c, ``CutMoveRuinValleyCheck``): Cut opens the door only when
``FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE`` (0x2E3) is clear, the player is on
``SIX_ISLAND_RUIN_VALLEY`` (map group 3, number 61) at (24, 25) and faces north.  The
party menu owns the field move, so the option walks to the tile, faces north and then
uses Cut through the existing party-menu macro.
"""

from types import SimpleNamespace

import pytest
from test_field_start_menu_entry import _ScriptedPerceiver, _ui
from test_probe_primitives import snapshot

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus, Tap
from pokegent.actions._exec.registry import ExecutorRegistry, StepContext, VerifierRegistry
from pokegent.actions.field import cut_door, fieldmenu, macros, verify
from pokegent.actions.field.attempts import (
    TYPED_FAILURE_LIMIT,
    AttemptLedger,
    field_failure_scope,
    typed_action_key,
)
from pokegent.actions.field.builder import FieldBuilder
from pokegent.errors import ErrorCode
from pokegent.games.gen3 import mechanics_constants as K
from pokegent.games.gen3 import mechanics_ids as I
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
from pokegent.games.gen3.firered.reader.schemas import BagItem, BagPocket, FlagSet
from pokegent.games.gen3.firered.reader.ui_schemas import SMenuInfo, TaskInfo, YesNoInfo
from pokegent.games.gen3.firered.rom.item_catalog import EffectClass
from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.options.registry import BuildContext
from pokegent.pipeline import Observation
from pokegent.state.scenes import SceneResult

RUIN_VALLEY = (3, 61)
BRAILLE_TILE = (24, 25)
FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE = 0x2E3
OPTION_ID = "cut_door:3:61"
# The plain warp option for the same door; the diagnostic and the exit carry different ids, so a
# control that only looks at one of them cannot prove the other was left alone.
_DOTTED_HOLE_WARP = "warp:3:61:0"


def _state(
    *,
    map_key: tuple[int, int] = RUIN_VALLEY,
    name: str = "SixIsland_RuinValley",
    objects: tuple[MapObject, ...] = (),
) -> MapState:
    width = height = 40
    columns = rows = width + 14  # 7-tile ring on each side, as the game's backup grid
    identity = MapIdentity(
        group=map_key[0],
        number=map_key[1],
        name=name,
        layout_id=1,
        region_section_id=0,
        map_type=0,
        map_type_name="outdoor",
        weather=0,
        cave=0,
        floor_num=0,
        battle_type=0,
        music=0,
        biking_allowed=True,
        allow_escaping=False,
        allow_running=True,
        identity_verified=True,
    )
    layout = MapLayoutInfo(
        width=width,
        height=height,
        border_width=1,
        border_height=1,
        border=(0,),
        primary_tileset=0,
        secondary_tileset=0,
        layout_ptr=0,
    )
    player = PlayerPlacement(
        save_x=20,
        save_y=30,
        avatar_x=20,
        avatar_y=30,
        prev_x=20,
        prev_y=30,
        x=20,
        y=30,
        position_consistent=True,
        facing="S",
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
    door = WarpInfo(
        index=0,
        x=24,
        y=24,
        elevation=0,
        dest_group=1,
        dest_number=115,
        dest_name="SixIsland_DottedHole_1F",
        dest_warp_id=0,
        dynamic=False,
        tile_behavior=None,
        tile_kind="door",
        trigger="door",
        trigger_direction=None,
    )
    return MapState(
        identity=identity,
        layout=layout,
        grid=MapGrid(
            columns=columns,
            rows=rows,
            blocks=tuple([0] * (columns * rows)),
            attributes=((0, 0),),
        ),
        player=player,
        warps=(door,),
        objects=objects,
    )


def _corridor_state() -> MapState:
    """Invented Ruin Valley corridor whose only exit waits behind a five-push boulder.

    No ROM layout or generated game data: floor/collision bits only, copied from the existing
    synthetic boulder fixtures.  The Dotted Hole objective does not need this unrelated exit,
    so keeping its plan proves the closed Cut gate no longer suppresses every boulder.
    """
    width = height = 16
    floor = 1
    row = 5
    floors = {(x, row) for x in range(1, 12)} | {(x, row + 1) for x in range(1, 7)}
    blocks = [0x3FF] * ((width + 14) * (height + 14))
    for y in range(height):
        for x in range(width):
            blocks[(y + 7) * (width + 14) + x + 7] = (
                (floor | (3 << 12))
                if (x, y) in floors
                else (floor | (1 << 10) | (3 << 12))
            )
    live = LiveObject(
        slot=1, local_id=1, x=10, y=row, prev_x=10, prev_y=row, initial_x=10,
        initial_y=row, facing=None, elevation=3, invisible=False, off_screen=False,
        moving=False, range_x=0, range_y=0, map_group=RUIN_VALLEY[0],
        map_number=RUIN_VALLEY[1], graphics_id=97, movement_type=0,
    )  # fmt: skip
    boulder = MapObject(
        local_id=1, graphics_id=97, role="boulder", x=10, y=row, elevation=3,
        movement_type=0, movement_type_name="none", range_x=0, range_y=0,
        trainer_type=0, trainer_range=0, script_ptr=None, hidden_flag_id=0,
        hidden_flag_set=None, source="template+live", live=live, blocks_tile=True,
    )  # fmt: skip
    return MapState(
        identity=MapIdentity(
            group=RUIN_VALLEY[0], number=RUIN_VALLEY[1], name="SixIsland_RuinValley",
            layout_id=1, region_section_id=0, map_type=0, map_type_name="cave",
            weather=0, cave=0, floor_num=0, battle_type=0, music=0,
            biking_allowed=False, allow_escaping=False, allow_running=True,
            identity_verified=True,
        ),  # fmt: skip
        layout=MapLayoutInfo(
            width=width, height=height, border_width=1, border_height=1, border=(0,),
            primary_tileset=0, secondary_tileset=0, layout_ptr=0,
        ),  # fmt: skip
        grid=MapGrid(
            columns=width + 14, rows=height + 14, blocks=tuple(blocks),
            attributes=((floor, MB["MB_NORMAL"]),),
        ),  # fmt: skip
        player=PlayerPlacement(
            save_x=11, save_y=row, avatar_x=11, avatar_y=row, prev_x=11, prev_y=row,
            x=11, y=row, position_consistent=True, facing="W", elevation=3,
            object_event_id=0, avatar_flags=0, surfing=False, underwater=False,
            biking=False, controllable_flag=True, forced=False, moving=False,
            tile_transition_state=0, running_state=0,
        ),  # fmt: skip
        objects=(boulder,),
        warps=(
            WarpInfo(
                index=0, x=1, y=row, elevation=3, dest_group=3, dest_number=60,
                dest_name="SixIsland_RuinValley_Other", dest_warp_id=0, dynamic=False,
                tile_behavior=MB["MB_NORMAL"], tile_kind="cave_door", trigger="step",
                trigger_direction=None,
            ),
        ),  # fmt: skip
        strength_active=True,
    )


def _blocker() -> MapObject:
    return MapObject(
        local_id=1,
        graphics_id=1,
        template_graphics_id=1,
        role="npc",
        x=BRAILLE_TILE[0],
        y=BRAILLE_TILE[1],
        elevation=0,
        movement_type=0,
        movement_type_name="face_up",
        range_x=0,
        range_y=0,
        trainer_type=0,
        trainer_range=0,
        script_ptr=0x100,
        hidden_flag_id=0,
        hidden_flag_set=None,
        source="template",
        live=None,
        blocks_tile=True,
    )


def _snapshot(
    *,
    state: MapState | None = None,
    flags: tuple[int, ...] = (),
    carrier: bool = True,
    badges: tuple[int, ...] = (K.BADGE_CASCADE,),
    flags_readable: bool = True,
    cut_pp: int = 15,
    is_egg: bool = False,
):
    base = snapshot()
    party = (
        (
            SimpleNamespace(
                slot=0,
                species=6,
                is_egg=is_egg,
                moves=(SimpleNamespace(move_id=I.MOVE_CUT, pp=cut_pp),),
            ),
        )
        if carrier
        else ()
    )
    return base.model_copy(
        update={
            "map": state or _state(),
            "party": party,
            "player": base.player.model_copy(update={"badges": badges}),
            "flags": FlagSet(set_ids=tuple(sorted(flags))) if flags_readable else None,
        }
    )


def _options(snap) -> tuple:
    draft = FieldBuilder(field_menu=False).build(
        BuildContext(
            snapshot=snap,
            scene=SceneResult(scene_id="field.free", confidence=1, detector="synthetic"),
        )
    )
    return draft.options


def _cut_door(snap):
    return [option for option in _options(snap) if option.id == OPTION_ID]


def test_offered_with_cut_usable_flag_clear_and_on_the_map():
    doors = _cut_door(_snapshot())

    assert len(doors) == 1
    option = doors[0]
    assert option.chooseable
    assert option.executor_ref == "field.use_cut_door"
    assert dict(option.executor_args) == {
        "x": BRAILLE_TILE[0],
        "y": BRAILLE_TILE[1],
        "direction": "N",
        "party_slot": 0,
        "move_id": I.MOVE_CUT,
    }
    assert option.postcondition_ref == "field.cut_door_done"
    target = option.facts["target"]
    assert target["kind"] == "tile"
    assert tuple(target["at"]) == BRAILLE_TILE
    assert target["facing"] == "N"
    assert option.facts["field_move"] == "cut"


def test_absent_on_another_map():
    other = _state(map_key=(3, 60), name="SixIsland_RuinValley_Other")
    assert _cut_door(_snapshot(state=other)) == []


def test_absent_when_the_flag_is_already_set():
    snap = _snapshot(flags=(FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE,))
    assert _cut_door(snap) == []


def test_absent_when_flags_are_unreadable():
    assert _cut_door(_snapshot(flags_readable=False)) == []


def test_absent_without_a_cut_carrier():
    assert _cut_door(_snapshot(carrier=False)) == []


def test_zero_battle_pp_carrier_gets_the_same_door_option_as_a_positive_pp_one():
    """The ROM's party-menu Cut checks move identity, not battle PP (#807)."""
    zero, = _cut_door(_snapshot(cut_pp=0))
    positive, = _cut_door(_snapshot(cut_pp=15))
    assert zero.chooseable
    assert dict(zero.executor_args) == dict(positive.executor_args)
    assert zero.postcondition_ref == positive.postcondition_ref


def test_zero_pp_cut_carrier_offers_no_lesson_and_no_pp_diagnostic():
    snap = _at_cut_gate((I.MOVE_CUT, 0, 0, 0))
    member = snap.party[0]
    zero_pp = SimpleNamespace(
        **{**vars(member), "moves": (SimpleNamespace(move_id=I.MOVE_CUT, pp=0),)}
    )
    snap = snap.model_copy(update={"party": (zero_pp,)})
    options = _goal_options(snap)
    assert not [o for o in options if o.executor_ref == "field.teach_hm"]
    assert not [o for o in options if o.facts.get("capability") == "cut"]
    assert [o for o in options if o.id == OPTION_ID and o.chooseable]


def test_zero_pp_cut_carrier_still_needs_the_badge_and_a_non_egg_member():
    assert _cut_door(_snapshot(cut_pp=0, badges=())) == []
    assert _cut_door(_snapshot(cut_pp=0, is_egg=True)) == []


def test_absent_without_the_cascade_badge():
    assert _cut_door(_snapshot(badges=())) == []


def _blocking_obstacle() -> MapObject:
    """A Cut-TREE-seat occupying the braille tile (an obstacle role, not a standing NPC).

    A real obstruction (role ``cut_tree``) on the stand is NOT the static-Scientist
    occupancy conflict, so it must keep the route (and the option) firmly closed.
    """
    return _blocker().model_copy(update={"role": "cut_tree", "graphics_id": 97})


def test_absent_when_the_static_npc_on_the_tile_is_unverifiable():
    """Fail closed on the stand when the occupying static body cannot be verified stale.

    ``_blocker()`` is the pret map-data static Scientist at (24,25), but its hide state is
    UNVERIFIABLE (``hidden_flag_set=None``, ``blocks_tile=True`` → ``blocks_navigation`` True).
    Per the corrected design the tile must stay blocked unless the occupant is *verified*
    stale/hidden (flag set, or non-colliding) — never loosen the route on an unknown.  The
    offerable, stale-verified case is covered by ``test_not_offered_without_relaxation...``.
    """
    blocked = _state(objects=(_blocker(),))
    doors = _cut_door(_snapshot(state=blocked))
    assert len(doors) == 0


def test_absent_when_a_non_npc_obstacle_seals_the_braille_tile():
    """Fail closed: the static-scientist exception never loosens a real obstruction.

    A Cut-tree / smash-rock seat (obstacle role) on the braille tile is not the static
    Scientist occupancy conflict, so the option must stay absent.  This guards that the
    fix only resolves the one map-data NPC conflict and does not loosen reachability.
    """
    sealed = _state(objects=(_blocking_obstacle(),))
    assert _cut_door(_snapshot(state=sealed)) == []


def _corridor_path_state() -> MapState:
    """A one-tile corridor reaching the braille stand, sealed by an unrelated static NPC.

    A horizontal floor corridor on row y=25 from x=20..25 with collision walls above/below,
    so the ONLY route to the stand (24,25) passes through (23,25).  An unrelated static NPC
    (a passer-by, NOT the door Scientist) occupies that single corridor tile.
    """
    width = 40
    ring = 7
    n = width + 14
    floor = 1 | (3 << 12)          # 0x3001  walk floor, elev 3
    wall = 1 | (1 << 10) | (3 << 12)  # 0x3401  collision wall
    blocks = [wall] * (n * n)
    for gx in range(20, 26):       # corridor tiles on row 25, incl. stand (24,25)
        blocks[(25 + ring) * n + (gx + ring)] = floor
    passer = _blocker().model_copy(update={"x": 23, "y": 25, "local_id": 2})
    st = _state(map_key=RUIN_VALLEY, name="SixIsland_RuinValley", objects=(passer,))
    return st.model_copy(update={
        "grid": MapGrid(
            columns=n, rows=n, blocks=tuple(blocks),
            attributes=((floor, MB["MB_NORMAL"]), (wall, MB["MB_NORMAL"])),
        ),
        "player": st.player.model_copy(update={
            "save_x": 20, "save_y": 25, "avatar_x": 20, "avatar_y": 25,
            "prev_x": 20, "prev_y": 25, "x": 20, "y": 25, "position_consistent": True,
            "facing": "E", "elevation": 3, "controllable_flag": True, "moving": False,
        }),
        "objects": (passer,),
    })


def test_absent_when_an_unrelated_static_npc_in_a_one_tile_corridor_seals_the_stand():
    """The static-scientist waiver must open ONLY the door's own stand tile.

    An unrelated static NPC standing on the single corridor tile leading to the stand must
    keep the route (and the option) firmly closed.  A route-wide ``statics=False`` fallback
    would silently route through this unrelated passer-by, which is a legality-contract
    violation (the NAVIGATION must never treat just any standing body as open).
    """
    sealed = _corridor_path_state()
    assert _cut_door(_snapshot(state=sealed)) == []


def test_not_offered_without_relaxation_when_the_stale_scientist_is_the_only_blocker():
    """Default ``statics=True`` planning reaches the stand with no constraint downgrade.

    A VERIFIED-STALE Scientist (its ROM hide flag set -> ``blocks_navigation`` False) is not
    a navigation blocker at all, so the default navigator already reaches (24,25).  The cut
    must NOT rely on a broad ``statics=False`` relaxation to be offerable here.
    """
    stale = _state(
        objects=(_blocker().model_copy(update={"hidden_flag_set": True}),),
    )
    from pokegent.actions.field import nav as _N
    from pokegent.actions.field import targets as _T
    nav = _N.Navigator(stale)
    plan = _T.plan_target(nav, nav.search(), cut_door.target(OPTION_ID))
    assert plan is not None
    doors = _cut_door(_snapshot(state=stale))
    assert len(doors) == 1
    assert doors[0].chooseable


def test_executor_and_verifier_are_registered():
    refs = {spec.ref for spec in macros.executor_specs()}
    assert "field.use_cut_door" in refs
    specs = {spec.ref: spec for spec in verify.verifier_specs()}
    assert "field.cut_door_done" in specs


def test_verifier_waits_for_the_door_flag():
    spec = {s.ref: s for s in verify.verifier_specs()}["field.cut_door_done"]
    clear = SimpleNamespace(after=_snapshot())
    opened = SimpleNamespace(after=_snapshot(flags=(FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE,)))
    unreadable = SimpleNamespace(after=_snapshot(flags_readable=False))

    assert spec.predicate(clear) is False
    assert spec.predicate(unreadable) is False
    assert spec.predicate(opened) is True


_DOTTED_HOLE_GOAL = ResolvedObjective(
    objective=Objective(
        objective_id="reach_sixisland_dottedhole_1f", revision=1, kind="reach",
        target=Target(map="SixIsland_DottedHole_1F"),
    ),
    target=ResolvedTarget(group=1, number=115, map_name="SixIsland_DottedHole_1F"),
    probes=(),
)


class _Learnset:
    def tmhm_move(self, item):
        return I.MOVE_CUT if item == 339 else None

    def can_learn_tmhm(self, species, item):
        return species == 6 and item == 339

    def move(self, move):
        return SimpleNamespace(
            name=f"synthetic move {move}",
            power={10: 40, 17: 25, 20: 0, 45: 0, I.MOVE_STRENGTH: 80}[move],
        )


def _at_cut_gate(moves, *, species=6, hm=True, badge=True, boulder=False, flags=()):
    objects = (
        _blocker().model_copy(update={"role": "boulder", "graphics_id": 97, "x": 22, "y": 30}),
    ) if boulder else ()
    snap = _snapshot(
        state=_state(objects=objects), carrier=False, flags=flags,
        badges=(K.BADGE_CASCADE, K.BADGE_RAINBOW) if badge else (K.BADGE_RAINBOW,),
    )
    ui = _ui()
    field = ui.field.model_copy(update={"forced_movement": False})
    return snap.model_copy(update={
        "ui": ui.model_copy(update={"field": field}),
        "party": (SimpleNamespace(
            slot=0, species=species, personality=3, is_egg=False,
            moves=tuple(SimpleNamespace(move_id=move, pp=10 if move else 0) for move in moves),
        ),),
        "bag": (
            BagPocket(pocket="tms_hms", capacity=58,
                      items=(BagItem(item_id=339, quantity=1),) if hm else ()),
            BagPocket(pocket="key_items", capacity=30, items=(BagItem(item_id=364, quantity=1),)),
        ),
    })


def _with_member(snap, slot: int, **changes):
    return snap.model_copy(update={
        "party": tuple(
            SimpleNamespace(**{**vars(member), **changes}) if member.slot == slot else member
            for member in snap.party
        ),
    })


def _with_moves(snap, moves_by_slot: dict[int, tuple[int, ...]]):
    party = tuple(
        SimpleNamespace(
            **{
                **vars(member),
                "moves": tuple(
                    SimpleNamespace(move_id=move_id, pp=10)
                    for move_id in moves_by_slot.get(
                        member.slot, tuple(int(move.move_id) for move in member.moves)
                    )
                ),
            }
        )
        for member in snap.party
    )
    return snap.model_copy(update={"party": party})


def _teaching_snapshot(moves=(10, 17, 45, 70)):
    """Two members: slot 0 is not Cut-compatible; slot 1 is the exact target."""
    snap = _at_cut_gate((I.MOVE_STRENGTH, 0, 0, 0), species=5)
    party = (
        SimpleNamespace(
            slot=0, species=5, personality=0x1111, is_egg=False, nickname="Lead",
            moves=(SimpleNamespace(move_id=I.MOVE_STRENGTH, pp=10),),
        ),
        SimpleNamespace(
            slot=1, species=6, personality=0x2222, is_egg=False, nickname="Cut target",
            moves=tuple(SimpleNamespace(move_id=move, pp=10) for move in moves),
        ),
    )
    return snap.model_copy(update={"party": party})


def _target_ui(slot_id: int):
    ui = _ui(callback="CB2_UpdatePartyMenu", menu_type="party_menu", party={
        "exit_callback": {"ptr": 0x08000101, "name": "CB2_ReturnToField"},
        "task": {"ptr": 0x08000201, "name": "Task_HandleChooseMonInput"},
        "menu_type": 0, "layout": 0, "slot_id": slot_id, "slot_id2": 0,
        "action": 3, "action_name": "use_item", "bag_item": 0,
        "active_hint": True, "item_id": 339,
    })
    task = TaskInfo(
        slot=0, func=ui.menu.party.task, priority=0, prev=0xFE, next=0xFF,
        data=(0,) * 16,
    )
    return ui.model_copy(update={"tasks": ui.tasks.model_copy(update={"active": (task,)})})


def _prompt_ui():
    ui = _ui(menu_type="dialog.yes_no")
    yes_no = YesNoInfo(
        window_id=1, window_in_use=True, task_active=True, input_ready=True,
        field_prompt_open=False,
    )
    choice = SMenuInfo(
        left=0, top=0, cursor_pos=0, min_cursor_pos=0, max_cursor_pos=1,
        window_id=1, font_id=0, option_width=1, option_height=1, columns=1, rows=2,
        window_in_use=True, consistent=True,
    )
    return ui.model_copy(update={
        "menu": ui.menu.model_copy(update={"yes_no": yes_no, "menu": choice}),
    })


def _summary_ui(cursor=0):
    ui = _ui(callback="obs_cb2_pokemon_summary_screen", menu_type="party.summary")
    return ui.model_copy(update={
        "menu": ui.menu.model_copy(
            update={"summary_screen_open": True, "summary_cursor": cursor}
        ),
    })


class _LessonCatalog:
    def __init__(self):
        self.tables = _Learnset()

    @staticmethod
    def item(_item_id):
        return SimpleNamespace(capability=SimpleNamespace(
            effects=(EffectClass.TEACH_MOVE,), consumable=False, field_action=None,
        ))


class _LessonActor:
    """Scripted RAM/UI for the real executor: each asserted input opens the next frame."""

    min_fps = 60.0
    wall_slack_s = 5.0

    def __init__(self, views):
        self.views = views
        self.stage = "target0"
        self.snap = views["target0"]
        self.taps = []
        self.summary_taps = []
        self.frames = 0

    def observe(self):
        scenes = {
            "target0": "party.list", "target1": "party.list",
            "prompt": "dialog.yes_no", "summary": "party.summary",
            "summary_changed": "party.summary", "field": "field.free",
        }
        return Observation(self.snap, SceneResult(scene_id=scenes[self.stage], confidence=1))

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        self.taps.append(buttons)
        if self.stage == "target0":
            assert buttons == "down"
            self.stage, self.snap = "target1", self.views["target1"]
        elif self.stage == "target1":
            assert buttons == "a"
            self.stage, self.snap = "prompt", self.views["prompt"]
        elif self.stage == "prompt":
            assert buttons == "a"
            self.stage, self.snap = "summary", self.views["summary"]
        elif self.stage == "summary":
            assert buttons in {"down", "a"}
            self.summary_taps.append(buttons)
            if len(self.summary_taps) == 1:
                return hold_frames  # the screen still opens: this press is lost
            if buttons == "a":
                self.stage, self.snap = "summary_changed", self.views["summary_changed"]
            else:
                cursor = self.snap.ui.menu.summary_cursor + 1
                self.snap = self.snap.model_copy(update={"ui": _summary_ui(cursor)})
        else:
            raise AssertionError(f"unexpected {buttons!r} input at {self.stage}")
        return hold_frames

    def advance_frames(self, frames):
        self.frames += frames
        if self.stage == "summary_changed" and frames >= 600:
            self.stage, self.snap = "field", self.views["field"]
        return frames

    def release_all(self):
        return None


def _run_cut_lesson(monkeypatch, snap, final_moves):
    initial = _with_moves(snap, {1: (10, 17, 45, 70)})
    final = _with_moves(snap, {1: tuple(final_moves)})
    views = {
        "target0": initial.model_copy(update={"ui": _target_ui(0)}),
        "target1": initial.model_copy(update={"ui": _target_ui(1)}),
        "prompt": initial.model_copy(update={"ui": _prompt_ui()}),
        "summary": initial.model_copy(update={"ui": _summary_ui()}),
        "summary_changed": final.model_copy(update={"ui": _summary_ui()}),
        "field": final.model_copy(update={"ui": _ui()}),
    }
    actor = _LessonActor(views)

    def begin_at_target(_self, _ctx):
        if False:  # pragma: no cover - make this a generator like the real macro
            yield
        return actor.observe()

    monkeypatch.setattr(macros.FieldMacros, "_begin_teach_tm", begin_at_target)
    lesson, = (o for o in _goal_options(initial) if o.executor_ref == "field.teach_hm")
    catalog = _LessonCatalog()
    executors = ExecutorRegistry()
    for spec in macros.executor_specs(item_catalog=catalog):
        executors.register(spec)
    verifiers = VerifierRegistry()
    for spec in verify.verifier_specs(item_catalog=catalog):
        verifiers.register(spec)
    executor = Executor(
        actor, executors, verifiers, _ScriptedPerceiver(actor.observe),
        clock=lambda: 0.0, interrupt_requested=lambda: False,
    )
    ctx = StepContext(
        lesson, lesson.executor_args, None, initial,
        SceneResult(scene_id="field.free", confidence=1, detector="synthetic"),
    )
    result = executor._run(
        executors.get(lesson.executor_ref), verifiers.get(lesson.postcondition_ref), ctx, {},
    )
    return actor, lesson, result


def _goal_options(snap, goal=_DOTTED_HOLE_GOAL, ledger=None):
    draft = FieldBuilder(
        field_menu=False, tables=_Learnset(), objectives=lambda _: goal, ledger=ledger,
    ).build(
        BuildContext(
            snapshot=snap,
            scene=SceneResult(scene_id="field.free", confidence=1, detector="synthetic"),
            goal_id=goal.objective.objective_id,
        )
    )
    return draft.options


@pytest.mark.parametrize("moves,forget", [((10, 0, 0, 0), 0), ((10, 17, 45, 70), 45)])
def test_cut_gate_offers_typed_hm01_teaching_as_the_next_objective_step(moves, forget):
    options = _goal_options(_at_cut_gate(moves))
    teach, = (o for o in options if o.chooseable and o.executor_ref == "field.teach_hm")
    assert teach.facts["serves_goal"] is True
    assert teach.facts["next_route_step"] is True
    assert teach.irreversible and teach.effect_description
    assert dict(teach.executor_args) == {
        "item_id": 339, "move_id": I.MOVE_CUT, "party_slot": 0, "forget_move": forget,
        "target_personality": 3,
    }
    specs = {spec.ref: spec for spec in macros.executor_specs()}
    assert specs[teach.executor_ref].check_args(teach.executor_args) is None


@pytest.mark.parametrize("missing,changes", [
    ("compatible_party_member", {"species": 5}),
    ("hm01", {"hm": False}),
    ("cascade_badge", {"badge": False}),
])
def test_cut_gate_names_the_missing_prerequisite(missing, changes):
    options = _goal_options(_at_cut_gate((I.MOVE_STRENGTH, 0, 0, 0), **changes))
    diagnostic, = (o for o in options if o.facts.get("capability") == "cut")
    assert not diagnostic.chooseable
    assert diagnostic.facts["reason"] == "missing_capability"
    assert missing in diagnostic.facts["missing"]


def test_existing_cut_carrier_needs_only_the_missing_badge():
    options = _goal_options(_at_cut_gate((I.MOVE_CUT, 0, 0, 0), hm=False, badge=False))
    diagnostic, = (o for o in options if o.facts.get("capability") == "cut")
    assert tuple(diagnostic.facts["missing"]) == ("cascade_badge",)


def test_cut_gate_claims_no_missing_prerequisite_when_the_badge_state_is_unreadable():
    """An unreadable player block must not be reported as a proven missing Cascade Badge."""
    unreadable = _at_cut_gate((I.MOVE_STRENGTH, 0, 0, 0)).model_copy(update={"player": None})
    diagnostic, = (o for o in _goal_options(unreadable) if o.facts.get("capability") == "cut")
    assert not diagnostic.chooseable
    assert diagnostic.facts["reason"] == "capability_unknown"
    assert list(diagnostic.facts["missing"]) == []
    assert "Cascade Badge" not in diagnostic.description


def test_cut_gate_does_not_replace_the_only_damaging_move():
    options = _goal_options(_at_cut_gate((10, I.MOVE_FLY, I.MOVE_SURF, I.MOVE_FLASH)))
    diagnostic, = (o for o in options if o.facts.get("capability") == "cut")
    assert not diagnostic.chooseable
    assert "safe_move_slot" in diagnostic.facts["missing"]


def test_cut_gate_only_closes_the_dotted_hole_warp():
    snap = _at_cut_gate((I.MOVE_STRENGTH, 0, 0, 0), species=5, boulder=True)
    options = _goal_options(snap)
    assert any(o.chooseable and o.id.startswith("strength:") for o in options)
    door, = (o for o in options if o.id == "warp:3:61:0")
    assert not door.chooseable
    assert door.facts["reason"] == "cut_door_closed"


def test_cut_gate_keeps_an_independent_boulder_exit():
    """Negative control: the Dotted Hole gate must not erase an unrelated boulder exit.

    The invented corridor's only exit needs five pushes to clear.  The Cut lesson is also
    offered, so the old ``needs_cut`` branch dropped every boulder plan even though the
    objective does not need that exit.
    """
    snap = _at_cut_gate((I.MOVE_STRENGTH, 0, 0, 0)).model_copy(
        update={"map": _corridor_state()},
    )
    options = _goal_options(snap)
    teach, = (o for o in options if o.chooseable and o.executor_ref == "field.teach_hm")
    assert teach.facts["serves_goal"] is True
    plan, = (o for o in options if o.chooseable and o.id.startswith("boulder_plan:"))
    assert plan.id == "boulder_plan:SixIsland_RuinValley:warp:0"
    assert plan.facts["pushes"] >= 4
    assert plan.facts["serves_goal"] is False
    warp, = (o for o in options if o.id == "warp:3:61:0")
    assert not warp.chooseable
    assert warp.facts["reason"] == "needs_field_move"


def test_cut_gate_demotes_only_the_boulder_plan_the_ledger_proved_failed():
    """The closed gate is not the demotion rule; the scoped ledger still is.

    The unrelated boulder exit stays chooseable until it has failed twice for the same
    target, approach and map state, and then only that plan is retired.
    """
    snap = _at_cut_gate((I.MOVE_STRENGTH, 0, 0, 0)).model_copy(
        update={"map": _corridor_state()},
    )
    ledger = AttemptLedger()
    plan, = (o for o in _goal_options(snap, ledger=ledger)
             if o.chooseable and o.id.startswith("boulder_plan:"))
    scope = field_failure_scope(snap, _DOTTED_HOLE_GOAL.objective.objective_id, None)
    for _ in range(TYPED_FAILURE_LIMIT):
        ledger.record_typed_outcome(
            scope, typed_action_key(snap, plan), ErrorCode.E_WAIT_TIMEOUT_FRAMES,
            clear=False, window=8,
        )
    after = _goal_options(snap, ledger=ledger)
    retired, = (o for o in after if o.id == plan.id)
    assert not retired.chooseable
    assert retired.facts["reason"] == "repeated_failure"
    # The unrelated failure never touches the Cut lesson that the objective does need.
    teach, = (o for o in after if o.executor_ref == "field.teach_hm")
    assert teach.chooseable


def test_after_teaching_cut_the_braille_door_serves_the_objective():
    options = _goal_options(_at_cut_gate((10, I.MOVE_CUT, 0, 0)))
    door, = (o for o in options if o.chooseable and o.id == OPTION_ID)
    assert door.facts["serves_goal"] is True
    assert not any(o.executor_ref == "field.teach_hm" for o in options)


def test_open_door_needs_no_cut_lesson_or_diagnostic():
    snap = _at_cut_gate((10, 0, 0, 0), flags=(FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE,))
    options = _goal_options(snap)
    assert any(o.chooseable and o.id == "warp:3:61:0" for o in options)
    assert not any(o.id.startswith(("teach_cut:", "missing_capability:cut")) for o in options)


def test_cut_lesson_executor_starts_only_after_fresh_party_proof():
    snap = _at_cut_gate((10, 17, 45, I.MOVE_STRENGTH))
    lesson, = (o for o in _goal_options(snap) if o.executor_ref == "field.teach_hm")
    ctx = SimpleNamespace(
        snapshot=snap, option=lesson, args=lesson.executor_args,
        scene=SceneResult(scene_id="field.free", confidence=1, detector="synthetic"),
    )
    specs = macros.executor_specs(item_catalog=SimpleNamespace(tables=_Learnset()))
    teach = next(spec.fn for spec in specs if spec.ref == lesson.executor_ref)
    first = next(teach(ctx))
    assert isinstance(first, Tap) and first.buttons == "start"

    ctx.snapshot = _at_cut_gate((10, 17, 45, I.MOVE_STRENGTH), species=5)
    with pytest.raises(RuntimeError, match="Cut lesson changed before input"):
        next(teach(ctx))


def test_cut_lesson_teaches_the_exact_party_target_and_chosen_replacement(monkeypatch):
    final = (10, 17, I.MOVE_CUT, 70)
    actor, lesson, result = _run_cut_lesson(
        monkeypatch, _teaching_snapshot(), final_moves=final,
    )
    assert result.status is ActionStatus.APPLIED, (result.reason, actor.taps)
    assert result.verified_outcome is True
    # Party target selection walks slot 0 -> slot 1 and confirms only that cursor position.
    assert actor.taps[:2] == ["down", "a"]
    assert dict(lesson.executor_args) == {
        "item_id": 339, "move_id": I.MOVE_CUT, "party_slot": 1,
        "forget_move": 45, "target_personality": 0x2222,
    }
    # The walk follows the cursor to the chosen move (index 2), whatever press was lost.
    assert actor.summary_taps == ["down", "down", "down", "a"]
    assert tuple(int(move.move_id) for move in actor.snap.party[1].moves) == final
    # HM01 is reusable: the terminal proof keeps the verified quantity.
    assert fieldmenu.quantity(actor.snap, I.ITEM_HM01_CUT) == 1


def test_cut_lesson_aborts_when_the_verified_target_changes_before_input():
    """A lesson that no longer matches fresh RAM must not be executed blindly."""
    snap = _teaching_snapshot()
    lesson, = (o for o in _goal_options(snap) if o.executor_ref == "field.teach_hm")
    catalog = _LessonCatalog()
    teach = next(
        spec.fn for spec in macros.executor_specs(item_catalog=catalog)
        if spec.ref == lesson.executor_ref
    )
    ctx = SimpleNamespace(
        snapshot=snap, option=lesson, args=dict(lesson.executor_args),
        scene=SceneResult(scene_id="field.free", confidence=1, detector="synthetic"),
    )
    reordered = _with_member(snap, 1, species=5)
    assert isinstance(next(teach(ctx)), Tap)
    # The target stopped being Cut-compatible between verification and input.  The option's own
    # args still look valid, so only the fresh re-proof can refuse the lesson.
    ctx.snapshot = reordered
    with pytest.raises(RuntimeError, match="Cut lesson changed before input"):
        next(teach(ctx))


def _capability_claims(options) -> list:
    """Every option that says something provable about the Cut capability."""
    return [o for o in options if "capability" in o.facts]


def test_unreadable_flags_never_prove_the_door_is_closed():
    """``gate_closed`` needs readable flags: an unreadable block is UNKNOWN, not closed.

    The review objection was that an unreadable flag block mapped to "closed" and so produced a
    proven ``missing Cut`` claim.  Unknown door state may neither claim a missing capability nor
    demote the exit it cannot read.
    """
    snap = _at_cut_gate((I.MOVE_STRENGTH, 0, 0, 0), species=5).model_copy(
        update={"flags": None}
    )
    options = _goal_options(snap)
    assert _capability_claims(options) == []
    assert [o for o in options if o.id == OPTION_ID] == []
    door, = (o for o in options if o.id == _DOTTED_HOLE_WARP)
    assert door.chooseable
    assert "reason" not in door.facts


def test_a_closed_door_off_the_objective_is_not_a_missing_capability():
    """The claim only holds where the door serves the objective.

    Same closed braille door, same missing Cut, but the goal is a ledge elsewhere on the map:
    the planner must not turn an unrelated closed door into a "go learn Cut" claim.
    """
    elsewhere = ResolvedObjective(
        objective=Objective(
            objective_id="reach_sixisland_ruinvalley_ledge",
            revision=1,
            kind="reach",
            target=Target(map="SixIsland_RuinValley"),
        ),
        target=ResolvedTarget(group=1, number=60, map_name="SixIsland_RuinValley"),
        probes=(),
    )
    snap = _at_cut_gate((I.MOVE_STRENGTH, 0, 0, 0), species=5)
    assert _capability_claims(_goal_options(snap, goal=elsewhere)) == []


def test_an_unreachable_braille_stand_is_a_reachability_blocker_not_a_missing_capability():
    """A closed gate you cannot walk up to proves nothing about the capability.

    The braille stand stays sealed by an unrelated static NPC in a one-tile corridor, so the
    "missing Cut" diagnostic must be withheld (the route is the blocker); the lesson stays, as an
    independent prep action that does not need the stand.
    """
    snap = _at_cut_gate((I.MOVE_STRENGTH, 0, 0, 0), species=5).model_copy(
        update={"map": _corridor_path_state()}
    )
    options = _goal_options(snap)
    assert _capability_claims(options) == []
    assert [o for o in options if o.id == OPTION_ID] == []
    door, = (o for o in options if o.id == _DOTTED_HOLE_WARP)
    assert not door.chooseable
    assert door.facts["reason"] == "cut_door_closed"
