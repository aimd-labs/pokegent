from types import SimpleNamespace as NS

import pytest

from pokegent.actions.field.macros import _field_free_after_bag_failure
from pokegent.games.gen3.firered.reader.ui import UiEvidenceReader
from pokegent.games.gen3.firered.rom.rom_data import load_profiles


def observation(task="Task_CancelAfterAorBPress", callback="CB2_UpdatePartyMenu"):
    menu = NS(start_menu=None, bag=None, party=NS(active_hint=True), list_menu=None,
              menu=None, yes_no=None, summary_screen_open=False)
    ui = NS(valid=True, main=NS(valid=True, callback2=NS(name=callback, verified=True)),
            tasks=NS(valid=True, active=(NS(func=NS(name=task, verified=True)),)),
            field=NS(valid=True, fade_active=False, forced_movement=False, prevent_step=False),
            menu=menu,
            text=NS(waiting_for_button=False), script=NS(running=False, controls_locked=False))
    return NS(snapshot=NS(ui=ui), scene=NS(scene_id="party.list", busy=True))


def test_cleanup_acknowledges_error_then_closes_party_and_verifies_field():
    current = observation()
    presses = []

    def tap(button, hold, wait):
        assert button == "b"
        presses.append(button)
        if len(presses) == 1:
            current.snapshot.ui.tasks.active[0].func.name = "Task_HandleChooseMonInput"
        else:
            current.snapshot.ui.menu.party = None
            current.snapshot.ui.main.callback2.name = "CB2_Overworld"
            current.snapshot.ui.tasks.active = ()
            current.scene.scene_id, current.scene.busy = "field.free", False

    actor = NS(tap=tap, advance_frames=lambda frames: None)
    _field_free_after_bag_failure(actor, NS(observe=lambda: current), None)
    assert presses == ["b", "b"]


@pytest.mark.parametrize("change", ["callback", "unverified", "invalid", "extra", "stuck"])
def test_cleanup_requires_proven_single_task_and_verified_exit(change):
    current = observation()
    ui = current.snapshot.ui
    if change == "callback":
        ui.main.callback2.name = "CB2_Unknown"
    elif change == "unverified":
        ui.tasks.active[0].func.verified = False
    elif change == "invalid":
        ui.tasks.valid = False
    elif change == "extra":
        ui.tasks.active += (NS(func=NS(name=None, verified=False)),)
    presses = []
    actor = NS(tap=lambda *args: presses.append(args), advance_frames=lambda frames: None)
    with pytest.raises(RuntimeError, match="input budget|did not restore"):
        _field_free_after_bag_failure(actor, NS(observe=lambda: current), None)
    assert len(presses) == (12 if change == "stuck" else 0)


def test_error_task_resolves_from_source_bound_profile():
    reader = UiEvidenceReader(None, load_profiles().get("firered-us-rev0"))
    ref = reader._fn(NS(used=set()), 0x0812492D)
    assert ref.name == "Task_CancelAfterAorBPress" and ref.verified
