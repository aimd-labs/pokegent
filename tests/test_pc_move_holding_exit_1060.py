"""Issue #1060: MOVE mode while carrying a Pokémon has to offer the put-back.

A swap into an occupied slot keeps the displaced Pokémon carried (holding=True), and the
storage back-out paths (log_off / back_to_pc_menu) only answer the "Continue BOX
operations?" prompt that appears with nothing carried.  The frame must not advertise
those exits as legal while carrying; it must offer move:cancel with the put-back
executor instead.
"""

from __future__ import annotations

from typing import Any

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


def _storage(holding: object, held: object) -> PokemonStorage:
    boxes = tuple(tuple(None for _ in range(BOX_CAPACITY)) for _ in range(BOX_COUNT))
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


def _frame(holding: object, held: object) -> dict[str, Any]:
    snapshot = StateSnapshot.create(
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
        storage=_storage(holding, held),
    )
    ctx = BuildContext(
        snapshot=snapshot,
        scene=SceneResult(scene_id=R.PC_MAIN, confidence=0.95),
    )
    verdict = Verdict(R.PC_MAIN, 0.95, evidence={"menu": "pc_storage", "phase": "storage"})
    draft = pc_main(ctx, snapshot, verdict, SystemFlowOptions())
    return {option.id: option for option in draft.options}


def test_carrying_offers_put_back_and_hides_the_exits():
    options = _frame(True, _box_mon(201))

    assert "move:place:party:0" in options
    cancel = options["move:cancel"]
    assert cancel.legality is Legality.LEGAL
    assert cancel.executor_ref == R.REF_PC_MOVE_PUT_BACK

    assert options["log_off"].legality is Legality.UNAVAILABLE
    assert options["log_off"].executor_ref is None
    assert options["back_to_pc_menu"].legality is Legality.UNAVAILABLE
    assert options["back_to_pc_menu"].executor_ref is None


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
