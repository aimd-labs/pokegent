"""Synthetic (no ROM): every number in a battle option comes from one use of one known move."""

from dataclasses import replace

import pytest

from pokegent.actions.battle import lines
from pokegent.games.gen3 import mechanics_constants as K
from pokegent.games.gen3 import mechanics_ids as I
from pokegent.games.gen3.firered.rom.rom_tables import (
    GameTables,
    MoveData,
    SpeciesData,
    TypeChart,
)
from pokegent.games.gen3.mechanics import duel
from pokegent.games.gen3.mechanics.facts import (
    ability_effects,
    move_option_facts,
    switch_option_facts,
)
from pokegent.games.gen3.mechanics.views import (
    BattlerView,
    FieldView,
    MoveSlotView,
    StagesView,
    StatsView,
)
from pokegent.games.gen3.ruleset.catch import catch_odds, catch_probability
from pokegent.games.gen3.ruleset.damage import estimate_damage

HIT, BOOM, SPORE, QUICK, SAND, SNORE, DREAM, SWIPE, EMBER, PURSUIT = range(1, 11)
_MOVES = [  # name, effect, power, type, accuracy, pp, priority
    ("-", 0, 0, 0, 0, 0, 0),
    ("SLAM", I.EFFECT_HIT, 80, K.TYPE_NORMAL, 75, 20, 0),
    ("SONICBOOM", I.EFFECT_SONICBOOM, 1, K.TYPE_NORMAL, 90, 20, 0),
    ("STUN SPORE", I.EFFECT_PARALYZE, 0, K.TYPE_GRASS, 75, 30, 0),
    ("QUICK ATTACK", I.EFFECT_HIT, 40, K.TYPE_NORMAL, 100, 30, 1),
    ("SAND-ATTACK", I.EFFECT_ACCURACY_DOWN, 0, K.TYPE_NORMAL, 100, 15, 0),
    ("SNORE", I.EFFECT_SNORE, 40, K.TYPE_NORMAL, 100, 15, 0),
    ("DREAM EATER", I.EFFECT_DREAM_EATER, 100, K.TYPE_PSYCHIC, 100, 15, 0),
    ("FALSE SWIPE", I.EFFECT_FALSE_SWIPE, 40, K.TYPE_NORMAL, 100, 40, 0),
    ("EMBER", I.EFFECT_HIT, 40, K.TYPE_FIRE, 100, 25, 0),
    ("PURSUIT", I.EFFECT_PURSUIT, 40, K.TYPE_DARK, 100, 20, 0),
]


def _species(number, name, types):
    return SpeciesData(
        species_id=number, name=name, base_hp=60, base_atk=60, base_def=60, base_spe=60,
        base_spa=60, base_spd=60, types=types, catch_rate=255, exp_yield=60,
        ev_yield=(0,) * 6, item_common=0, item_rare=0, gender_ratio=127, egg_cycles=20,
        friendship=70, growth_rate=0, egg_groups=(1, 1), abilities=(0, 0), safari_flee_rate=0,
    )


TABLE_PARTS = dict(
    moves=tuple(
        MoveData(move_id=number, name=name, effect=effect, power=power, type=kind,
                 accuracy=accuracy, pp=pp, secondary_chance=0, target=0, priority=priority,
                 flags=K.FLAG_PROTECT_AFFECTED)
        for number, (name, effect, power, kind, accuracy, pp, priority) in enumerate(_MOVES)
    ),
    species=(_species(0, "?", (0, 0)), _species(1, "MEOWTH", (0, 0)),
             _species(2, "ODDISH", (K.TYPE_GRASS, K.TYPE_GRASS))),
    items=(),
    type_chart=TypeChart(bytes([K.TYPE_FIRE, K.TYPE_GRASS, 20, 0xFE, 0, 0, 0xFF, 0, 0])),
    ability_names=("-",),
    type_names=(),
)
TABLES = GameTables(**TABLE_PARTS)
FIELD = FieldView()


def _mon(moves=(HIT,), *, species=1, hp=100, speed=50, ours=True, **more):
    return BattlerView(
        species=species, level=30, hp=hp, max_hp=100, ability=0, held_item=0,
        stats=StatsView(60, 60, 60, 60, speed), is_player_side=ours, position=0 if ours else 1,
        moves=tuple(MoveSlotView(move_id=move, pp=10) for move in moves), **more)


