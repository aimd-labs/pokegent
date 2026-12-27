"""An answer that leads straight to the next box has worked (live-0753, the Seagallop menu).

"Other destinations" opens the second page of the same menu. The page was turned, the action was
reported as ``dialog.prompt_closed not met`` and cost its whole wait. Invented RAM only.
"""

from types import SimpleNamespace as NS

import pytest
from test_field_start_menu_entry import _snap
from test_stale_yes_no_window import _yes_no_ui

from pokegent.actions.menu.dialog.verify import _prompt_closed
from pokegent.games.gen3.firered.reader.ui_schemas import MultichoiceInfo

PAGE_ONE, PAGE_TWO = 0x08171000, 0x08171040


def _menu(script_ptr, entries, *, running=True):
    """A multichoice of ``entries`` rows that the script at ``script_ptr`` waits for."""
    choice = MultichoiceInfo(task_slot=0, window_id=1, multichoice_id=255, ignore_b=False,
                             wrap_around=False, window_in_use=True)  # fmt: skip
    ui = _yes_no_ui(in_use=False, task_active=False, max_cursor=entries - 1, multichoice=choice)
    return _with_script(ui, script_ptr, running)


def _question(script_ptr):
    return _with_script(_yes_no_ui(task_active=True, input_ready=True), script_ptr, True)


def _with_script(ui, script_ptr, running):
    script = ui.script.model_copy(update={"script_ptr": script_ptr, "running": running})
    return _snap(ui=ui.model_copy(update={"script": script}))


def _closed(before, after):
    return _prompt_closed(NS(before=before, after=after, option=NS(facts={})))


def test_the_other_page_of_a_menu_is_the_next_prompt():
    assert _closed(_menu(PAGE_ONE, 6), _menu(PAGE_TWO, 5))


def test_a_question_that_follows_a_choice_or_a_question_is_the_next_prompt():
    assert _closed(_menu(PAGE_ONE, 6), _question(PAGE_TWO))
    assert _closed(_question(PAGE_ONE), _question(PAGE_TWO))


@pytest.mark.parametrize("make", [lambda at: _menu(at, 6), _question])
def test_the_same_box_still_waiting_is_not_answered(make):
    assert not _closed(make(PAGE_ONE), make(PAGE_ONE))


def test_without_a_readable_script_an_open_box_proves_nothing():
    assert not _closed(_menu(None, 6), _menu(PAGE_TWO, 5))
    assert not _closed(_menu(PAGE_ONE, 6), _menu(None, 5))
    assert not _closed(_menu(PAGE_ONE, 6, running=False), _menu(PAGE_TWO, 5))
