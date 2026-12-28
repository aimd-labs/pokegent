"""Party list after resume is ready for close even when the choose task is missing (#165)."""

from types import SimpleNamespace

from pokegent.actions.menu.start_party import refs as R
from pokegent.actions.menu.start_party.builder import StartPartyBuilder
from pokegent.actions.menu.start_party.detect import StartPartyDetector
from pokegent.options.registry import BuildContext


def _party_snapshot(*task_names: str, fade: bool = False) -> SimpleNamespace:
    tasks = tuple(
        SimpleNamespace(func=SimpleNamespace(name=name, verified=False))
        for name in task_names
    )
    party = SimpleNamespace(active_hint=True, menu_type=0, slot_id=0, action_name="",
                            action_ids=(), slot_id2=0, item_id=None, forced_send_out=None)
    ui = SimpleNamespace(
        valid=True,
        main=SimpleNamespace(valid=True, in_battle=False, callback2=None),
        tasks=SimpleNamespace(valid=True, active=tasks), menu_type=None,
        menu=SimpleNamespace(valid=True, yes_no=None, menu=None, multichoice=None,
                             party=party, start_menu=None),
        text=SimpleNamespace(valid=True, windows=(), printers=()),
        field=SimpleNamespace(valid=True, fade_active=fade),
        controls_locked=False,
    )
    mon = SimpleNamespace(
        personality=0x12345678, slot=0, nickname="Pikachu", is_egg=False,
        held_item=0, species=25, level=5, hp=20, max_hp=20,
        moves=(SimpleNamespace(move_id=33, pp=35),),
    )
    return SimpleNamespace(health=SimpleNamespace(valid=True), party=(mon,), ui=ui)


def _frame(snapshot) -> object:
    scene = StartPartyDetector().detect(snapshot)
    return StartPartyBuilder(item_options=None).build(
        BuildContext(snapshot=snapshot, scene=scene, objective="Test")
    )


def test_resumed_party_list_is_ready_close_only() -> None:
    scene = StartPartyDetector().detect(_party_snapshot("Task_HandleMenuInput"))
    assert scene is not None and scene.scene_id == R.PARTY_LIST
    assert not scene.busy
    assert scene.evidence["phase"] == "close_only"


def test_resumed_party_list_offers_close_only() -> None:
    frame = _frame(_party_snapshot("Task_HandleMenuInput"))
    assert {opt.id for opt in frame.options} == {"party:cancel"}


def test_loading_party_menu_stays_busy() -> None:
    busy = StartPartyDetector().detect
    assert busy(_party_snapshot("Task_TryCreateSelectionWindow")).busy is True
    assert busy(_party_snapshot("Task_HandleChooseMonInput", fade=True)).busy is True


def test_choose_party_list_still_offers_select_mon() -> None:
    snapshot = _party_snapshot("Task_HandleChooseMonInput")
    scene = StartPartyDetector().detect(snapshot)
    assert not scene.busy and scene.evidence["phase"] == "choose_mon"
    frame = _frame(snapshot)
    assert {opt.id for opt in frame.options} >= {"party:cancel", "party:12345678"}


def _give_ack_snapshot(*task_names: str) -> SimpleNamespace:
    """Synthetic copy of the live #274 post-give dump (stale yes/no flag, choose_mon action)."""
    snap = _party_snapshot(*task_names)
    ui = snap.ui
    ui.main.callback2 = SimpleNamespace(name="CB2_UpdatePartyMenu", verified=True)
    ui.menu.party.action_name, ui.menu.party.slot_id, ui.menu.party.item_id = "choose_mon", 5, 182
    ui.menu.yes_no = SimpleNamespace(window_in_use=True, window_id=6)
    holder = SimpleNamespace(**{**vars(snap.party[0]), "slot": 5, "held_item": 182})
    snap.party = (*snap.party, holder)
    return snap