def _facts(move, me=None, foe=None):
    me, foe = me or _mon((move,)), foe or _mon(ours=False)
    slot = [entry.move_id for entry in me.moves].index(move)
    foe_moves = duel.strikes(foe, me, TABLES, FIELD)
    return move_option_facts(me, foe, slot, TABLES, FIELD, foe_moves=foe_moves)


def test_a_fixed_damage_move_is_worth_its_fixed_damage():
    """Sonicboom does 20: it cannot knock out a Pokemon with 34 HP, and does so with 20."""
    foe = _mon((BOOM,), ours=False)
    boom, = duel.strikes(foe, _mon(hp=34), TABLES, FIELD)
    assert boom["damage_pct"] == [59, 59] and boom["hits_to_ko"] == [2, 2]
    assert "effectiveness" not in boom
    boom, = duel.strikes(foe, _mon(hp=20), TABLES, FIELD)
    assert boom["hits_to_ko"] == [1, 1]


def test_a_sleeping_pokemon_promises_no_knock_out():
    awake = _facts(QUICK, foe=_mon(hp=5, ours=False))
    asleep = _facts(QUICK, me=_mon((QUICK,), status=K.STATUS_SLEEP), foe=_mon(hp=5, ours=False))
    assert awake["ko_chance_pct"] == 100 and awake["can_ko"] == "yes"
    assert asleep.get("ko_chance_pct") is None and asleep["can_ko"] == "maybe"
    assert "asleep: cannot act until it wakes up" in duel.conditions(
        _mon(status=K.STATUS_SLEEP))


@pytest.mark.parametrize("condition,chance", [
    ({"status": K.STATUS_PARALYSIS}, 75), ({"volatile": frozenset({K.V_CONFUSION})}, 50),
])
def test_a_condition_lowers_the_knock_out_chance(condition, chance):
    facts = _facts(QUICK, me=_mon((QUICK,), **condition), foe=_mon(hp=5, ours=False))
    assert facts["ko_chance_pct"] == chance


@pytest.mark.parametrize("move,speeds,foe_moves,order", [
    (SPORE, (40, 60), (HIT,), "second"),
    (SPORE, (60, 40), (HIT,), "first"),
    (SPORE, (60, 40), (HIT, QUICK), "first unless it uses Quick Attack"),
    (QUICK, (40, 60), (HIT,), "first"),
])
def test_order_of_status_and_priority_moves(move, speeds, foe_moves, order):
    me, foe = _mon((move,), speed=speeds[0]), _mon(foe_moves, speed=speeds[1], ours=False)
    assert _facts(move, me, foe)["order"] == order


def test_accuracy_is_the_printed_one_and_the_present_one():
    plain = _facts(HIT)
    assert plain["accuracy"] == 75 and "accuracy_now" not in plain
    sanded = _facts(HIT, me=_mon((HIT,), stat_stages=StagesView(acc=-1)))
    assert sanded["accuracy"] == 75 and sanded["accuracy_now"] == 56
    assert "accuracy 75 (now 56)" in lines.move_line(sanded)


@pytest.mark.parametrize("move,me,foe,works", [
    (SNORE, {}, {}, False), (SNORE, {"status": K.STATUS_SLEEP}, {}, True),
    (DREAM, {}, {}, False), (DREAM, {}, {"status": K.STATUS_SLEEP}, True),
])
def test_moves_that_fail_now_say_so(move, me, foe, works):
    est = estimate_damage(_mon((move,), **me), _mon(ours=False, **foe), move, TABLES, FIELD)
    assert est.no_effect is not works


def test_the_team_overview_calls_a_status_move_status():
    from types import SimpleNamespace as NS

    from pokegent.games.gen3.mechanics.team_planning import render_member_fact

    mon = NS(species=1, nickname="ODDISH", level=15, hp=40, max_hp=40, status=0, held_item=0,
             ability_num=0, is_egg=False, pp_bonuses=0, experience=0, friendship=70,
             stats=NS(hp=40, attack=20, defense=20, sp_attack=20, sp_defense=20, speed=20),
             moves=(NS(move_id=SPORE, pp=30), NS(move_id=HIT, pp=20)))
    text = render_member_fact(mon, TABLES, next_name="", e4_teams=())
    assert "Stun Spore unknown status PP 30" in text
    assert "80 physical" in text


