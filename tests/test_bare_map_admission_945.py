"""RED (reopened #945): a bare family name must survive admission, reload and serving.

#956 taught ``prefer_standing_floor`` to choose the floor the player stands on, but
``_spelled`` canonicalised ``"Victory Road"`` to ``VictoryRoad_1F`` BEFORE the parsed
objective existed, so the helper never saw a bare name in any objective that came
through admission (only tests that built ``ResolvedObjective`` by hand exercised it).

And a reach objective whose map is a bare family name derived a single ``map_arrival``
probe on the FIRST floor, so standing on Victory Road 2F - where the adapter now routes
- could never complete the goal.

These tests run the real admission path (validate) against a synthetic map index, then
the JSON round trip (reload) and the open-frame builder (served frame).
"""

import importlib
import json
from types import SimpleNamespace

import pytest
from test_open_training_run import runs
from test_train_standing_floor_945 import _room_as_vr_2f

from pokegent.goals.tracker import evaluate_probe
from pokegent.goals.validate import validate

VR_1F, VR_2F, VR_3F = (1, 39), (1, 40), (1, 41)
ROUTE_1, ROUTE_10 = (1, 3), (1, 58)
NAMES = {
    VR_1F: "VictoryRoad_1F",
    VR_2F: "VictoryRoad_2F",
    VR_3F: "VictoryRoad_3F",
    ROUTE_1: "Route_1",
    ROUTE_10: "Route_10",
}


@pytest.fixture()
def vr_index(monkeypatch):
    """A synthetic map index: the real one is local data CI does not ship."""
    module = importlib.import_module("pokegent.goals.validate")
    index = {
        "victoryroad1f": VR_1F,
        "victoryroad2f": VR_2F,
        "victoryroad3f": VR_3F,
        "route1": ROUTE_1,
        "route10": ROUTE_10,
    }
    monkeypatch.setattr(module, "_name_index", lambda: index)
    monkeypatch.setattr(module, "_labels", lambda: {})
    monkeypatch.setattr(module.map_names, "map_name", lambda g, n: NAMES.get((g, n)))
    module._family_floors.cache_clear()
    yield module
    module._family_floors.cache_clear()


def _train(raw: str):
    return validate(
        {"kind": "train", "objective_id": "train_vr", "revision": 1,
         "target": {"map": raw, "level": 60}}
    )


def _reach(raw: str):
    return validate(
        {"kind": "reach", "objective_id": "reach_vr", "revision": 1, "target": {"map": raw}}
    )


# -- the rule -----------------------------------------------------------------------------------


def test_family_floors_lists_every_floor_of_a_bare_name(vr_index):
    assert set(vr_index._family_floors("Victory Road")) == {VR_1F, VR_2F, VR_3F}
    assert vr_index.bare_family_name("Victory Road") is True


@pytest.mark.parametrize("raw", [
    "VictoryRoad", "victory_road", "MAP_VICTORY_ROAD", "victory-road",
])
def test_every_spelling_the_resolver_accepts_is_the_same_place(vr_index, raw):
    verdict = _reach(raw)
    assert verdict.ok, verdict.as_dicts()
    assert verdict.objective.target.map == raw
    assert len(verdict.resolved.probes[0].children) == 3
    assert vr_index.prefer_standing_floor(raw, VR_2F, "VictoryRoad_2F") == VR_2F
    assert vr_index.prefer_standing_floor("route1", ROUTE_10, "Route_10") is None


def test_a_single_map_and_an_explicit_floor_are_not_a_bare_family(vr_index):
    assert vr_index._family_floors("Route 1") == ()
    assert vr_index.bare_family_name("Route 1") is False
    assert vr_index.bare_family_name("Victory Road 2F") is False
    assert vr_index.bare_family_name("Nowhere") is False


def test_missing_map_index_fails_open(monkeypatch):
    module = importlib.import_module("pokegent.goals.validate")

    def boom():
        raise RuntimeError("no index")

    monkeypatch.setattr(module, "_name_index", boom)
    module._family_floors.cache_clear()
    assert module.bare_family_name("Victory Road") is False
    module._family_floors.cache_clear()