def test_post_give_message_offers_only_a() -> None:
    snap = _give_ack_snapshot("Task_UpdateHeldItemSprite", "Task_PrintAndWaitForText")
    scene = StartPartyDetector().detect(snap)
    assert scene is not None and not scene.busy and scene.evidence["phase"] == "ack_message"
    options = _frame(snap).options
    assert [(o.id, o.verb) for o in options] == [("acknowledge_party_message", "ADVANCE_TEXT")]


def test_post_give_message_without_sprite_task_stays_busy() -> None:
    scene = StartPartyDetector().detect(_give_ack_snapshot("Task_PrintAndWaitForText"))
    assert scene is not None and scene.busy and scene.evidence["phase"] == "load_party"


def test_post_give_message_with_a_yes_no_task_stays_busy() -> None:
    snap = _give_ack_snapshot(
        "Task_UpdateHeldItemSprite", "Task_PrintAndWaitForText", "Task_SwitchItemsYesNo"
    )
    scene = StartPartyDetector().detect(snap)
    assert scene is not None and scene.evidence["phase"] != "ack_message"


def test_post_give_message_without_proven_transfer_stays_busy() -> None:
    snap = _give_ack_snapshot("Task_UpdateHeldItemSprite", "Task_PrintAndWaitForText")
    snap.party[1].held_item = 0
    scene = StartPartyDetector().detect(snap)
    assert scene is not None and scene.busy and scene.evidence["phase"] == "load_party"


def _boot_ack_snapshot() -> SimpleNamespace:
    """live-1081 boot state (#954): party list open with a finished message waiting for A.

    The give flow's held-item sprite task is absent (none in the task list), the stale
    ``item_id`` residue remains, and a verified ``Task_PrintAndWaitForText`` sits beside a
    printer waiting for the button on a verified ``CB2_UpdatePartyMenu``. This is exactly
    the state a rollover ``final.state`` captured after answering a dialog left the list
    open with the message up.
    """
    snap = _party_snapshot("Task_PrintAndWaitForText")
    ui = snap.ui
    ui.main.callback2 = SimpleNamespace(name="CB2_UpdatePartyMenu", verified=True)
    ui.menu.party.action_name, ui.menu.party.slot_id, ui.menu.party.item_id = (
        "choose_mon", 0, 68,
    )
    ui.menu.party.slot_id2 = 4
    ui.text = SimpleNamespace(
        valid=True,
        windows=(SimpleNamespace(window_id=6),),
        printers=(SimpleNamespace(window_id=6, waiting_for_button=True),),
    )
    # the real boot task func is verified; the shared helper creates verified=False, so
    # re-stamp the print waiter with the live verification flag.
    snap.ui.tasks.active[0].func.verified = True
    return snap


def test_boot_party_message_ack_is_ready_not_busy() -> None:
    """#954: a rollover boot with the party list open on a finished message must offer A."""
    snap = _boot_ack_snapshot()
    scene = StartPartyDetector().detect(snap)
    assert scene is not None and scene.scene_id == R.PARTY_LIST
    assert not scene.busy
    assert scene.evidence["phase"] == "ack_message"
    frame = _frame(snap)
    assert [(o.id, o.verb) for o in frame.options] == [
        ("acknowledge_party_message", "ADVANCE_TEXT")
    ]


def _move_tutor_residue(*task_names: str, action_name: str = "move_tutor") -> SimpleNamespace:
    """Live #518 post-grant frame: the move tutor (action 12) left the party list idle."""
    snap = _party_snapshot(*task_names)
    snap.ui.menu.party.action_name = action_name
    snap.ui.menu.party.item_id = None
    return snap


def test_move_tutor_residue_is_close_only_not_busy() -> None:
    """#518: after a tutor grants a move the idle party list must not busy-loop forever."""
    scene = StartPartyDetector().detect(_move_tutor_residue())
    assert scene is not None and scene.scene_id == R.PARTY_LIST
    assert not scene.busy
    assert scene.evidence["phase"] == "close_only"
    frame = _frame(_move_tutor_residue())
    assert {opt.id for opt in frame.options} == {"party:cancel"}


