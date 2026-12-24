"""Synthetic (no ROM): the battle state names the foe's types next to its species and HP."""

from types import SimpleNamespace as NS

import pytest

from pokegent.actions.battle.builder import BattleBuilder


def _context(types):
    view = NS(
        kind="trainer",
        block=NS(turn=1, next_opponent=None, sides={}, battlers=()),
        player=NS(
            name="Pidgeot", species=18, level=50, hp=30, max_hp=40, status=(), stat_stages={},
            volatile=(), types=(),
        ),
        opponent=NS(
            name="Charizard", species=6, level=54, hp_percent=80, status=(), stat_stages={},
            volatile=(),
            types=types,
        ),
        weather=(),
        is_trainer=True,
        enemy_party_alive=None,
        party=(),
        tables=None,
    )
    return BattleBuilder()._context(view)


@pytest.mark.parametrize("types,text", [
    (("Fire", "Flying"), "Charizard Lv54 fire/flying HP 80%"),
    (("Normal",), "Charizard Lv54 normal HP 80%"),
    ((), "Charizard Lv54 HP 80%"),
])
def test_context_names_the_foe_with_its_types(types, text):
    assert _context(types)["opposing_pokemon"] == text