# -- admission ----------------------------------------------------------------------------------


def test_admission_keeps_the_bare_family_name_as_written(vr_index):
    verdict = _train("Victory Road")
    assert verdict.ok, verdict.as_dicts()
    assert verdict.objective.target.map == "Victory Road"
    # The stateless resolution is still the first floor: the choice of floor needs the player.
    assert verdict.resolved.target.map_key == VR_1F


def test_admission_still_canonicalises_explicit_floors_and_numeric_names(vr_index):
    assert _train("Victory Road 2F").objective.target.map == "VictoryRoad_2F"
    assert _train("1:40").objective.target.map == "VictoryRoad_2F"
    assert _train("Route 1").objective.target.map == "Route_1"


def test_admission_keeps_the_bare_name_across_a_reload(vr_index):
    first = _train("Victory Road")
    stored = json.loads(json.dumps(first.objective.model_dump(mode="json")))
    reloaded = validate(stored)
    assert reloaded.ok, reloaded.as_dicts()
    assert reloaded.objective.target.map == "Victory Road"
    assert reloaded.resolved.target.map_key == VR_1F
    assert reloaded.resolved.objective.target.map == "Victory Road"


# -- completion ---------------------------------------------------------------------------------


def test_a_bare_reach_is_complete_on_any_floor_of_its_family(vr_index):
    verdict = _reach("Victory Road")
    assert verdict.ok, verdict.as_dicts()
    [probe] = verdict.resolved.probes
    assert probe.kind == "any_of"
    assert sorted(child.map_key for child in probe.children) == [VR_1F, VR_2F, VR_3F]
    assert all(child.derived and child.kind == "map_arrival" for child in probe.children)

    def standing(group, number):
        return SimpleNamespace(
            usable=True, player=SimpleNamespace(map_group=group, map_num=number)
        )

    assert evaluate_probe(probe, standing(*VR_2F)) is True
    assert evaluate_probe(probe, standing(*VR_1F)) is True
    assert evaluate_probe(probe, standing(*ROUTE_1)) is False


def test_an_explicit_floor_reach_keeps_its_single_probe(vr_index):
    verdict = _reach("Victory Road 2F")
    assert verdict.ok, verdict.as_dicts()
    [probe] = verdict.resolved.probes
    assert probe.kind == "map_arrival" and probe.map_key == VR_2F


# -- the served frame ---------------------------------------------------------------------------


def test_admitted_bare_name_serves_the_run_on_the_standing_floor(vr_index):
    from test_no_objective_local_movement import _context

    from pokegent.actions.field.builder import FieldBuilder

    verdict = _train("Victory Road")
    assert verdict.ok, verdict.as_dicts()
    goal = verdict.resolved
    builder = FieldBuilder(
        field_menu=False, open_field=True, objectives=lambda _goal: goal,
        navigation=SimpleNamespace(graph=None, guide=None),
    )
    builder.route.plan = lambda *_args: None
    draft = builder.build(_context(_room_as_vr_2f(), goal_id="train_vr"))
    route = draft.context.get("route") or {}
    options = {option.id: option for option in draft.options}

    [run] = runs(options)
    assert route["option"] == run


def test_admitted_explicit_other_floor_still_offers_no_run(vr_index):
    from test_no_objective_local_movement import _context

    from pokegent.actions.field.builder import FieldBuilder

    verdict = _train("Victory Road 1F")
    assert verdict.ok, verdict.as_dicts()
    goal = verdict.resolved
    builder = FieldBuilder(
        field_menu=False, open_field=True, objectives=lambda _goal: goal,
        navigation=SimpleNamespace(graph=None, guide=None),
    )
    builder.route.plan = lambda *_args: None
    draft = builder.build(_context(_room_as_vr_2f(), goal_id="train_vr"))
    route = draft.context.get("route") or {}
    options = {option.id: option for option in draft.options}

    assert runs(options) == [] and "option" not in route
