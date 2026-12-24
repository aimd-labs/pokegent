"""What a player reads and sees during a battle, collected while the runner waits.

A turn prints several messages without asking for a button, so the frame after it shows at most the
last one. Every full read passes here; whatever a text printer is drawing is on the screen.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator, Sequence
from typing import Any

from pokegent.games.gen3.firered.reader.battle_reader import DrawnText, drawn_text
from pokegent.games.gen3.firered.reader.memory_port import MemoryPort
from pokegent.games.gen3.firered.rom.rom_data import RomProfile

_STATS = {"max_hp": "HP", "attack": "Attack", "defense": "Defense", "sp_attack": "Sp. Atk",
          "sp_defense": "Sp. Def", "speed": "Speed"}


class BattleLog:
    """Messages, HP and level changes since the last :meth:`drain`."""

    def __init__(self) -> None:
        self._lines: deque[str] = deque(maxlen=100)
        self._drawn: DrawnText | None = None
        self._battle_on = False
        #: key -> [name, HP at the last drain, HP now, max HP]; in the order they were seen
        self._hp: dict[tuple[str, int], list[Any]] = {}
        self._party: dict[int, Any] = {}
        self._party_now: dict[int, Any] = {}

    def note(self, port: MemoryPort, profile: RomProfile, ui: Any, snapshot: Any, block: Any,
             *, evolving: bool = False) -> None:
        active = bool(block is not None and block.active)
        if active or evolving:
            before, now = self._drawn, drawn_text(port, profile, ui)
            if now is not None:
                goes_on = before is not None and (
                    before.pages == now.pages and before.offset <= now.offset)
                fresh = now.pages[before.index + 1 if goes_on else 0 : now.index + 1]
                self._lines.extend(page for page in fresh if page)
                self._battle_on = self._battle_on or bool(fresh)
            self._drawn = now
        if snapshot.usable:
            self._party_now = {mon.personality: mon for mon in snapshot.party}
            if not self._party:
                self._party = self._party_now
        if not active:
            self._battle_on = False
        elif self._battle_on and block.valid:  # before the first message the structs are stale
            self._note_hp(block)

    def _note_hp(self, block: Any) -> None:
        for mon in block.battlers:
            if not mon.present or not mon.max_hp:
                continue
            row = self._hp.setdefault(
                (mon.side, mon.personality), [mon.nickname, mon.hp, mon.hp, mon.max_hp])
            row[2:] = mon.hp, mon.max_hp

    def drain(self) -> tuple[str, ...]:
        lines = [*self._lines, *self._hp_line(), *self._level_lines()]
        self._lines.clear()
        self._hp = {key: [row[0], row[2], *row[2:]] for key, row in self._hp.items()
                    } if self._battle_on else {}
        self._party = self._party_now
        return tuple(lines)

    def _hp_line(self) -> Sequence[str]:
        changes = []
        for (side, _), (name, before, now, most) in self._hp.items():
            if before == now:
                continue
            if side == "player":
                changes.append(f"{name} {before} -> {now}/{most}")
            else:  # a player sees the foe's bar, not its numbers
                old, new = ((max(1, hp * 100 // most) if hp else 0) for hp in (before, now))
                changes.append(f"foe {name} {old}% -> {new}%")
        return ("HP: " + "; ".join(changes),) if changes else ()

    def _level_lines(self) -> Iterator[str]:
        for key, now in self._party_now.items():
            before = self._party.get(key)
            if before is None or now.level <= before.level:
                continue
            gains = [f"{label} +{gain}" for stat, label in _STATS.items()
                     if (gain := _stat(now, stat) - _stat(before, stat)) > 0]
            yield f"{now.nickname} Lv{before.level} -> Lv{now.level}: " + ", ".join(gains)


def _stat(mon: Any, name: str) -> int:
    return mon.max_hp if name == "max_hp" else getattr(mon.stats, name)
