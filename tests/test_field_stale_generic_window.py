"""The #844 stale generic-window guard: a left-behind sMenu flag must not withhold the field.

Live-0973 wedge: a peripheral flow (Safari START) closed its menu but
``menu.menu.window_in_use`` stayed set, so every walk/press verb was withheld on a
visibly clean overworld.  ``stale_generic_window`` only trusts the flag while something
corroborates a live window and frees the field when the slot is the ONLY evidence of a
menu, the field is otherwise input-ready, and no live menu can be proven.
"""

from test_field_start_menu_entry import _member
from test_field_targets_hidden_flags import _state
from test_probe_primitives import snapshot

from pokegent.actions.field.macros import _free_field_observation
from pokegent.games.gen3.firered.reader.ui_schemas import (
    UiEvidence,
    stale_generic_window,
)
from pokegent.pipeline import Observation
from pokegent.state.scenes import SceneResult

START_MENU_OPEN = {
    "cursor_pos": 0,
    "num_items": 6,
    "window_id": 0,
    "task_active": True,
}
#: a generic sMenu structure exactly like the one the wedged run left allocated
GENERIC_WINDOW = {
    "left": 0,
    "top": 0,
    "cursor_pos": 0,
    "min_cursor_pos": 0,
    "max_cursor_pos": 1,
    "window_id": 0,
    "font_id": 0,
    "option_width": 0,
    "option_height": 0,
    "columns": 1,
    "rows": 2,
    "window_in_use": True,
    "consistent": True,
}


def _fn(name):
    return {"ptr": 0x08000101, "name": name, "verified": True}


def _ui(*, menu=None, start=None, party=None, bag=None, list_menu=None,
        yes_no=None, waiting=False, script=False, callback="CB2_Overworld"):
    section = {"valid": True, "confidence": 1}
    return UiEvidence.model_validate(
        {
            "valid": True,
            "callback_id": callback,
            "main": {**section, "callback2": _fn(callback), "in_battle": False},
            "tasks": {**section, "active": []},
            "text": {**section, "waiting_for_button": waiting},
            "script": {
                **section, "running": script, "controls_locked": script,
            },
            "menu": {
                **section,
                "menu": menu,
                "start_menu": start,
                "party": party,
                "bag": bag,
                "list_menu": list_menu,
                "yes_no": yes_no,
                "summary_screen_open": False,
            },
            "field": {
                **section,
                "fade_active": False,
                "moving": False,
                "turning": False,
                "prevent_step": False,
                "forced_movement": False,
            },
        }
    )


def _snap(ui):
    return snapshot().model_copy(
        update={
            "map": _state(()),
            "party": (_member(0),),
            "ui": ui,
        }
    )


def _obs(ui):
    return Observation(
        _snap(ui),
        SceneResult(scene_id="field.free", confidence=1, busy=False, detector="invented"),
    )


def test_wedged_generic_window_alone_is_stale():
    ui = _ui(menu=GENERIC_WINDOW)
    assert stale_generic_window(ui)
    assert _free_field_observation(_obs(ui))


def test_live_start_menu_task_keeps_the_gate():
    ui = _ui(menu=GENERIC_WINDOW, start=START_MENU_OPEN)
    assert not stale_generic_window(ui)
    assert not _free_field_observation(_obs(ui))


def test_live_party_list_keeps_the_gate():
    party = {
        "exit_callback": _fn("CB2_PartyMenuExit"),
        "task": _fn("Task_HandleMonMenu"),
        "menu_type": 0,
        "layout": 0,
        "slot_id": 0,
        "slot_id2": 0,
        "action": 0,
        "action_name": None,
        "bag_item": 0,
        "active_hint": True,
        "action_ids": (),
    }
    ui = _ui(menu=GENERIC_WINDOW, party=party)
    assert not stale_generic_window(ui)
    assert not _free_field_observation(_obs(ui))


def test_message_box_waiting_keeps_the_gate():
    ui = _ui(menu=GENERIC_WINDOW, waiting=True)
    assert not stale_generic_window(ui)
    assert not _free_field_observation(_obs(ui))


def test_script_lock_keeps_the_gate():
    ui = _ui(menu=GENERIC_WINDOW, script=True)
    assert not stale_generic_window(ui)
    assert not _free_field_observation(_obs(ui))


def test_missing_generic_window_is_not_stale():
    assert not stale_generic_window(_ui(menu=None))
    assert _free_field_observation(_obs(_ui(menu=None)))


def test_window_ids_left_in_memory_are_no_yes_no_box():
    """After CONTINUE both ids are 0, the text window every map keeps open, and no menu ran."""
    menu = {**GENERIC_WINDOW, "max_cursor_pos": 0}
    box = {"window_id": 0, "window_in_use": True, "task_active": False, "input_ready": None,
           "field_prompt_open": False}  # fmt: skip
    ui = _ui(menu=menu, yes_no=box)
    assert _free_field_observation(_obs(ui))
    assert not _free_field_observation(_obs(_ui(menu=menu, yes_no={**box, "task_active": True})))
