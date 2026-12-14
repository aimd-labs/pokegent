"""A recycled yes/no window pair must not withhold every walk verb (live-0769).

live-0769 (Fuchsia City Pokemon Center 1F, 2026-12-13 04:17-04:33Z) soft-locked after the
nurse goodbye box. ``gWindows`` allocation outlives the box and the next menu reused the
slot, so ``sYesNoWindowId`` named an allocated window that also carried a consistent
two-entry ``sMenu`` while nothing was drawn. The field gate read that pair as "yes/no window
open" and withheld every walk verb, so the decider could only repeat a press nothing
consumed and the run gave up.

What separates a live prompt from a leftover pair is the *owner* of the input, and it has to
be positively absent: the yes/no input task observed ``False`` (``None`` is unknown evidence
and never proves staleness), the field message box observed ``False`` (a field script yes/no
is drawn by that box), and no other live menu drawing on the same window id (the slot may
have been recycled by a real menu that owns the screen).

The tests classify the frame through the production detectors of the field and dialog
families, then read the movement gate and the served field options -- no stubbed scene ids.

Synthetic RAM only: no ROM, no save.
"""

from types import SimpleNamespace

import pytest
from test_field_start_menu_entry import _draft_options, _snap, _ui

from pokegent.actions.field import detect as field_detect
from pokegent.actions.field import macros as M
from pokegent.actions.menu.dialog import detect as dialog_detect
from pokegent.games.gen3.firered.reader.ui_schemas import (
    MultichoiceInfo,
    PrinterInfo,
    SMenuInfo,
    YesNoInfo,
    stale_yes_no_window,
    yes_no_window_open,
)
from pokegent.state.scenes import SceneResult


def _yes_no_ui(
    *,
    window_id=1,
    in_use=True,
    menu_window=1,
    menu_in_use=True,
    min_cursor=0,
    max_cursor=1,
    menu_present=True,
    task_active=None,
    input_ready=None,
    message_task: bool | None = False,
    multichoice=None,
    consistent=True,
    printers=(),
):
    """An overworld frame whose ``sYesNoWindowId`` names ``window_id``."""
    ui = _ui()
    smenu = (
        SMenuInfo(
            left=1,
            top=1,
            cursor_pos=0,
            min_cursor_pos=min_cursor,
            max_cursor_pos=max_cursor,
            window_id=menu_window,
            font_id=1,
            option_width=1,
            option_height=1,
            columns=1,
            rows=2,
            window_in_use=menu_in_use,
            consistent=consistent,
        )
        if menu_present
        else None
    )
    prompt = YesNoInfo(
        window_id=window_id,
        window_in_use=in_use,
        task_active=task_active,
        input_ready=input_ready,
        field_prompt_open=(task_active and in_use) if task_active is not None else None,
    )
    menu = ui.menu.model_copy(update={"yes_no": prompt, "menu": smenu, "multichoice": multichoice})
    text = ui.text.model_copy(update={"field_message_task": message_task, "printers": printers})
    field = ui.field.model_copy(update={"forced_movement": False})
    return ui.model_copy(update={"menu": menu, "text": text, "field": field})


def _claims(ui):
    """The scene ids the production field and dialog detectors claim, and the winner.

    The winner is what the detector registry would resolve to: highest priority class first,
    then highest specificity (``PriorityClass.MODAL`` prompts beat ``FIELD`` movement).
    """
    snapshot = _snap(ui=ui)
    claims = [
        detector
        for detector in (*field_detect.build_detectors(), *dialog_detect.build_detectors())
        if detector.detect(snapshot) is not None
    ]
    ids = {detector.scene_id for detector in claims}
    winner = min(claims, key=lambda d: (d.priority, -d.specificity)).scene_id if claims else None
    return ids, winner


def _gate(ui, scene_id="field.free"):
    return M._free_field_observation(
        SimpleNamespace(
            snapshot=_snap(ui=ui),
            scene=SceneResult(scene_id=scene_id, confidence=1, busy=False),
        )
    )


def _served(ui):
    return {option.id for option in _draft_options(ui=ui)}


def test_recycled_pair_is_stale_and_the_frame_classifies_as_field_free():
    ui = _yes_no_ui(task_active=False, message_task=False)

    claims, winner = _claims(ui)

    assert stale_yes_no_window(ui) is True
    assert "field.free" in claims
    assert "dialog.yes_no" not in claims
    assert winner == "field.free"
    assert _gate(ui) is True
    assert "open_start" in _served(ui)


