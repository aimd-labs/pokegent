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
        {
            "species": "Gyarados",
            "how": "evolve Magikarp",
            "where": "box 1 slot 1",
            "needs": "level 20",
        },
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
        {
            "species": "Gyarados",
            "how": "evolve Magikarp",
            "where": "box 1 slot 1",
            "needs": "level 20",
        },
    ]


def test_owned_species_drop_out_of_the_rows():
    rows = _dex_targets_context(
        _snapshot((1, 129, 2), party=(1,), boxed=(129,)),
        World(ENCOUNTERS, GIFTS),
        Tables(NAMES, EVOLUTIONS),
    )
    assert "Ivysaur" not in [row["species"] for row in rows]
    assert rows[0]["species"] == "Gyarados"


def test_the_party_pre_evolution_is_listed_first_even_past_the_four_row_cap():
    names = {
        25: "Pikachu",
        26: "Raichu",
        35: "Clefairy",
        36: "Clefable",
        39: "Jigglypuff",
        40: "Wigglytuff",
        58: "Growlithe",
        59: "Arcanine",
        98: "Krabby",
        99: "Kingler",
    }
    evolutions = {
        25: (N(method=7, parameter=96, target_species=26),),
        35: (N(method=7, parameter=93, target_species=36),),
        39: (N(method=7, parameter=93, target_species=40),),
        58: (N(method=7, parameter=95, target_species=59),),
        98: (N(method=4, parameter=28, target_species=99),),
    }
    rows = _dex_targets_context(
        _snapshot((25, 35, 39, 58, 98), party=(98,), boxed=(25, 35, 39, 58)),
        World({}, ()),
        ItemTables(names, evolutions),
    )
    assert len(rows) == 4
    assert rows[0] == {
        "species": "Kingler",
        "how": "evolve Krabby",
        "where": "party",
        "needs": "level 28",
    }
    assert rows[1]["species"] == "Raichu"


def test_a_box_pre_evolution_carries_its_box_and_slot():
    names = {25: "Pikachu", 26: "Raichu"}
    evolutions = {25: (N(method=7, parameter=96, target_species=26),)}
    snap = N(
        pokedex=Pokedex(owned=(25,), seen=(25,)),
        party=(),
        storage=N(boxes=((N(species=1), N(species=4)), (N(species=129), N(species=25)))),
    )
    rows = _dex_targets_context(snap, World({}, ()), ItemTables(names, evolutions))
    assert rows == [
        {
            "species": "Raichu",
            "how": "evolve Pikachu",
            "where": "box 2 slot 2",
            "needs": "Thunderstone",
        }
    ]


def test_free_play_keeps_the_dex_targets_and_other_objectives_do_not():
    from pokegent.actions.field.builder import _dex_targets_for_context

    snapshot = _snapshot((1, 129), party=(1,), boxed=(129,))
    world, tables = World(ENCOUNTERS, GIFTS), Tables(NAMES, EVOLUTIONS)
    assert _dex_targets_for_context(None, snapshot, world, tables)
    assert _dex_targets_for_context(N(kind="dex"), snapshot, world, tables)
    assert _dex_targets_for_context(N(kind="train"), snapshot, world, tables) is None
    assert _dex_targets_for_context(N(kind="reach"), snapshot, world, tables) is None



class _Source:
    def __init__(self, name, status):
        self.map_name = name
        self.status = status


class MoonTables(ItemTables):
    ITEMS = {94: "MOON STONE"}


class SourceWorld(World):
    def collect_sources(self, snapshot, item_id):
        assert item_id == 94
        return (
            _Source("Mt Moon 1F", "available"),
            _Source("Rocket Hideout B2F", "available"),
            _Source("Old Place", "used"),
        )