def test_false_swipe_leaves_one_hp():
    facts = _facts(SWIPE, foe=_mon(hp=3, ours=False))
    assert facts["can_ko"] == "no" and facts["ko_chance_pct"] == 0


def test_a_foe_without_known_moves_gets_no_numbers():
    assert duel.strikes(_mon((), ours=False), _mon(), TABLES, FIELD) == []
    facts = switch_option_facts(_mon(), _mon((HIT,)), _mon((), ours=False), TABLES, FIELD,
                                forced=True)
    assert not facts.get("takes")


def test_a_bench_pokemon_is_rated_by_both_sides_moves():
    """Oddish that takes little and hits hard is the better matchup, whatever its level."""
    foe = _mon((EMBER,), species=2, ours=False)
    good, bad = _mon((EMBER,)), _mon((SAND,), species=2)
    rated = [duel.matchup(duel.strikes(mon, foe, TABLES, FIELD),
                          duel.strikes(foe, mon, TABLES, FIELD)) for mon in (good, bad)]
    assert rated[0] > rated[1]
    facts = switch_option_facts(_mon(), good, foe, TABLES, FIELD, forced=True)
    text = lines.switch_line({**facts, "level": 30}, "ODDISH")
    assert "on ODDISH: Ember x2" in text and "takes: Ember" in text


def test_one_compact_line_per_move_with_every_fact():
    text = lines.move_line({**_facts(HIT), "pp": 9, "max_pp": 20})
    for part in ("normal", "physical", "power 80", "accuracy 75", "PP 9/20", "STAB",
                 "of HP left", "KO in", "turn order unsure"):
        assert part in text
    assert len(text) < 160


def test_a_status_move_shows_its_effect_and_the_games_own_words():
    text = lines.move_line(_facts(SAND))
    assert "status" in text and "physical" not in text and "foe accuracy -1" in text
    card = lines.move_card({"name": "Stun Spore", "type": "Grass", "category": "status",
                            "accuracy": 75, "pp": 30, "description": "May paralyze the foe."})
    assert card == "Stun Spore (grass, status, accuracy 75, PP 30): May paralyze the foe"


