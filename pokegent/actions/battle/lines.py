"""One compact line per battle option: the facts a player weighs, once and in a fixed order.

Percentages are of the target's current HP. Pure text: every number comes from the facts.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

STAT_NAMES = {"atk": "Attack", "def": "Defense", "spa": "Sp. Atk", "spd": "Sp. Def",
              "spe": "Speed", "acc": "accuracy", "eva": "evasion"}
_ORDER = {"first": "you act first", "second": "foe acts first", "unsure": "turn order unsure"}
_NOTES = {
    "charge_turn": "charges first, hits next turn",
    "must_recharge": "then loses a turn to recharge",
    "crashes_on_miss": "hurts you if it misses",
    "locked_for_2_to_3_turns": "locks you in for 2-3 turns, then confuses you",
    "doubled_on_switch_out": "double damage if the foe switches out",
    "target_semi_invulnerable": "the target is out of reach",
    "hits_the_substitute": "its Substitute takes the hit",
    "attacker_level_below_target": "fails on a higher level",
}


def span(value: Any, unit: str = "") -> str:
    """``[12, 15]`` as ``12-15%``; an open end as ``4+``."""
    if not isinstance(value, (list, tuple)):
        return f"{value}{unit}"
    low, high = (f"{part:g}" if isinstance(part, float) else part for part in value)
    if high is None:
        return f"{low}+{unit}"
    return f"{low}{unit}" if low == high else f"{low}-{high}{unit}"


def _damage(move: Mapping[str, Any], pct: Any, chance: int | None, whom: str) -> str:
    """Damage below a knock-out, and the chance of one; what goes beyond the HP says nothing."""
    out = []
    if move.get("effectiveness") not in (None, 1, 1.0):
        out.append(f"x{move['effectiveness']:g}")
    if pct and pct[1] < 100:
        out.append(f"{span(pct, '%')} of HP left")
        if (chance or 0) >= 10:  # critical hits alone
            out[-1] += f", {chance}% to KO"
    elif pct:
        least = f"at least {pct[0]}% of HP left, " if pct[0] < 100 else ""
        out.append(least + (f"KOs {whom}" if chance == 100 else f"{chance}% to KO" if chance
                            else "no KO now" if chance == 0
                            else "can KO" if least else f"KOs {whom} if it hits"))
    return " ".join(out)


def order_text(order: Any) -> str:
    word, _, rest = str(order or "").partition(" ")
    return _ORDER.get(word, "") + (f" {rest}" if rest else "")


def _effects(f: Mapping[str, Any]) -> list[str]:
    out = []
    inflicts = f.get("inflicts")
    if isinstance(inflicts, Mapping):
        chance = inflicts.get("chance_pct")
        name = str(inflicts["status"]).replace("_", " ")
        out.append(f"{chance}% {name}" if chance and chance < 100 else f"causes {name}")
    if f.get("status_blocked_by"):
        out.append(f"no status: {f['status_blocked_by']}")
    for change in f.get("stat_changes") or ():
        whose = "your" if change["who"] == "self" else "foe"
        stat = STAT_NAMES.get(change["stat"], change["stat"])
        now, after = change["current_stage"], change["resulting_stage"]
        chance = change.get("chance_pct")
        text = f"{whose} {stat} {after - now:+d}" if after != now else (
            f"{whose} {stat} cannot change further ({now:+d})")
        if now and after != now:
            text += f" (from {now:+d})"
        out.append(f"{chance}% {text}" if chance and chance < 100 else text)
    recoil = f.get("recoil")
    if isinstance(recoil, Mapping):
        if recoil.get("pct_of_damage_dealt"):
            out.append(f"recoil {recoil['pct_of_damage_dealt']}% of the damage")
        if recoil.get("user_faints"):
            out.append("you faint")
    if f.get("heals_pct_of_max_hp"):
        out.append(f"heals {f['heals_pct_of_max_hp']}% of your HP")
    if f.get("drains_pct_of_damage"):
        out.append(f"heals you by {f['drains_pct_of_damage']}% of the damage")
    out += [_NOTES[note] for note in f.get("notes") or () if note in _NOTES]
    crit = f.get("crit_chance_pct")
    if crit and crit[1] > 7 and f.get("ko_chance_pct") != 100:
        out.append(f"{span(crit, '%')} critical hits")
    return out


def move_line(f: Mapping[str, Any], description: str = "") -> str:
    """Type, power, accuracy, PP, damage, turn order, special effect of one of your moves.

    ``description`` is the game's own text; it stands in where no effect is computed.
    """
    bits = [str(f["type"]).lower()] if f.get("type") else []
    if f.get("category"):
        bits.append(str(f["category"]))
    if (f.get("power") or 0) > 1 and not f.get("fixed_damage"):
        bits.append(f"power {f['power']}")
    if f.get("accuracy"):
        now = f.get("accuracy_now")
        changed = f" (now {span(now)})" if now is not None else ""
        bits.append(f"accuracy {f['accuracy']}{changed}")
    elif f.get("never_misses"):
        bits.append("never misses")
    if f.get("pp") is not None:
        bits.append(f"PP {f['pp']}" + (f"/{f['max_pp']}" if f.get("max_pp") else ""))
    if f.get("stab"):
        bits.append("STAB")
    if f.get("hits"):
        bits.append(f"strikes {span(f['hits'])} times")
    parts = [", ".join(bits)]
    if f.get("no_effect"):
        why = str(f.get("no_effect_reason") or "").replace("type", "immune type")
        parts.append("no effect" + (f": {why}" if why else ""))
    else:
        damage = _damage(f, f.get("estimated_damage_pct_of_hp"), f.get("ko_chance_pct"), "it")
        if damage:
            hits = f.get("hits_to_ko")
            if hits and hits[0] > 1:
                damage += f", KO in {span(hits)} hits"
            parts.append(damage)
        elif f.get("damage_estimate") == "unavailable":
            parts.append("damage varies")
        effects = _effects(f)
        if effects:
            parts.append(", ".join(effects))
        elif description and (f.get("category") == "status" or f.get("damage_estimate")):
            parts.append(description.rstrip("."))
    if f.get("order"):
        parts.append(order_text(f["order"]))
    if f.get("restrictions"):
        parts.append("not selectable: " + ", ".join(f["restrictions"]).replace("_", " "))
    return "; ".join(part for part in parts if part)


def strike_text(move: Mapping[str, Any], whom: str = "it") -> str:
    """``Hyper Fang x0.5 45-88% of HP left at 90% accuracy``, ``Slam 71% to KO``."""
    if move.get("status_move"):
        return str(move["name"])
    if move.get("no_effect"):
        return f"{move['name']} no effect"
    pct = move.get("damage_pct")
    text = f"{move['name']} {_damage(move, pct, move.get('ko_chance'), whom)}".rstrip()
    if pct is None:
        text += " (damage varies)"
    elif pct[1] >= 100 and move.get("ko_chance"):
        return text  # the chance includes the accuracy
    accuracy = move.get("accuracy")
    return text + (f" at {span(accuracy)}% accuracy" if accuracy and accuracy[0] < 100 else "")


def foe_move_texts(moves: Iterable[Mapping[str, Any]]) -> list[str]:
    """The foe's known moves against your active Pokemon."""
    out = []
    for move in moves:
        text = strike_text(move, "you")
        if move.get("on_switch"):
            text += f" (if you switch out it hits first: {_damage({}, *move['on_switch'], 'you')})"
        priority = move.get("priority") or 0
        out.append(f"{text} [{move['type']}]" + (
            "" if not priority else " acts first" if priority > 0 else " acts last"))
    return out


