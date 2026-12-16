"""Opt-in compact rows for a served decision frame.

The default ``/frame`` payload repeats the seven-slot criterion sentence for every option
(measured 10,390 B of 13,970 B for a 41-option walk frame), which is most of the prompt weight
a decider re-reads on every step. This module projects the same decision into
``{id, label, cost_steps, flags}`` plus one legend entry per flag actually used, so a caller can
opt in with ``detail=compact`` and still see which option serves the objective, which one is the
next route step, which one risks an encounter and which one cannot be undone.

It is a projection only: ids are copied verbatim (``/choose`` keeps working), labels and cost come
from the option the criterion already renders, and every flag is derived from facts the criterion
already published. No executor reference, argument, postcondition or fingerprint is read here.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pokegent.options.models import DecisionFrame, Legality, Option

COMPACT_SCHEMA = "frame/compact/1"

#: Flag token -> legend text. The tuple order is the order flags appear in a row, so the served
#: shape stays deterministic; the legend only ever carries the tokens the frame actually uses.
LEGEND: tuple[tuple[str, str], ...] = (
    ("objective", "serves the current objective"),
    ("route", "the next route step"),
    ("wild", "wild encounter may start"),
    ("trainer", "trainer battle"),
    ("blocked", "route is blocked or needs a move"),
    ("irreversible", "cannot be undone"),
    ("no_effect", "did nothing on earlier tries"),
    ("visited", "already visited, read or talked to"),
    ("uncertain", "outcome depends on hidden state"),
    ("ko", "likely knocks the foe out"),
    ("no_damage", "does no damage"),
)
FLAG_ORDER: tuple[str, ...] = tuple(token for token, _ in LEGEND)

#: Fact names that carry a travel/action cost in steps, in precedence order.
_COST_FACTS: tuple[str, ...] = ("steps", "distance_steps", "travel_cost", "cost")


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if float(value).is_integer() else float(value)


def cost_steps(option: Option) -> int | float | None:
    """The travel/action cost the criterion would print, as a number, or ``None``."""
    for name in _COST_FACTS:
        value = _number(option.facts.get(name))
        if value is not None:
            return value
    return None


def _target_kind(option: Option) -> str | None:
    target = option.facts.get("target")
    if isinstance(target, Mapping) and isinstance(target.get("kind"), str):
        return str(target["kind"])
    return None


def flags(option: Option) -> list[str]:
    """The decision-relevant tokens of one option, in :data:`FLAG_ORDER`."""
    facts = option.facts
    kind = _target_kind(option)
    is_move = option.id.startswith("move:")
    present = {
        "objective": facts.get("serves_goal") is True,
        "route": (
            facts.get("route_step") is True
            or facts.get("next_route_step") is True
            or facts.get("route_relation") == "next route step"
        ),
        "wild": (
            kind in {"grass", "encounter"}
            or bool(_number(facts.get("encounter_tiles")))
            or bool(_number(facts.get("grass_tiles")))
            or bool(facts.get("encounters"))
        ),
        "trainer": facts.get("trainer") is True or facts.get("forced_battle") is True,
        "blocked": (
            facts.get("route_relation") == "unreachable"
            or facts.get("blocked_by_npc") is True
            or bool(facts.get("route_needs"))
        ),
        "irreversible": option.irreversible or facts.get("irreversible") is True,
        "no_effect": (
            facts.get("ineffective") is True
            or facts.get("no_effect") is True
            or bool(_number(facts.get("nothing_changed_streak")))
        ),
        "visited": (
            facts.get("already_visited") is True
            or facts.get("already_read") is True
            or facts.get("talked_before") is True
            or facts.get("no_new_information") is True
        ),
        "uncertain": option.legality is Legality.CONDITIONAL,
        "ko": is_move and facts.get("can_ko") in {"yes", "likely"},
        "no_damage": is_move
        and (facts.get("category") == "status" or facts.get("no_damage") is True),
    }
    return [token for token in FLAG_ORDER if present[token]]


def row(option: Option) -> dict[str, Any]:
    """One compact option row. Ids and labels are copied, never re-rendered."""
    return {
        "id": option.id,
        "label": option.label,
        "cost_steps": cost_steps(option),
        "flags": flags(option),
    }


def legend_for(rows: list[dict[str, Any]]) -> dict[str, str]:
    """The used subset of :data:`LEGEND`, so a frame never ships an unused explanation."""
    used = {token for item in rows for token in item["flags"]}
    return {token: text for token, text in LEGEND if token in used}


def served_compact(frame: DecisionFrame) -> dict[str, Any]:
    """The private compact projection of one frame, stored beside the served frame.

    The legend is built when the response is served (:func:`legend_for`) so it only ever explains
    the rows that response actually carries.
    """
    return {
        "schema": COMPACT_SCHEMA,
        "options": [row(option) for option in frame.chooseable()],
        "all_options": [row(option) for option in frame.all_options],
    }
