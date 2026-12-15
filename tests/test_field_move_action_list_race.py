"""The party action list can be drawn before its RAM is populated (task-turn race).

Live: ``ctl:field_move:surf`` on Seafoam B4F (live-0865) failed with
``CursorExecutionError: model_unreadable: menu model could not be decoded`` on 3 of 15
attempts while the other 12 reached the game's own refusal (``field_move_refused``).  The
SMenu action window is drawn by ``Task_TryCreateSelectionWindow`` on the A press that leaves
the choose-mon list, but ``PartyMenuInternal.actions`` is only filled on the NEXT task turn.
In between, ``decode_party_action`` sees a drawn window with an empty ``action_ids`` and
returns ``None`` -> ``select_menu_entry`` reports ``model_unreadable``.

``use_fly`` already gates on the action list being RAM-built before it confirms (the comment
at the call site says so).  ``_use_party_field_move`` -- the path Surf, Flash and the
``ctl:field_move:*`` controls all take -- had no such gate, so a confirmation sent during the
handoff read an empty action list.  The macro must wait for the list to be RAM-built (bounded,
and only while the party menu is still open) before it sends the move confirmation.
"""

from types import SimpleNamespace

import pytest
from test_field_move_confirm_closes_party import (
    _action_window,
    _ctx,
    _party,
    _Script,
    _start_view,
    _ui,
)
from test_field_targets_hidden_flags import _state
from test_probe_primitives import snapshot

from pokegent.actions._exec.menu_executor import CursorExecutionError
from pokegent.actions.field.macros import FieldMacros

FLASH_MOVE = 148
#: The ROM action id of Flash: CURSOR_OPTION_FIELD_MOVES + FIELD_MOVE_IDS index.
FLASH_ACTION = 18 + 0
MOVES = (FLASH_MOVE,)


def _member(slot, moves):
    return SimpleNamespace(
        slot=slot,
        personality=slot + 1,
        species=1,
        moves=tuple(SimpleNamespace(move_id=move) for move in moves),
        level=5,
        hp=10,
        max_hp=10,
        held_item=0,
        is_egg=False,
        nickname=f"M{slot}",
    )


def _map_state():
    state = _state(())
    return state.model_copy(
        update={"identity": state.identity.model_copy(update={"group": 1, "number": 87})}
    )


def _snap_with(ui):
    return snapshot().model_copy(
        update={
            "map": _map_state(),
            "party": (_member(0, MOVES), _member(1, ())),
            "ui": ui,
        }
    )


def _party_list_view():
    return _snap_with(
        _ui(
            party=_party(action_ids=(), action_name="choose"),
            tasks=((0, "Task_HandleChooseMonInput"),),
        )
    )


def _empty_action_view():
    """The action window is drawn but the RAM action list is not built yet."""
    return _snap_with(
        _ui(
            party=_party(action_ids=(), action_name="choose"),
            menu=_action_window(),
            tasks=((0, "Task_HandleChooseMonInput"),),
        )
    )


def _ready_action_view():
    """The action window is drawn and the RAM action list is built."""
    return _snap_with(
        _ui(
            party=_party(action_ids=(FLASH_ACTION,), action_name="field_move"),
            menu=_action_window(),
            tasks=((0, "Task_HandleSelectionMenuInput"),),
        )
    )


def _closed_field_view():
    return _snap_with(_ui())


def test_field_move_waits_for_the_action_list_to_be_ram_built():
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (_party_list_view(), "party.list"),
            (_empty_action_view(), "party.action"),
            (_ready_action_view(), "party.action"),
            (_closed_field_view(), "field.free"),
        ]
    )
    ctx = _ctx(_start_view(), "menu.start", {"party_slot": 0, "move_id": FLASH_MOVE})

    taps = script.run(FieldMacros().use_flash(ctx))

    # START -> Pokemon, party slot, then the Flash confirmation -- no confirmation was sent
    # while the action list was still being built.
    assert taps == ["a", "a", "a"]
    assert script.index == len(script.views) - 1


def test_field_move_fails_closed_when_the_action_list_never_builds():
    # The party menu stays open but the action list is never RAM-built: the bounded gate
    # must exhaust its retries without ever sending the confirmation.
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (_party_list_view(), "party.list"),
            (_empty_action_view(), "party.action"),
            (_empty_action_view(), "party.action"),
            (_empty_action_view(), "party.action"),
        ]
    )
    ctx = _ctx(_start_view(), "menu.start", {"party_slot": 0, "move_id": FLASH_MOVE})

    with pytest.raises(AssertionError):
        script.run(FieldMacros().use_flash(ctx))

    # No confirmation (the third "a") was sent into a menu the agent cannot prove.
    assert script.taps == ["a", "a"]


def test_field_move_still_reports_an_unreadable_model_when_the_party_is_gone():
    # The party menu is gone (not just empty): the gate has nothing to wait for, so the
    # confirmation is still refused by the decoder as model_unreadable -- the fail-closed
    # path the confirm-closes-party tests pin down.
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (_party_list_view(), "party.list"),
            (_snap_with(_ui(menu=_action_window())), "party.action"),
        ]
    )
    ctx = _ctx(_start_view(), "menu.start", {"party_slot": 0, "move_id": FLASH_MOVE})

    with pytest.raises(CursorExecutionError) as failure:
        script.run(FieldMacros().use_flash(ctx))

    assert failure.value.failure.code == "model_unreadable"
    assert script.taps == ["a", "a"]
