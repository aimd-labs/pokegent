"""Generic MenuModel cursor execution for START and field-party choices."""

from __future__ import annotations

from pokegent.actions._exec.menu_executor import select_menu_entry
from pokegent.actions._exec.models import ExecutionKind, Interrupt, Tap, WaitUntil
from pokegent.actions._exec.registry import Arg, ExecutorSpec, StepContext
from pokegent.actions.field.macros import _field_free_after_bag_failure
from pokegent.actions.menu.dialog.macros import CursorMismatch, _navigate, menu_cursor
from pokegent.actions.menu.start_party import refs as R
from pokegent.actions.menu.start_party.detect import asked, item_animation
from pokegent.games.gen3.firered.reader.menu_decoders import (
    decode_party_action,
    decode_party_menu,
    decode_party_reorder,
    decode_start_menu,
)
from pokegent.pipeline import Observation


def _bag_item_quantity(snapshot, item_id: int) -> int:
    return sum(
        item.quantity
        for pocket in snapshot.bag
        for item in pocket.items
        if item.item_id == item_id
    )


#: pret/pokefirered 037335f4 include/constants/items.h 121..132; mail_data.c ItemIsMail is
#: true exactly for those ids and false otherwise.  Public game facts, not table reads.
MAIL_ITEM_IDS = frozenset(range(121, 133))


def _swap_binding_failures(
    snapshot,
    *,
    selected_slot,
    target_personality,
    old_held,
    item_id,
    bag_count,
    pre_action,
) -> tuple[str, ...]:
    """Named premises of the swap prompt that do not hold (empty = bound).

    The names ride in the Interrupt reason so the next live occurrence shows which premise the
    reader missed (issue #1044: live-1163 04:46:15Z interrupted with no way to tell).
    """
    if not 1 <= item_id <= 65535 or item_id in MAIL_ITEM_IDS:
        return ("item_id",)
    if old_held in (0, item_id) or old_held in MAIL_ITEM_IDS:
        return ("old_held",)
    ui = snapshot.ui
    if ui is None or ui.menu is None:
        return ("ui",)
    # ``ui.valid`` is only ``main.valid``: every section is read independently and an invalid
    # section's empty/None values mean unknown, never "no task/window/fade/script".
    for section_name in ("main", "tasks", "text", "script", "menu", "field"):
        section = getattr(ui, section_name, None)
        if section is None or section.valid is not True:
            return (f"ui_invalid:{section_name}",)
    script = ui.script
    # A loaded script is a positive fact; None (unknown) is not proof that no script exists.
    if script.running is not False:
        return ("script_running",)
    if not _party_prompt_candidate(snapshot):
        return ("prompt_shape",)
    party, menu, yes_no, text = ui.menu.party, ui.menu.menu, ui.menu.yes_no, ui.text
    callback = ui.main.callback2
    mon = next((member for member in snapshot.party if member.slot == selected_slot), None)
    if callback is None or callback.name != "CB2_UpdatePartyMenu" or callback.verified is not True:
        return ("callback",)
    if party.slot_id != selected_slot or party.item_id != item_id:
        return ("slot_or_item",)
    # The source preserves gPartyMenu.action across CursorCB_Give/CB2_GiveHoldItem.  Require the
    # same proven pre-give action, restricted to the two source-owned give entries.
    if pre_action not in ("choose_mon", "give_item") or party.action_name != pre_action:
        return ("pre_action",)
    if mon is None or mon.personality != target_personality or mon.held_item != old_held:
        return ("member",)
    if _bag_item_quantity(snapshot, item_id) != bag_count:
        return ("bag_count",)
    # sLockFieldControls stays set for the whole out-of-battle item script: the live give
    # (live-1163 04:46:15Z) and an offline replay of ckpt-0000125.state both stop here with
    # '(unmet: script_locked)'.  The lock blocks field movement, not the party menu input - the
    # message acknowledgement and the YES/NO window work with the lock set (issue #1044).
    if text is None or text.valid is not True:
        return ("text",)
    if yes_no is None or yes_no.window_in_use is not True:
        return ("yes_no_window",)
    if menu.cursor_pos != 0:
        return ("yes_no_cursor",)
    if menu.window_id != yes_no.window_id:
        return ("window_id",)
    if not any(window.window_id == yes_no.window_id for window in text.windows):
        return ("text_windows",)
    return ()


def _swap_binding(snapshot, **kwargs) -> bool:
    """Prove the prompt is the swap question for THIS member/item from owned transition facts."""
    return not _swap_binding_failures(snapshot, **kwargs)


