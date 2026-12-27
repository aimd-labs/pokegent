"""Dig and Teleport wait for the party action menu like every other field move.

The A press on a party member draws the action menu one task turn before the game fills its
action list.  Choosing in that turn failed with ``model_unreadable`` before any input.  Fly and the
other field moves waited for the list; Dig and Teleport did not.
"""

import pytest
from test_field_move_confirm_closes_party import (
    DESTINATION,
    _ctx,
    _party,
    _party_open_view,
    _Script,
    _start_view,
    _ui,
)
from test_field_targets_hidden_flags import _state
from test_probe_primitives import snapshot

from pokegent.actions._exec.menu_executor import CursorExecutionError
from pokegent.actions.field.macros import FieldMacros

#: DIG move id; DIG_ACTION = CURSOR_OPTION_FIELD_MOVES + index 8 in FIELD_MOVE_IDS.
DIG_MOVE = 91
DIG_ACTION = 18 + 8
MOVES = (DIG_MOVE,)


def _member(slot, moves):
    from types import SimpleNamespace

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


def _action_window(cursor=0, maximum=1):
    """SMenuInfo: the action list window the game draws over the party menu."""
    return {
        "left": 0,
        "top": 0,
        "cursor_pos": cursor,
        "min_cursor_pos": 0,
        "max_cursor_pos": maximum,
        "window_id": 1,
        "font_id": 0,
        "option_width": 1,
        "option_height": 1,
        "columns": 1,
        "rows": maximum + 1,
        "window_in_use": True,
        "consistent": True,
    }


def _map_state():
    """Where the save block says Dig ends."""
    state, (group, number) = _state(()), DESTINATION.map_key
    return state.model_copy(
        update={"identity": state.identity.model_copy(update={"group": group, "number": number})}
    )


def _snap_with(ui):
    return snapshot().model_copy(
        update={
            "map": _map_state(),
            "party": (_member(0, MOVES), _member(1, ())),
            "ui": ui,
        }
    )


def _empty_action_view():
    """The action window is drawn but the RAM action list is not built yet."""
    return _snap_with(
        _ui(
            party=_party(action_ids=(), action_name="choose"),
            menu=_action_window(),
            tasks=((0, "Task_TryCreateSelectionWindow"),),
        )
    )


def _ready_action_view():
    """The action window is drawn and the RAM action list is built."""
    return _snap_with(
        _ui(
            party=_party(action_ids=(DIG_ACTION,), action_name="field_move"),
            menu=_action_window(),
            tasks=((0, "Task_HandleSelectionMenuInput"),),
        )
    )


def _field_free_view():
    return _snap_with(_ui())


def test_use_dig_teleport_waits_for_the_action_list_to_be_ram_built():
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (_party_open_view(), "party.list"),
            (_empty_action_view(), "party.action"),
            (_ready_action_view(), "party.action"),
            (_field_free_view(), "field.free"),
        ]
    )
    ctx = _ctx(_start_view(), "menu.start", {"party_slot": 0, "move_id": DIG_MOVE})

    taps = script.run(FieldMacros().use_dig_teleport(ctx))

    # START -> Pokemon, party slot, then the Dig confirmation -- no confirmation was sent
    # while the action list was still being built.
    assert taps == ["a", "a", "a"]
    assert script.index == len(script.views) - 1


def test_use_dig_teleport_fails_closed_when_the_action_list_never_builds():
    # The party menu stays open but the action list is never RAM-built: the bounded gate
    # must exhaust its retries without ever sending the confirmation.
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (_party_open_view(), "party.list"),
            (_empty_action_view(), "party.action"),
            (_empty_action_view(), "party.action"),
            (_empty_action_view(), "party.action"),
        ]
    )
    ctx = _ctx(_start_view(), "menu.start", {"party_slot": 0, "move_id": DIG_MOVE})

    with pytest.raises(AssertionError):
        script.run(FieldMacros().use_dig_teleport(ctx))

    # No confirmation (the third "a") was sent into a menu the agent cannot prove.
    assert script.taps == ["a", "a"]


def test_use_dig_teleport_still_reports_model_unreadable_when_the_party_is_gone():
    # The party menu is gone: the gate has nothing to wait for, so the confirmation is
    # still refused by the decoder as model_unreadable (fail-closed contract).
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (_party_open_view(), "party.list"),
            (_snap_with(_ui(menu=None)), "party.action"),
        ]
    )
    ctx = _ctx(_start_view(), "menu.start", {"party_slot": 0, "move_id": DIG_MOVE})

    with pytest.raises(CursorExecutionError) as failure:
        script.run(FieldMacros().use_dig_teleport(ctx))

    assert failure.value.failure.code == "model_unreadable"
    assert script.taps == ["a", "a"]
