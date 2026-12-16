"""A parked waitstate script with the field still settling must be a busy claim, not unknown.

live-0874/0875/0876 death frame (One Island Kindle Road, map [3,45]):

* ``CB2_Overworld``, ``script.running=True``, ``status_name="waiting"``, ``mode_name="bytecode"``,
  ``controls_locked=False`` -- a parked waitstate script;
* ``field.moving=True`` -- the avatar is mid-step (the walk action of the policy just landed);
* ``warp_pending=False``, ``fade_active=False``, no task kinds, no printer.

The field family withholds ``field.free`` on this frame (the #487 guard: a mid-step parked script
is not decision-ready) and defers to the dialog family, which claims ``field.scripted_movement`` /
``field.map_transition`` only for a LOCKED script. Nobody claims -> ``scene.unknown`` /
``no_detector_matched``; three consecutive polls inside the ~16-frame step animation escalate
``E_SCENE_UNKNOWN`` and the run dies rc=1.

Fix: the dialog family's busy phases claim the settling phases of a running unlocked script
(``field.scripted_movement`` for a mid-step, ``field.map_transition`` for a fade / pending warp).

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
    TextEvidence,
    UiEvidence,
)


def _parked_snapshot(
    *,
    moving: bool | None = True,
    turning: bool | None = False,
    warp_pending: bool | None = False,
    fade_active: bool | None = False,
    running: bool = True,
) -> StateSnapshot:
    """A parked bytecode script with the controls released (the #486/#487 fixture shape)."""
    cb = FnRef(ptr=0x08100001, name="CB2_Overworld", verified=True, thumb_rom=True)
    ui = UiEvidence(
        valid=True,
        callback_id="CB2_Overworld",
        main=MainEvidence(valid=True, confidence=1.0, callback2=cb, in_battle=False),
        tasks=TaskEvidence(valid=True, confidence=1.0, active=(), signatures=(), count=0),
        text=TextEvidence(valid=True, confidence=1.0),
        script=ScriptEvidence(
            valid=True,
            confidence=1.0,
            running=running,
            status_name="waiting" if running else "shutdown",
            mode_name="bytecode" if running else "stopped",
            controls_locked=False,
        ),
        menu=MenuEvidence(valid=True, confidence=1.0),
        field=FieldEvidence(
            valid=True,
            confidence=1.0,
            moving=moving,
            turning=turning,
            warp_pending=warp_pending,
            fade_active=fade_active,
            forced_movement=False,
        ),
        confidence={
            "main": 1.0,
            "tasks": 1.0,
            "menu": 1.0,
            "script": 1.0,
            "text": 1.0,
            "field": 1.0,
        },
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
            map_num=45,
            map_layout_id=0,
            x=12,
            y=85,
            money=0,
            coins=0,
        ),
        flags=FlagSet(),
        vars=VarTable(),
        ui=ui,
    )


def _detect(snapshot: StateSnapshot):
    regs = Registries.new()
    register_all(regs)
    return regs.detectors.detect(snapshot)


def test_parked_script_mid_step_is_busy_not_unknown():
    """RED: mid-step under a parked waitstate script resolves scene.unknown -> escalates."""
    result = _detect(_parked_snapshot(moving=True))
    assert result.scene_id == "field.scripted_movement"
    assert result.busy is True
    assert result.confidence >= 0.6
    assert result.evidence.get("script") == "waiting"


def test_parked_script_mid_step_with_warp_pending_is_busy_not_unknown():
    result = _detect(_parked_snapshot(moving=True, warp_pending=True))
    assert result.scene_id == "field.map_transition"
    assert result.busy is True


def test_parked_script_with_fade_active_is_busy_not_unknown():
    result = _detect(_parked_snapshot(moving=False, fade_active=True))
    assert result.scene_id == "field.map_transition"
    assert result.busy is True


def test_parked_script_plain_is_still_playable_field_free():
    """Negative control: the #486 relaxation still holds for a stationary parked script."""
    result = _detect(_parked_snapshot(moving=False))
    assert result.scene_id == "field.free"
    assert result.busy is False


def test_stopped_script_mid_step_untouched():
    """Negative control: a shut-down script mid-step is the field family's stepping claim."""
    result = _detect(_parked_snapshot(moving=True, running=False))
    assert result.scene_id == "field.free"
    assert result.busy is True
