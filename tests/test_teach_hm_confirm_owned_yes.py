"""The HM replacement confirmation presses A only on its own prompt with YES selected.

``teach_hm`` used to accept any two-row window, advance 30 frames and press A without reading the
screen again (issue #693).  The frames here are authored and the menu work before the prompt is
stubbed, so this is not native evidence.
"""

from types import SimpleNamespace as NS

import pytest

from pokegent.actions.field.macros import FieldMacros
from pokegent.pipeline import Observation

HM_FLY = 340
MOVE_FLY = 19


def _returns(value):
    return value
    yield value  # pragma: no cover - makes this a generator


class _Stop(Exception):
    """The confirmation is over; do not drive the macro into the summary screen."""


def _frame(menu=None, text=None):
    return Observation(
        NS(ui=NS(valid=True, text=text, menu=menu, main=None), bag=None, party=(), map=None), None
    )


def _window(cursor=0, *, rows=1, consistent=True, yes_no=True):
    return _frame(
        menu=NS(
            party=None,
            yes_no=NS(window_in_use=True, task_active=True) if yes_no else None,
            menu=NS(
                window_in_use=True, consistent=consistent, max_cursor_pos=rows, cursor_pos=cursor
            ),
        )
    )


def _run(monkeypatch, *, prompt, after_advance, after_taps=()):
    """Drive ``teach_hm`` through its prompt; return the buttons pressed from the prompt on."""
    monkeypatch.setattr(FieldMacros, "_open_tm_case", lambda self, ctx: _returns(_window()))
    monkeypatch.setattr(
        FieldMacros, "_move_cursor", lambda self, ctx, obs, row, row_of, limit: _returns(obs)
    )
    monkeypatch.setattr(
        FieldMacros, "_select_party_slot", lambda self, ctx, obs, slot: _returns(obs)
    )
    macro = FieldMacros.__new__(FieldMacros)
    macro.item_catalog = None
    mon = NS(slot=0, moves=tuple(NS(move_id=value) for value in (1, 2, 3, 4)))
    bag = (NS(pocket="tms_hms", capacity=58, items=(NS(item_id=HM_FLY, quantity=1),)),)
    ctx = NS(
        args={"item_id": HM_FLY, "move_id": MOVE_FLY, "party_slot": 0},
        snapshot=NS(party=(mon,), bag=bag, map=None),
        option=NS(executor_ref="teach_hm"),
        scene=None,
    )
    party = _frame(menu=NS(party=NS(active_hint=True), menu=None, yes_no=None))
    waits = iter((party, prompt))
    replies = iter(after_taps)
    buttons = []
    gen = macro.teach_hm(ctx)
    step = next(gen)
    taps = 0
    advanced = False
    try:
        while True:
            name = type(step).__name__
            if name == "WaitUntil":
                reply = next(waits, None)
                if reply is None:
                    raise _Stop
            elif name == "Advance":
                advanced = True
                reply = after_advance
            else:
                taps += 1
                if taps <= 2:  # the TM Case's own A presses
                    reply = _window()
                else:
                    assert advanced, "a button was pressed before the prompt was re-read"
                    buttons.append(step.buttons)
                    reply = next(replies, _frame())
            step = gen.send(reply)
    except _Stop:
        return buttons, None
    except RuntimeError as exc:
        return buttons, str(exc)


def test_the_owned_prompt_with_yes_selected_is_confirmed(monkeypatch):
    assert _run(monkeypatch, prompt=_window(), after_advance=_window()) == (["a"], None)


def test_an_ignored_confirmation_is_repeated_while_yes_stays_selected(monkeypatch):
    result = _run(monkeypatch, prompt=_window(), after_advance=_window(), after_taps=(_window(),))

    assert result == (["a", "a"], None)


@pytest.mark.parametrize(
    "after_advance",
    [
        pytest.param(_window(cursor=1), id="no-selected"),
        pytest.param(_window(rows=3), id="foreign-four-rows"),
        pytest.param(_window(yes_no=False), id="foreign-two-rows"),
        pytest.param(_window(consistent=False), id="changed-inconsistent"),
        pytest.param(_frame(menu=NS(party=None, yes_no=None, menu=None)), id="window-gone"),
        pytest.param(_frame(text=NS(waiting_for_button=True)), id="menu-absent"),
    ],
)
def test_anything_else_after_the_advance_gets_no_a(monkeypatch, after_advance):
    buttons, error = _run(monkeypatch, prompt=_window(), after_advance=after_advance)

    assert buttons == []
    assert error is not None and "A not pressed" in error
