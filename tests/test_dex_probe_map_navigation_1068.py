"""Issue #1068: a map-less objective with a map_arrival probe routes to the probe map.

Live-1226 on Route 9 (1 Jan 17:17Z): the objective was a count-only dex goal with
``success_probes: [{kind: map_arrival, map: Route2}]``.  Nothing resolved a navigation
target, so the field builder emitted no ``tile:`` route at all and the Player only ever
saw ``edge:E`` back to Route 10.
"""

from dataclasses import replace
from types import SimpleNamespace

from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation import objectives
from pokegent.navigation.objectives import resolve_collect_navigation


def _world() -> SimpleNamespace:
    return SimpleNamespace(
        wild_encounter_sources=lambda species: (),
        tables=SimpleNamespace(species_name=lambda s: "SPECIES"),
        pokemon_gift_sources=lambda snapshot, species: (),
    )


def _resolved(**extra) -> ResolvedObjective:
    objective = Objective(
        objective_id="dex_goal",
        revision=2,
        kind="dex",
        target={"count": 60},
        success_probes=[{"kind": "map_arrival", "map": "Route2"}],
    )
    return ResolvedObjective(objective=objective, target=ResolvedTarget(**extra), probes=())


def _snapshot(group: int, number: int) -> SimpleNamespace:
    identity = SimpleNamespace(group=group, number=number, name="Route 9")
    return SimpleNamespace(map=SimpleNamespace(identity=identity))


def _maps(monkeypatch):
    monkeypatch.setattr(objectives, "resolve_map", lambda name: {"Route2": (3, 2)}.get(name))
    monkeypatch.setattr(objectives.map_names, "map_name", lambda g, n: "Route 2")


def test_dex_count_objective_routes_to_the_map_arrival_probe_map(monkeypatch):
    _maps(monkeypatch)
    resolved, _ = resolve_collect_navigation(_snapshot(3, 27), _resolved(), _world())

    assert resolved.navigation_target is not None
    assert resolved.navigation_target.map_key == (3, 2)
    assert resolved.navigation_target.map_name == "Route 2"
    assert resolved.navigation_reason is None


def test_probe_map_that_is_the_current_map_does_not_route(monkeypatch):
    _maps(monkeypatch)
    resolved, _ = resolve_collect_navigation(_snapshot(3, 2), _resolved(), _world())

    assert resolved.navigation_target is None


def test_objective_with_its_own_map_target_is_untouched(monkeypatch):
    _maps(monkeypatch)
    resolved = _resolved()
    objective = Objective(
        objective_id="reach_route2", revision=2, kind="reach", target=Target(map="Route2")
    )
    resolved = replace(resolved, objective=objective)

    out, _ = resolve_collect_navigation(_snapshot(3, 27), resolved, _world())

    assert out.navigation_target is None