def test_a_stone_no_shop_sells_names_its_item_ball_maps():
    evolutions = {35: (N(method=7, parameter=94, target_species=36),)}
    names = {35: "Clefairy", 36: "Clefable"}
    rows = _dex_targets_context(
        _snapshot((35,), party=(35,)),
        SourceWorld({}, ()),
        MoonTables(names, evolutions),
    )
    assert rows == [
        {
            "species": "Clefable",
            "how": "evolve Clefairy",
            "where": "party",
            "needs": "Moon Stone",
            "get_at": "Mt Moon 1F, Rocket Hideout B2F",
        }
    ]



class HiddenWorld(World):
    def collect_sources(self, snapshot, item_id):
        return ()

    def hidden_item_sources(self, snapshot, item_id):
        return (("PokemonMansion_1F", 2, 21, "available"),)


def test_hidden_item_spots_are_not_named_in_get_at():
    # docs/capabilities/compatibility.yaml: world.hidden_items is a gap and hidden locations must
    # not be revealed by default (#1039).
    evolutions = {39: (N(method=7, parameter=94, target_species=40),)}
    names = {39: "Jigglypuff", 40: "Wigglytuff"}
    rows = _dex_targets_context(
        _snapshot((39,), party=(39,)),
        HiddenWorld({}, ()),
        MoonTables(names, evolutions),
    )
    assert rows == [
        {
            "species": "Wigglytuff",
            "how": "evolve Jigglypuff",
            "where": "party",
            "needs": "Moon Stone",
        }
    ]


def test_friendship_evolution_offers_the_friendship_requirement():
    # EVO_FRIENDSHIP (1) is the level-up friendship evolution (threshold 220), parameter 0.
    evolutions = {42: (N(method=1, parameter=0, target_species=169),)}
    names = {42: "Golbat", 169: "Crobat"}
    rows = _dex_targets_context(
        _snapshot((42,), party=(42,)),
        World({}, ()),
        Tables(names, evolutions),
    )
    assert rows == [
        {
            "species": "Crobat",
            "how": "evolve Golbat",
            "where": "party",
            "needs": "friendship",
        }
    ]


def test_time_of_day_friendship_evolutions_are_not_advertised():
    # EVO_FRIENDSHIP_DAY (2) and EVO_FRIENDSHIP_NIGHT (3) are commented out in pokefirered.
    evolutions = {
        133: (
            N(method=2, parameter=0, target_species=134),
            N(method=3, parameter=0, target_species=135),
        )
    }
    names = {133: "Eevee", 134: "Vaporeon", 135: "Jolteon"}
    rows = _dex_targets_context(
        _snapshot((133,), party=(133,)),
        World({}, ()),
        Tables(names, evolutions),
    )
    assert not rows or all(row["species"] not in ("Vaporeon", "Jolteon") for row in rows)


def test_a_party_pre_evolution_past_the_eighth_target_is_still_listed():
    pairs = [
        (25, 26, "Pikachu", "Raichu", 30),
        (35, 36, "Clefairy", "Clefable", 30),
        (39, 40, "Jigglypuff", "Wigglytuff", 30),
        (58, 59, "Growlithe", "Arcanine", 30),
        (60, 61, "Poliwag", "Poliwhirl", 25),
        (66, 67, "Machop", "Machoke", 28),
        (72, 73, "Tentacool", "Tentacruel", 30),
        (77, 78, "Ponyta", "Rapidash", 40),
        (98, 99, "Krabby", "Kingler", 28),
    ]
    names, evolutions = {}, {}
    for base, target, base_name, target_name, level in pairs:
        names[base] = base_name
        names[target] = target_name
        evolutions[base] = (N(method=4, parameter=level, target_species=target),)
    bases = [pair[0] for pair in pairs]
    rows = _dex_targets_context(
        _snapshot(bases, party=(98,), boxed=tuple(b for b in bases if b != 98)),
        World({}, ()),
        Tables(names, evolutions),
    )
    assert len(rows) == 4
    assert rows[0] == {
        "species": "Kingler",
        "how": "evolve Krabby",
        "where": "party",
        "needs": "level 28",
    }
