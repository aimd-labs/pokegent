"""Regression: a ChangeMap flash transition must not escalate as scene.unknown.

Symptom (live-0730, incident E_SCENE_UNKNOWN): the Player warped into the Three
Island Dunsparce Tunnel (map [3,49]). For the whole white-flash transition the
active ``gMain.callback2`` is ``CB2_ChangeMapMain`` (0x080C9BD0) with the
transition task ``Task_FlashTransition_Exit_0`` (0x080C9E30) then
``Task_FlashTransition_Exit_2`` (0x080C9EF0) in ``gTasks``, ``inBattle`` clear.
No detector claims that callback: the field classifier bails (not
``CB2_Overworld``) and the dialog family's map-load branch only knows
``CB2_LoadMap`` / ``CB2_LoadMap2`` / ``CB2_DoChangeMap`` / ... . The run
reported ``scene.unknown`` / ``no_detector_matched`` for 3 consecutive
snapshots and escalated, which paused the live lane for 8h.

Fix contract: the callback belongs to the map-load family (decompile:
``src/field_fadetransition.c`` pairs ``CB2_ChangeMapMain`` with
``Task_FlashTransition_Exit_*`` before the map is drawn), so name it in
``CALLBACK2_KINDS`` as ``map_load`` and let the existing busy
``field.map_transition`` claim cover it - the runner then waits out the fade
instead of escalating.

Synthetic, no ROM.
"""

from __future__ import annotations

from pokegent.actions import Registries, register_all
from pokegent.games.gen3.firered.reader.schemas import (
    FlagSet,
    Health,
    Player,
    StateSnapshot,
    VarTable,
)
from pokegent.games.gen3.firered.reader.ui_schemas import (
    FieldEvidence,
    FnRef,
    MainEvidence,
    MenuEvidence,
    ScriptEvidence,
    TaskEvidence,
    TaskInfo,
    TextEvidence,
    UiEvidence,
)


def _snapshot_with_callback(name: str, ptr: int, tasks=()) -> StateSnapshot:
    cb = FnRef(ptr=ptr, name=name, verified=True, thumb_rom=True)
    active = tuple(
        TaskInfo(
            slot=i,
            func=FnRef(ptr=ptr, name=t, verified=True, thumb_rom=True),
            priority=0,
            prev=0,
            next=0,
            data=(0,) * 16,
        )
        for i, t in enumerate(tasks)
    )
    ui = UiEvidence(
        valid=True,
        callback_id=name,
        main=MainEvidence(valid=True, confidence=1.0, callback2=cb, in_battle=False),
        tasks=TaskEvidence(
            valid=True,
            confidence=1.0,
            active=active,
            signatures=tuple(sorted(tasks)),
            count=len(tasks),
        ),
        text=TextEvidence(valid=True, confidence=1.0),
        script=ScriptEvidence(valid=True, confidence=1.0, running=False),
        menu=MenuEvidence(valid=True, confidence=1.0),
        field=FieldEvidence(valid=True, confidence=1.0, fade_active=True),
        confidence={"main": 1.0, "tasks": 1.0, "menu": 1.0, "field": 1.0},
    )
    return StateSnapshot.create(
        rom_profile="firered-us-rev0",
        snapshot_seq=1,
        health=Health(valid=True),
        player=Player(
            name="Test",
            gender="male",
            tid=0,
            sid=0,
            map_group=3,
            map_num=49,
            map_layout_id=0,
            x=25,
            y=1,
            money=0,
            coins=0,
        ),
        flags=FlagSet(),
        vars=VarTable(),
        ui=ui,
    )


# pret/pokefirered.sym (FireRed USA Rev 0), symbols branch:
#   080c9bd0 l 00000016 CB2_ChangeMapMain
#   080c9e30 l 0000001c Task_FlashTransition_Exit_0
#   080c9ef0 l 00000048 Task_FlashTransition_Exit_2
CHANGE_MAP = "CB2_ChangeMapMain"


def test_change_map_callback_claimed_as_transition():
    regs = Registries.new()
    register_all(regs)
    scene = regs.detectors.detect(_snapshot_with_callback(CHANGE_MAP, 0x080C9BD0))
    assert scene.scene_id == "field.map_transition"
    assert scene.busy is True


def test_change_map_with_flash_transition_tasks_claimed_as_transition():
    regs = Registries.new()
    register_all(regs)
    snap = _snapshot_with_callback(
        CHANGE_MAP, 0x080C9BD0, tasks=("Task_FlashTransition_Exit_2",)
    )
    scene = regs.detectors.detect(snap)
    assert scene.scene_id == "field.map_transition"
    assert scene.busy is True


def test_plain_overworld_still_field():
    # guard: the field callback must keep its non-busy field scene
    regs = Registries.new()
    register_all(regs)
    scene = regs.detectors.detect(_snapshot_with_callback("CB2_Overworld", 0x08055A19))
    assert scene.scene_id == "field.free"
