"""Issue #1060 / #1067: MOVE mode while carrying a Pokémon.

A swap into an occupied slot keeps the displaced Pokémon carried (holding=True), and the
storage back-out paths (log_off / back_to_pc_menu) only answer the "Continue BOX
operations?" prompt that appears with nothing carried.  The frame must not advertise
those exits as legal while carrying.

Issue #1067: FireRed's B button does NOT put the carried Pokémon back (Task_OnBPressed
only prints the holding-a-Pokemon line), so there is no B put-back verb.  The carry ends
only with a real place into an EMPTY slot: move:cancel while carrying is that place (the
first empty slot of the current box), and when the box is full the frame offers the box
pages instead.
"""

from __future__ import annotations

from typing import Any

from pokegent.actions.menu.system_flow import box as screen
from pokegent.actions.menu.system_flow import refs as R
from pokegent.actions.menu.system_flow.build_pc import pc_main
from pokegent.actions.menu.system_flow.evidence import Verdict
from pokegent.actions.menu.system_flow.policy import SystemFlowOptions
from pokegent.games.gen3.firered.reader.schemas import (
    BoxMon,
    FlagSet,
    Health,
    PartyMember,
    Player,
    StateSnapshot,
    VarTable,
)
from pokegent.games.gen3.firered.reader.storage import BOX_CAPACITY, BOX_COUNT, PokemonStorage
from pokegent.options.models import Legality
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult

_UNSET = object()


def _zero_stats() -> dict[str, int]:
    return {"hp": 0, "attack": 0, "defense": 0, "speed": 0, "sp_attack": 0, "sp_defense": 0}


def _mon(slot: int, pid: int) -> PartyMember:
    zero = _zero_stats()
    return PartyMember.model_validate(
        {
            "personality": pid,
            "ot_id": 1,
            "nickname": f"MON{pid}",
            "language": 2,
            "ot_name": "TEST",
            "markings": 0,
            "species": pid % 300 + 1,
            "held_item": 0,
            "experience": 0,
            "pp_bonuses": 0,
            "friendship": 70,
            "moves": (),
            "evs": zero,
            "ivs": zero,
            "is_egg": False,
            "ability_num": 0,
            "pokerus": 0,
            "met_location": 0,
            "met_level": 5,
            "met_game": 0,
            "pokeball": 4,
            "ot_gender": 0,
            "slot": slot,
            "status": 0,
            "level": 5,
            "hp": 20,
            "max_hp": 20,
            "stats": {**zero, "hp": 20},
            "mail": 0,
        }
    )


def _box_mon(pid: int) -> BoxMon:
    zero = _zero_stats()
    return BoxMon.model_validate(
        {
            "personality": pid,
            "ot_id": 1,
            "nickname": f"MON{pid}",
            "language": 2,
            "ot_name": "TEST",
            "markings": 0,
            "species": pid % 300 + 1,
            "held_item": 0,
            "experience": 0,
            "pp_bonuses": 0,
            "friendship": 70,
            "moves": (),
            "evs": zero,
            "ivs": zero,
            "is_egg": False,
            "ability_num": 0,
            "pokerus": 0,
            "met_location": 0,
            "met_level": 5,
            "met_game": 0,
            "pokeball": 4,
            "ot_gender": 0,
        }
    )


def _storage(holding: object, held: object, fill_box: bool = False) -> PokemonStorage:
    boxes = [list(None for _ in range(BOX_CAPACITY)) for _ in range(BOX_COUNT)]
    if fill_box:
        boxes[0] = [_box_mon(300 + slot) for slot in range(BOX_CAPACITY)]
    boxes = tuple(tuple(row) for row in boxes)
    return PokemonStorage(
        current_box=0,
        boxes=boxes,
        names=tuple(f"Box {index}" for index in range(BOX_COUNT)),
        wallpapers=tuple(range(BOX_COUNT)),
        box_option=2,
        ui_state=0,
        is_holding_mon=holding,
        held_mon=held,
        held_origin_kind="box",
        held_origin_box=0,
        held_origin_slot=0,
    )


