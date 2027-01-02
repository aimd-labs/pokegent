"""The Silph Co 1F entrance map transition runs under CB2_ChangeMapMain (0x080C9BD0).

Live 2027-01-02 (live-1234 10:45:40Z, live-1242 10:52:52Z, issue #1079): after
`ctl:walk:N:4` on Silph Co 1F the scene went field.scripted_movement -> scene.unknown
with gMain.callback2 = fn:0x080C9BD0 and one task fn:0x080CA190; three unknown reads
escalated (E_SCENE_UNKNOWN) and the run stopped.  The callback is the neighbour of
CB2_DoChangeMap in src/fldeff_flash.c (CB2_ChangeMapMain, VBC_ChangeMapVBlank,
CB2_DoChangeMap) but was missing from the ROM profile symbols and CALLBACK2_KINDS,
so the map load read as unknown.
"""

from types import SimpleNamespace as NS

from pokegent.actions.menu.dialog import evidence as E
from pokegent.games.gen3.firered.reader import ui_symbols as U
from pokegent.games.gen3.firered.rom.rom_data import load_profiles

CHANGE_MAP_MAIN = 0x080C9BD0


def _snap(callback_name):
    ui = NS(
        valid=True,
        confidence={"main": 1.0, "tasks": 1.0, "text": 1.0, "script": 1.0, "menu": 1.0},
        main=NS(valid=True, in_battle=False, callback2=NS(name=callback_name)),
        tasks=NS(valid=True, active=()),
        menu=NS(valid=True, menu=None,
                yes_no=NS(window_id=6, window_in_use=False, task_active=False,
                          input_ready=None, field_prompt_open=False),
                multichoice=None, list_menu=None, quest_log_state=0,
                party=NS(menu_type=0, active_hint=False), bag=NS(bag_open=False),
                summary_screen_open=False,
                start_menu=NS(cursor_pos=0, num_items=7, window_id=255, task_active=False)),
        text=NS(valid=True, printers=(), windows=(), any_active=False, printing=False,
                waiting_for_button=False, field_message_task=False),
        script=NS(valid=True, controls_locked=False, status_name="shutdown",
                  mode_name="stopped", native=None),
        field=NS(valid=True, fade_active=False),
    )
    return NS(ui=ui, rom_profile="firered-us-rev0", map=None)


def test_change_map_main_is_in_the_firered_profile_at_the_rom_address():
    profile = load_profiles().get("firered-us-rev0")
    symbol = profile.symbols.get("CB2_ChangeMapMain")
    assert symbol is not None
    assert symbol.address == CHANGE_MAP_MAIN


def test_change_map_main_is_a_map_load_callback():
    assert "CB2_ChangeMapMain" in U.MAP_LOAD_CALLBACKS


def test_the_transition_under_change_map_main_is_a_busy_map_transition():
    verdict = E.classify(_snap("CB2_ChangeMapMain"))
    assert verdict is not None
    assert verdict.scene_id == E.MAP_TRANSITION
    assert verdict.busy is True


def test_the_neighbour_callback_still_classifies_as_before():
    verdict = E.classify(_snap("CB2_DoChangeMap"))
    assert verdict is not None
    assert verdict.scene_id == E.MAP_TRANSITION
