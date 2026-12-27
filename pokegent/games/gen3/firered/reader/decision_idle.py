"""Player/selection identity and a conservative byte prefilter for realtime waits."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pokegent.actions.menu.system_flow.symbols import PC_STORAGE_CALLBACK, PRE_GAME_CALLBACKS
from pokegent.emulator import AtomicSnapshot
from pokegent.games.gen3.firered.reader import ui_symbols as U
from pokegent.games.gen3.firered.rom import constants as C

if TYPE_CHECKING:
    from pokegent.games.gen3.firered.reader.snapshot_sources import CompositeRead


def _pick(source: object, *names: str) -> dict[str, object]:
    """An unread section and one that says nothing are the same to the player."""
    return {name: getattr(source, name, None) for name in names}


def decision_facts(read: CompositeRead | None, *, allow_invalid_core: bool = False) -> dict:
    """What makes this the same question to the player: the screen, the place, the selection.

    Only facts named here can withdraw an open decision. This is an early notice, not the safety
    check: before any input the executor rebuilds the frame and compares scene, fingerprint and
    option (``Executor._revalidate``). So a fact missing here costs at most one refused answer,
    while an animation byte listed here makes a menu unanswerable. Never compare a whole model.
    """
    if read is None:
        raise ValueError("missing composite read")
    snapshot = read.snapshot
    ui = snapshot.ui
    if ui is None or not ui.valid or ui.read_errors:
        raise ValueError("incomplete UI/map evidence")
    main, menu, field = ui.main, ui.menu, ui.field
    pre_game = bool(main.callback2 and main.callback2.name in PRE_GAME_CALLBACKS)
    if read.map_errors and not pre_game:
        raise ValueError("incomplete map evidence")
    # Pre-game snapshots may lack an avatar. The ordinary executor still owns whether such
    # scenes are usable.
    if not snapshot.health.valid and not allow_invalid_core:
        raise ValueError("invalid core evidence")
    if main.in_battle:
        if read.battle is None or not read.battle.valid:
            raise ValueError("incomplete battle evidence")
    elif snapshot.usable and snapshot.map is None and not pre_game:
        raise ValueError("missing field map")
    # Elsewhere the box pointer names freed memory: it keeps changing and shows nothing.
    in_boxes = main.callback2 is not None and main.callback2.name == PC_STORAGE_CALLBACK
    # Every menu the overworld opens locks the controls. While they are free, a window is
    # decoration: the place-name banner takes and frees the slot an old menu still names.
    walking = bool(main.callback2 and main.callback2.name == "CB2_Overworld"
                   and ui.script.controls_locked is False)
    facts: dict[str, object] = {
        "screen": {
            "callback": main.callback2.ptr if main.callback2 else None,
            "in_battle": main.in_battle,
            "script_running": ui.script.running,
            "controls_locked": ui.script.controls_locked,
            "fade_active": field.fade_active,
            "warp_pending": field.warp_pending,
        },
        "text": {
            "pages": read.text.pages if read.text else None,
            "page": read.text.page_index if read.text else None,
            "prompt": read.text.prompt_index if read.text else None,
            "printer": ui.text_printer,
        },
        "menu": {
            "generic": _pick(None if walking else menu.menu, "window_id", "window_in_use",
                             "cursor_pos", "max_cursor_pos"),
            "yes_no": _pick(None if walking else menu.yes_no, "window_in_use", "task_active",
                            "input_ready"),
            "multichoice": _pick(menu.multichoice, "multichoice_id"),
            "list": _pick(menu.list_menu, "total_items", "scroll_offset", "cursor_row"),
            "start": _pick(menu.start_menu, "task_active", "cursor_pos", "num_items"),
            "party": _pick(menu.party, "active_hint", "menu_type", "action", "slot_id",
                           "action_ids", "item_id"),
            "bag": _pick(menu.bag, "bag_open", "pocket", "items_above", "cursor_pos"),
            "summary": [menu.summary_screen_open, menu.summary_cursor],
            "replay": menu.quest_log_state in (2, 3),
            "fly_map": _pick(ui.fly_map, "input_ready", "cursor_x", "cursor_y"),
            "naming": _pick(main, "naming_screen_state", "naming_screen_page", "naming_cursor_x",
                            "naming_cursor_y", "naming_text"),
            "box": _pick(snapshot.storage if in_boxes else None, "ui_state", "box_option",
                         "cursor_area", "cursor_position", "deposit_box_cursor", "is_holding_mon"),
        },
    }
    if snapshot.map is not None:
        facts["place"] = {
            "map": [snapshot.map.identity.group, snapshot.map.identity.number],
            # The avatar can lead or lag the saved position during scripted movement.
            "player": _pick(snapshot.map.player, "x", "y", "avatar_x", "avatar_y", "elevation",
                            "facing", "moving", "forced", "surfing", "biking"),
        }
    if main.in_battle:
        facts["battle"] = _battle_facts(read.battle, ui.battle)
    return facts


def _battle_facts(block, evidence) -> dict[str, object]:
    from pokegent.actions.battle.detect import yes_no_state

    prompt = yes_no_state(block)
    return {
        **_pick(block, "kind", "turn", "input_battlers", "party_indexes", "outcome", "shown",
                "move_to_learn", "dex_registration_state", "safari_balls"),
        "prompt": prompt,
        "prompt_cursor": block.yes_no_cursor if prompt else None,
        "phases": [c.phase for c in evidence.controllers] if evidence else None,
        "cursors": _pick(evidence, "action_cursor", "move_cursor", "target_cursor"),
        "battlers": [
            [b.battler, b.present, b.species, b.hp, b.status1, b.status2,
             [[m.move_id, m.pp] for m in b.moves]]
            for b in block.battlers
        ],
    }


def _difference(prefix: str, old: object, new: object, out: list[str], limit: int) -> None:
    if old == new or len(out) >= limit:
        return
    if isinstance(old, dict) and isinstance(new, dict):
        for key in sorted(set(old) | set(new), key=str):
            _difference(f"{prefix}.{key}" if prefix else str(key),
                        old.get(key), new.get(key), out, limit)
    elif (isinstance(old, (list, tuple)) and isinstance(new, (list, tuple))
          and len(old) == len(new)):
        for i, (a, b) in enumerate(zip(old, new)):
            _difference(f"{prefix}[{i}]", a, b, out, limit)
    else:
        out.append(prefix)


def changed_facts(expected: object, current: object, *, limit: int = 4) -> tuple[str, ...]:
    """The names, never the values, of the facts in which two :func:`decision_facts` differ."""
    out: list[str] = []
    _difference("", expected, current, out, limit)
    return tuple(out)


class DecisionReadTrace:
    """Record decoder RAM dependencies, including pointer targets, without actor reads.

    Comparing these byte ranges is only a prefilter: any change still gets a complete decode.
    Unlisted clocks may cause extra decoding, never acceptance of a changed fact.
    """

    def __init__(self, atomic: AtomicSnapshot):
        self.atomic = atomic
        self.ranges: list[tuple[int, int]] = []

    def __getattr__(self, name):
        return getattr(self.atomic, name)

    def read_range(self, address: int, size: int) -> bytes:
        if 0x02000000 <= address < 0x04000000:
            self.ranges.append((address, address + size))
        return self.atomic.read_range(address, size)

    def probe_ranges(self, profile, read: CompositeRead) -> tuple[tuple[int, int], ...]:
        """Merge dependencies and omit only raw inputs decision_facts never reads.

        Menu task data stays in the probe because derived cursor/readiness fields use it.
        Ordinary background task counters and non-player object animation do not.
        """
        omitted = []

        def omit(name, offset, size):
            entry = profile.symbols.get(name)
            if entry is not None:
                omitted.append((entry.address + offset, entry.address + offset + size))

        omit("gMain", 12, U.MAIN_STATE - 12)
        for slot in range(U.NUM_TEXT_PRINTERS):
            omit("sTextPrinters", slot * U.TEXT_PRINTER_SIZE + U.TP_DELAY_COUNTER, 1)
        ui = read.snapshot.ui
        tasks = {task.slot: task for task in ui.tasks.active}
        for slot in range(U.NUM_TASKS):
            task = tasks.get(slot)
            kind = U.TASK_KINDS.get(task.func.name) if task else None
            if kind not in ("yes_no", "multichoice", "list_menu", "party_use_item"):
                omit("gTasks", slot * U.TASK_SIZE + U.TASK_DATA,
                     U.TASK_SIZE - U.TASK_DATA)
        # Keep the full player record: even forced steps and player creation must wake decode.
        avatar = profile.symbols.get("gPlayerAvatar")
        player_id = (self.atomic.read_u8(avatar.address + C.AVATAR_OBJECT_EVENT_ID_OFFSET)
                     if avatar else None)
        for slot in range(C.OBJECT_EVENTS_COUNT):
            if slot != player_id:
                # Keep active/is-player bits for the core's avatar validity check.
                omit("gObjectEvents", slot * C.OBJECT_EVENT_SIZE + 3,
                     C.OBJECT_EVENT_SIZE - 3)
                omit("gObjectEvents", slot * C.OBJECT_EVENT_SIZE + 1, 1)
        # SaveBlock2 play time lies within the reader's bulk read, but is not state identity.
        pointer = profile.symbols.get("gSaveBlock2Ptr")
        fields = profile.structs.get("SaveBlock2")
        if pointer and fields:
            sb2 = self.atomic.read_u32(pointer.address)
            for name, field in fields.fields.items():
                if name.startswith("playTime"):
                    omitted.append((sb2 + field.offset, sb2 + field.offset + field.size))
        merged: list[tuple[int, int]] = []
        for start, end in sorted(self.ranges):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
            else:
                merged.append((start, end))
        for lo, hi in omitted:
            remaining = []
            for start, end in merged:
                if hi <= start or lo >= end:
                    remaining.append((start, end))
                else:
                    if start < lo:
                        remaining.append((start, lo))
                    if hi < end:
                        remaining.append((hi, end))
            merged = remaining
        return tuple((start, end - start) for start, end in merged if end > start)
