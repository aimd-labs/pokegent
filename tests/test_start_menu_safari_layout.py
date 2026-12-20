"""The Safari Zone START menu prepends RETIRE: navigation must resolve live rows.

Regression for the live-0969/0970 block: while standing in the Safari Zone West
pond, BAG (rod) and POKEMON (fly) cursor targets were hardcoded to the normal
field layout (1 and 2).  The ROM builds the Safari menu as RETIRE, POKEDEX,
POKEMON, BAG, PLAYER, OPTION, EXIT (src/start_menu.c
SetUpStartMenu_SafariZone), so the same taps landed on POKEMON -> party.list
and POKEDEX -> pokedex.list instead.  The fix is the same source of truth the
ROM uses: FLAG_SYS_SAFARI_MODE.

Synthetic RAM/UI only; no emulator.
"""

import pytest
from test_field_start_menu_entry import START_MENU, _snap, _ui
from test_start_bag_unsupported import _start_snapshot

from pokegent.actions.field import macros as M
from pokegent.games.gen3.firered.reader.menu_decoders import (
    SAFARI_COUNT,
    SAFARI_START_LABELS,
    decode_start_menu,
)
from pokegent.games.gen3.firered.reader.schemas import FlagSet
from pokegent.games.gen3.firered.rom import constants as C


def _safari_snapshot(*, count=7, cursor=0):
    menu = _ui(
        start={**START_MENU, "num_items": count, "cursor_pos": cursor},
        menu_type="start_menu",
    )
    return _snap(ui=menu).model_copy(update={"flags": FlagSet(set_ids=(C.FLAG_SYS_SAFARI_MODE,))})


def test_safari_start_menu_decodes_retire_first_without_save():
    snapshot = _safari_snapshot(cursor=1)
    model = decode_start_menu(snapshot)
    assert model is not None
    keys = [entry.stable_key for entry in model.entries]
    assert keys == [
        "start:retire",
        "start:pokedex",
        "start:pokemon",
        "start:bag",
        "start:player",
        "start:options",
        "start:exit",
    ]
    assert model.selected_key == "start:pokedex"


def test_safari_start_menu_has_no_save_row():
    snapshot = _safari_snapshot()
    model = decode_start_menu(snapshot)
    assert model is not None
    assert all("save" not in entry.stable_key for entry in model.entries)
    assert len(model.entries) == SAFARI_COUNT == len(SAFARI_START_LABELS)


def test_normal_field_layout_is_unchanged():
    # Control: the same snapshot without the Safari flag keeps POKEMON=1, BAG=2.
    snapshot = _start_snapshot()
    model = decode_start_menu(snapshot)
    assert model is not None
    keys = [entry.stable_key for entry in model.entries]
    assert keys.index("start:pokemon") == 1
    assert keys.index("start:bag") == 2


def test_start_role_cursor_resolves_safari_shift():
    snapshot = _safari_snapshot(cursor=0)
    assert M.FieldMacros._start_role_cursor(snapshot, M.START_POKEMON) == 2
    assert M.FieldMacros._start_role_cursor(snapshot, M.START_BAG) == 3
    # A role that is absent from the decoded layout is never guessed.
    with pytest.raises(RuntimeError):
        M.FieldMacros._start_role_cursor(snapshot, "start:unknown")


def test_start_role_cursor_normal_field_keeps_fixed_indices():
    snapshot = _start_snapshot()
    assert M.FieldMacros._start_role_cursor(snapshot, M.START_POKEMON) == 1
    assert M.FieldMacros._start_role_cursor(snapshot, M.START_BAG) == 2


def test_start_role_cursor_fails_closed_when_menu_undecodable():
    # Decode requires menu.task_active; a task-less snapshot must fail closed
    # instead of trusting a flag, so a select never presses A on an unverified
    # row (the flag alone stays valid for decoding, not for guessing indices).
    snapshot = _snap().model_copy(
        update={"flags": FlagSet(set_ids=(C.FLAG_SYS_SAFARI_MODE,))}
    )
    with pytest.raises(RuntimeError):
        M.FieldMacros._start_role_cursor(snapshot, M.START_BAG)
    with pytest.raises(RuntimeError):
        M.FieldMacros._start_role_cursor(snapshot, M.START_POKEMON)