def _swap_message_waiting(snapshot, *, selected_slot, target_personality, old_held, item_id,
                          bag_count, pre_action) -> bool:
    """The "already holding X.\\pWould you like to switch..." message paused for A (#274).

    pokefirered party_menu.c prints that text with a ``\\p`` break; ``Task_SwitchItemsYesNo`` only
    opens the YES/NO window after ``Task_PrintAndWaitForText`` ends.  Both pinned tasks must be
    active and the same member/item/bag premises as ``_swap_binding`` must hold.  This only
    licenses acknowledging the message, never the YES.
    """
    ui = snapshot.ui
    if ui is None or getattr(getattr(ui, "menu", None), "party", None) is None:
        return False
    if any(getattr(s, "valid", None) is not True for s in (ui.main, ui.tasks, ui.field, ui.script)):
        return False
    names = {task.func.name for task in ui.tasks.active}
    if not {"Task_SwitchItemsYesNo", "Task_PrintAndWaitForText"} <= names:
        return False
    party, callback = ui.menu.party, ui.main.callback2
    mon = next((m for m in snapshot.party if m.slot == selected_slot), None)
    return bool(
        old_held not in (0, item_id) and old_held not in MAIL_ITEM_IDS
        and item_id not in MAIL_ITEM_IDS and ui.main.in_battle is False
        and ui.field.fade_active is False and ui.script.running is False
        and callback is not None and callback.name == "CB2_UpdatePartyMenu"
        and callback.verified is True and party.slot_id == selected_slot
        and party.item_id == item_id and party.action_name == pre_action
        and pre_action in ("choose_mon", "give_item")
        and mon is not None and mon.personality == target_personality
        and mon.held_item == old_held and _bag_item_quantity(snapshot, item_id) == bag_count
    )


def _party_prompt_candidate(snapshot) -> bool:
    """A live two-entry party prompt on the give return path, used only to STOP.

    Pinned ``party_menu.c`` opens ``Task_SwitchItemsYesNo`` only when the target already holds an
    item.  The current profile does not prove that task symbol, so this structural shape cannot
    prove that YES means swap: it may only withhold input.  (The settled prompt's text printer is
    deliberately inactive, so text activity is not a valid discriminator either.)
    """
    ui = snapshot.ui
    if ui is None or not ui.valid or ui.main.in_battle is not False:
        return False
    party = ui.menu.party
    menu = ui.menu.menu
    if party is None or party.active_hint is not True or getattr(party, "menu_type", None) != 0:
        return False
    if ui.field is None or ui.field.fade_active is not False:
        return False
    if any(task.func.name == "Task_HandleSelectionMenuInput" for task in ui.tasks.active):
        return False
    if ui.menu.bag is not None and ui.menu.bag.bag_open:
        return False
    listing = ui.menu.list_menu
    if listing is not None and listing.window_in_use:
        return False
    return bool(
        menu is not None
        and menu.window_in_use
        and menu.consistent
        and menu.min_cursor_pos == 0
        and menu.max_cursor_pos == 1
        and menu.cursor_pos in (0, 1)
    )


def _waits_for_a(current) -> bool:
    ui = current.snapshot.ui
    return ui is not None and any(p.waiting_for_button for p in ui.text.printers)


def _party_input_ready(current) -> bool:
    """A settled party menu is the verifier's turn, not a reason to send more input."""
    ui = current.snapshot.ui
    party = ui.menu.party if ui is not None and ui.valid else None
    return bool(
        current.scene.busy is False
        and current.scene.scene_id
        in (R.PARTY_LIST, R.PARTY_ACTION, R.PARTY_REORDER, R.PARTY_HELD_ITEM)
        and party is not None
        and party.active_hint is True
        and ui.field is not None
        and ui.field.fade_active is False
    )


def _decoder(scene: str):
    if scene == R.START:
        return decode_start_menu
    if scene == R.PARTY_LIST:
        return decode_party_menu
    if scene == R.PARTY_REORDER:
        return decode_party_reorder
    return decode_party_action


