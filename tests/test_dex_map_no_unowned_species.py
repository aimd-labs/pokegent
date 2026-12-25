"""Regression tests for issue #902: dex-count objectives on fully-owned maps.

The dex planner proposes objectives like ``dex_route_11`` (kind=dex, target
``{"count": 151, "map": "Route 11"}``) and the store used to accept them even
when every wild species on that map is already in the pokedex. The objective can
then never advance and the player grinds already-seen grass (the night-long
Route 11 loop before this issue).

Expected behaviour: at admission, a dex objective that carries a ``count`` and
names a concrete map is rejected with ``dex_map_no_unowned_species`` when the
ROM wild table for that map has zero species the snapshot does not already own.
Everything else keeps historical behaviour; the check fails open whenever the
snapshot or the wild table is unavailable.

These tests drive the real ``ObjectiveStore.propose`` path with a synthetic wild
table (monkeypatched) and the shared already-satisfied snapshot helpers.
"""

import importlib

import pytest
from test_objective_already_satisfied import (
    MAP,
    MAP_KEY,
    snapshot,
    store_with_active,
)

from pokegent.games.gen3.firered.rom.wild import Encounter


def dex_count(revision, *, count, target_map=MAP, objective_id=None):
    return {
        "objective_id": objective_id or f"dex{revision}",
        "revision": revision,
        "kind": "dex",
        "target": {"count": count, "map": target_map},
    }


ROUTE_KEY = (4, 4)


@pytest.fixture(autouse=True)
def map_resolution(monkeypatch):
    module = importlib.import_module("pokegent.goals.validate")
    monkeypatch.setattr(
        module,
        "resolve_map",
        lambda name: None if name == "Nowhere" else (ROUTE_KEY if name == "Route11" else MAP_KEY),
    )
    monkeypatch.setattr(module.map_names, "map_name", lambda group, number: "MAP_PEWTER_CITY")


def patch_wild_table(monkeypatch, rows):
    wild = importlib.import_module("pokegent.games.gen3.firered.rom.wild")
    monkeypatch.setattr(wild, "load_wild_table", lambda path=None: tuple(rows))


@pytest.fixture()
def unowned_elsewhere_table():
    """MAP_KEY carries only already-owned species; an unowned species lives elsewhere."""
    return [
        Encounter(map=MAP, method="land", species=16, probability=0.5, min_level=3, max_level=5),
        Encounter(map=MAP, method="land", species=19, probability=0.5, min_level=3, max_level=5),
        Encounter(
            map="Route11", method="land", species=25, probability=1.0,
            min_level=14, max_level=17,
        ),
    ]


def test_dex_count_on_fully_owned_map_is_rejected(
    tmp_path, monkeypatch, unowned_elsewhere_table
):
    store = store_with_active(tmp_path)
    store.bind_snapshot(lambda: snapshot(owned=(16, 19)))
    patch_wild_table(monkeypatch, unowned_elsewhere_table)

    result = store.propose(dex_count(2, count=151))

    assert result.accepted is False
    assert [reason.code for reason in result.reasons] == ["dex_map_no_unowned_species"]
    assert store.current().objective_id == "hold1"
    assert store.revision() == 1


def test_dex_count_on_map_with_unowned_species_is_accepted(
    tmp_path, monkeypatch, unowned_elsewhere_table
):
    # The target map itself still has an unowned wild species: keep accepting.
    store = store_with_active(tmp_path)
    store.bind_snapshot(lambda: snapshot(owned=(16,)))
    patch_wild_table(monkeypatch, unowned_elsewhere_table)

    result = store.propose(dex_count(2, count=151))

    assert result.accepted is True
    assert store.current().revision == 2


def test_dex_count_without_map_keeps_historical_acceptance(
    tmp_path, monkeypatch, unowned_elsewhere_table
):
    # No concrete map: the planner may pick any map later; never reject on this rule.
    store = store_with_active(tmp_path)
    store.bind_snapshot(lambda: snapshot(owned=(16, 19)))
    patch_wild_table(monkeypatch, unowned_elsewhere_table)

    result = store.propose(dex_count(2, count=151, target_map=None))

    assert result.accepted is True
    assert store.current().revision == 2


def test_dex_count_with_unreadable_or_missing_snapshot_stays_accepted(
    tmp_path, monkeypatch, unowned_elsewhere_table
):
    # Optional admission fact: without usable RAM the check fails open.
    unreadable = store_with_active(tmp_path)
    unreadable.bind_snapshot(lambda: snapshot(usable=False))
    patch_wild_table(monkeypatch, unowned_elsewhere_table)
    assert unreadable.propose(dex_count(2, count=151)).accepted is True

    unknown_dir = tmp_path / "unknown"
    unknown_dir.mkdir(parents=True, exist_ok=True)
    unknown = store_with_active(unknown_dir)
    unknown.bind_snapshot(lambda: None)
    patch_wild_table(monkeypatch, unowned_elsewhere_table)
    assert unknown.propose(dex_count(2, count=151)).accepted is True


def test_dex_species_objective_is_not_affected(tmp_path, monkeypatch, unowned_elsewhere_table):
    # Species-only objectives (no count) are governed by the already-satisfied
    # rule, not by the wild-table rule.  Species 25 (Pikachu) is in the patched
    # wild table on Route11, so it is also obtainable and thus accepted.
    from test_objective_already_satisfied import dex as make_dex

    store = store_with_active(tmp_path)
    store.bind_snapshot(lambda: snapshot(owned=(16,)))
    patch_wild_table(monkeypatch, unowned_elsewhere_table)

    result = store.propose(make_dex(2, species=25))

    assert result.accepted is True
    assert store.current().revision == 2
