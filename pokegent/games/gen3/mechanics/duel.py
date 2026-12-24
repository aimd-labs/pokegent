"""One against one: what the moves of two Pokemon do to each other.

Everything the battle options say about winning, losing and turn order comes from here, and all of
it from :func:`estimate_damage` of a move the attacker is known to have. Nothing is simulated over
several turns and nothing is filled in: without a known move there is no number.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from typing import Any

from pokegent.games.gen3 import mechanics_constants as K
from pokegent.games.gen3 import mechanics_ids as I
from pokegent.games.gen3.firered.rom.rom_tables import GameTables, MoveData
from pokegent.games.gen3.mechanics.views import BattlerView, FieldView
from pokegent.games.gen3.ruleset.damage import DamageEstimate, estimate_damage

#: what a condition does to the turn of the Pokemon that has it: chance to act, words. Sleep and
#: its hidden counter have no honest number.
_CONDITIONS: tuple[tuple[str, float | None, str], ...] = (
    (K.STATUS_SLEEP, None, "asleep: cannot act until it wakes up"),
    (K.STATUS_FREEZE, 0.2, "frozen: thaws with 20% chance each turn"),
    (K.STATUS_PARALYSIS, 0.75, "paralysed: 25% chance to lose each turn, Speed quartered"),
    (K.STATUS_POISON, 1.0, "poisoned: loses 1/8 HP each turn"),
    (K.STATUS_TOXIC, 1.0, "badly poisoned: loses more HP each turn"),
    (K.STATUS_BURN, 1.0, "burned: loses 1/8 HP each turn, physical damage halved"),
    (K.V_CONFUSION, 0.5, "confused: hits itself half of the time"),
    (K.V_INFATUATION, 0.5, "infatuated: 50% chance to lose each turn"),
    (K.V_RECHARGING, 0.0, "must recharge: loses this turn"),
)


def conditions(mon: BattlerView) -> list[str]:
    return [text for name, _, text in _CONDITIONS if mon.status == name or name in mon.volatile]


def act_chance(mon: BattlerView) -> float | None:
    """Chance that its move is carried out this turn; None while it sleeps."""
    chance = 1.0
    for name, factor, _ in _CONDITIONS:
        if mon.status == name or name in mon.volatile:
            if factor is None:
                return None
            chance *= factor
    return chance


def percent(low: float | None, high: float | None) -> list[int] | None:
    if low is None or high is None:
        return None
    return [round(low * 100), round(high * 100)]


def ko_chance(attacker: BattlerView, est: DamageEstimate) -> int | None:
    """Percent chance that this use knocks the target out; None when it cannot be known."""
    if est.no_effect or est.damage_model == "none":
        return 0
    acts = act_chance(attacker)
    if est.ko_probability is None or acts is None:
        return None
    chance = est.ko_probability * acts * sum(est.accuracy) / 2
    # 0 and 100 are promises: only a certain result is one.
    return round(chance) if chance in (0, 100) else min(99, max(1, round(chance)))


def strike(attacker: BattlerView, defender: BattlerView, move: MoveData, tables: GameTables,
           field: FieldView) -> dict[str, Any]:
    """One move of ``attacker`` against ``defender``."""
    est = estimate_damage(attacker, defender, move.move_id, tables, field)
    out: dict[str, Any] = {
        "move_id": move.move_id,
        "name": move.name.title(),
        "type": K.TYPE_NAMES[est.move_type],
        "priority": move.priority,
        "accuracy": None if est.always_hits else list(est.accuracy),
    }
    if est.no_effect:
        out["no_effect"] = True
    elif est.damage_model == "none":
        out["status_move"] = True
    elif est.damage_model in ("formula", "fixed"):
        out["damage_pct"] = percent(est.min_share, est.max_share)
        out["hits_to_ko"] = list(est.hits_to_ko) if est.hits_to_ko else None
        out["ko_chance"] = ko_chance(attacker, est)
        out["max_damage"], out["crit_damage"] = est.max_damage, est.crit_max
        out["ability_matters"] = "attacker_ability_unknown" in est.uncertain_modifiers
        if est.damage_model == "formula":  # fixed damage only knows immunity
            out["effectiveness"] = est.effectiveness
    if move.effect == I.EFFECT_PURSUIT and K.V_SWITCHING_OUT not in defender.volatile:
        leaving = replace(defender, volatile=defender.volatile | {K.V_SWITCHING_OUT})
        doubled = strike(attacker, leaving, move, tables, field)
        out["on_switch"] = [doubled.get("damage_pct"), doubled.get("ko_chance")]
    return out


def strikes(attacker: BattlerView, defender: BattlerView, tables: GameTables,
            field: FieldView) -> list[dict[str, Any]]:
    """Every known move of ``attacker`` that has PP left, the strongest first."""
    out = []
    for slot in attacker.moves:
        if not slot.move_id or slot.pp == 0:
            continue
        try:
            out.append(strike(attacker, defender, tables.move(slot.move_id), tables, field))
        except (KeyError, IndexError):
            continue

    def weight(entry: dict[str, Any]) -> float:
        damage = entry.get("damage_pct") or [0, 0]
        accuracy = entry["accuracy"] or [100, 100]
        return min(100, sum(damage) / 2) * sum(accuracy)

    return sorted(out, key=weight, reverse=True)


def crit_would_ko(foe_moves: Iterable[dict[str, Any]], hp: int) -> bool:
    """Whether only a critical hit of the foe can take the last ``hp`` HP this turn."""
    hits = [move for move in foe_moves if move.get("max_damage")]
    return any(move["crit_damage"] >= hp for move in hits) and all(
        move["max_damage"] < hp for move in hits)


def turn_order(est: DamageEstimate, foe_moves: Iterable[dict[str, Any]]) -> str:
    """``first``, ``second`` or ``unsure``, with the foe's known moves that change it."""
    def against(priority: int) -> str:
        if est.priority != priority:
            return "first" if est.priority > priority else "second"
        mine, theirs = est.speed_attacker, est.speed_defender
        if (0, 0) in (mine, theirs):
            return "unsure"
        if est.priority == 0 and est.faster == "unknown":
            return "unsure"  # also a held Quick Claw
        return "first" if mine[0] > theirs[1] else "second" if mine[1] < theirs[0] else "unsure"

    usual = against(0)
    other = [move["name"] for move in foe_moves if against(move["priority"]) != usual]
    return usual + (f" unless it uses {' or '.join(other)}" if other else "")


def matchup(mine: Sequence[dict[str, Any]], theirs: Sequence[dict[str, Any]]) -> float:
    """Hits the foe needs minus hits you need, to list the better matchups first."""
    def hits(moves: Sequence[dict[str, Any]]) -> float:
        needed = [(low + (high or low + 5)) / 2 for move in moves
                  for low, high in [move.get("hits_to_ko") or (None, None)] if low]
        return min(needed, default=10)

    return min(hits(theirs), 10) - min(hits(mine), 10)
