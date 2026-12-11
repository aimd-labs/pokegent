"""Regression controls for issue #674: event completion is a typed predicate.

A ``reach`` objective that claims an event outcome must use an explicit ``event`` probe with
event-specific saved-state proof. ``map_arrival`` never proves a scene, defeat or clear, and an
``any_of`` only proves the event when *every* successful child carries the event predicate.
Bare flags, vars and badges do not become event proof through an id or rationale.

Synthetic only: invented map resolution and RAM snapshots, no ROM, saves or network.
"""

import importlib

import pytest

from pokegent.games.gen3.firered.reader.schemas import (
    FlagSet,
    Health,
    Player,
    StateSnapshot,
    VarTable,
)
from pokegent.goals.models import Objective
from pokegent.goals.tracker import evaluate_probe
from pokegent.goals.validate import (
    ResolvedProbe,
    _check_event_claims,
    validate,
)

MAP = "PewterCity"


@pytest.fixture(autouse=True)
def map_resolution(monkeypatch):
    """Every map name resolves to one synthetic key; the index itself is not consulted."""
    module = importlib.import_module("pokegent.goals.validate")
    monkeypatch.setattr(module, "resolve_map", lambda name: (3, 7))
    monkeypatch.setattr(module.map_names, "map_name", lambda group, number: "MAP_PEWTER_CITY")


def arrival():
    return {"kind": "map_arrival", "map": MAP}


def event(event_id="four_icefall_clear", proof=None):
    return {
        "kind": "event",
        "event": event_id,
        "proof": proof if proof is not None else {"kind": "flag", "flag": 7},
    }


def either(*children):
    return {"kind": "any_of", "children": list(children)}


def reach_event(objective_id, *, rationale="", probes=None):
    return {
        "objective_id": objective_id,
        "revision": 1,
        "kind": "reach",
        "target": {"map": MAP},
        "success_probes": probes if probes is not None else [arrival()],
        "rationale": rationale,
    }


def snapshot(*, flag=False):
    """A usable frame on the resolved target map, with one invented event flag."""
    return StateSnapshot.create(
        rom_profile="synthetic",
        snapshot_seq=1,
        emulator_frame=0,
        player=Player(
            name="Test",
            gender="male",
            tid=0,
            sid=0,
            map_group=3,
            map_num=7,
            map_layout_id=0,
            x=0,
            y=0,
            money=0,
            coins=0,
        ),
        health=Health(valid=True, read_errors=()),
        flags=FlagSet(set_ids=(7,) if flag else ()),
        vars=VarTable(),
    )


def reasons_of(verdict):
    return [(r.code, r.field) for r in verdict.reasons]


# -- the live-run objectives from #674 still cannot complete on arrival ---------------------------


def test_icefall_clear_with_map_arrival_only_is_rejected():
    verdict = validate(reach_event("four_icefall_clear", rationale="Clear Icefall Cave."))
    assert not verdict.ok
    assert ("bad_probe", "success_probes") in reasons_of(verdict)
    assert any("event probe" in r.detail for r in verdict.reasons)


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


# -- event proof is typed and event-specific -----------------------------------------------------


@pytest.mark.parametrize(
    "proof",
    [
        {"kind": "flag", "flag": 7},
        {"kind": "var", "var": 0x4000, "value": 1},
        {"kind": "var_at_least", "var": 0x4000, "value": 1},
        {"kind": "badge", "badge": 1},
        {"kind": "trainer_defeated", "trainer_id": 1},
        {"kind": "game_clear"},
    ],
)
def test_event_claim_with_typed_event_proof_validates(proof):
    verdict = validate(
        reach_event(
            "four_icefall_clear",
            rationale="Clear Icefall Cave.",
            probes=[event(proof=proof)],
        )
    )
    assert verdict.ok, verdict.reasons


def test_event_probe_rejects_map_arrival_as_proof():
    verdict = validate(
        reach_event("four_icefall_clear", probes=[event(proof=arrival())])
    )
    assert not verdict.ok
    assert any(reason.code == "schema_invalid" for reason in verdict.reasons)


@pytest.mark.parametrize(
    "unrelated",
    [{"kind": "flag", "flag": 7}, {"kind": "badge", "badge": 1}],
)
def test_unrelated_already_set_state_leaf_is_not_event_proof(unrelated):
    # The snapshot can have this flag/badge set; it still says nothing about the named event.
    verdict = validate(reach_event("four_icefall_clear", probes=[unrelated]))
    assert not verdict.ok
    assert ("bad_probe", "success_probes") in reasons_of(verdict)


# -- every successful alternative must entail the event -------------------------------------------


def test_mixed_any_of_with_one_event_branch_is_rejected():
    probes = [either(arrival(), event())]
    verdict = validate(reach_event("four_icefall_clear", probes=probes))
    assert not verdict.ok
    assert ("bad_probe", "success_probes") in reasons_of(verdict)
    assert any("every successful alternative" in r.detail for r in verdict.reasons)


