"""Names the way a person writes them: case, spaces, accents and constant prefixes do not matter."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from difflib import SequenceMatcher
from typing import TypeVar

T = TypeVar("T")

_SIGNS = str.maketrans({"♀": " f", "♂": " m"})  # NIDORAN♀ is SPECIES_NIDORAN_F


def fold(name: str) -> str:
    """``"Poké Ball"``, ``"POKE_BALL"`` and ``"pokeball"`` are one name: its letters and digits."""
    text = unicodedata.normalize("NFKD", name.translate(_SIGNS).casefold())
    return re.sub(r"[^a-z0-9]", "", text)


def spellings(name: str, prefix: str) -> tuple[str, ...]:
    """The folded name, then without its constant prefix, then without a plural s."""
    text = fold(name)
    bare = text.removeprefix(prefix)
    return tuple(dict.fromkeys(key for key in (text, bare, text.removesuffix("s"),
                                               bare.removesuffix("s")) if key))  # fmt: skip


def lookup(name: str, index: Mapping[str, T], prefix: str) -> T | None:
    return next((index[key] for key in spellings(name, prefix) if key in index), None)


def number(name: object) -> int | None:
    text = str(name).strip().removeprefix("#")
    return int(text) if text.isascii() and text.isdigit() else None


def closest(name: str, known: Iterable[str], prefix: str = "", limit: int = 4) -> list[str]:
    """The known names that look most like ``name``: shared beginnings and parts first."""
    wanted = fold(name).removeprefix(prefix)
    if not wanted:
        return []

    def score(candidate: str) -> float:
        text = fold(candidate)
        ratio = SequenceMatcher(None, wanted, text, autojunk=False).ratio()
        words = [fold(word) for word in re.findall(r"[^\W_]+", name) if len(word) > 2]
        inside = sum(word in text for word in words) / len(words) if words else 0.0
        return ratio + inside

    ranked = sorted(((score(item), item) for item in dict.fromkeys(known) if fold(item)),
                    key=lambda row: (-row[0], len(row[1]), row[1]))  # fmt: skip
    return [item for value, item in ranked[:limit] if value >= 0.6]


def no_such(kind: str, name: object, near: Iterable[str]) -> str:
    """One sentence for a refused name."""
    near = list(near)
    quoted = [f"\"{item}\"" for item in near]
    hint = " or ".join(filter(None, (", ".join(quoted[:-1]), quoted[-1]))) if quoted else ""
    said = f"There is no {kind} called \"{name}\"."
    return f"{said} Did you mean {hint}?" if hint else said


def by_words(name: str, known: Mapping[str, T]) -> T | None:
    """The only entry that has every word of ``name``: "Viridian Mart" is Viridian City, Mart.

    Of several the one the others belong to is meant: the island and not its Pokémon Center, the
    ground floor and not the second, the ship where one boards it."""
    def split(text: str) -> set[str]:
        text = re.sub(r"['’]|(?<=\b\w)\.(?=\w\b)", "", text)  # S.S. is one word
        return {fold(word) for word in re.findall(r"[^\W_]+", text)}

    wanted = split(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name))
    found = [text for text in known if wanted and wanted <= split(text)]
    for entrance in (" 1F", " Exterior", " B1F", " Center"):
        if len(found) > 1:
            base = [text for text in found
                    if all(split(text.removesuffix(entrance)) <= split(other) for other in found)]
            found = base if len(base) == 1 else found
    return known[found[0]] if len(found) == 1 else None


def matching(name: str, people: Mapping[int, object]) -> list[int]:
    """Who on a map is meant: the exact name if somebody has it, else every name containing it."""
    wanted = re.sub(r"^(trainer|the|an|a)[\s_]+", "", name.strip(), flags=re.IGNORECASE)
    key = fold(wanted)
    called = {who: {re.sub(r"^(the|an|a) ", "", text) for text in person.names}
              for who, person in people.items()}  # fmt: skip
    exact = [who for who, texts in called.items() if key in map(fold, texts)]
    return exact or [who for who, texts in called.items()
                     if len(key) > 2 and any(key in fold(text) for text in texts)]  # fmt: skip
