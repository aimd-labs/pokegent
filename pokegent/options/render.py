"""Render the consequence facts of an option as concise English for the model (contract v1.2).

Why this exists: ``to_system_one_payload`` hands System One only ``criteria {option_id: text}``.
The facts that carry a decision (damage range, KO chance, who moves first, what a potion restores,
how far a walk is) live in ``Option.facts`` and were invisible to the model. ``criterion_text``
appends the output of :func:`render_facts` so that every family gets the same, deterministic
wording without inventing its own.

Rules
* Whitelist, not dump: only keys with a registered renderer are shown. Internal values (ids, slots,
  addresses, argument names) never reach the text, and the payload leak guard still runs after.
* Facts, not advice: the wording states consequences ("may KO", "moves second"), never "best".
* Deterministic: renderers run in a fixed order; the same facts give the same text, bytes for bytes.
* Defensive: a fact of an unexpected shape is skipped (counted in :data:`STATS`), never an
  exception;
  the contract tests pin the real shapes the families produce.
* Bounded: the text is cut at a phrase boundary at ``max_chars``; the most decision-relevant phrases
  come first, so the cut drops the least relevant ones.

Families may add renderers for their own keys with :func:`register_fact_renderer`.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from pokegent.actions._exec.contracts import MenuEntry, MenuModel

#: renderers: name -> function(facts) -> phrases. Order = priority (first = most relevant).
FactRenderer = Callable[[Mapping[str, Any]], Sequence[str]]

DEFAULT_MAX_CHARS = 600

#: diagnostics only (never part of a decision): number of renderer failures on odd shapes
STATS: dict[str, int] = {"renderer_errors": 0}

_RENDERERS: list[tuple[str, FactRenderer]] = []


def route_blocker_label(value: Any) -> str:
    """Turn a route requirement into text suitable for the model-facing payload."""
    token = str(value)
    parts = token.split(":")
    if len(parts) >= 3 and parts[0] == "boulder_plan":
        return {
            "switch": "a Strength boulder puzzle (switch not yet pressed)",
            "hole": "a Strength boulder puzzle (hole not yet cleared)",
            "warp": "a Strength boulder puzzle (exit not yet cleared)",
            "edge": "a Strength boulder puzzle (exit not yet cleared)",
        }.get(parts[2], "a Strength boulder puzzle")
    return {
        "surf": "Surf required",
        "cut": "Cut required",
        "strength": "Strength required",
    }.get(token.casefold(), token if ":" not in token else "a gated route requirement")


def route_blockers(values: Any) -> list[str]:
    if not isinstance(values, (list, tuple)):
        return []
    return [route_blocker_label(value) for value in values]


def _field_option_kind(facts: Mapping[str, Any]) -> str | None:
    target = facts.get("target")
    allowed = {
        "edge",
        "warp",
        "sign",
        "npc",
        "item",
        "obstacle",
        "grass",
        "tile",
        "surf",
        "landing",
        "fly",
        "elevator",
        "gate",
    }
    if isinstance(target, Mapping) and target.get("kind") in allowed:
        return str(target["kind"])
    if facts.get("prompt_kind") == "field_move":
        return "field_move"
    if facts.get("mode") in ("on_foot", "biking") and "item_id" in facts:
        return "bike"
    return None


def _field_prerequisites(facts: Mapping[str, Any]) -> str:
    route_needs = facts.get("route_needs")
    if (
        facts.get("route_relation") == "unreachable"
        and isinstance(route_needs, (list, tuple))
        and route_needs
    ):
        return "unmet (needs " + " and ".join(route_blockers(route_needs)) + ")"
    capability = facts.get("capability")
    if capability == "ready":
        return "met"
    if capability == "missing":
        requirement = facts.get("requirement")
        if isinstance(requirement, Mapping) and requirement.get("kind") == "key_item":
            name = requirement.get("name")
            if isinstance(name, str) and name:
                return f"unmet (needs {name} in the Bag)"
        needs = facts.get("needs")
        if isinstance(needs, Mapping):
            move, badge = needs.get("move"), needs.get("badge")
            requirements = [str(x) for x in (move, badge) if isinstance(x, str) and x]
            if requirements:
                return "unmet (" + " and ".join(requirements) + ")"
        return "unmet"
    if capability == "unknown" or facts.get("reason") == "capability_unknown":
        return "unknown"
    return "met"


def _encounter_phrase(value: Any) -> str | None:
    if not isinstance(value, (list, tuple)):
        return None
    rows = [row for row in value if isinstance(row, Mapping)]
    labels = []
    for row in rows[:8]:
        name = row.get("name", "unknown")
        levels = row.get("levels")
        level_text = (
            f" Lv {levels[0]}-{levels[1]}"
            if isinstance(levels, (list, tuple)) and len(levels) == 2
            else ""
        )
        chance = row.get("chance")
        rate_text = (
            f" {round(float(chance) * 100):.0f}%" if isinstance(chance, (int, float)) else ""
        )
        status = (
            "owned"
            if row.get("owned") is True
            else "new"
            if row.get("new") is True
            else "seen"
            if row.get("seen") is True
            else "unseen"
            if row.get("unseen") is True
            else "Pokedex unknown"
        )
        labels.append(f"{name}{level_text}{rate_text} ({status})")
    if not labels:
        return None
    extra = f" +{len(rows) - len(labels)} more" if len(rows) > len(labels) else ""
    return "wild encounters: " + ", ".join(labels) + extra


def route_objective_slot(facts: Mapping[str, Any]) -> str | None:
    """The ``Objective:`` slot for an option navigation annotated, else ``None``.

    Options outside the seven-slot field contract (boulder plans, HM teaching, ...) still
    carry navigation's route facts; this keeps the agent-facing text from dropping them.
    """
    if facts.get("route_relation") is None and facts.get("next_route_step") is not True:
        return None
    return _field_objective(facts)


def _field_objective(facts: Mapping[str, Any]) -> str:
    if facts.get("objective_unknown") is True:
        return "unknown"
    if facts.get("objective_no_route") is True:
        return "active but no route: no target map was given"
    relation = facts.get("route_relation")
    if relation in ("next route step", "on route", "off route"):
        return str(relation)
    if relation == "unreachable":
        route_needs = facts.get("route_needs")
        if isinstance(route_needs, (list, tuple)) and route_needs:
            return "unreachable: needs " + " and ".join(route_blockers(route_needs))
        return "unreachable"
    progression_relation = facts.get("progression_relation")
    if facts.get("next_route_step") is True:
        objective = "next route step"
    elif facts.get("on_route") is True:
        objective = "on route"
    elif facts.get("serves_goal") is True:
        objective = "serves"
    elif facts.get("serves_goal") is False:
        objective = "does not serve"
    else:
        objective = "no objective"
    if isinstance(progression_relation, str) and progression_relation:
        return f"{objective}; Progression: {progression_relation}"
    return objective


def _field_effect(kind: str, facts: Mapping[str, Any], label: str, effect: str | None) -> str:
    if kind == "field_move":
        move = facts.get("field_move") or "the field move"
        action = "use" if effect is None or effect.startswith("Uses") else "do not use"
        return f"{action} {str(move).upper()}"
    if kind == "bike":
        return "ride the Bicycle" if facts.get("mode") == "on_foot" else "dismount the Bicycle"
    return {
        "warp": "travel through the warp",
        "edge": "travel to the connected map",
        "sign": "read the sign",
        "npc": "talk to the person",
        "item": "pick up the item",
        "obstacle": "clear the obstacle",
        "grass": "walk through tall grass",
        "tile": "walk to the tile",
        "surf": "surf onto the water",
        "landing": "step ashore",
        "fly": "fly to the destination",
        "elevator": "choose the elevator floor",
        "gate": "pass through the gate",
    }.get(kind, label.rstrip("."))


def render_field_criterion(
    *,
    label: str,
    facts: Mapping[str, Any],
    effect_description: str | None = None,
    irreversible: bool = False,
    repetition: str | None = None,
) -> str | None:
    """Render the fixed seven-slot contract used by field options and field-move prompts."""
    kind = _field_option_kind(facts)
    if kind is None:
        return None
    steps = _num(facts.get("steps"))
    travel = "unknown" if steps is None else f"{_fmt(steps)} travel step{'s' if steps != 1 else ''}"
    no_effect_streak = _num(facts.get("nothing_changed_streak"))
    if steps == 0 and no_effect_streak:
        travel += f" (but nothing changed last {_fmt(no_effect_streak)} times)"
    if kind == "field_move":
        action_cost = "one dialog choice"
    elif kind == "bike":
        action_cost = "one menu action"
    else:
        action_cost = "one field action"
    talked_before = facts.get("talked_before") is True or (
        kind == "npc" and isinstance(repetition, str) and "nothing changed" in repetition
    )
    if talked_before:
        novelty = "nothing new (already talked)"
    elif facts.get("already_read") is True or facts.get("no_new_information") is True:
        novelty = "already read/completed"
    elif kind == "sign":
        novelty = "new information expected"
    elif kind == "npc":
        novelty = "unknown"
    else:
        novelty = "n/a"
    outcome = _field_effect(kind, facts, label, effect_description)
    details: list[str] = []
    destination = facts.get("destination")
    if isinstance(destination, str) and destination:
        details.append(f"leads to {destination}")
    elif kind == "obstacle":
        unlocks = facts.get("unlocks")
        if isinstance(unlocks, str) and unlocks:
            details.append(f"opens {unlocks}")
    if facts.get("edge_bounced"):
        details.append(
            f"crossed here {_fmt(_num(facts['edge_bounced']) or 0)} times without getting closer"
        )
    if facts.get("bounce_count"):
        details.append(
            f"tried this person {_fmt(_num(facts['bounce_count']) or 0)} times without progress"
        )
    route_needs = facts.get("route_needs")
    if isinstance(route_needs, (list, tuple)) and route_needs:
        details.append("route blocked by " + " and ".join(route_blockers(route_needs)))
    gap_text = _r_field_move_gap(facts)
    if gap_text:
        details.extend(gap_text)
    if facts.get("blocked_by_npc") is True:
        details.append("blocked by a person in the way")
    if facts.get("script_tiles"):
        details.append("crosses a scripted event tile")
    if facts.get("declinable") is True:
        decline = facts.get("decline_outcome")
        details.append(
            "a YES/NO prompt can be declined"
            + (f" ({decline})" if isinstance(decline, str) and decline else "")
        )
    if facts.get("trigger_untested") is True:
        details.append("trigger is untested")
    if facts.get("already_visited") is True:
        novelty = "already visited"
    encounter_text = _encounter_phrase(facts.get("encounters"))
    if encounter_text:
        details.append(encounter_text)
    risk = (
        "wild"
        if kind == "grass" or _num(facts.get("grass_tiles")) or _num(facts.get("encounter_tiles"))
        else (
            "forced trainer battles if accepted"
            if facts.get("forced_battle") is True
            else ("trainer" if facts.get("trainer") is True else "none")
        )
    )
    slots = [
        f"Objective: {_field_objective(facts)}",
    ]
    if repetition:
        slots.append(repetition.rstrip(". "))
    slots.extend(
        [
            f"Cost: {travel}; action cost: {action_cost}",
            f"Prerequisites: {_field_prerequisites(facts)}",
            f"Novelty: {novelty}",
            "Outcome: " + "; ".join([outcome, *details]),
            f"Risk: {risk}; reversible "
            f"{'no' if irreversible or facts.get('irreversible') is True else 'yes'}",
        ]
    )
    return f"{label}: " + "; ".join(slots) + "."


def render_item_criterion(
    *,
    label: str,
    facts: Mapping[str, Any],
    irreversible: bool = False,
    repetition: str | None = None,
) -> str | None:
    """Render generic item options through the fixed seven-slot vocabulary."""
    if facts.get("domain") != "item":
        return None
    effects = _str_list(facts.get("effect_classes"))
    objective = ", ".join(effects) if effects else "use item"
    if facts.get("next_route_step") is True:
        # Navigation marked this item (e.g. teaching a needed HM) as the next route step.
        objective = f"next route step ({objective})"
    target = facts.get("target_name")
    if isinstance(facts.get("move_name"), str):
        target = f"{target or 'the Pokemon'} / {facts['move_name']}"
    cost = facts.get("cost") if isinstance(facts.get("cost"), str) else "unknown"
    prerequisites = facts.get("prerequisites")
    outcome = facts.get("outcome")
    slots = [f"Objective: {objective}"]
    if repetition:
        slots.append(repetition.rstrip(". "))
    slots.extend(
        [
            f"Target: {target or 'none'}",
            f"Cost: {cost}; {facts.get('quantity', '?')} in the bag",
            f"Prerequisites: {prerequisites or 'unknown'}",
            "Novelty: n/a",
            f"Outcome: {outcome or 'unknown'}",
            "Risk: none; reversible "
            f"{'no' if irreversible or facts.get('irreversible') is True else 'yes'}",
        ]
    )
    return f"{label}: " + "; ".join(slots) + "."


def render_adapter_choice(
    *,
    label: str,
    facts: Mapping[str, Any],
    repetition: str | None = None,
) -> str | None:
    """Render a live menu choice with the same seven slots System One and agent receive."""
    if facts.get("menu_choice") is not True:
        return None
    objective = facts.get("menu_objective")
    cost = facts.get("menu_cost")
    prerequisites = facts.get("menu_prerequisites")
    novelty = facts.get("menu_novelty")
    outcome = facts.get("menu_outcome")
    risk = facts.get("menu_risk")
    reversible = facts.get("menu_reversible") is not False
    slots = [f"Objective: {objective if isinstance(objective, str) else 'not stated'}"]
    slots.append(repetition.rstrip(". ") if repetition else "Repetition: not chosen here yet")
    slots.extend(
        (
            f"Cost: {cost if isinstance(cost, str) else 'one menu action'}",
            "Prerequisites: " + (prerequisites if isinstance(prerequisites, str) else "enabled"),
            f"Novelty: {novelty if isinstance(novelty, str) else 'n/a'}",
            f"Outcome: {outcome if isinstance(outcome, str) else 'select this entry'}",
            f"Risk: {risk if isinstance(risk, str) else 'none'}; reversible "
            f"{'yes' if reversible else 'no'}",
        )
    )
    return f"{label}: " + "; ".join(slots) + "."


def render_adapter_criterion(model: "MenuModel", entry: "MenuEntry") -> str:
    """Render a generic adapter entry through the same seven-slot criterion vocabulary.

    Adapter models are not registered in PR1.  This hook is intentionally a pure bridge so a
    later adapter can use the established renderer without changing option text or family code.
    """
    del model
    rendered = render_adapter_choice(
        label=entry.label,
        facts={
            "menu_choice": True,
            "menu_objective": "adapter choice",
            "menu_cost": "one menu action",
            "menu_prerequisites": "enabled" if entry.enabled else "disabled",
            "menu_novelty": "n/a",
            "menu_outcome": entry.effect or "select this entry",
            "menu_risk": "none",
            "menu_reversible": True,
        },
    )
    assert rendered is not None
    return rendered


def register_fact_renderer(
    name: str, fn: FactRenderer, *, before: str | None = None, replace: bool = False
) -> None:
    """Add a renderer (at the end, or before the renderer named ``before``)."""
    names = [n for n, _ in _RENDERERS]
    if name in names:
        if not replace:
            raise ValueError(f"fact renderer {name!r} is already registered")
        _RENDERERS[names.index(name)] = (name, fn)
        return
    if before is None:
        _RENDERERS.append((name, fn))
        return
    if before not in names:
        raise ValueError(f"unknown renderer {before!r}")
    _RENDERERS.insert(names.index(before), (name, fn))


def renderer_names() -> tuple[str, ...]:
    return tuple(n for n, _ in _RENDERERS)


# -- small helpers -------------------------------------------------------------------------------


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if math.isfinite(v) else None


def _pair(v: Any) -> tuple[float, float] | None:
    """``[lo, hi]`` (or a single number) as an ordered pair."""
    if isinstance(v, (list, tuple)) and len(v) == 2:
        lo, hi = _num(v[0]), _num(v[1])
        if lo is not None and hi is not None:
            return (min(lo, hi), max(lo, hi))
        return None
    n = _num(v)
    return (n, n) if n is not None else None


def _fmt(n: float) -> str:
    return str(int(round(n))) if abs(n - round(n)) < 1e-9 else f"{n:.2f}".rstrip("0").rstrip(".")


def _word(v: Any) -> str:
    return str(v).replace("_", " ").strip()


def _str_list(v: Any) -> list[str]:
    if isinstance(v, str):
        return [_word(v)] if v.strip() else []
    if isinstance(v, (list, tuple)):
        return [_word(x) for x in v if isinstance(x, str) and x.strip()]
    return []


# -- field ---------------------------------------------------------------------------------------


def _r_prompt(f: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    relation = f.get("objective_relation")
    if relation == "does_not_serve_current_objective":
        out.append("does not serve the current objective")
    elif f.get("serves_goal") is True:
        out.append("serves the current objective")
    elif f.get("serves_goal") is False:
        out.append("does not serve the current objective")
    cost = f.get("wrong_answer_cost")
    if isinstance(cost, str) and cost:
        out.append(f"a wrong answer costs a {cost}")
    if f.get("other_fossil_gone") is True:
        out.append("the other fossil is gone after this choice")
    return out


def _r_field(f: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    obstacle = f.get("obstacle")
    obstacle_names = {
        "cut_tree": "the tree",
        "rock_smash": "the rock",
        "boulder": "the boulder",
        "snorlax": "the sleeping Snorlax",
        "fossil": "this fossil",
    }
    if obstacle in obstacle_names:
        requirement = f.get("requirement")
        if isinstance(requirement, Mapping) and requirement.get("kind") == "key_item":
            name = requirement.get("name")
            if isinstance(name, str) and name:
                out.append(f"needs {name} in the Bag")
        needs = f.get("needs")
        if isinstance(needs, Mapping):
            move = needs.get("move")
            badge = needs.get("badge")
            if isinstance(move, str) and isinstance(badge, str):
                out.append(f"needs a Pokemon that knows {move} and the {badge} Badge")
            elif isinstance(move, str):
                out.append(f"needs a Pokemon that knows {move}")
        unlocks = f.get("unlocks")
        if isinstance(unlocks, str) and unlocks:
            out.append(f"opens the area on {unlocks}")
        if obstacle == "fossil" or f.get("irreversible") is True:
            if obstacle == "fossil":
                out.append("the other fossil is gone after this choice")
            elif f.get("consequence") == "wakes a battle":
                out.append("irreversible: wakes a battle")
    patch_size = _num(f.get("patch_size"))
    if patch_size is not None:
        out.append(f"grass patch has {_fmt(patch_size)} tiles")
    bound = _num(f.get("bound_steps"))
    if bound is not None:
        out.append(f"walks between two grass tiles for at most {_fmt(bound)} steps")
    encounter_table = f.get("encounter_table")
    if isinstance(encounter_table, (list, tuple)) and encounter_table:
        names = [str(name) for name in encounter_table if isinstance(name, str)]
        if names:
            out.append("encounters include " + ", ".join(names))
    encounter_text = _encounter_phrase(f.get("encounters"))
    if encounter_text:
        out.append(encounter_text)
    steps = _num(f.get("steps"))
    if steps is not None:
        out.append(f"{_fmt(steps)} step{'s' if steps != 1 else ''} away")
    dest = f.get("destination")
    if isinstance(dest, str) and dest:
        out.append(f"leads to {dest}")
    elif isinstance(dest, Mapping) and dest.get("name"):
        out.append(f"leads to {dest['name']}")
    if f.get("serves_goal") is True and not f.get("prompt_kind"):
        out.append("serves the current objective")
    grass = _num(f.get("grass_tiles", f.get("grass")))
    if grass:
        out.append(
            f"crosses {_fmt(grass)} tall-grass tile{'s' if grass != 1 else ''} "
            "(wild encounters possible)"
        )
    encounter_tiles = _num(f.get("encounter_tiles"))
    if encounter_tiles and (not grass or encounter_tiles > grass):
        out.append(
            f"crosses {_fmt(encounter_tiles)} encounter-risk tile"
            f"{'s' if encounter_tiles != 1 else ''} (wild encounters possible)"
        )
    if f.get("blocked_by_npc") is True:
        out.append("currently blocked by a person in the way")
    ledges = _num(f.get("ledges"))
    if ledges:
        out.append("includes a one-way ledge jump")
    elif f.get("one_way") is True:
        out.append("one-way")
    if f.get("already_visited") is True:
        out.append("already visited")
    if f.get("declined_before") is True:
        out.append("declined before for this objective on this map")
    forced_tiles = _num(f.get("forced_tiles"))
    if forced_tiles:
        out.append("crosses forced-movement tiles and lands at the predicted exit")
    fail = f.get("last_failure")
    if isinstance(fail, str) and fail:
        out.append(f"the last attempt failed: {_word(fail)}")
    return out


def _r_field_move_gap(f: Mapping[str, Any]) -> list[str]:
    """Render the adapter's narrow field-move gap from fixed templates only."""
    gap = f.get("field_move_gap")
    if not isinstance(gap, Mapping):
        return []
    move, badge = gap.get("move"), gap.get("badge")
    if not isinstance(move, str) or not isinstance(badge, str):
        return []
    move, badge = _word(move)[:40], _word(badge)[:40]
    carrier = gap.get("carrier_missing") is True
    missing_badge = gap.get("badge_missing") is True
    if carrier and missing_badge:
        return [f"no party member knows {move}; {badge} Badge not obtained"]
    if carrier:
        return [f"no party member knows {move}; {badge} Badge obtained"]
    if missing_badge:
        return [f"{badge} Badge not obtained; party has {move}"]
    return []


for _name, _fn in (
    ("field_move_gap", _r_field_move_gap),
    ("field", _r_field),
    ("prompt", _r_prompt),
):
    register_fact_renderer(_name, _fn)


# -- entry point ---------------------------------------------------------------------------------


def render_facts(
    facts: Mapping[str, Any] | None,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    """Phrases joined by ``"; "`` (no trailing period), most relevant first.

    Output is cut at ``max_chars``.
    """
    if not facts:
        return ""
    phrases: list[str] = []
    for _name, fn in _RENDERERS:
        try:
            rendered = [p for p in fn(facts) if p]
            phrases.extend(rendered)
        except Exception:  # noqa: BLE001 - a bad shape must never stop a decision
            STATS["renderer_errors"] += 1
    out: list[str] = []
    used = 0
    for p in phrases:
        extra = len(p) + (2 if out else 0)
        if used + extra > max_chars:
            break
        out.append(p)
        used += extra
    return "; ".join(out)
