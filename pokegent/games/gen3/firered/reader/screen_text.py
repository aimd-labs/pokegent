"""What an open menu shows, for any menu: its rows and where the cursor is.

Read from the game's own menu structures, so a menu no builder knows is still readable. A row
whose text cannot be resolved is shown as ``?``; nothing is guessed.
"""

from __future__ import annotations

import struct
import unicodedata
from typing import Any

from pokegent.games.gen3.firered.reader.memory_port import MemoryPort, MemoryReadError
from pokegent.games.gen3.firered.reader.menu_decoders import (
    LIST_MENU_ITEM_SIZE,
    MAX_MENU_ENTRIES,
    _bounded_pointer,
    decode_start_menu,
)
from pokegent.games.gen3.firered.reader.schemas import StateSnapshot
from pokegent.games.gen3.firered.rom.dialog_text import decode_message

UNREADABLE = "?"
HIDDEN = "\N{REPLACEMENT CHARACTER}"  # screen_ocr.py: a shape or word that cannot be read
MAX_ROW_BYTES = 48
#: The tasks that ask "how many", with the amount in data[8] and the most allowed in data[2]
DIAL_TASKS = {
    0x08109DEC: "toss",  # bag
    0x0810AB88: "deposit",  # bag, into the player's PC
    0x0810E6D8: "withdraw",  # the player's PC
    0x08132BC8: "sell",  # TM CASE
    0x0813E010: "toss",  # BERRY POUCH
    0x0813E690: "sell",  # BERRY POUCH
}
SHOP_DIAL_TASKS = (0x0809BD8C, 0x0810A85C)  # the same dial when buying and selling in a shop
#: ``Task_InputHandler_SelectOrForgetMove``: A gives the move up, the game does not ask again
FORGET_TASK = 0x081393D4
#: the tasks of ``src/party_menu.c`` that read a yes/no: swap the held item ...
SWAP_TASKS = (0x08123930, 0x08127268)
#: ... send the mail to the PC, and go on although its message is lost ...
MAIL_TO_PC_TASK, MAIL_LOST_TASK = 0x08123E8C, 0x08123F80
#: ... and all of them, beside those the dialog family owns
PARTY_YES_NO_TASKS = (0x0811FEA4, 0x08120AC4, *SWAP_TASKS, MAIL_TO_PC_TASK, MAIL_LOST_TASK)
CONFIRM_TASK = 0x080BF560  # Task_CallYesOrNoCallback: waits for the answer to a yes/no


def open_menu(snapshot: StateSnapshot, port: MemoryPort, resolver: Any) -> dict[str, Any] | None:
    """``{"rows": [...], "cursor": index}`` plus ``above``/``below`` for a scrolled list.

    ``None`` if no menu is open or none of its rows can be read.
    """
    found = _open_menu(snapshot, port, resolver)
    return found if found and set(found["rows"]) != {UNREADABLE} else None


def _open_menu(snapshot: StateSnapshot, port: MemoryPort, resolver: Any) -> dict[str, Any] | None:
    ui = snapshot.ui
    if ui is None or not ui.valid or not ui.menu.valid:
        return None
    listing, menu, choice = ui.menu.list_menu, ui.menu.menu, ui.menu.multichoice
    if listing is not None and listing.window_in_use and listing.max_showed > 0:
        return None if _covered(ui) else _list_rows(listing, port)
    start = decode_start_menu(snapshot)
    if start is not None:
        return {"rows": [entry.label for entry in start.entries],
                "cursor": ui.menu.start_menu.cursor_pos}  # fmt: skip
    if menu is None or not menu.window_in_use or not menu.consistent or menu.columns > 1:
        return None
    count = menu.max_cursor_pos - menu.min_cursor_pos + 1
    if not 0 < count <= MAX_MENU_ENTRIES:
        return None
    rows = [UNREADABLE] * count
    if choice is not None:
        entries = resolver.multichoice(snapshot, choice.multichoice_id, count)
        rows = [entry.label for entry in entries] if entries else rows
    return {"rows": rows, "cursor": menu.cursor_pos - menu.min_cursor_pos}


def _covered(ui: Any) -> bool:
    """The bag's list stays drawn, without input, under USE/GIVE/TOSS and the questions it asks."""
    return any(
        task.func.name == "Task_FieldItemContextMenuHandleInput"
        or task.func.ptr & ~1 in (*DIAL_TASKS, *SHOP_DIAL_TASKS, CONFIRM_TASK)
        for task in ui.tasks.active
    )


def plain(text: str) -> str:
    """For comparing: without accents and case."""
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


def visible_menu(known: dict[str, Any] | None, screen: Any) -> dict[str, Any] | None:
    """The menu a person sees. RAM knows a list's hidden rows, but it also still holds menus that
    are closed or covered: it is believed only while its cursor row is really there to be seen."""
    if screen is None:
        return known
    seen = screen.menu()
    shown = [screen.lines] if seen is None else [[seen.rows[seen.row][0]]]
    texts = [plain(getattr(line, "text", line)) for lines in shown for line in lines]
    if known is not None and known["cursor"] < len(known["rows"]):
        at = plain(known["rows"][known["cursor"]])
        if at != UNREADABLE and at in texts:
            return known
    if seen is None:
        return None
    rows = [[cell for cell in row if HIDDEN not in cell] for row in seen.rows]
    return {"rows": ["  ".join(row) if HIDDEN not in first else UNREADABLE
                     for row, (first, *_) in zip(rows, seen.rows, strict=True)],
            "cursor": seen.row}  # fmt: skip


def _text(port: MemoryPort, pointer: int) -> str | None:
    """One row's text without its colour codes."""
    if not _bounded_pointer(pointer, MAX_ROW_BYTES):
        return None
    try:
        found = decode_message(port.read_range(pointer, MAX_ROW_BYTES))
    except (MemoryReadError, ValueError):
        return None
    return found.text or None if found is not None else None


def _list_rows(listing: Any, port: MemoryPort) -> dict[str, Any] | None:
    first, total = listing.scroll_offset, listing.total_items
    count = min(listing.max_showed, total - first)
    if not 0 < count <= MAX_MENU_ENTRIES or first < 0 or not isinstance(listing.items_ptr, int):
        return None
    start = listing.items_ptr + first * LIST_MENU_ITEM_SIZE
    if not _bounded_pointer(start, count * LIST_MENU_ITEM_SIZE):
        return None
    try:
        raw = port.read_range(start, count * LIST_MENU_ITEM_SIZE)
    except (MemoryReadError, ValueError):
        return None
    pointers = [struct.unpack_from("<I", raw, i * LIST_MENU_ITEM_SIZE)[0] for i in range(count)]
    found: dict[str, Any] = {
        "rows": [_text(port, pointer) or UNREADABLE for pointer in pointers],
        "cursor": listing.cursor_row,
    }  # fmt: skip
    if first:
        found["above"] = first
    if total > first + count:
        found["below"] = total - first - count
    return found
