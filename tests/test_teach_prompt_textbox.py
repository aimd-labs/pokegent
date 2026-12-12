"""A teach prompt starts as a plain text box; the yes/no window appears only later.

Live report (issue #693): ``TM teach with a move replacement times out at the first text box``.
``_teach_prompt_observation`` gated every branch on ``yes_no.window_in_use``, so the opening
"<MON> wants to learn <MOVE>." box could never satisfy it: the ``WaitUntil`` in the TM path
(macros.py:~2641) and the HM path (macros.py:~1932) raised before their ``Tap("a")`` ran, and the
runs died with ``E_WAIT_TIMEOUT_FRAMES`` at ~264 frames.

The predicate decides "there is something to press A on", so a waiting text box is prompt-ready on
its own, while the yes/no answer still requires the window. Every case that was true before stays
true (the widening is strictly additive), which is what keeps the existing teach flows identical.
"""

from types import SimpleNamespace as NS

import pytest

from pokegent.actions.field.macros import _teach_prompt_observation


def obs(text=None, yes_no=None, choice=None, valid=True):
    return NS(snapshot=NS(ui=NS(valid=valid, text=text, menu=NS(yes_no=yes_no, menu=choice))))


@pytest.mark.parametrize(
    "case",
    [
        "opening text box",
        "second text box, yes/no window not up yet",
    ],
)
def test_a_waiting_teach_text_box_is_prompt_ready(case):
    text = NS(waiting_for_button=True)
    # ``None``/unused yes-no window is the real state for the opening boxes.
    yes_no = None if case == "opening text box" else NS(window_in_use=False, task_active=False)
    assert _teach_prompt_observation(obs(text=text, yes_no=yes_no)) is True


def test_the_yes_no_answer_still_needs_its_window():
    text = NS(waiting_for_button=False)
    assert _teach_prompt_observation(obs(text=text, yes_no=NS(window_in_use=False))) is False
    assert _teach_prompt_observation(obs(text=None, yes_no=None)) is False


def test_the_yes_no_prompt_stays_prompt_ready():
    text = NS(waiting_for_button=False)
    yes_no = NS(window_in_use=True, task_active=True)
    assert _teach_prompt_observation(obs(text=text, yes_no=yes_no)) is True
    choice = NS(window_in_use=True, max_cursor_pos=1, cursor_pos=1)
    unused = NS(window_in_use=True, task_active=False)
    assert _teach_prompt_observation(obs(text=None, yes_no=unused, choice=choice)) is True


def test_an_invalid_ui_is_never_prompt_ready():
    assert _teach_prompt_observation(obs(text=NS(waiting_for_button=True), valid=False)) is False
