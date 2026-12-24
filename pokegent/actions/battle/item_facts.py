"""What using a battle item would do, as short text. The mechanics layer owns the numbers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pokegent.actions.battle.lines import STAT_NAMES
from pokegent.options.render import register_fact_renderer, renderer_names


def _render(facts: Mapping[str, Any]) -> Sequence[str]:
    out: list[str] = []
    if facts.get("would_have_effect") is False:
        reason = facts.get("reason")
        out.append("would have no effect" + (f" ({reason})" if reason else ""))
        if facts.get("turn_still_used") is True:
            out.append("the turn is still used")
    elif facts.get("item_id") is not None or facts.get("kind"):
        if isinstance(facts.get("hp_restored"), int):
            before, most = facts.get("target_hp"), facts.get("target_max_hp")
            out.append(f"restores {facts['hp_restored']} HP" if before is None else
                       f"HP {before} -> {facts.get('hp_after')}/{most}")
        cures = facts.get("cures_current") or facts.get("cures") or ()
        if cures:
            out.append("cures " + ", ".join(map(str, cures)))
        if facts.get("kind") == "revive":
            out.append("revives a fainted Pokemon")
        if facts.get("wakes"):
            out.append(f"wakes up {' and '.join(map(str, facts['wakes']))}")
        if facts.get("restores_pp") is not None:
            amount = "all" if facts["restores_pp"] == "full" else facts["restores_pp"]
            scope = "every move" if facts.get("restores_pp_scope") == "all_moves" else "one move"
            out.append(f"restores {amount} PP of {scope}")
        out += [f"{STAT_NAMES.get(change['stat'], change['stat'])} {change['stages']:+d}"
                for change in facts.get("stat_changes") or () if "chance_pct" not in change]
        if facts.get("raises_crit_stage"):
            out.append(f"critical-hit stage +{facts['raises_crit_stage']}")
        if facts.get("protects_stats_turns"):
            out.append(f"no stat can be lowered for {facts['protects_stats_turns']} turns")
        if facts.get("kind") == "escape" and facts.get("would_have_effect") is True:
            out.append("escapes from the wild battle for sure")
    # Shop options also carry a quantity; the shop family renders those itself.
    if isinstance(facts.get("quantity"), int) and "price" not in facts:
        out.append(f"{facts['quantity']} left")
    return out


def register_renderer() -> None:
    """Register once; family registration is intentionally repeat-safe in tests."""
    if "item" in renderer_names():
        register_fact_renderer("item", _render, replace=True)
    else:
        register_fact_renderer("item", _render)


__all__ = ["register_renderer"]
