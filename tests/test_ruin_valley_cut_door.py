"""Ruin Valley Dotted Hole door: Cut on the braille tile (24,25) facing north.

pret facts (src/fldeff_cut.c, ``CutMoveRuinValleyCheck``): Cut opens the door only when
``FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE`` (0x2E3) is clear, the player is on
``SIX_ISLAND_RUIN_VALLEY`` (map group 3, number 61) at (24, 25) and faces north.  The
party menu owns the field move, so the option walks to the tile, faces north and then
uses Cut through the existing party-menu macro.
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_field_start_menu_entry import _ui
from test_probe_primitives import snapshot

from pokegent.actions._exec.models import Tap
from pokegent.actions.field import macros, verify
from pokegent.actions.field.builder import FieldBuilder
from pokegent.games.gen3 import mechanics_constants as K
from pokegent.games.gen3 import mechanics_ids as I
from pokegent.games.gen3.firered.maps.map_schema import (
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapObject,
    MapState,
    PlayerPlacement,
    WarpInfo,
)
from pokegent.games.gen3.firered.reader.schemas import BagItem, BagPocket, FlagSet
from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult

RUIN_VALLEY = (3, 61)
BRAILLE_TILE = (24, 25)
FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE = 0x2E3
OPTION_ID = "cut_door:3:61"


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
        dest_group=3,
        dest_number=67,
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
):
    base = snapshot()
    party = (
        (
            SimpleNamespace(
                slot=0,
                species=6,
                moves=(SimpleNamespace(move_id=I.MOVE_CUT, pp=15),),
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


def test_absent_without_the_cascade_badge():
    assert _cut_door(_snapshot(badges=())) == []


def test_absent_when_the_braille_tile_is_not_reachable():
    blocked = _state(objects=(_blocker(),))
    assert _cut_door(_snapshot(state=blocked)) == []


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
    target=ResolvedTarget(group=3, number=67, map_name="SixIsland_DottedHole_1F"),
    probes=(),
)


class _Learnset:
    def tmhm_move(self, item):
        return I.MOVE_CUT if item == 339 else None

    def can_learn_tmhm(self, species, item):
        return species == 6 and item == 339

    def move(self, move):
        return SimpleNamespace(
            name=f"synthetic move {move}", power={10: 40, 17: 25, 45: 0, I.MOVE_STRENGTH: 80}[move],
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


def _goal_options(snap, goal=_DOTTED_HOLE_GOAL):
    draft = FieldBuilder(field_menu=False, tables=_Learnset(), objectives=lambda _: goal).build(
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


def test_cut_gate_does_not_replace_the_only_damaging_move():
    options = _goal_options(_at_cut_gate((10, I.MOVE_FLY, I.MOVE_SURF, I.MOVE_FLASH)))
    diagnostic, = (o for o in options if o.facts.get("capability") == "cut")
    assert not diagnostic.chooseable
    assert "safe_move_slot" in diagnostic.facts["missing"]


def test_cut_gate_stops_boulder_choices_until_cut_can_be_used():
    snap = _at_cut_gate((I.MOVE_STRENGTH, 0, 0, 0), species=5, boulder=True)
    other_goal = replace(_DOTTED_HOLE_GOAL, target=ResolvedTarget(group=3, number=68))
    assert any(
        o.chooseable and o.id.startswith("strength:") for o in _goal_options(snap, other_goal)
    )
    assert not any(
        o.chooseable and o.id.startswith(("strength:", "boulder_plan:"))
        for o in _goal_options(snap)
    )
    assert not any(o.chooseable and o.id == "warp:3:61:0" for o in _goal_options(snap))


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