def test_any_of_with_event_proof_in_every_branch_validates():
    probes = [
        either(
            event(proof={"kind": "flag", "flag": 7}),
            event(proof={"kind": "var", "var": 0x4000, "value": 1}),
        )
    ]
    verdict = validate(reach_event("four_icefall_clear", probes=probes))
    assert verdict.ok, verdict.reasons


def test_any_of_branches_proving_different_events_is_rejected():
    # Every branch needs an event proof, but the claim must also be the same event. Otherwise
    # success means "one of two events", so neither named event is entailed.
    probes = [
        either(
            event("four_icefall_clear", {"kind": "flag", "flag": 7}),
            event("defeat_lorelei", {"kind": "flag", "flag": 8}),
        )
    ]
    verdict = validate(reach_event("four_icefall_clear", probes=probes))
    assert not verdict.ok
    assert ("bad_probe", "success_probes") in reasons_of(verdict)


def test_top_level_event_guards_a_mixed_any_of_by_conjunction():
    # ``success_probes`` is a conjunction, so the event fact is still required on arrival.
    probes = [event(), either(arrival(), {"kind": "flag", "flag": 8})]
    verdict = validate(reach_event("four_icefall_clear", probes=probes))
    assert verdict.ok, verdict.reasons


def test_nested_any_of_event_check_recurses_even_though_schema_rejects_nesting():
    # Nested groups are schema-invalid today. Keep the structural check recursive as defense in
    # depth: an inner alternative without the event must not make the outer group prove it.
    objective = Objective.model_validate(reach_event("four_icefall_clear"))
    resolved = (
        ResolvedProbe(
            "any_of",
            children=(
                ResolvedProbe(
                    "event",
                    event="four_icefall_clear",
                    children=(ResolvedProbe("flag", flag=7),),
                ),
                ResolvedProbe(
                    "any_of",
                    children=(ResolvedProbe("map_arrival", map_key=(3, 7)),),
                ),
            ),
        ),
    )
    reasons = _check_event_claims(objective, resolved)
    assert [(reason.code, reason.field) for reason in reasons] == [
        ("bad_probe", "success_probes")
    ]


# -- positive control: real event proof changes only with its own RAM fact ------------------------


def test_genuine_event_proof_is_false_until_the_event_flag_changes():
    resolved = validate(reach_event("four_icefall_clear", probes=[event()])).resolved
    assert resolved is not None
    probe = resolved.probes[0]
    # Arrival is already true in both frames; the event result comes only from its proof.
    assert evaluate_probe(probe, snapshot(flag=False)) is False
    assert evaluate_probe(probe, snapshot(flag=True)) is True
    assert "event four_icefall_clear" in probe.label()


# -- plain travel and derived probes are untouched ------------------------------------------------


@pytest.mark.parametrize("objective_id", ["reach_icefall_1f", "enter_dotted_hole"])
def test_plain_travel_reach_still_validates(objective_id):
    verdict = validate(reach_event(objective_id))
    assert verdict.ok, verdict.reasons


def test_ordinary_travel_with_event_related_rationale_still_validates():
    # Rationale is prose, not completion evidence. Saying a future clear/defeat is not a claim
    # that either happened, so it must not force an event probe onto ordinary travel.
    verdict = validate(
        reach_event(
            "reach_icefall_b1f",
            rationale="Walk to B1F; we will clear the cave later and avoid defeat.",
            probes=[arrival()],
        )
    )
    assert verdict.ok, verdict.reasons


def test_bare_reach_derived_arrival_is_not_an_event_proof():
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


# -- rule 2: "verified" without any state proof is rejected even without an event claim ----------


def test_verified_rationale_without_probe_is_rejected():
    verdict = validate(
        {
            "objective_id": "reach_icefall_1f",
            "revision": 1,
            "kind": "reach",
            "target": {"map": MAP},
            "success_probes": [arrival()],
            "rationale": "Verified game state: the warp on 1F leads onward.",
        }
    )
    assert not verdict.ok
    assert ("bad_probe", "rationale") in reasons_of(verdict)


@pytest.mark.parametrize("proof", [{"kind": "badge", "badge": 1},
                                            {"kind": "trainer_defeated", "trainer_id": 1}])
def test_verified_rationale_accepts_other_saved_state_proofs(proof):
    verdict = validate(
        reach_event(
            "reach_icefall_1f",
            rationale="Verified game state: the warp on 1F leads onward.",
            probes=[proof],
        )
    )
    assert verdict.ok, verdict.reasons


def test_verified_rationale_with_top_level_flag_probe_validates():
    verdict = validate(
        reach_event(
            "reach_icefall_1f",
            rationale="Verified game state: the warp on 1F leads onward.",
            probes=[{"kind": "flag", "flag": 7}],
        )
    )
    assert verdict.ok, verdict.reasons


def test_rationale_without_claims_is_never_blocked():
    verdict = validate(
        reach_event("reach_icefall_1f", rationale="Walk to the cave entrance on foot.")
    )
    assert verdict.ok, verdict.reasons