def strikes_text(moves: Sequence[Mapping[str, Any]], most: int) -> str:
    hurting = [move for move in moves if not move.get("status_move") and not move.get("no_effect")]
    text = ", ".join(strike_text(move) for move in hurting[:most]) or "nothing that hurts"
    others = [str(move["name"]) for move in moves if move.get("status_move")]
    return text + (f" (also {', '.join(others)})" if others else "")


def switch_line(f: Mapping[str, Any], foe: str) -> str:
    """Who comes in, what it does to ``foe`` and what ``foe`` does to it."""
    parts = [", ".join(filter(None, [
        f"Lv{f['level']}" if f.get("level") is not None else "",
        "/".join(f.get("types") or ()),
        f"HP {f['hp']}/{f['max_hp']}" if f.get("max_hp") else "",
        *(f.get("conditions") or ()),
    ]))]
    if f.get("strikes") is not None:
        parts.append(f"on {foe}: {strikes_text(f['strikes'], 2)}")
        stab = f.get("foe_stab_vs_candidate")
        if f.get("takes"):
            parts.append(f"takes: {strikes_text(f['takes'], 4)}")
        elif stab:
            parts.append(f"{foe}'s {stab['foe_type']} type hits it x{stab['effectiveness']:g}")
        parts.append(order_text(f.get("order")).replace("you act", "it acts"))
    if f.get("training_target_goal_level"):
        parts.append(f"training goal Lv{f['training_target_goal_level']}")
    if f.get("is_training_target") and f.get("training_level_gap_vs_foe") is not None:
        gap = f["training_level_gap_vs_foe"]
        sign = "+" if gap >= 0 else ""
        parts.append(f"{sign}{gap} Lv vs foe Lv{f.get('foe_level')}")
    if f.get("exp_share_held"):
        parts.append("EXP Share")
    return "; ".join(part for part in parts if part)


def move_card(f: Mapping[str, Any]) -> str:
    """A move without an opponent, to compare what is learned with what is forgotten."""
    line = move_line({**f, "restrictions": None})
    text = str(f.get("description") or "").rstrip(".")
    return f"{f['name']} ({line})" + (f": {text}" if text else "")
