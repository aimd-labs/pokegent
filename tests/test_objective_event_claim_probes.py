"""Issue #674: an objective that claims a story event needs an event probe, not map arrival."""

import importlib

import pytest

module = importlib.import_module("pokegent.goals.validate")

_MAPS = {"FourIsland_IcefallCave_Entrance": (1, 1), "FourIsland_IcefallCave_B1F": (1, 2),
         "Route1": (3, 1)}


@pytest.fixture(autouse=True)
def map_resolution(monkeypatch):
    monkeypatch.setattr(module, "resolve_map", lambda name: _MAPS.get(name))
    monkeypatch.setattr(module.map_names, "map_name", lambda group, number: "MAP_SYNTHETIC")


def _reach(objective_id, rationale, probes, target_map="FourIsland_IcefallCave_Entrance"):
    return {
        "objective_id": objective_id,
        "revision": 1,
        "kind": "reach",
        "target": {"map": target_map},
        "success_probes": probes,
        "rationale": rationale,
    }


ARRIVAL_ENTRANCE = [{"kind": "map_arrival", "map": "FourIsland_IcefallCave_Entrance"}]
ARRIVAL_B1F = [{"kind": "map_arrival", "map": "FourIsland_IcefallCave_B1F"}]
CLEAR = _reach("four_icefall_clear", "Clear the cave.", ARRIVAL_ENTRANCE)
SCENE = _reach("icefall_lorelei_scene", "Watch the scene in the back cave.", ARRIVAL_B1F)


@pytest.mark.parametrize("data", [CLEAR, SCENE], ids=["clear", "scene"])
def test_event_claim_with_only_map_arrival_is_rejected(data):
    result = module.validate(data)
    assert not result.ok
    reason = next(r for r in result.reasons if r.field == "success_probes")
    assert reason.code == "bad_probe"
    assert "flag, var or trainer_defeated" in reason.detail


@pytest.mark.parametrize("data", [CLEAR, SCENE], ids=["clear", "scene"])
def test_same_event_claim_with_flag_probe_validates(data):
    proven = dict(data, success_probes=[*data["success_probes"], {"kind": "flag", "flag": 0x2A0}])
    assert module.validate(proven).ok


def test_event_claim_in_rationale_with_derived_arrival_is_rejected():
    data = _reach("go_cave", "Lorelei rescue is done here.", [])
    assert not module.validate(data).ok


@pytest.mark.parametrize(
    "data",
    [
        _reach("reach_route1", "Walk to Route 1.", [{"kind": "map_arrival", "map": "Route1"}],
               target_map="Route1"),
        _reach("reach_route1", "Walk to Route 1.", [], target_map="Route1"),
    ],
    ids=["explicit_arrival", "derived_arrival"],
)
def test_plain_travel_objective_still_validates(data):
    assert module.validate(data).ok


def test_verified_rationale_without_event_probe_is_rejected():
    data = _reach("reach_b1f", "Verified game state: ready for B1F.", ARRIVAL_B1F)
    result = module.validate(data)
    assert not result.ok
    assert any(r.code == "bad_probe" and r.field == "rationale" for r in result.reasons)


def test_verified_rationale_with_trainer_probe_validates():
    data = _reach(
        "reach_b1f",
        "Verified game state: ready for B1F.",
        [*ARRIVAL_B1F, {"kind": "trainer_defeated", "trainer_id": 12}],
    )
    assert module.validate(data).ok


def test_any_of_counts_as_proof_only_when_every_child_is_an_event_probe():
    mixed = {"kind": "any_of", "children": [*ARRIVAL_B1F, {"kind": "flag", "flag": 0x2A0}]}
    assert not module.validate(_reach("icefall_scene", "Scene.", [mixed])).ok
    flags = {"kind": "any_of", "children": [{"kind": "flag", "flag": 0x2A0},
                                            {"kind": "var", "var": 0x4050, "value": 2}]}
    assert module.validate(_reach("icefall_scene", "Scene.", [flags])).ok