def select(ctx: StepContext):
    scene = ctx.frame.scene_id
    contract = ctx.option.action_contract
    if contract is None or contract.cursor_key is None:
        raise RuntimeError("START/party selection has no cursor key in its action contract")
    stable_key = contract.cursor_key
    observation = Observation(ctx.snapshot, ctx.scene)
    if scene in (R.PARTY_LIST, R.PARTY_REORDER):
        # CB2_UpdatePartyMenu exposes the party cursor task before the fade finishes, but
        # FireRed deliberately ignores keys while that game-owned input gate is active.
        # Waiting here only advances a pure fade; the decider still owns every semantic input.
        observation = yield WaitUntil(
            lambda current: bool(
                current.snapshot.ui is not None
                and current.snapshot.ui.valid
                and current.snapshot.ui.menu.party is not None
                and current.snapshot.ui.menu.party.active_hint is True
                and current.snapshot.ui.field.fade_active is False
            ),
            max_frames=90,
        )
    if stable_key == "party:cancel":
        # The ROM's choose-mon list has no physical BACK row; B is its verified close input.
        # Keep BACK in the model so agent always has a way out, but never walk into a synthetic
        # cursor row that the game does not own.
        return (yield Tap("b", hold_frames=4, wait_frames=12))
    observation = yield from select_menu_entry(
        observation,
        stable_key,
        _decoder(scene),
        tap=lambda button: Tap(button, hold_frames=4, wait_frames=12),
        max_moves=12,
        readback_retries=2,
    )
    if scene == R.PARTY_HELD_ITEM and stable_key == "party_action:give":
        item_id = ctx.args.get("item_id")
        if not isinstance(item_id, int):
            raise RuntimeError("give-item action has no verified item id")
        selected_slot = ctx.snapshot.ui.menu.party.slot_id  # type: ignore[union-attr]
        target = next((mon for mon in ctx.snapshot.party if mon.slot == selected_slot), None)
        if target is None:
            raise RuntimeError("party member disappeared before giving the item")
        target_personality = target.personality
        old_held = target.held_item
        pre_action = getattr(ctx.snapshot.ui.menu.party, "action_name", None)

        def bag_ready(current):
            ui = current.snapshot.ui
            return bool(
                ui is not None
                and ui.valid
                and ui.menu.bag is not None
                and ui.menu.bag.bag_open
                and ui.menu.bag.active_hint is True
                and ui.menu.list_menu is not None
                and ui.menu.list_menu.window_in_use
            )

        observation = yield WaitUntil(bag_ready, max_frames=180)
        ui = observation.snapshot.ui
        if ui is None or not ui.valid or ui.menu.bag is None:
            raise RuntimeError("bag did not become ready after selecting an item")
        pocket_names = {"items": 0, "key_items": 1, "poke_balls": 2, "tms_hms": 3, "berries": 4}
        pocket_index = next(
            (
                pocket_names[pocket.pocket]
                for pocket in observation.snapshot.bag
                if any(item.item_id == item_id and item.quantity > 0 for item in pocket.items)
            ),
            None,
        )
        if pocket_index is None:
            raise RuntimeError("held item is not available in the verified bag")
        for _ in range(6):
            current = observation.snapshot.ui.menu.bag.pocket  # type: ignore[union-attr]
            if current == pocket_index:
                break
            button = "right" if pocket_index > current else "left"
            observation = yield Tap(button, hold_frames=4, wait_frames=20)
        else:
            raise RuntimeError("bag pocket cursor did not reach the held-item pocket")

        def list_row(current):
            listing = current.snapshot.ui.menu.list_menu  # type: ignore[union-attr]
            if listing is None or not listing.window_in_use:
                return None
            return listing.scroll_offset + listing.cursor_row

        items = next(
            pocket.items
            for pocket in observation.snapshot.bag
            if pocket_names.get(pocket.pocket) == pocket_index
        )
        row = next((index for index, item in enumerate(items) if item.item_id == item_id), None)
        if row is None:
            raise RuntimeError("held item disappeared from the verified bag")
        for _ in range(len(items) + 4):
            current = list_row(observation)
            if current == row:
                break
            if current is None:
                raise RuntimeError("held-item list cursor is unreadable")
            button = "down" if row > current else "up"
            observation = yield Tap(button, hold_frames=4, wait_frames=20)
        else:
            raise RuntimeError("held-item list cursor did not reach the requested item")
        observation = yield WaitUntil(
            bag_ready, max_frames=120, failure_reason="bag declined input before the item row"
        )
        bag_count = _bag_item_quantity(observation.snapshot, item_id)
        # The item row is the give input: ``Task_ItemContext_FieldGive`` closes the bag, then the
        # game gives directly (empty slot) or asks the two-entry swap question.  There is no bag
        # context menu and no second bag confirmation.
        def give_applied(current) -> bool:
            if _bag_item_quantity(current.snapshot, item_id) != bag_count - 1:
                return False
            return any(
                mon.personality == target_personality and mon.held_item == item_id
                for mon in current.snapshot.party
            )

        def prompt_candidate(current) -> bool:
            return _party_prompt_candidate(current.snapshot)

        def swap_bound(current) -> bool:
            return _swap_binding(
                current.snapshot,
                selected_slot=selected_slot,
                target_personality=target_personality,
                old_held=old_held,
                item_id=item_id,
                bag_count=bag_count,
                pre_action=pre_action,
            )

        def swap_message(current) -> bool:
            return _swap_message_waiting(
                current.snapshot, selected_slot=selected_slot, bag_count=bag_count,
                target_personality=target_personality, old_held=old_held, item_id=item_id,
                pre_action=pre_action,
            )

        settled = lambda current: (  # noqa: E731
            give_applied(current) or swap_bound(current) or prompt_candidate(current)
            or _party_input_ready(current)
        )

        def give_wait(current) -> bool:
            return settled(current) or swap_message(current)

        def bag_row_bound(current) -> bool:
            """The bag still shows the verified pocket row for this item, member and count.

            bag_ready only proves an open active bag/list window (QA on #1044): before a retry A
            the row is re-bound to the CURRENT pocket contents, never the cached index, and the
            recipient and the bag count must be unchanged.  Anything uncertain stops the retry.
            """
            snap = current.snapshot
            if snap.health is None or snap.health.valid is not True:
                return False
            ui = snap.ui
            if ui is None or ui.valid is not True or ui.menu is None or ui.menu.bag is None:
                return False
            if not bag_ready(current):
                return False
            if ui.menu.bag.pocket != pocket_index:
                return False
            if list_row(current) != row:
                return False
            pocket = next(
                (one for one in snap.bag if pocket_names.get(one.pocket) == pocket_index), None
            )
            if pocket is None or row >= len(pocket.items):
                return False
            if pocket.items[row].item_id != item_id:
                return False
            if _bag_item_quantity(snap, item_id) != bag_count:
                return False
            member = next((mon for mon in snap.party if mon.slot == selected_slot), None)
            if member is None or member.personality != target_personality:
                return False
            return member.held_item == old_held

        # The item row is the give input.  The game drops an A that lands right after the bag
        # opens: live-1169 05:20:25Z had the remembered bag cursor already on the row (no cursor
        # tap before the A), the bag stayed open for the whole 600-frame wait, and an offline
        # replay of ckpt-0000100.state shows a second A gives normally (issue #1044).  Keep the
        # A honest: tap again only while the bag is still open, the row is rebound and nothing
        # changed.
        observation = yield Tap("a", hold_frames=4, wait_frames=20)
        for _attempt in range(3):
            if give_wait(observation) or not bag_ready(observation):
                break
            if not bag_row_bound(observation):
                break
            observation = yield Tap("a", hold_frames=4, wait_frames=40)
        observation = yield WaitUntil(
            give_wait,
            max_frames=600,
            failure_reason="party give did not reach a transfer or party menu",
        )
        acknowledged = False
        for _ in range(3):  # the "already holding" text pauses at \p: A advances it, never YES
            if give_applied(observation) or not swap_message(observation):
                break
            if acknowledged:  # A is lost on a page that is still printing
                observation = yield WaitUntil(
                    lambda current: settled(current) or _waits_for_a(current), max_frames=600,
                    failure_reason="swap message did not reach the yes/no prompt",
                )
                if not _waits_for_a(observation):
                    break
            observation = yield Tap("a", hold_frames=4, wait_frames=60)
            acknowledged = True
        if acknowledged:
            observation = yield WaitUntil(
                settled, max_frames=600,
                failure_reason="swap message did not reach the yes/no prompt",
            )
        if not give_applied(observation) and swap_bound(observation):
            observation = yield Tap("a", hold_frames=4, wait_frames=20)
            observation = yield WaitUntil(
                lambda current: give_applied(current) or _party_input_ready(current),
                max_frames=600,
                failure_reason="swap YES did not return to the party menu",
            )
        elif not give_applied(observation) and prompt_candidate(observation):
            # No proven swap binding: zero confirmation.  Every identity premise (callback, slot,
            # PID, old/current item, bag count, YES/NO window) must hold before the single YES.
            unmet = _swap_binding_failures(
                observation.snapshot,
                selected_slot=selected_slot,
                target_personality=target_personality,
                old_held=old_held,
                item_id=item_id,
                bag_count=bag_count,
                pre_action=pre_action,
            )
            yield Interrupt(
                "party give reached an unverified swap prompt: the game asks whether to swap the "
                f"held items, which is not answered here (unmet: {', '.join(unmet) or 'none'})"
            )
        return observation
    if scene != R.PARTY_LIST or stable_key == "party:cancel":
        return observation

    # The first confirmation can land during the choose-mon -> selection-window task
    # handoff. Retry only while RAM proves that the same decoded member remains selected;
    # once action ids appear, the semantic choice has been accepted.
    def action_menu_ready(current) -> bool:
        ui = current.snapshot.ui
        return bool(
            ui is not None
            and ui.valid
            and ui.menu.party is not None
            and ui.menu.party.action_ids
            and any(task.func.name == "Task_HandleSelectionMenuInput" for task in ui.tasks.active)
        )

    def confirmation_retryable(current) -> bool:
        ui = current.snapshot.ui
        model = decode_party_menu(current.snapshot)
        return bool(
            ui is not None
            and ui.valid
            and ui.menu.party is not None
            and ui.field.fade_active is False
            and model is not None
            and model.selected_key == stable_key
            and any(task.func.name == "Task_HandleChooseMonInput" for task in ui.tasks.active)
        )

    def accepted(current) -> bool:
        """The choice opened its menu, or it asks further, answers, or shows the item's effect."""
        if action_menu_ready(current):
            return True
        ui = current.snapshot.ui
        if ui is None or not ui.valid:
            return False
        choosing = any(task.func.name == "Task_HandleChooseMonInput" for task in ui.tasks.active)
        return not choosing and bool(asked(ui) or item_animation(ui))

    for _ in range(2):
        if accepted(observation):
            return observation
        observation = yield WaitUntil(
            lambda current: accepted(current) or confirmation_retryable(current),
            max_frames=90,
        )
        if accepted(observation):
            return observation
        if not confirmation_retryable(observation):
            return observation
        observation = yield Tap("a", hold_frames=4, wait_frames=12)
    return observation


