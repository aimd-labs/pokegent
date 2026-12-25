"""Regression tests for issue #904: species-level dex objectives the engine can never reach.

The dex planner keeps proposing species that only exist behind a scripted
gift/prize/trade path (Porygon - Game Corner prize, Eevee - Celadon gift,
Hitmonlee/Hitmonchan - Dojo gift, fossils, trade evolutions) and the store used
to accept them.  The player then walks every shop and gift NPC searching for a
path that does not exist, and the objective can never advance.

Expected behaviour: at admission, a dex objective that names a concrete species
is rejected with ``dex_species_unobtainable`` when that species is neither in the
ROM wild table nor a (transitive) driveable evolution (level-up/stone/friendship)
of a wild species.  Trade evolutions are not driveable (the engine cannot trade).
Everything else keeps historical behaviour; the check fails open whenever the
wild table or the evolution table is unavailable.
"""

import importlib

import pytest
from test_objective_already_satisfied import MAP, store_with_active

from pokegent.games.gen3.firered.rom.rom_tables import EvolutionData
from pokegent.games.gen3.firered.rom.wild import Encounter


@pytest.fixture()
def map_resolution(monkeypatch):
    validate_module = importlib.import_module("pokegent.goals.validate")
    monkeypatch.setattr(
        validate_module, "resolve_map", lambda name: None if name == "Nowhere" else (3, 7)
    )
    monkeypatch.setattr(
        validate_module.map_names, "map_name", lambda group, number: "MAP_PEWTER_CITY"
    )


def dex_species(revision, species, objective_id=None):
    return {
        "objective_id": objective_id or f"dex{revision}",
        "revision": revision,
        "kind": "dex",
        "target": {"species": species},
    }


def dex_count(revision, count, objective_id=None):
    return {
        "objective_id": objective_id or f"dex{revision}",
        "revision": revision,
        "kind": "dex",
        "target": {"count": count},
    }


def patch_wild_table(monkeypatch, rows):
    wild = importlib.import_module("pokegent.games.gen3.firered.rom.wild")
    monkeypatch.setattr(wild, "load_wild_table", lambda path=None: tuple(rows))


def patch_evolution_table(monkeypatch, rows_by_species):
    rom_tables = importlib.import_module("pokegent.games.gen3.firered.rom.rom_tables")
    monkeypatch.setattr(
        rom_tables,
        "load_evolution_table",
        lambda path=None: tuple(tuple(rows_by_species.get(i, ())) for i in range(151)),
    )


# A realistic fragment of the FRLG acquisition graph.
WILD = (
    Encounter(map=MAP, method="land", species=16, probability=0.5, min_level=3, max_level=5),
    Encounter(map=MAP, method="land", species=19, probability=0.5, min_level=3, max_level=5),
    Encounter(map=MAP, method="land", species=63, probability=0.5, min_level=5, max_level=7),
)
EVOLUTIONS = {
    # Abra -> Kadabra (level 16): driveable.
    63: (EvolutionData(method=4, parameter=16, target_species=64),),
    # Kadabra -> Alakazam (trade): NOT driveable -> Alakazam unobtainable.
    64: (EvolutionData(method=5, parameter=0, target_species=65),),
    # Eevee has no wild row here; its evolution targets stay unobtainable.
    133: (
        EvolutionData(method=7, parameter=95, target_species=136),
        EvolutionData(method=7, parameter=96, target_species=135),
        EvolutionData(method=7, parameter=97, target_species=134),
    ),
}


@pytest.fixture()
def reachable_tables(monkeypatch):
    patch_wild_table(monkeypatch, WILD)
    patch_evolution_table(monkeypatch, EVOLUTIONS)


def test_gift_only_species_is_rejected(tmp_path, monkeypatch, reachable_tables):
    # Porygon: no wild row, no driveable evolution into it (Game Corner prize only).
    patch_wild_table(monkeypatch, WILD)
    patch_evolution_table(monkeypatch, EVOLUTIONS)
    store = store_with_active(tmp_path)

    result = store.propose(dex_species(2, species=137))

    assert result.accepted is False
    assert [reason.code for reason in result.reasons] == ["dex_species_unobtainable"]
    assert store.current().objective_id == "hold1"
    assert store.revision() == 1


def test_wild_species_is_accepted(tmp_path, reachable_tables):
    store = store_with_active(tmp_path)

    result = store.propose(dex_species(2, species=63))  # Abra: wild encounter

    assert result.accepted is True
    assert store.current().revision == 2


