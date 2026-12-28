"""Frame context ``dex_targets`` for a ``dex`` objective (#1013 follow-up).

Live-1135 (27.12.): the coach briefing listed the 8 missing species and how to get them, but the
frame the Player decides on had none of it, so it kept hunting Safari Zone North/East and Route 4
whose wild tables were fully owned.  On a ``dex`` objective the field frame now carries the four
top rows in a compact shape.
"""

import importlib
from types import SimpleNamespace as N

import pytest
from test_dex_targets_1013 import ENCOUNTERS, EVOLUTIONS, GIFTS, NAMES, Tables, World

from pokegent.actions.field.builder import _dex_targets_context
from pokegent.games.gen3.firered.reader.schemas import Pokedex

MAPS = {
    (3, 7): "FuchsiaCity",
    (3, 8): "VermilionCity",
    (3, 9): "CeladonCity",
    (3, 22): "Route22",
    (3, 32): "Route24",
}


@pytest.fixture(autouse=True)
def map_resolution(monkeypatch):
    module = importlib.import_module("pokegent.state.briefing")
    monkeypatch.setattr(module.map_names, "map_name", lambda group, num: MAPS.get((group, num)))


def _snapshot(owned, *, party=(), boxed=()):
    return N(
        pokedex=Pokedex(owned=tuple(sorted(owned)), seen=tuple(sorted(owned))),
        party=tuple(N(species=species) for species in party),
        storage=N(boxes=tuple(tuple(N(species=species) for species in box) for box in (boxed,))),
    )


def test_evolve_rows_say_where_the_pre_evolution_is():
    rows = _dex_targets_context(
        _snapshot((1, 129), party=(1,), boxed=(129,)),
        World(ENCOUNTERS, GIFTS),
        Tables(NAMES, EVOLUTIONS),
    )
    assert rows[:2] == [
        {"species": "Ivysaur", "how": "evolve Bulbasaur", "where": "party", "needs": "level 16"},
        {"species": "Gyarados", "how": "evolve Magikarp", "where": "box", "needs": "level 20"},
    ]


class ItemTables(Tables):
    """Tables with an item name table so a stone evolution can name its stone."""

    ITEMS = {96: "THUNDERSTONE"}

    def item_name(self, item_id):
        return self.ITEMS[item_id]


def test_stone_evolution_names_the_stone():
    evolutions = {25: (N(method=7, parameter=96, target_species=26),)}
    names = {25: "Pikachu", 26: "Raichu"}
    rows = _dex_targets_context(
        _snapshot((25,), party=(25,)),
        World({}, ()),
        ItemTables(names, evolutions),
    )
    assert rows == [
        {
            "species": "Raichu",
            "how": "evolve Pikachu",
            "where": "party",
            "needs": "Thunderstone",
        }
    ]


def test_rows_are_capped_at_four_and_carry_gift_and_wild_shape():
    rows = _dex_targets_context(
        _snapshot((1, 129), party=(1,), boxed=(129,)),
        World(ENCOUNTERS, GIFTS),
        Tables(NAMES, EVOLUTIONS),
    )
    assert len(rows) == 4
    assert rows[2] == {"species": "Charmander", "how": "gift", "where": "Fuchsia City"}
    assert rows[3] == {"species": "Squirtle", "how": "wild", "where": "Route 24 Surf"}


def test_a_stone_evolution_names_a_shop_that_sells_the_stone(monkeypatch):
    from pokegent.navigation import errands as errands_module

    class _Service:
        def __init__(self, map_key, sells):
            self.map_key = map_key
            self.sells = frozenset(sells)

    class _Errands:
        def __init__(self, world):
            self.services = (_Service((3, 22), {96}),)

    monkeypatch.setattr(errands_module, "Errands", _Errands)
    monkeypatch.setattr(
        errands_module,
        "places",
        lambda keys, limit=6: "Celadon City Department Store 4F",
    )
    evolutions = {25: (N(method=7, parameter=96, target_species=26),)}
    names = {25: "Pikachu", 26: "Raichu"}
    rows = _dex_targets_context(
        _snapshot((25,), party=(25,)),
        World({}, ()),
        ItemTables(names, evolutions),
    )
    assert rows == [
        {
            "species": "Raichu",
            "how": "evolve Pikachu",
            "where": "party",
            "needs": "Thunderstone",
            "buy_at": "Celadon City Department Store 4F",
        }
    ]


def test_no_pokedex_or_empty_owned_returns_none():
    world, tables = World(ENCOUNTERS, GIFTS), Tables(NAMES, EVOLUTIONS)
    assert _dex_targets_context(_snapshot(()), world, tables) is None
    assert _dex_targets_context(N(pokedex=None, party=(), storage=None), world, tables) is None
    assert _dex_targets_context(_snapshot((1, 129), party=(1,)), None, tables) is None


def test_raw_upper_case_species_names_still_match_the_evolve_row():
    upper = {species: name.upper() for species, name in NAMES.items()}
    rows = _dex_targets_context(
        _snapshot((1, 129), party=(1,), boxed=(129,)),
        World(ENCOUNTERS, GIFTS),
        Tables(upper, EVOLUTIONS),
    )
    assert rows[:2] == [
        {"species": "Ivysaur", "how": "evolve Bulbasaur", "where": "party", "needs": "level 16"},
        {"species": "Gyarados", "how": "evolve Magikarp", "where": "box", "needs": "level 20"},
    ]


def test_owned_species_drop_out_of_the_rows():
    rows = _dex_targets_context(
        _snapshot((1, 129, 2), party=(1,), boxed=(129,)),
        World(ENCOUNTERS, GIFTS),
        Tables(NAMES, EVOLUTIONS),
    )
    assert "Ivysaur" not in [row["species"] for row in rows]
    assert rows[0]["species"] == "Gyarados"