def _frame(holding: object, held: object, fill_box: bool = False) -> dict[str, Any]:
    return {option.id: option for option in _draft(holding, held, fill_box).options}


def _snapshot(storage: PokemonStorage) -> StateSnapshot:
    return StateSnapshot.create(
        rom_profile="synthetic",
        snapshot_seq=1,
        health=Health(valid=True, confidence={}),
        player=Player(
            name="TEST",
            gender="male",
            tid=0,
            sid=0,
            map_group=0,
            map_num=0,
            map_layout_id=1,
            x=0,
            y=0,
            money=0,
            coins=0,
        ),
        party=(_mon(0, 101), _mon(1, 102)),
        flags=FlagSet(),
        vars=VarTable(),
        storage=storage,
    )


def _draft(holding: object, held: object, fill_box: bool = False):
    snapshot = _snapshot(_storage(holding, held, fill_box))
    ctx = BuildContext(
        snapshot=snapshot,
        scene=SceneResult(scene_id=R.PC_MAIN, confidence=0.95),
    )
    verdict = Verdict(R.PC_MAIN, 0.95, evidence={"menu": "pc_storage", "phase": "storage"})
    return pc_main(ctx, snapshot, verdict, SystemFlowOptions())


def test_carrying_offers_a_real_place_into_the_first_empty_slot_and_hides_the_exits():
    options = _frame(True, _box_mon(201))

    assert "move:place:party:0" in options
    cancel = options["move:cancel"]
    assert cancel.legality is Legality.LEGAL
    # Issue #1067: B does not put the carried mon back; move:cancel is a real place.
    assert cancel.executor_ref == R.REF_PC_MOVE_PLACE
    assert cancel.postcondition_ref == R.POST_PC_MOVE_PLACED
    assert cancel.executor_args == {
        "pid": 201,
        "target_kind": "box",
        "target_box": 0,
        "target_slot": 0,
    }

    assert options["log_off"].legality is Legality.UNAVAILABLE
    assert options["log_off"].executor_ref is None
    assert options["back_to_pc_menu"].legality is Legality.UNAVAILABLE
    assert options["back_to_pc_menu"].executor_ref is None


def test_carrying_in_a_full_box_offers_the_box_pages_instead_of_move_cancel():
    options = _frame(True, _box_mon(201), fill_box=True)

    assert "move:cancel" not in options
    pages = [key for key in options if key.startswith("box:")]
    assert pages == [f"box:{number}" for number in range(2, BOX_COUNT + 1)]
    page = options["box:2"]
    assert page.legality is Legality.LEGAL
    assert page.executor_ref == screen.REF_GO
    assert page.executor_args == {"box": 1}


def test_not_carrying_keeps_the_existing_cancel_and_exits():
    options = _frame(False, None)

    cancel = options["move:cancel"]
    assert cancel.legality is Legality.LEGAL
    assert cancel.executor_ref == R.REF_PC_MOVE_CANCEL

    assert options["log_off"].legality is Legality.LEGAL
    assert options["log_off"].executor_ref == R.REF_LEAVE_PC
    assert options["back_to_pc_menu"].legality is Legality.LEGAL
    assert options["back_to_pc_menu"].executor_ref == R.REF_PC_STORAGE_BACK


def test_unknown_held_state_makes_exits_unknown():
    options = _frame(None, None)

    assert "move:cancel" not in options
    assert options["log_off"].legality is Legality.UNKNOWN
    assert options["log_off"].executor_ref is None
    assert options["back_to_pc_menu"].legality is Legality.UNKNOWN


def test_carrying_summary_says_a_pokemon_is_carried_and_how_to_end_it():
    summary = _draft(True, _box_mon(201)).context["summary"]
    assert "MOVE mode: carrying" in summary
    assert "B does not put it back" in summary
    assert "first empty slot" in summary

    assert _draft(False, None).context["summary"] == "The PC storage screen is open."


