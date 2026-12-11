"""Regression tests for issue #674: event claims need a flag probe, not map arrival.

A ``reach`` objective whose ``objective_id`` or ``rationale`` claims a story event outcome
(``clear``, ``scene``, ``defeat``, ``beat``, ``rescue``, ``done``) must not be satisfied by
``map_arrival`` alone (including the probe a bare ``reach`` target derives). The same is true
when the rationale asserts "verified" game state without a probe (flag, var or trainer) that
proves it. Plain travel objectives keep validating.

Synthetic only: invented map resolution and data, no ROM, saves or network.
"""

import importlib

import pytest

from pokegent.goals.validate import validate

MAP = "PewterCity"


@pytest.fixture(autouse=True)
def map_resolution(monkeypatch):
    """Every map name resolves to one synthetic key; the index itself is not consulted."""
    module = importlib.import_module("pokegent.goals.validate")
    monkeypatch.setattr(module, "resolve_map", lambda name: (3, 7))
    monkeypatch.setattr(module.map_names, "map_name", lambda group, number: "MAP_PEWTER_CITY")


def reach_event(objective_id, *, rationale="", probes=None):
    return {
        "objective_id": objective_id,
        "revision": 1,
        "kind": "reach",
        "target": {"map": MAP},
        "success_probes": probes
        if probes is not None
        else [{"kind": "map_arrival", "map": MAP}],
        "rationale": rationale,
    }


def reasons_of(verdict):
    return [(r.code, r.field) for r in verdict.reasons]


# -- the two live-run objectives from #674 are rejected ------------------------------------------


def test_icefall_clear_with_map_arrival_only_is_rejected():
    verdict = validate(reach_event("four_icefall_clear", rationale="Clear Icefall Cave."))
    assert not verdict.ok
    assert ("bad_probe", "success_probes") in reasons_of(verdict)
    assert any("flag" in r.detail for r in verdict.reasons)


def test_icefall_scene_with_verified_rationale_is_rejected():
    verdict = validate(
        reach_event(
            "icefall_lorelei_scene",
            rationale="Verified game state: the scene is DONE.",
        )
    )
    assert not verdict.ok
    assert ("bad_probe", "success_probes") in reasons_of(verdict)
    assert ("bad_probe", "rationale") in reasons_of(verdict)


# -- the same objectives with a state probe validate ---------------------------------------------


@pytest.mark.parametrize(
    "probe",
    [
        {"kind": "flag", "flag": 7},
        {"kind": "var", "var": 0x4000, "value": 1},
        {"kind": "var_at_least", "var": 0x4000, "value": 1},
        {"kind": "trainer_defeated", "trainer_id": 1},
    ],
)
def test_event_claim_with_flag_var_or_trainer_probe_validates(probe):
    verdict = validate(
        reach_event("four_icefall_clear", rationale="Clear Icefall Cave.", probes=[probe])
    )
    assert verdict.ok, verdict.reasons


def test_verified_rationale_with_flag_probe_validates():
    verdict = validate(
        reach_event(
            "icefall_lorelei_scene",
            rationale="Verified game state: the scene is DONE.",
            probes=[{"kind": "flag", "flag": 7}],
        )
    )
    assert verdict.ok, verdict.reasons


# -- plain travel and derived probes are untouched ------------------------------------------------


@pytest.mark.parametrize("objective_id", ["reach_icefall_1f", "enter_dotted_hole"])
def test_plain_travel_reach_still_validates(objective_id):
    verdict = validate(reach_event(objective_id))
    assert verdict.ok, verdict.reasons


def test_bare_reach_derived_arrival_is_not_an_event_proof():
    # No explicit probes: the target derives map arrival, which cannot prove an event either.
    verdict = validate(
        {
            "objective_id": "icefall_cave_cleared",
            "revision": 1,
            "kind": "reach",
            "target": {"map": MAP},
            "rationale": "The cave is cleared after this scene.",
        }
    )
    assert not verdict.ok
    assert ("bad_probe", "success_probes") in reasons_of(verdict)


# -- rule 2: "verified" without any probe is rejected even without an event claim ----------------


def test_verified_rationale_without_probe_is_rejected():
    verdict = validate(
        {
            "objective_id": "reach_icefall_1f",
            "revision": 1,
            "kind": "reach",
            "target": {"map": MAP},
            "success_probes": [{"kind": "map_arrival", "map": MAP}],
            "rationale": "Verified game state: the warp on 1F leads onward.",
        }
    )
    assert not verdict.ok
    assert ("bad_probe", "rationale") in reasons_of(verdict)


def test_rationale_without_claims_is_never_blocked():
    verdict = validate(
        reach_event("reach_icefall_1f", rationale="Walk to the cave entrance on foot.")
    )
    assert verdict.ok, verdict.reasons
