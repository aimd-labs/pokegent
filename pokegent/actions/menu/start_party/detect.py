"""RAM/task based detection for the regular START and field-party menus."""

from __future__ import annotations

from typing import Any

from pokegent.actions.menu.dialog.evidence import (
    party_close_message_waiting,
    party_exit_yes_no_open,
    party_learning_yes_no_task,
)
from pokegent.actions.menu.start_party import refs as R
from pokegent.games.gen3.firered.reader.schemas import StateSnapshot
from pokegent.games.gen3.firered.reader.screen_text import PARTY_YES_NO_TASKS
from pokegent.state.scenes import PriorityClass, SceneResult

#: ``gPartyMenu.action`` values that mean an item/held-item transfer owns the screen. Such a list
#: must never be treated as an idle resume list (B-cancel) while the transfer is unproven (#274).
_GIVE_ACTIONS = frozenset(
    {"use_item", "give_item", "give_pc_item", "give_mailbox_mail", "reusable_item"}
)


_SCRIPTED_CHOOSE_MENU_TYPE = 3
_SCRIPTED_CHOOSE_ACTION = "choose_and_close"
# The only task a field move from the action menu leaves on the party list: A or B cancels.
_CANCEL_AFTER_A_OR_B = frozenset({"Task_CancelAfterAorBPress"})


def scripted_choose_menu(party: Any, members: Any) -> bool:
    """True for the scripted ``ChoosePartyMon`` list, which is a choose list by construction.

    That menu type never grows an action submenu and closes the instant a row is picked, so its
    rows are chooseable even on the frames where the reader has not resolved the cursor task and
    the detector would otherwise park it as a busy ``load_party`` (#PLAY BLOCKER, live-0757/0758).

    ``menu_type``/``action`` live in a struct that outlives the list, so the pair alone can also
    describe a list that is not on screen. The cursor index has to land inside the party the
    reader can see: that second, independent fact is what says this list is taking input now.
    """
    if party is None:
        return False
    if getattr(party, "menu_type", None) != _SCRIPTED_CHOOSE_MENU_TYPE:
        return False
    if getattr(party, "action_name", None) != _SCRIPTED_CHOOSE_ACTION:
        return False
    slot = getattr(party, "slot_id", None)
    return isinstance(slot, int) and 0 <= slot < len(members or ())


def _tasks(ui: Any) -> frozenset[str]:
    return frozenset(task.func.name for task in ui.tasks.active if task.func.name is not None)


def _idle_resume_list(ui: Any, party: Any, task_names: frozenset[str]) -> bool:
    """True when the party list is showing with no input owner committed to it.

    A scripted handoff (e.g. a move tutor granting a move, ``PARTY_ACTION_MOVE_TUTOR``,
    closes a dialog and leaves the party list open and idle: no live choose/submenu task and
    no item transfer). Only B (close) is safe there. Fail closed: a transfer, a build modal,
    an open list menu or a waiting printer all keep it busy.
    """
    if party is None or party.menu_type != 0:
        return False
    text = getattr(ui, "text", None)
    if text is not None and any(p.waiting_for_button for p in getattr(text, "printers", ())):
        return False
    menu = ui.menu
    # A field move chosen from the action menu (Surf/Strength) returns with its message
    # ("No SURFING here!") and leaves the list with only Task_CancelAfterAorBPress running:
    # the next A or B press cancels the menu (live-1127, #1006). The action byte, item id and
    # the yes/no window in use are leftovers of that selection, with no task owning them —
    # only B (party:cancel) is safe there, the same close-only contract as below.
    if task_names and task_names <= _CANCEL_AFTER_A_OR_B:
        if menu is not None:
            for owner in ("multichoice", "list_menu"):
                sub = getattr(menu, owner, None)
                if sub is not None and sub.window_in_use:
                    return False
            yes_no = getattr(menu, "yes_no", None)
            if (
                yes_no is not None
                and yes_no.window_in_use
                and getattr(yes_no, "task_active", None) is not False
            ):
                return False
        return True
    if getattr(party, "item_id", None) is not None or party.action_name in _GIVE_ACTIONS:
        return False
    if menu is not None:
        yes_no = getattr(menu, "yes_no", None)
        if yes_no is not None and yes_no.window_in_use:
            return False
        choice = getattr(menu, "multichoice", None)
        if choice is not None and choice.window_in_use:
            return False
        list_menu = getattr(menu, "list_menu", None)
        if list_menu is not None and list_menu.window_in_use:
            return False
    # A tutor that just granted a move leaves the action byte at ``move_tutor`` (12) and only a
    # no-op/recovery task; a fully idle resume list may have no task at all (the #415 case). Both
    # are B-close only. Any other unclaimed task means an owner we do not know still holds input.
    if party.action_name == "move_tutor":
        return True
    return not task_names


