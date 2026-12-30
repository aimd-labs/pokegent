"""A field LIST menu with a question above it is dialog.list, not a busy dialog.yes_no.

live-1197 froze in CeruleanCity_House1 (30.12.2026): the NPC opened a 9-entry field list menu
(Task_FieldListMenuHandleInput) under a question text ("...?").  question_menu_open() read the
stale two-entry SMenu struct (window_id 1, min 0 / max 1) and claimed dialog.yes_no with
busy=(script controls_locked) -> no options -> E_BUSY_STUCK -> the run churned 1198/1199/1200.
The open list is the scene; the question only means yes/no when no list is open.
"""

from types import SimpleNamespace as NS

from pokegent.actions.menu.dialog import evidence as E
from pokegent.actions.menu.dialog.text import DialogText

QUESTION = DialogText(("Which one?",), source="synthetic")


def _snap(*, list_open=True, controls_locked=True):
    menu = NS(window_id=1, cursor_pos=0, min_cursor_pos=0, max_cursor_pos=1,
              window_in_use=True, consistent=True)
    list_menu = (NS(total_items=9, max_showed=4, window_id=1, window_in_use=True)
                 if list_open else None)
    task = NS(func=NS(name="Task_FieldListMenuHandleInput", verified=True,
                      label="Task_FieldListMenuHandleInput"),
              data=[0, 0, 0, 0, 0, 0, 1] + [0] * 9)
    ui = NS(
        valid=True,
        confidence={"main": 1.0, "tasks": 0.5, "text": 1.0, "script": 1.0, "menu": 1.0},
        main=NS(valid=True, in_battle=False, callback2=NS(name="CB2_Overworld")),
        tasks=NS(valid=True, active=(task,)),
        menu=NS(valid=True, menu=menu,
                yes_no=NS(window_id=6, window_in_use=False, task_active=False,
                          input_ready=None, field_prompt_open=False),
                multichoice=None, list_menu=list_menu, quest_log_state=0,
                party=NS(menu_type=0, active_hint=False), bag=NS(bag_open=False),
                summary_screen_open=False,
                start_menu=NS(cursor_pos=0, num_items=7, window_id=255, task_active=False)),
        text=NS(valid=True, printers=(), windows=(), any_active=False, printing=False,
                waiting_for_button=False, field_message_task=False),
        script=NS(valid=True, controls_locked=controls_locked, status_name="waiting",
                  mode_name="bytecode", native=None),
        field=NS(valid=True, fade_active=False),
    )
    return NS(ui=ui, rom_profile="firered-us-rev0", map=None)


def test_open_list_with_a_question_is_dialog_list_not_a_busy_yes_no():
    verdict = E.classify(_snap(list_open=True), QUESTION)
    assert verdict is not None
    assert verdict.scene_id == E.LIST
    assert not verdict.busy
    assert verdict.evidence["total"] == 9


def test_question_without_an_open_list_is_still_the_yes_no_prompt():
    verdict = E.classify(_snap(list_open=False, controls_locked=False), QUESTION)
    assert verdict is not None
    assert verdict.scene_id == E.YES_NO
