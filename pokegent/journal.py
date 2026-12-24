"""What a run achieved, one line per news: badges, key items, new places, saves.

``journal.jsonl`` in the run directory is written while the game runs, so a killed run keeps it.
The run ledger and ``pokegent saves`` read it; nothing in the game depends on it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pokegent.games.gen3.firered.reader.schemas import StateSnapshot

FILE = "journal.jsonl"
#: what makes a new line; the game clock alone does not
NEWS = ("badges", "key_items", "hms", "map", "pokedex")
_SAVE_NAME = re.compile(r"[\w][\w .'-]{0,39}")


def save_name(text: Any) -> str:
    """``text`` as the name of a save. It becomes a file name, so it is plain or refused."""
    name = " ".join(text.split()) if isinstance(text, str) else ""
    if not _SAVE_NAME.fullmatch(name) or name.endswith("."):
        raise ValueError("a save name is 1 to 40 letters, digits, blanks, - or _")
    return name


def observation_block(snapshot: StateSnapshot) -> dict[str, Any]:
    """Compact operator-only facts; absent RAM fields remain unknown (None)."""
    player = snapshot.player if snapshot.usable else None
    ready = bool(player and player.name.strip())
    if not ready:
        return {
            "snapshot_seq": snapshot.snapshot_seq,
            "rom_profile": snapshot.rom_profile,
            "game_seconds": None,
            "badges": None,
            "key_items": None,
            "hms": None,
            "map": None,
            "pokedex": None,
            "flags": None,
        }
    assert player is not None
    pockets = {p.pocket: p for p in snapshot.bag}
    key_items = None
    hms = None
    if "key_items" in pockets:
        key_items = sorted({i.item_id for i in pockets["key_items"].items if i.quantity > 0})
    if "tms_hms" in pockets:
        hms = sorted(
            {
                i.item_id
                for i in pockets["tms_hms"].items
                if 339 <= i.item_id <= 346 and i.quantity > 0
            }
        )
    clock = player.play_time
    return {
        "snapshot_seq": snapshot.snapshot_seq,
        "rom_profile": snapshot.rom_profile,
        "game_seconds": (
            clock.hours * 3600 + clock.minutes * 60 + clock.seconds if clock else None
        ),
        "badges": sorted(set(player.badges)),
        "key_items": key_items,
        "hms": hms,
        "map": f"{player.map_group}:{player.map_num}",
        "pokedex": (
            {"seen": snapshot.pokedex.seen_count, "owned": snapshot.pokedex.owned_count}
            if snapshot.pokedex
            else None
        ),
        "flags": list(snapshot.flags.set_ids) if snapshot.flags else None,
    }


class Journal:
    def __init__(self, run_dir: Path) -> None:
        self.path = Path(run_dir) / FILE
        self._last: tuple | None = None

    def note(self, snapshot: StateSnapshot | None, *, save: str | None = None) -> None:
        """Write a line when there is news, and always for a save."""
        block = observation_block(snapshot) if snapshot is not None else {}
        if block.get("map") is None:
            if save is None:
                return  # before the game proper, or unreadable for a moment
            block = {}
        news = tuple(json.dumps(block.get(key), sort_keys=True) for key in NEWS)
        if save is None and news == self._last:
            return
        self._last = news
        block.pop("flags", None)
        row = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **block}
        if save is not None:
            row["save"] = save
        with self.path.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")


def read(run_dir: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    """The numbered lines of a journal. A line cut off by a crash is skipped."""
    path = Path(run_dir) / FILE
    if not path.is_file():
        return
    with path.open(encoding="utf-8", errors="replace") as lines:
        for number, line in enumerate(lines):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and isinstance(row.get("at"), str):
                yield number, row
