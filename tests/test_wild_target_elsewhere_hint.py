"""An unreachable wild target names where the species IS obtainable.

Seam: ``resolve_collect_navigation`` with an objective that pins a map which has no
wild row for the species.  Live evidence: objective ``fish_seadra_route12`` —
SEADRA (117) has 21 ``super_rod`` rows in the ROM wild table and none of them is
ROUTE12, so the frame answered "not in the ROM wild table for Route 12" and left the
player with a dead end instead of a re-target.  The reason keeps failing closed (no
navigation keys), but now says where the species can be found.
"""

from types import SimpleNamespace

import pytest

from pokegent.goals.models import Objective
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation import objectives as nav_objectives
from pokegent.navigation.objectives import resolve_collect_navigation

SEADRA = 117
ROUTE12 = (3, 30)
ROUTE19 = (3, 40)
ROUTE20 = (3, 41)
PALLET = (3, 42)
CINNABAR = (3, 43)
ONE_ISLAND = (3, 44)
FOUR_ISLAND = (3, 45)

NAMES = {
    ROUTE12: "Route 12",
    ROUTE19: "Route 19",
    ROUTE20: "Route 20",
    PALLET: "Pallet Town",
    CINNABAR: "Cinnabar Island",
    ONE_ISLAND: "One Island",
    FOUR_ISLAND: "Four Island",
}


@pytest.fixture(autouse=True)
def _map_names(monkeypatch):
    monkeypatch.setattr(nav_objectives.map_names, "map_name", lambda *key: NAMES.get(tuple(key)))


def _resolve(sources, *, target=None):
    objective = Objective(objective_id="fish", revision=1, kind="collect")
    resolved = ResolvedObjective(
        objective=objective,
        target=target
        or ResolvedTarget(group=ROUTE12[0], number=ROUTE12[1], map_name="Route 12", species=SEADRA),
        probes=(),
    )
    world = SimpleNamespace(
        wild_encounter_sources=lambda species: tuple(sources),
        tables=SimpleNamespace(species_name=lambda s: "SEADRA"),
    )
    return resolve_collect_navigation(SimpleNamespace(), resolved, world)[0]


def test_unreachable_pinned_map_names_where_the_species_is_obtainable() -> None:
    resolved = _resolve(
        (
            (ROUTE20, frozenset({"super_rod"})),
            (ROUTE19, frozenset({"super_rod"})),
            (CINNABAR, frozenset({"super_rod", "land"})),
        )
    )
    assert resolved.navigation_map_keys == frozenset()
    assert resolved.navigation_target is None
    assert resolved.navigation_reason == (
        "SEADRA (117) is not in the ROM wild table for Route 12; "
        "obtainable on Cinnabar Island (land, super_rod), Route 19 (super_rod), "
        "Route 20 (super_rod)"
    )


def test_the_hint_names_at_most_four_maps_and_counts_the_rest() -> None:
    resolved = _resolve(
        (
            (ROUTE19, frozenset({"super_rod"})),
            (ROUTE20, frozenset({"super_rod"})),
            (PALLET, frozenset({"super_rod"})),
            (CINNABAR, frozenset({"super_rod"})),
            (ONE_ISLAND, frozenset({"super_rod"})),
            (FOUR_ISLAND, frozenset({"super_rod"})),
        )
    )
    reason = resolved.navigation_reason or ""
    assert reason.endswith(
        "obtainable on Cinnabar Island (super_rod), Four Island (super_rod), "
        "One Island (super_rod), Pallet Town (super_rod) and 2 more"
    )
    assert "Route 20" not in reason


def test_maps_with_only_unsupported_methods_are_not_offered() -> None:
    resolved = _resolve(((ROUTE19, frozenset({"trade"})),))
    assert resolved.navigation_reason == ("SEADRA (117) is not in the ROM wild table for Route 12")


def test_a_pinned_map_that_has_the_species_still_resolves_without_a_reason() -> None:
    resolved = _resolve(
        (
            (ROUTE12, frozenset({"super_rod"})),
            (ROUTE19, frozenset({"super_rod"})),
        ),
        target=None,
    )
    assert resolved.navigation_map_keys == frozenset({ROUTE12})
    assert resolved.navigation_reason is None