def test_driveable_evolution_target_is_accepted(tmp_path, reachable_tables):
    store = store_with_active(tmp_path)

    result = store.propose(dex_species(2, species=64))  # Kadabra: level-up from Abra

    assert result.accepted is True
    assert store.current().revision == 2


def test_trade_evolution_target_is_rejected(tmp_path, reachable_tables):
    store = store_with_active(tmp_path)

    result = store.propose(dex_species(2, species=65))  # Alakazam: trade-only

    assert result.accepted is False
    assert [reason.code for reason in result.reasons] == ["dex_species_unobtainable"]
    assert store.current().objective_id == "hold1"


def test_gift_family_evolution_target_is_rejected(tmp_path, reachable_tables):
    store = store_with_active(tmp_path)

    result = store.propose(dex_species(2, species=134))  # Vaporeon: needs gift Eevee

    assert result.accepted is False
    assert [reason.code for reason in result.reasons] == ["dex_species_unobtainable"]


def test_fossil_and_static_only_species_are_rejected(tmp_path, monkeypatch, reachable_tables):
    # Omanyte/Aerodactyl (revive script) and Snorlax/Mewtwo (static battles) have no
    # wild row and no driveable evolution path.
    patch_wild_table(monkeypatch, WILD)
    patch_evolution_table(monkeypatch, EVOLUTIONS)
    for species in (138, 142, 143, 150):
        store_dir = tmp_path / str(species)
        store_dir.mkdir()
        store = store_with_active(store_dir)
        result = store.propose(dex_species(2, species=species))
        assert result.accepted is False, f"species {species} should be rejected"
        assert [reason.code for reason in result.reasons] == ["dex_species_unobtainable"]


def test_missing_evolution_table_keeps_historical_acceptance(tmp_path, monkeypatch):
    # No ROM evolution table locally: fail open, exactly like the map rule.
    patch_wild_table(monkeypatch, WILD)
    rom_tables = importlib.import_module("pokegent.games.gen3.firered.rom.rom_tables")

    def _fail(*args, **kwargs):
        raise RuntimeError("no ROM data cache")

    monkeypatch.setattr(rom_tables, "load_evolution_table", _fail)
    store = store_with_active(tmp_path)

    result = store.propose(dex_species(2, species=137))

    assert result.accepted is True
    assert store.current().revision == 2


def test_count_objective_over_reachable_cap_is_rejected(tmp_path, monkeypatch, reachable_tables):
    # The fixture graph reaches 4 species (wild 16/19/63 + level-up 64).
    # A "catch every Kanto species" total like 151 can never finish.
    patch_wild_table(monkeypatch, WILD)
    patch_evolution_table(monkeypatch, EVOLUTIONS)
    store = store_with_active(tmp_path)

    result = store.propose(dex_count(2, count=151))

    assert result.accepted is False
    assert [reason.code for reason in result.reasons] == ["dex_count_beyond_reachable"]
    assert store.current().objective_id == "hold1"
    assert store.revision() == 1


def test_count_objective_within_reachable_cap_is_accepted(tmp_path, reachable_tables):
    store = store_with_active(tmp_path)

    result = store.propose(dex_count(2, count=4))

    assert result.accepted is True
    assert store.current().revision == 2


def test_count_objective_map_scoped_over_cap_is_rejected(
    tmp_path, monkeypatch, reachable_tables, map_resolution
):
    patch_wild_table(monkeypatch, WILD)
    patch_evolution_table(monkeypatch, EVOLUTIONS)
    store = store_with_active(tmp_path)

    result = store.propose(
        {
            "objective_id": "dex151safari",
            "revision": 2,
            "kind": "dex",
            "target": {"count": 151, "map": MAP},
        }
    )

    assert result.accepted is False
    assert [reason.code for reason in result.reasons] == ["dex_count_beyond_reachable"]
    assert store.revision() == 1


def test_count_objective_missing_evolution_table_keeps_historical_acceptance(
    tmp_path, monkeypatch
):
    # No ROM evolution table locally: fail open for counts too.
    patch_wild_table(monkeypatch, WILD)
    rom_tables = importlib.import_module("pokegent.games.gen3.firered.rom.rom_tables")

    def _fail(*args, **kwargs):
        raise RuntimeError("no ROM data cache")

    monkeypatch.setattr(rom_tables, "load_evolution_table", _fail)
    store = store_with_active(tmp_path)

    result = store.propose(dex_count(2, count=151))

    assert result.accepted is True
    assert store.current().revision == 2