def test_drawn_prompt_keeps_the_gate_and_the_field_options_withheld():
    """Negative control: the owner is present, so the same window pair is a real prompt."""
    ui = _yes_no_ui(task_active=True, input_ready=True, message_task=False)

    claims, winner = _claims(ui)

    assert stale_yes_no_window(ui) is False
    # the field family still claims the frame; the modal prompt outranks it, so the served
    # family is the dialog one and no movement is offered
    assert "dialog.yes_no" in claims
    assert winner == "dialog.yes_no"
    assert _gate(ui) is False


@pytest.mark.parametrize("task_active", [None, True])
def test_unknown_or_live_task_owner_never_proves_staleness(task_active):
    ui = _yes_no_ui(task_active=task_active, message_task=False)

    assert stale_yes_no_window(ui) is False
    assert _gate(ui) is False


def test_another_live_menu_on_the_owner_window_blocks_staleness():
    """The recycled slot can carry a real menu, which owns the screen."""
    ui = _yes_no_ui(
        task_active=False,
        message_task=False,
        multichoice=MultichoiceInfo(
            task_slot=1,
            window_id=1,
            multichoice_id=1,
            ignore_b=False,
            wrap_around=False,
            window_in_use=True,
        ),
    )

    assert stale_yes_no_window(ui) is False
    assert _gate(ui) is False


@pytest.mark.parametrize(
    "kwargs",
    [
        {"in_use": False},  # window released: nothing to withhold
        {"menu_window": 2},  # sMenu belongs to another window
        {"max_cursor": 2},  # not the two-entry prompt menu
        {"menu_present": False},  # no sMenu at all
        {"message_task": None},  # box state unknown: never proves staleness
        {"message_task": True},  # box is drawing the prompt
    ],
)
def test_only_a_matching_pair_with_both_owners_absent_can_be_stale(kwargs):
    assert stale_yes_no_window(_yes_no_ui(task_active=False, **kwargs)) is False


#

def _printer(window_id=1, state_name="scroll", waiting_for_button=True):
    return PrinterInfo(
        window_id=window_id,
        state=2,
        state_name=state_name,
        waiting_for_button=waiting_for_button,
        text_speed=0,
        delay_counter=0,
        font_id=1,
        current_char_ptr=0,
    )


def test_an_unresolved_owner_does_not_serve_an_answer():
    """Ownership nobody proved is not actionable: no answer verb, no walk verb.

    ``sYesNoWindowId`` in use plus a two-entry ``sMenu`` on that window is a structure, not an
    owner: the task list can be sampled before the task spawns (or the symbol can be unresolved
    for the profile), and answering then presses through a prompt that never existed.  The field
    side is withheld too, so the frame is non-actionable rather than handed to either family.
    """
    ui = _yes_no_ui(task_active=None, message_task=None)

    claims, _winner = _claims(ui)

    assert stale_yes_no_window(ui) is False
    assert yes_no_window_open(ui) is False
    assert "dialog.yes_no" not in claims
    assert "field.free" not in claims
    assert _gate(ui) is False
    assert not [o for o in _served(ui) if o.startswith("ctl:walk:")]


def test_an_inconsistent_two_entry_menu_is_not_retired_as_stale():
    """A two-entry ``sMenu`` whose structure does not hold is not a leftover pair either.

    ``consistent`` is what says the struct still describes its two entries; without it the cursor
    bounds can be mid-write, so the pair proves neither a prompt nor a leftover.  Retiring the
    pair here would hand out walk verbs on a frame that is still holding a menu.
    """
    retired = _yes_no_ui(task_active=False, message_task=False)
    mid_write = _yes_no_ui(task_active=False, message_task=False, consistent=False)

    assert stale_yes_no_window(retired) is True
    assert stale_yes_no_window(mid_write) is False
    assert _gate(retired) is True
    assert _gate(mid_write) is False
    assert [o for o in _served(retired) if o.startswith("ctl:walk:")]
    assert not [o for o in _served(mid_write) if o.startswith("ctl:walk:")]


def test_a_printer_still_drawing_on_the_window_keeps_the_pair():
    """A printer on the owner window is an active draw, so the pair is not a leftover.

    A finished message box task and a printer that is still putting the prompt on the screen are
    different states: the box task is per frame, the printer outlives it until the text is done.
    Reading ``field_message_task is False`` as "no prompt" while a printer is drawing the prompt
    text spends the pair on a frame that is mid-draw.
    """
    drawing = _yes_no_ui(task_active=False, message_task=False, printers=(_printer(),))
    elsewhere = _yes_no_ui(
        task_active=False, message_task=False, printers=(_printer(window_id=2),)
    )

    assert stale_yes_no_window(drawing) is False
    assert _gate(drawing) is False
    # control: the same printer on another window says nothing about this pair
    assert stale_yes_no_window(elsewhere) is True