def give_message_waiting(snapshot: Any, task_names: frozenset[str]) -> bool:
    """The post-give party message waits for A (#274): sprite task beside the text waiter.

    Fail closed: any ``*YesNo*`` task means A could answer YES, and the slot must already
    hold the bag item the menu was opened with (the transfer is proven).
    """
    if not {"Task_UpdateHeldItemSprite", "Task_PrintAndWaitForText"} <= task_names:
        return False
    ui = snapshot.ui
    cb = ui.main.callback2
    party = ui.menu.party
    held = next((m.held_item for m in snapshot.party if m.slot == party.slot_id), None)
    return bool(
        not any("YesNo" in name for name in task_names)
        and not task_names & {"Task_HandleChooseMonInput"}
        and party.item_id and held == party.item_id
        and cb is not None and cb.name == "CB2_UpdatePartyMenu" and cb.verified is True
        and ui.field.fade_active is False
    )


def party_message_ack_waiting(ui: Any, task_names: frozenset[str]) -> bool:
    """A party text message waits on the open list, and no menu input owns the screen.

    Verified ``Task_PrintAndWaitForText`` with a waiting printer on a verified
    ``CB2_UpdatePartyMenu`` means the party screen is showing a finished message: the only
    legal input is A (advance). This is the same ack as :func:`give_message_waiting` but
    also reachable when the give/held-item sprite task is absent (boot from a rollover
    ``final.state`` whose last action answered a dialog and left the list open with the
    message up, live-1081..1083). Fail closed: any choose/submenu/build/menu task or any
    live menu window keeps it busy, because there A could mean YES/no cursor action.
    """
    if not (ui is not None and ui.valid and ui.main.valid and ui.main.in_battle is False):
        return False
    if ui.tasks is None or not ui.tasks.valid or ui.text is None or not ui.text.valid:
        return False
    if "Task_PrintAndWaitForText" not in task_names:
        return False
    printers = getattr(ui.text, "printers", ())
    if not any(getattr(p, "waiting_for_button", False) for p in printers):
        return False
    cb = ui.main.callback2
    if cb is None or cb.name != "CB2_UpdatePartyMenu" or cb.verified is not True:
        return False
    party = ui.menu.party
    if party is None or party.active_hint is not True or party.menu_type != 0:
        return False
    if ui.field is None or ui.field.fade_active is True:
        return False
    if task_names & {
        "Task_HandleChooseMonInput",
        "Task_HandleSelectionMenuInput",
        "Task_TryCreateSelectionWindow",
        "Task_HandleMenuInput",
        "Task_ClosePartyMenuAfterText",
    }:
        return False
    menu = ui.menu
    # ``sYesNoWindowId`` is a global that outlives the question and can point at the window the
    # party message is printed in (take a held item: window 6, #1056). Only a live yes/no task
    # makes A a cursor answer; a stale window id with ``task_active is False`` does not, and a
    # live yes/no was already taken by ``party_exit_yes_no_open`` / ``party_learning_yes_no_task``.
    yes_no = getattr(menu, "yes_no", None)
    if (
        yes_no is not None
        and getattr(yes_no, "window_in_use", False)
        and getattr(yes_no, "task_active", None) is not False
    ):
        return False
    for box in (
        getattr(menu, "menu", None),
        getattr(menu, "multichoice", None),
        getattr(menu, "list_menu", None),
    ):
        if box is not None and getattr(box, "window_in_use", False):
            return False
    return True


#: Task_HandleWhichMoveInput: "Restore which move?" / "Raise the PP of which move?"
WHICH_MOVE_TASK = 0x081256C0
#: The tasks of src/party_menu.c that read a yes/no answer (swap the held items, mail, cancel),
#: beside those the dialog family owns. The window alone stays allocated after the answer.
YES_NO_TASKS = PARTY_YES_NO_TASKS


def item_animation(ui: Any) -> str | None:
    """The picture an item used from the party plays; at the end it waits for A."""
    states = [task.item_use_anim.state for task in ui.tasks.active if task.item_use_anim]
    return ("ack_message" if 12 in states else "load_party") if states else None


def asked(ui: Any) -> str | None:
    """What the party screen waits for beside its lists: a move, a yes/no, or A on a message."""
    text, menu = ui.text, ui.menu.menu
    if text.valid and any(p.waiting_for_button for p in text.printers):
        return "ack_message"
    if text.valid and text.printers or menu is None or not menu.window_in_use:
        return None
    if not menu.consistent or menu.min_cursor_pos != 0:
        return None
    owners = {task.func.ptr & ~1 for task in ui.tasks.active}
    if WHICH_MOVE_TASK in owners:
        return "choose_move"
    return "yes_no" if menu.max_cursor_pos == 1 and owners.intersection(YES_NO_TASKS) else None


