"""Unknown field evidence must be labeled unknown, not reported as a confirmed blocker.

REWORK 6/16: ``_field_blocker`` used ``is not False``, so a RAM field whose value is
unknown (``None``) was named as a confirmed owner ("script holds input", "forced movement",
"script running"). The gate is fail-closed either way — an unknown layer still withholds the
walk controls — but the prose told the decider a layer it had not actually observed.
"""

from types import SimpleNamespace

from pokegent.actions.field.macros import _field_blocker


def _obs(
    *,
    controls_locked=False,
    running=False,
    forced_movement=False,
    status_name=None,
    mode_name="bytecode",
    warp_pending=False,
    moving=False,
    fade_active=False,
):
    ui = SimpleNamespace(
        valid=True,
        main=SimpleNamespace(callback2=SimpleNamespace(name="CB2_Overworld")),
        script=SimpleNamespace(
            controls_locked=controls_locked,
            running=running,
            status_name=status_name,
            mode_name=mode_name,
        ),
        field=SimpleNamespace(
            forced_movement=forced_movement,
            warp_pending=warp_pending,
            moving=moving,
            fade_active=fade_active,
        ),
        menu=SimpleNamespace(
            start_menu=None,
            bag=None,
            party=None,
            list_menu=None,
            menu=None,
            multichoice=None,
            yes_no=None,
            summary_screen_open=False,
        ),
        text=SimpleNamespace(field_message_task=False),
    )
    return SimpleNamespace(snapshot=SimpleNamespace(ui=ui))


def _is_unknown(reason):
    assert reason is not None, "unknown evidence must still withhold the controls (fail closed)"
    return "unknown" in reason.lower()


def test_confirmed_script_hold_is_still_a_confirmed_blocker():
    assert _field_blocker(_obs(controls_locked=True)) == "script holds input"


def test_unknown_script_hold_is_labeled_unknown():
    reason = _field_blocker(_obs(controls_locked=None))
    assert reason != "script holds input", (
        "controls_locked=None was reported as a confirmed script hold"
    )
    assert _is_unknown(reason), reason


def test_confirmed_forced_movement_is_still_a_confirmed_blocker():
    assert _field_blocker(_obs(forced_movement=True)) == "forced movement"


def test_unknown_forced_movement_is_labeled_unknown():
    reason = _field_blocker(_obs(forced_movement=None))
    assert reason != "forced movement", (
        "forced_movement=None was reported as confirmed forced movement"
    )
    assert _is_unknown(reason), reason


def test_unknown_running_state_is_labeled_unknown():
    reason = _field_blocker(_obs(running=None))
    assert reason != "script running", "running=None was reported as a confirmed running script"
    assert _is_unknown(reason), reason


def test_free_field_is_still_none():
    assert _field_blocker(_obs()) is None
