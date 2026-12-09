"""FireRed wild encounter data generated privately from the user's verified ROM."""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

WildMethod = Literal["land", "water", "rock_smash", "old_rod", "good_rod", "super_rod"]
ROD_ITEMS: dict[str, int] = {"old_rod": 262, "good_rod": 263, "super_rod": 264}
_METHOD_WEIGHTS = (
    (("land", (20, 20, 10, 10, 10, 10, 5, 5, 4, 4, 1, 1)),),
    (("water", (60, 30, 5, 4, 1)),),
    (("rock_smash", (60, 30, 5, 4, 1)),),
    (("old_rod", (70, 30)), ("good_rod", (60, 20, 20)), ("super_rod", (40, 40, 15, 4, 1))),
)


@dataclass(frozen=True)
class Encounter:
    map: str
    method: str
    species: int
    probability: float
    min_level: int
    max_level: int
    encounter_rate: int | None = None


def read_wild_slots(image: bytes, profile) -> dict[
    tuple[int, int], tuple[tuple[str, int, float, int, int, int], ...]
]:
    """Read the pinned FireRed ``gWildMonHeaders`` layout.

    Each 20-byte header is ``(map group, map number, pad, land, water, rock smash, fishing)`` as in
    pret/pokefirered at commit 037335f4c725d7c9aecdac87066f2002b4bd7e14. A duplicate map key is an
    alternate live table whose RAM selector is not modelled here, so the map is dropped instead of
    guessing; zero, out-of-ROM and slot-crossing pointers are bounds-checked and contribute no rows.
    The per-slot weights are the static table rates, not a live-selection or capture-rate proof.
    """
    table = profile.rom_table("gWildMonHeaders")
    start = table.address - 0x0800_0000
    if not 0 <= start <= len(image) - table.size:
        raise ValueError("wild header table outside ROM")
    result = {}
    for at in range(start, start + table.size - 19, 20):
        group, number, _pad, *pointers = struct.unpack_from("<BBHIIII", image, at)
        if group == 0xFF:
            break
        key = (group, number)
        if key in result:
            # Alternate live tables (e.g. Altering Cave) need their RAM selector.
            result[key] = ()
            continue
        rows = []
        for methods, pointer in zip(_METHOD_WEIGHTS, pointers, strict=True):
            info = pointer - 0x0800_0000
            if not 0 <= info <= len(image) - 8:
                continue
            rate, slots_pointer = struct.unpack_from("<B3xI", image, info)
            slots = slots_pointer - 0x0800_0000
            width = 4 * sum(len(weights) for _, weights in methods)
            if not 0 <= slots <= len(image) - width:
                continue
            for method, weights in methods:
                for weight in weights:
                    low, high, species = struct.unpack_from("<BBH", image, slots)
                    slots += 4
                    rows.append((method, species, weight / 100, low, high, rate))
        result[key] = tuple(rows)
    return result


@lru_cache(maxsize=1)
def load_wild_table(path: str | Path | None = None) -> tuple[Encounter, ...]:
    if path is None:
        from pokegent.games.gen3.firered.rom.rom_cache import ensure

        source = ensure(None) / "wild_encounters.json"
    else:
        source = Path(path)
    raw = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"generated wild encounter table is not a list: {source}")
    return tuple(Encounter(**row) for row in raw)


def by_species(table: tuple[Encounter, ...]) -> dict[int, tuple[Encounter, ...]]:
    result: dict[int, list[Encounter]] = {}
    for row in table:
        result.setdefault(row.species, []).append(row)
    return {species: tuple(rows) for species, rows in result.items()}
