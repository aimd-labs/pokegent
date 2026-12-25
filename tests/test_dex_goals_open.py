"""Issue #917 item 2: no dex goal is refused as "not obtainable by the engine".

Since #899 a goal only marks the way; it never removes a choice.  The three
admission refusals added for #902/#904 (``dex_map_without_unowned``,
``dex_species_unobtainable``, ``dex_count_beyond_reachable``) were removed
again: a person can obtain every species 1..151 in FireRed, so the engine must
accept the goal and leave it to the player to find the path.

Expected behaviour: at admission, a dex objective that names a concrete species
or a count is accepted unless it is already satisfied in RAM (that separate rule
still exists).  Every species 1..151 and the count 151 are accepted.
"""

import importlib

import pytest
from test_objective_already_satisfied import MAP, store_with_active

from pokegent.games.gen3.firered.rom.rom_tables import EvolutionData
from pokegent.games.gen3.firered.rom.wild import Encounter


def dex_count(revision, count, target_map=None, objective_id=None):
    target = {"count": count}
    if target_map is not None:
        target["map"] = target_map
    return {
        "objective_id": objective_id or f"dex{revision}",
        "revision": revision,
        "kind": "dex",
        "target": target,
    }


def patch_wild_table(monkeypatch, rows):
    wild = importlib.import_module("pokegent.games.gen3.firered.rom.wild")
    monkeypatch.setattr(wild, "load_wild_table", lambda path=None: tuple(rows))


@pytest.fixture()
def map_resolution(monkeypatch):
    validate_module = importlib.import_module("pokegent.goals.validate")
    monkeypatch.setattr(
        validate_module, "resolve_map", lambda name: None if name == "Nowhere" else (3, 7)
    )
    names = importlib.import_module("pokegent.games.gen3.firered.maps.map_names")
    monkeypatch.setattr(names, "map_name", lambda group, number: "MAP_PEWTER_CITY")


def dex_species(revision, species, objective_id=None):
    return {
        "objective_id": objective_id or f"dex{revision}",
        "revision": revision,
        "kind": "dex",
        "target": {"species": species},
    }


def patch_evolution_table(monkeypatch, rows_by_species):
    rom_tables = importlib.import_module("pokegent.games.gen3.firered.rom.rom_tables")
    monkeypatch.setattr(
        rom_tables,
        "load_evolution_table",
        lambda path=None: tuple(tuple(rows_by_species.get(i, ())) for i in range(151)),
    )


WILD = (
    Encounter(map=MAP, method="land", species=16, probability=0.5, min_level=3, max_level=5),
    Encounter(map=MAP, method="land", species=19, probability=0.5, min_level=3, max_level=5),
    Encounter(map=MAP, method="land", species=63, probability=0.5, min_level=5, max_level=7),
)
EVOLUTIONS = {
    63: (EvolutionData(method=4, parameter=16, target_species=64),),
    64: (EvolutionData(method=5, parameter=0, target_species=65),),
    133: (
        EvolutionData(method=7, parameter=95, target_species=136),
        EvolutionData(method=7, parameter=96, target_species=135),
        EvolutionData(method=7, parameter=97, target_species=134),
    ),
}


@pytest.fixture()
def patched_tables(monkeypatch):
    patch_wild_table(monkeypatch, WILD)
    patch_evolution_table(monkeypatch, EVOLUTIONS)


def test_every_species_1_to_151_is_accepted(tmp_path, monkeypatch, patched_tables):
    # Definition of done for #917 item 2: every species 1..151 is accepted as a goal.
    for species in range(1, 152):
        store_dir = tmp_path / str(species)
        store_dir.mkdir()
        store = store_with_active(store_dir)
        result = store.propose(dex_species(2, species=species))
        assert result.accepted is True, f"species {species} should be accepted"
        assert store.current().revision == 2


def test_count_151_is_accepted(tmp_path, monkeypatch, patched_tables):
    # Definition of done for #917 item 2: the caught-count 151 is accepted.
    store = store_with_active(tmp_path)
    result = store.propose(dex_count(2, count=151))
    assert result.accepted is True
    assert store.current().revision == 2


def test_gift_only_species_is_accepted(tmp_path, monkeypatch, patched_tables):
    # Porygon: no wild row, no driveable evolution (Game Corner prize only).
    # Accepted anyway: only already-satisfied is a reason to decline.
    store = store_with_active(tmp_path)
    result = store.propose(dex_species(2, species=137))
    assert result.accepted is True
    assert store.current().revision == 2


def test_wild_species_is_accepted(tmp_path, patched_tables):
    store = store_with_active(tmp_path)
    result = store.propose(dex_species(2, species=63))  # Abra: wild encounter
    assert result.accepted is True
    assert store.current().revision == 2


def test_driveable_evolution_target_is_accepted(tmp_path, patched_tables):
    store = store_with_active(tmp_path)
    result = store.propose(dex_species(2, species=64))  # Kadabra: level-up from Abra
    assert result.accepted is True
    assert store.current().revision == 2


def test_trade_evolution_target_is_accepted(tmp_path, patched_tables):
    store = store_with_active(tmp_path)
    result = store.propose(dex_species(2, species=65))  # Alakazam: trade-only
    assert result.accepted is True
    assert store.current().revision == 2


def test_gift_family_evolution_target_is_accepted(tmp_path, patched_tables):
    store = store_with_active(tmp_path)
    result = store.propose(dex_species(2, species=134))  # Vaporeon: needs gift Eevee
    assert result.accepted is True
    assert store.current().revision == 2


def test_fossil_and_static_only_species_are_accepted(
    tmp_path, monkeypatch, patched_tables
):
    # Omanyte/Aerodactyl (revive script) and Snorlax/Mewtwo (static battles) have
    # no wild row and no driveable evolution path; accepted anyway.
    for species in (138, 142, 143, 150):
        store_dir = tmp_path / str(species)
        store_dir.mkdir()
        store = store_with_active(store_dir)
        result = store.propose(dex_species(2, species=species))
        assert result.accepted is True, f"species {species} should be accepted"


def test_count_within_reachable_cap_is_accepted(tmp_path, patched_tables):
    store = store_with_active(tmp_path)
    result = store.propose(dex_count(2, count=4))
    assert result.accepted is True
    assert store.current().revision == 2


def test_count_objective_map_scoped_is_accepted(
    tmp_path, monkeypatch, patched_tables, map_resolution
):
    store = store_with_active(tmp_path)
    result = store.propose(
        {
            "objective_id": "dex151safari",
            "revision": 2,
            "kind": "dex",
            "target": {"count": 151, "map": MAP},
        }
    )
    assert result.accepted is True
    assert store.current().revision == 2
