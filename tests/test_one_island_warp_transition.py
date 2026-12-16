"""Regression: a fade-in map transition carrying a stale yes/no pair must not escalate
scene.unknown (live-0800..0804, live-0831, One Island / [3,8]-[3,12] warp).

The death frame (probed from ``public-live/runs/live-0831/final.state`` and the
``live-0800..0804`` finals) is uniform:

* ``CB2_Overworld``, ``controls_locked: true``, script ``shutdown`` / mode ``stopped``;
* the field section is READABLE (``field.valid: true``) with a live fade-in
  (``fade_active: true``, ``fade_direction: "in"``) -- the avatar has just landed and the
  screen is fading in;
* a retired two-entry yes/no pair is left on window 1 (``sYesNoWindowId`` in use,
  ``task_active: false``, a consistent ``sMenu`` 0..1 on the same window, no printer,
  ``field_message_task: false``) -- i.e. ``stale_yes_no_window`` is true;
* no warp task, no printer, no other menu.

The dialog family's stale-yes/no gate (``evidence.py`` ``stale_yes_no_window``) returned
``None`` unconditionally -- deferring the frame to the field family. But the field family
defers every ``controls_locked`` frame BACK to the dialog family
(``field/evidence.py``: ``field.scripted_movement`` / ``field.map_transition`` are the
dialog family's). With the controls locked mid-transition, neither family claims the frame,
so it resolved ``scene.unknown`` / ``no_detector_matched`` and the run died
(``E_SCENE_UNKNOWN``, streak 3, ``runtime.stopped``).

Fix: the stale gate defers to the field family ONLY while the controls are free (the
warden shape, where the walk verbs must be served). When the controls are LOCKED the frame
is a busy transition the dialog family owns, so it falls through to the busy phases and is
claimed as ``field.map_transition`` (fade) / ``field.scripted_movement`` instead of
escaping to ``scene.unknown``.

Synthetic RAM only: no ROM, no save.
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
    SMenuInfo,
    TaskEvidence,
    TextEvidence,
    UiEvidence,
    YesNoInfo,
)


def _stale_pair_fade_in_snapshot() -> StateSnapshot:
    """The live-0831 death frame: fade-in, controls locked, stale two-entry yes/no pair."""
    cb = FnRef(ptr=0x08100001, name="CB2_Overworld", verified=True, thumb_rom=True)
    # retired two-entry yes/no pair on window 1: in use, task gone, consistent sMenu 0..1
    menu = MenuEvidence(
        valid=True,
        confidence=1.0,
        yes_no=YesNoInfo(
            window_id=1,
            window_in_use=True,
            task_active=False,
            input_ready=None,
            field_prompt_open=False,
        ),
        menu=SMenuInfo(
            left=1,
            top=1,
            cursor_pos=0,
            min_cursor_pos=0,
            max_cursor_pos=1,
            window_id=1,
            font_id=1,
            option_width=1,
            option_height=1,
            columns=1,
            rows=2,
            window_in_use=True,
            consistent=True,
        ),
    )
    ui = UiEvidence(
        valid=True,
        callback_id="CB2_Overworld",
        controls_locked=True,
        main=MainEvidence(valid=True, confidence=1.0, callback2=cb, in_battle=False),
        tasks=TaskEvidence(valid=True, confidence=1.0, active=(), signatures=(), count=0),
        # no printer, field message box gone (the pair is a leftover slot)
        text=TextEvidence(valid=True, confidence=1.0, field_message_task=False, printers=()),
        script=ScriptEvidence(
            valid=True,
            confidence=1.0,
            running=False,
            controls_locked=True,
            status_name="shutdown",
            mode_name="stopped",
        ),
        menu=menu,
        # the field section is READABLE mid fade-in (this is the shape the old fix missed)
        field=FieldEvidence(
            valid=True,
            confidence=1.0,
            forced_movement=False,
            moving=False,
            turning=False,
            fade_active=True,
            fade_direction="in",
            warp_pending=False,
        ),
        confidence={
            "main": 1.0, "tasks": 1.0, "menu": 1.0,
            "script": 1.0, "text": 1.0, "field": 1.0,
        },
    )
    return StateSnapshot.create(
        rom_profile="firered-us-rev0",
        snapshot_seq=1,
        health=Health(valid=True),
        player=Player(
            name="T",
            gender="male",
            tid=0,
            sid=0,
            map_group=3,
            map_num=8,
            map_layout_id=0,
            x=0,
            y=0,
            money=0,
            coins=0,
        ),
        flags=FlagSet(),
        vars=VarTable(),
        ui=ui,
    )


def test_fade_in_with_stale_yes_no_pair_is_a_busy_transition_not_unknown():
    """The death frame must be claimed as a busy map transition, not scene.unknown."""
    regs = Registries.new()
    register_all(regs)
    scene = regs.detectors.detect(_stale_pair_fade_in_snapshot())
    assert scene.scene_id == "field.map_transition"
    assert scene.busy is True


def test_fade_in_with_stale_yes_no_pair_is_not_unknown():
    """Negative control on the symptom: the frame must never resolve scene.unknown."""
    regs = Registries.new()
    register_all(regs)
    scene = regs.detectors.detect(_stale_pair_fade_in_snapshot())
    assert scene.scene_id != "scene.unknown"