def _answer(ctx: StepContext):
    entry = int(ctx.args["entry"])
    if entry < 0:
        return (yield Tap("b", hold_frames=4, wait_frames=12))
    if not (yield from _navigate(menu_cursor(ctx.snapshot), entry, menu_cursor, limit=4)):
        raise CursorMismatch(f"the cursor did not reach entry {entry}; A not pressed")
    return (yield Tap("a", hold_frames=4, wait_frames=12))


def executor_specs() -> tuple[ExecutorSpec, ...]:
    return (
        ExecutorSpec(
            R.REF_GIVE,
            ExecutionKind.MACRO,
            select,
            args={"item_id": Arg(int, required=False, min=1, max=65535)},
            # Give owns the bag close -> party transfer return.  ``macro_manages_busy`` keeps the
            # input-waiting swap prompt out of the generic post-step busy settle, which can never
            # clear without an answer.  No failure cleanup: it would answer an unknown party
            # prompt with a blind A, so a failed give leaves the menu open for a safe pause.
            allowed_scenes=frozenset(
                {
                    R.START,
                    R.PARTY_LIST,
                    R.PARTY_ACTION,
                    R.PARTY_REORDER,
                    R.PARTY_HELD_ITEM,
                    "menu.open",
                    "scene.unknown",
                }
            ),
            max_inputs=15,
            max_frames=2400,
            settle_frames=1800,
            settle_wall_s=90.0,
            macro_manages_busy=True,
        ),
        ExecutorSpec(
            R.REF_SELECT,
            ExecutionKind.MACRO,
            select,
            args={"item_id": Arg(int, required=False, min=1, max=65535)},
            # GIVE is the only selection that opens the bag and its item context menu on the way
            # to the held-item delta; the registered detector names that live menu scene
            # ``menu.open``. Every other selection still verifies its own postcondition.
            allowed_scenes=frozenset(
                {
                    R.START,
                    R.PARTY_LIST,
                    R.PARTY_ACTION,
                    R.PARTY_REORDER,
                    R.PARTY_HELD_ITEM,
                    "menu.open",
                    "scene.unknown",
                }
            ),
            max_inputs=15,
            max_frames=2400,
            settle_frames=1800,
            settle_wall_s=90.0,
            failure_cleanup=_field_free_after_bag_failure,
        ),
        ExecutorSpec(
            R.REF_ANSWER, ExecutionKind.MACRO, _answer, args={"entry": Arg(int, min=-1, max=3)},
            max_inputs=6, max_frames=240, settle_frames=600, settle_wall_s=40.0,
        ),  # fmt: skip
    )