def test_catch_chance_of_a_common_pokemon_near_full_hp_is_really_that_high():
    """Meowth: rate 255, Great Ball 15/10, 87% HP, poison 15/10; every step in integers."""
    odds = catch_odds(255, 15, 40, 46, K.STATUS_POISON)
    assert odds == (255 * 15 // 10) * (46 * 3 - 80) // (46 * 3) * 15 // 10 == 240
    assert catch_probability(odds) > 0.999
    healthy = catch_odds(255, 10, 46, 46, None)
    assert healthy == 85 and 0.3 < catch_probability(healthy) < 0.45


def _unseen(hp_pct=100.0, *, abilities=(0, 0), moves=(HIT,)):
    """A foe as a player sees it: no stats, no HP numbers, one of two abilities."""
    names = ("-", "RUN AWAY", *["?"] * (I.ABILITY_GUTS - 2), "GUTS")
    species = (*TABLE_PARTS["species"][:2],
               replace(_species(2, "RATTATA", (0, 0)), abilities=abilities))
    tables = GameTables(**{**TABLE_PARTS, "species": species, "ability_names": names})
    foe = BattlerView(species=2, level=30, hp=None, max_hp=None, hp_pct=hp_pct, position=1,
                      moves=tuple(MoveSlotView(move_id=move) for move in moves),
                      is_player_side=False, held_item=0)
    return foe, tables


@pytest.mark.parametrize("hp", range(24, 60, 5))
def test_the_chance_to_knock_out_is_the_share_of_rolls_and_critical_hits(hp):
    """Everything known: count the 16 rolls of a normal and of a critical hit by hand."""
    est = estimate_damage(_mon((QUICK,)), _mon(hp=hp, ours=False), QUICK, TABLES,
                          FieldView(badges=frozenset()))
    base = 60 * 40 * (2 * 30 // 5 + 2) // 60 // 50 + 2
    rolls = [[(base * factor * 15 // 10) * roll // 100 for roll in range(85, 101)]
             for factor in (1, 2)]
    share = [sum(roll >= hp for roll in row) / 16 for row in rolls]
    assert est.ko_probability == pytest.approx(share[0] * 15 / 16 + share[1] / 16)


def test_an_unseen_foe_still_gets_one_chance_between_the_extremes():
    me = _mon((QUICK,), hp=100)
    chances = []
    for hp_pct in (15.0, 25.0, 30.0, 35.0, 60.0):
        foe, tables = _unseen(hp_pct)
        chances.append(estimate_damage(me, foe, QUICK, tables, FIELD).ko_probability)
    assert chances == sorted(chances, reverse=True)
    assert chances[0] == 1.0 and chances[-1] < 0.07 and any(0.1 < c < 0.9 for c in chances)


def test_damage_beyond_the_remaining_hp_is_only_a_knock_out():
    facts = {"type": "normal", "category": "physical", "power": 80, "hits_to_ko": [1, 1]}
    sure = {**facts, "estimated_damage_pct_of_hp": [186, 230], "ko_chance_pct": 100}
    assert lines.move_line(sure).endswith("; KOs it")
    assert lines.move_line({**sure, "ko_chance_pct": 85}).endswith("; 85% to KO")
    close = {**facts, "estimated_damage_pct_of_hp": [83, 117], "hits_to_ko": [1, 2],
             "ko_chance_pct": 44}
    assert lines.move_line(close).endswith("; at least 83% of HP left, 44% to KO")
    asleep = {**sure, "ko_chance_pct": None}
    assert lines.move_line(asleep).endswith("; KOs it if it hits")


@pytest.mark.parametrize("status,note", [
    (K.STATUS_NONE, False), (K.STATUS_POISON, True),
])
def test_an_unknown_ability_is_named_where_it_changes_a_number(status, note):
    foe, tables = _unseen(abilities=(1, I.ABILITY_GUTS))
    foe = replace(foe, status=status)
    hit, = duel.strikes(foe, _mon(), tables, FIELD)
    assert hit["ability_matters"] is note
    if note:
        text, = ability_effects(foe, None, tables)
        assert text.startswith("the foe's ability is Run Away or Guts (Guts: ")


def test_pursuit_says_what_it_does_to_a_pokemon_that_leaves():
    hit, = duel.strikes(_mon((PURSUIT,), ours=False), _mon(), TABLES, FIELD)
    low, high = hit["damage_pct"]
    assert hit["on_switch"][0][0] >= 2 * low - 2 and hit["on_switch"][0][1] > high
    text, = lines.foe_move_texts([hit])
    assert "if you switch out it hits first" in text


def test_a_critical_hit_is_a_risk_only_when_nothing_less_knocks_out():
    foe = _mon((HIT,), ours=False)
    rolls = duel.strikes(foe, _mon(), TABLES, FIELD)[0]
    normal, crit = rolls["max_damage"], rolls["crit_damage"]
    assert duel.crit_would_ko([rolls], normal + 1) and duel.crit_would_ko([rolls], crit)
    assert not duel.crit_would_ko([rolls], normal) and not duel.crit_would_ko([rolls], crit + 1)


def test_a_substitute_and_a_foe_out_of_reach_are_never_called_a_knock_out():
    behind = _facts(QUICK, foe=_mon(hp=5, ours=False, volatile=frozenset({K.V_SUBSTITUTE})))
    text = lines.move_line({**behind, "pp": 9, "max_pp": 20})
    assert "KOs" not in text and "Substitute takes the hit" in text
    for state in (K.V_UNDERGROUND, K.V_ON_AIR, K.V_UNDERWATER):
        away = _facts(QUICK, foe=_mon(hp=5, ours=False, volatile=frozenset({state})))
        text = lines.move_line({**away, "pp": 9, "max_pp": 20})
        assert "KOs" not in text and "out of reach" in text


def test_what_takes_a_battler_out_of_reach_arrives_at_the_estimate():
    from pokegent.actions.battle.state import volatile_names
    from pokegent.games.gen3.adapters.battle_facts import _VOLATILE

    for bit, known in ((6, K.V_ON_AIR), (7, K.V_UNDERGROUND), (18, K.V_UNDERWATER)):
        assert [_VOLATILE[name] for name in volatile_names(0, 1 << bit)] == [known]
