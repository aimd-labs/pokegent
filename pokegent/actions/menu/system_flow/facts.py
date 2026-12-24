"""Facts rendering for this family and the run-level ``game_clear`` fact.

* :func:`register_renderers` adds ONE renderer for the keys this family writes into ``Option.facts``
  (contract v1.2: whitelist, deterministic, facts not advice). Registration is idempotent.
* ``game_clear`` (``FLAG_SYS_GAME_CLEAR``, 0x82C) is a RUN-LEVEL fact, not a scene: it stays set for
  the rest of the game, in every scene. The family puts it into the context of every frame it
  builds,
  and :class:`GameClearWatch` reports the first snapshot that shows it (see
  the runtime contracts
  for the one-line runner hook; the objective tracker's ``game_clear`` probe already reads the same
  flag from ``snapshot.flags``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pokegent.actions.menu.system_flow.evidence import game_clear
from pokegent.games.gen3.firered.reader.schemas import StateSnapshot
from pokegent.options import render


def render_system_flow(f: Mapping[str, Any]) -> Sequence[str]:
    out: list[str] = []
    if f.get("default") is True:
        out.append("the default answer")
    if f.get("new_game_forbidden") is True and f.get("new_game_mode") is not True:
        out.append("NEW GAME is never chosen (it would start over)")
    if f.get("game_clear") is True:
        out.append("the game is already cleared")
    return out


def register_renderers() -> None:
    render.register_fact_renderer("system_flow", render_system_flow, replace=True)


@dataclass
class GameClearWatch:
    """Remembers whether the clear flag was seen; ``observe`` is True exactly once, at the first
    usable snapshot that shows it. Pure state, no event system: the caller decides what to emit
    (``EventType.PROGRESS_GAME_CLEARED`` exists and nothing emits it today)."""

    seen: bool = False
    first_snapshot_seq: int | None = None

    def observe(self, snapshot: StateSnapshot) -> bool:
        if self.seen or game_clear(snapshot) is not True:
            return False
        self.seen = True
        self.first_snapshot_seq = snapshot.snapshot_seq
        return True
