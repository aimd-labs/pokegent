"""Briefing dex targets (#1013): where the unowned species can still be obtained.

The snapshot and the ROM sources are invented: the briefing only needs the Pokedex owned
list, a species table and a wild/gift source index shaped like ``WorldAdapter``.
"""

import importlib
from types import SimpleNamespace as N

import pytest

from pokegent.games.gen3.firered.reader.schemas import (
    FlagSet,
    Health,
    Player,
    Pokedex,
    StateSnapshot,
    VarTable,
)
from pokegent.state.briefing import DEX_TARGET_LIMIT, build_briefing

MAPS = {
    (3, 7): "FuchsiaCity",
    (3, 8): "VermilionCity",
    (3, 9): "CeladonCity",
    (3, 22): "Route22",
    (3, 32): "Route24",
    (3, 37): "Route19",
}


@pytest.fixture(autouse=True)
def map_resolution(monkeypatch):
    module = importlib.import_module("pokegent.state.briefing")
    monkeypatch.setattr(module.map_names, "map_name", lambda group, num: MAPS.get((group, num)))


def snapshot(owned, *, pokedex=True):
    return StateSnapshot.create(
        rom_profile="synthetic",
        snapshot_seq=1,
        emulator_frame=0,
        health=Health(valid=True, read_errors=()),
        player=Player(
            name="Test",
            gender="male",
            tid=0,
            sid=0,
            map_group=3,
            map_num=7,
            map_layout_id=0,
            x=4,
            y=5,
            money=0,
            coins=0,
        ),
        flags=FlagSet(set_ids=()),
        vars=VarTable(),
        pokedex=Pokedex(owned=tuple(sorted(owned)), seen=tuple(sorted(owned))) if pokedex else None,
    )


class Tables:
    def __init__(self, names, evolutions=None):
        self._names = dict(names)
        self._evolutions = dict(evolutions or {})
        self.all_species = tuple(
            N(species_id=species, name=name) for species, name in sorted(self._names.items())
        )

    def species_name(self, species_id):
        return self._names[species_id]

    def national_dex(self, species_id):
        return species_id

    def evolutions_for(self, species_id):
        return tuple(self._evolutions.get(species_id, ()))


class World:
    def __init__(self, encounters=None, gifts=()):
        self._encounters = dict(encounters or {})
        self._gifts = tuple(gifts)

    def wild_encounter_maps(self, species):
        return frozenset(
            key
            for key, rows in self._encounters.items()
            if any(row[1] == species for row in rows)
        )

    def wild_encounters(self, map_key):
        return tuple(self._encounters.get(tuple(map_key), ()))

    def pokemon_gift_sources(self, snap, species):
        return tuple(
            gift for gift in self._gifts if species is None or gift.species == species
        )


NAMES = {
    1: "Bulbasaur",
    2: "Ivysaur",
    4: "Charmander",
    7: "Squirtle",
    25: "Pikachu",
    129: "Magikarp",
    130: "Gyarados",
    144: "Articuno",
}
EVOLUTIONS = {
    1: (N(method=4, parameter=16, target_species=2), N(method=0, parameter=0, target_species=0)),
    129: (N(method=4, parameter=20, target_species=130),),
    25: (N(method=5, parameter=0, target_species=26),),  # trade evolution: not driveable
}
ENCOUNTERS = {
    (3, 22): (("land", 25, 0.2, 2, 4),),
    (3, 32): (("land", 25, 0.4, 3, 5), ("water", 7, 0.6, 5, 5)),
}
GIFTS = (
    N(species=4, map_key=(3, 7), status="available", level=10),
    N(species=7, map_key=(3, 8), status="available", level=5),
    N(species=2, map_key=(3, 9), status="used", level=5),
)


def briefing(owned=(1, 129), *, encounters=ENCOUNTERS, gifts=GIFTS):
    return build_briefing(
        snapshot(owned),
        tables=Tables(NAMES, EVOLUTIONS),
        world=World(encounters, gifts),
        trim=False,
    )


def test_missing_species_name_where_to_obtain_them():
    result = briefing()
    rows = result["dex_targets"]
    # Evolutions first (owned pre-evolution, no search), then gifts, then wild by chance.
    assert [row["species"] for row in rows] == [2, 130, 4, 7, 25]
    assert rows[0] == {
        "species": 2,
        "name": "Ivysaur",
        "how": "evolve",
        "from": "Bulbasaur",
    }
    assert rows[1] == {
        "species": 130,
        "name": "Gyarados",
        "how": "evolve",
        "from": "Magikarp",
    }
    assert rows[2]["how"] == "gift"
    assert rows[2]["where"][0]["map"] == "Fuchsia City"
    assert rows[2]["where"][0]["status"] == "available"
    assert rows[2]["where"][0]["level"] == 10
    # Wild rows keep the best method per map and the two highest-chance locations.
    assert rows[3]["how"] == "wild"
    assert rows[3]["where"] == [{"map": "Route 24", "method": "Surf", "chance": 0.6}]
    assert rows[4] == {
        "species": 25,
        "name": "Pikachu",
        "how": "wild",
        "where": [
            {"map": "Route 24", "method": "land", "chance": 0.4},
            {"map": "Route 22", "method": "land", "chance": 0.2},
        ],
    }


def test_species_with_no_source_is_counted_not_named():
    result = briefing()
    assert result["dex_no_source"] == 1  # Articuno: no wild row, no gift, no owned evolution
    assert all(row["species"] != 144 for row in result["dex_targets"])


def test_used_gift_is_not_a_source():
    result = briefing(
        encounters={},
        gifts=(
            N(species=4, map_key=(3, 7), status="used", level=10),
            N(species=7, map_key=(3, 8), status="available", level=5),
        ),
    )
    rows = result["dex_targets"]
    assert [row["species"] for row in rows] == [2, 130, 7]
    assert rows[2]["how"] == "gift" and rows[2]["where"][0]["map"] == "Vermilion City"
    assert {row["how"] for row in rows[:2]} == {"evolve"}
    # 4 (used gift), 25 (no source), 144 (no source) are counted.
    assert result["dex_no_source"] == 3


def test_dex_targets_are_capped():
    names = {species: f"Mon{species}" for species in range(1, 20)}
    encounters = {(3, 20 + species): (("land", species, 0.2, 2, 4),) for species in range(1, 15)}
    result = build_briefing(
        snapshot(owned=(1,)),
        tables=Tables(names),
        world=World(encounters),
        trim=False,
    )
    assert len(result["dex_targets"]) == DEX_TARGET_LIMIT


def test_no_pokedex_means_no_dex_targets():
    result = build_briefing(
        snapshot((), pokedex=False), tables=Tables(NAMES), world=World(ENCOUNTERS)
    )
    assert "dex_targets" not in result and "dex_no_source" not in result