def _storage_with(
    box0: dict[int, BoxMon], *, holding: object, held: object, origin_slot: int = 0
) -> PokemonStorage:
    boxes = [list(None for _ in range(BOX_CAPACITY)) for _ in range(BOX_COUNT)]
    for slot, mon in box0.items():
        boxes[0][slot] = mon
    return PokemonStorage(
        current_box=0,
        boxes=tuple(tuple(row) for row in boxes),
        names=tuple(f"Box {index}" for index in range(BOX_COUNT)),
        wallpapers=tuple(range(BOX_COUNT)),
        box_option=2,
        ui_state=0,
        is_holding_mon=holding,
        held_mon=held,
        held_origin_kind="box",
        held_origin_box=0,
        held_origin_slot=origin_slot,
    )


def _placed_predicate(monkeypatch):
    monkeypatch.delenv("FIRERED_ROM_PATH", raising=False)
    from pokegent.actions import Registries, register_all

    registries = Registries.new()
    register_all(registries)
    spec = registries.verifiers.get(R.POST_PC_MOVE_PLACED)
    assert spec is not None
    return spec.predicate


def _verify(predicate, before_storage, after_storage, args):
    from pokegent.actions._exec.registry import VerifyContext

    scene = SceneResult(scene_id=R.PC_MAIN, confidence=0.95)
    return predicate(
        VerifyContext(
            before=_snapshot(before_storage),
            after=_snapshot(after_storage),
            scene=scene,
            option=None,
            frame=None,
            args=args,
        )
    )


def test_move_placed_verifier_empty_slot_clears_holding(monkeypatch):
    """Executor/verifier outcome: a place into an EMPTY slot ends the carry."""
    predicate = _placed_predicate(monkeypatch)
    carried = _box_mon(201)
    args = {"pid": 201, "target_kind": "box", "target_box": 0, "target_slot": 0}
    before = _storage_with({}, holding=True, held=carried)
    after = _storage_with({0: carried}, holding=False, held=None)

    assert _verify(predicate, before, after, args) is True
    # Negative control: nothing changed (still carried, target still empty) never verifies.
    assert _verify(predicate, before, before, args) is False


def test_move_placed_verifier_occupied_swap_keeps_the_displaced_identity_held(monkeypatch):
    """Executor/verifier outcome: an occupied target is a swap, not a release."""
    predicate = _placed_predicate(monkeypatch)
    carried, displaced = _box_mon(201), _box_mon(202)
    args = {"pid": 201, "target_kind": "box", "target_box": 0, "target_slot": 0}
    before = _storage_with({0: displaced}, holding=True, held=carried)
    swapped = _storage_with({0: carried}, holding=True, held=displaced, origin_slot=0)

    assert _verify(predicate, before, swapped, args) is True
    # Negative controls: the carried identity must move, and the displaced mon must be the
    # one held with its origin at the target slot.
    assert _verify(predicate, before, before, args) is False
    wrong_held = _storage_with({0: carried}, holding=True, held=_box_mon(999), origin_slot=0)
    assert _verify(predicate, before, wrong_held, args) is False
    wrong_origin = _storage_with({0: carried}, holding=True, held=displaced, origin_slot=5)
    assert _verify(predicate, before, wrong_origin, args) is False
    released = _storage_with({0: carried}, holding=False, held=None)
    assert _verify(predicate, before, released, args) is False


def test_ordinary_exit_executor_refuses_while_holding_is_true_or_unknown():
    """Issue #1067 QA: revalidate fresh holding at ordinary exit execution."""
    from types import SimpleNamespace as NS

    from pokegent.actions.menu.system_flow.macros import _carried_blocks_exit

    def obs(storage):
        return NS(snapshot=NS(storage=storage))

    carrying = _storage_with({}, holding=True, held=_box_mon(201))
    assert _carried_blocks_exit(obs(carrying)) is not None
    unknown = _storage_with({}, holding=None, held=None)
    assert _carried_blocks_exit(obs(unknown)) is not None
    assert _carried_blocks_exit(obs(_storage_with({}, holding=False, held=None))) is None
    assert _carried_blocks_exit(obs(None)) is None
    # Not in MOVE mode: a missing held flag must not block the ordinary exit.
    from dataclasses import replace

    other = replace(_storage_with({}, holding=None, held=None), box_option=0)
    assert _carried_blocks_exit(obs(other)) is None