def test_move_tutor_residue_with_leftover_task_is_close_only() -> None:
    """A residual recovery task behind the tutor action must not force a live choose above B."""
    scene = StartPartyDetector().detect(_move_tutor_residue("Task_MoveTutorRecovery"))
    assert scene is not None and not scene.busy and scene.evidence["phase"] == "close_only"


def test_move_tutor_residue_during_fade_stays_busy() -> None:
    # A snapshot with fade has not settled; it must stay busy until the fade completes.
    snap = _move_tutor_residue()
    snap.ui.field.fade_active = True
    assert StartPartyDetector().detect(snap).busy


def test_item_transfer_list_never_reads_idle_close_only() -> None:
    """An unproven item transfer (give context) must still stay busy, never B-cancel (#274)."""
    snap = _party_snapshot("Task_PrintAndWaitForText")
    snap.ui.menu.party.action_name = "use_item"
    snap.ui.menu.party.item_id = 182
    scene = StartPartyDetector().detect(snap)
    assert scene is not None and scene.busy and scene.evidence["phase"] == "load_party"

def test_party_list_with_cancel_after_a_or_b_press_is_close_only() -> None:
    # #1006: a field move picked from the action menu leaves the list with only
    # Task_CancelAfterAorBPress; it must be close-only (B), never a permanent busy load.
    scene = StartPartyDetector().detect(_party_snapshot("Task_CancelAfterAorBPress"))
    assert scene is not None and scene.scene_id == R.PARTY_LIST
    assert not scene.busy
    assert scene.evidence["phase"] == "close_only"


def test_party_list_with_cancel_after_a_or_b_press_offers_cancel_only() -> None:
    frame = _frame(_party_snapshot("Task_CancelAfterAorBPress"))
    assert {opt.id for opt in frame.options} == {"party:cancel"}


def test_cancel_after_a_or_b_press_beside_an_unknown_task_stays_busy() -> None:
    scene = StartPartyDetector().detect(
        _party_snapshot("Task_CancelAfterAorBPress", "Task_SomeOtherOwner")
    )
    assert scene is not None and scene.busy is True


def _take_ack_snapshot(yes_no_task_active: bool = False) -> SimpleNamespace:
    """Live-1182 #1056: the EXP. Share was taken off a party member, message waiting for A.

    The party message owns window 6 and the stale ``sYesNoWindowId`` points at that same
    window: ``window_in_use`` is True while no yes/no task is live (``task_active`` False).
    """
    snap = _party_snapshot("Task_UpdateHeldItemSprite", "Task_PrintAndWaitForText")
    ui = snap.ui
    ui.main.callback2 = SimpleNamespace(name="CB2_UpdatePartyMenu", verified=True)
    ui.menu.party.action_name, ui.menu.party.slot_id, ui.menu.party.item_id = "choose_mon", 1, 20
    ui.menu.party.action_ids = (4, 5, 9)
    ui.menu.yes_no = SimpleNamespace(
        window_id=6, window_in_use=True, task_active=yes_no_task_active
    )
    ui.text = SimpleNamespace(
        valid=True,
        windows=(SimpleNamespace(window_id=6),),
        printers=(SimpleNamespace(window_id=6, waiting_for_button=True),),
    )
    return snap


def test_taken_held_item_message_offers_a_ack() -> None:
    """#1056: the post-TAKE message must be acknowledged, not a busy load_party loop."""
    snap = _take_ack_snapshot()
    scene = StartPartyDetector().detect(snap)
    assert scene is not None and scene.scene_id == R.PARTY_LIST
    assert not scene.busy
    assert scene.evidence["phase"] == "ack_message"
    assert [(o.id, o.verb) for o in _frame(snap).options] == [
        ("acknowledge_party_message", "ADVANCE_TEXT")
    ]


def test_taken_held_item_message_with_a_live_yes_no_task_stays_busy() -> None:
    """A live yes/no task still blocks the A acknowledge (fail closed)."""
    snap = _take_ack_snapshot(yes_no_task_active=True)
    scene = StartPartyDetector().detect(snap)
    assert scene is not None and scene.busy