class StartPartyDetector:
    name = "start_party"
    priority = PriorityClass.MENU
    specificity = 40
    claimed_scenes = R.CLAIMED_SCENES

    def __init__(self, open_mode: bool = False) -> None:
        self.open = open_mode  # name every question instead of taking it for a busy screen

    def detect(self, snapshot: StateSnapshot) -> SceneResult | None:
        ui = snapshot.ui
        if ui is None or not ui.valid or ui.main.in_battle is not False:
            return None
        if (party_exit_yes_no_open(ui) or party_learning_yes_no_task(ui) is not None
                or party_close_message_waiting(ui)):
            return None  # The modal dialog owns the input; do not add a busy party claim.
        task_names = _tasks(ui)
        start = ui.menu.start_menu
        if start is not None and start.task_active is True and ui.menu_type == "start_menu":
            fade = ui.field.fade_active is True
            return SceneResult(
                scene_id=R.START,
                confidence=0.98,
                busy=fade,
                evidence={
                    "phase": "fade" if fade else "choose",
                    "cursor": start.cursor_pos,
                    "entries": start.num_items,
                },
            )

        party = ui.menu.party
        if self.open and (phase := item_animation(ui)):
            return SceneResult(
                scene_id=R.PARTY_LIST,
                confidence=0.9,
                busy=phase == "load_party",
                evidence={"phase": phase, "party_action": "item_animation"},
            )
        if party is None or party.active_hint is not True:
            return None
        scripted_choose = scripted_choose_menu(party, getattr(snapshot, "party", ()))
        if party.menu_type != 0 and not scripted_choose:
            return None
        fade = ui.field.fade_active is True
        # ``CHOOSE_SINGLE_MON`` never grows an action menu, so it is the choose phase even on a
        # frame where the cursor task has not resolved yet.
        choose = "Task_HandleChooseMonInput" in task_names or scripted_choose
        submenu = "Task_HandleSelectionMenuInput" in task_names
        building = "Task_TryCreateSelectionWindow" in task_names
        if choose and party.action_name == "switch":
            scene, phase = R.PARTY_REORDER, "choose_swap_target"
        elif submenu:
            ids = frozenset(party.action_ids)
            if ids and ids <= frozenset({4, 5, 9}):
                scene = R.PARTY_HELD_ITEM
            elif ids and ids <= frozenset({7, 8, 9}):
                # Mail is deliberately left to a later party increment; do not claim it as
                # covered merely because the common action decoder can label it.
                return None
            else:
                scene = R.PARTY_ACTION
            phase = "choose_action"
        elif building:
            scene, phase = R.PARTY_ACTION, "build_action_menu"
        elif self.open and not choose:
            scene, phase = R.PARTY_LIST, asked(ui) or "load_party"
            if phase == "load_party" and _idle_resume_list(ui, party, task_names):
                phase = "close_only"
        elif give_message_waiting(snapshot, task_names):
            scene, phase = R.PARTY_LIST, "ack_message"
        elif choose:
            scene, phase = R.PARTY_LIST, "choose_mon"
        elif "Task_HandleMenuInput" in task_names:
            scene, phase = R.PARTY_LIST, "close_only"  # idle resume list: B closes it (fail-closed)
        elif _idle_resume_list(ui, party, task_names):
            # A move tutor granted a move and left the party list idle: offer B-cancel (tutor
            # residue), never a permanent busy ``load_party`` that churns with 0 actions (#518).
            scene, phase = R.PARTY_LIST, "close_only"
        elif party_message_ack_waiting(ui, task_names):
            # A finished party message waits for A with no input owner (boot from a rollover
            # final.state, #954): never ``load_party`` busy that churns with 0 actions.
            scene, phase = R.PARTY_LIST, "ack_message"
        else:
            scene, phase = R.PARTY_LIST, "load_party"
        busy = fade or building or phase == "load_party"
        return SceneResult(
            scene_id=scene,
            confidence=0.98 if choose or submenu else 0.9,
            busy=busy,
            evidence={
                "phase": "fade" if fade else phase,
                "slot": party.slot_id,
                "party_action": party.action_name,
                "action_count": len(party.action_ids),
            },
        )


def build_detectors(open_mode: bool = False) -> tuple[StartPartyDetector, ...]:
    return (StartPartyDetector(open_mode),)
