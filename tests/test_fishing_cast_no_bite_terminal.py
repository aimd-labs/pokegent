"""RED regression: a rod cast whose no-bite box AUTO-DISMISSES never settles.

Live FireRed symptom (standing-goal unblocker): casting a rod that gets no bite
hangs and times out to ``E_WAIT_TIMEOUT_FRAMES`` after ``TERMINAL_FRAMES`` (3600)
frames instead of resolving as a no-battle.

Root cause (``pokegent/actions/field/fishing.py``): the no-bite result box is
delivered with ``waiting_for_button = False`` -- it auto-dismisses and returns to
``field.free``.  But the terminal detector ``_fishing_result_dialog`` only accepts
a post-cast dialog when ``waiting_for_button is True`` (the button-wait variant).
So the auto-dismiss box matches neither the dialog detector nor the settled-free
field (a text box is still on screen), ``TerminalTracker`` returns False for the
whole ``TERMINAL_FRAMES`` window, and the cast times out.

Tricky companion: the mid-reel "dots" dialog ALSO prints with
``waiting_for_button = False``.  A terminate detector must NOT treat that box as a
no-bite terminal -- the two are told apart by ``prevent_step`` (held True while the
rod task is reeling, False once the avatar is released for the no-bite result).

These tests assert the DESIRED behaviour.  Against the current (unfixed) source the
RED tests fail; the companion/GREEN tests document behaviour that is already
correct and must not change.  Test-only: no production code is modified.
"""

from types import SimpleNamespace

from test_field_fishing import _obs

from pokegent.actions.field import fishing


def _auto_dismiss_box(scene: str, *, frame: int, prevent_step: bool):
    """A post-reel result box that is on screen (``any_active``) but does NOT wait
    for a button (``waiting_for_button`` False) -- the auto-dismiss no-bite box.

    The shared ``_obs`` helper ties ``any_active`` and ``waiting_for_button``
    together via ``text_waiting``; the auto-dismiss box needs them split, so build
    the observation directly with the same shape.
    """
    ui = SimpleNamespace(
        valid=True,
        main=SimpleNamespace(in_battle=scene.startswith("battle.")),
        field=SimpleNamespace(valid=True, prevent_step=prevent_step, fade_active=False),
        text=SimpleNamespace(valid=True, any_active=True, waiting_for_button=False),
        script=SimpleNamespace(valid=True, controls_locked=False),
    )
    return SimpleNamespace(
        scene=SimpleNamespace(scene_id=scene, busy=False),
        snapshot=SimpleNamespace(ui=ui, emulator_frame=frame),
    )


def test_auto_dismiss_no_bite_box_must_settle_as_no_battle():
    """RED: the no-bite box that auto-dismisses (``waiting_for_button`` False, avatar
    released) MUST resolve to a terminal ``no_battle`` -- it must not leave the cast
    hanging to ``E_WAIT_TIMEOUT_FRAMES``.

    Against the unfixed source ``_fishing_result_dialog`` demands
    ``waiting_for_button is True``, so this box matches no detector and the tracker
    returns False (outcome None) -- the cast times out.
    """
    tracker = fishing.TerminalTracker()
    settled = tracker(_auto_dismiss_box("dialog.advance", frame=2400, prevent_step=False))
    assert settled is True
    assert tracker.outcome == "no_battle"


def test_auto_dismiss_no_bite_box_is_accepted_by_the_postcondition():
    """RED (companion): the postcondition ``resolved`` must also accept the auto-dismiss
    no-bite box as a real, completed attempt -- the same detector gap that hangs the
    cast also leaves the postcondition unable to verify the no-battle outcome.
    """
    ctx = SimpleNamespace(
        scene=SimpleNamespace(scene_id="dialog.advance", busy=False),
        before=_obs(scene="field.free", frame=0).snapshot,
        after=_auto_dismiss_box("dialog.advance", frame=2400, prevent_step=False).snapshot,
    )
    assert fishing.resolved(ctx) is True


def test_mid_reel_dots_dialog_is_not_a_no_bite_terminal():
    """Companion (GREEN): the mid-reel "dots" dialog also prints with
    ``waiting_for_button`` False, but the rod task still holds the avatar
    (``prevent_step`` True).  It is NOT the no-bite terminal and must not settle --
    a fix that keys only on ``waiting_for_button`` would wrongly terminate the cast
    mid-roll.
    """
    tracker = fishing.TerminalTracker()
    assert tracker(_auto_dismiss_box("dialog.advance", frame=1200, prevent_step=True)) is False
    assert tracker.outcome is None


def test_button_wait_no_bite_box_must_be_dismissed():
    """The button-wait no-bite box (``waiting_for_button`` True) is the PAUSE_UNTIL_PRESS result.
    Per Task_Fishing it must be dismissed with A before the avatar is released -- it is a handoff,
    not itself a terminal.  The tracker must NOT report it as ``no_battle`` (a bite 'on the hook'
    box is indistinguishable and would otherwise be dropped as a settled field).  ``drive``
    advances it via ``Tap`` and then the real battle-XOR-settled-field terminal decides.
    """
    tracker = fishing.TerminalTracker()
    assert tracker(_obs(scene="dialog.advance", text_waiting=True, frame=2400)) is False
    assert tracker.outcome is None
