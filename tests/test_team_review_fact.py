"""Synthetic Center/PC preparation facts reach the model without changing choices."""
import json
import threading
from dataclasses import replace
from types import SimpleNamespace as N

import pytest
from test_field_start_menu_entry import _snap

from addons.system_one.questions import QuestionLimits, plan_decision
from pokegent.actions.field.builder import FieldBuilder
from pokegent.actions.menu.system_flow import build_pc
from pokegent.actions.menu.system_flow.evidence import Verdict
from pokegent.actions.menu.system_flow.policy import SystemFlowOptions
from pokegent.options.models import DecisionFrame, to_system_one_payload
from pokegent.options.registry import BuildContext
from pokegent.server import ExternalDecider
from pokegent.state.briefing import trim_briefing
from pokegent.state.scenes import SceneResult


def _tables():
    return N(species=lambda s: N(name=f"Species{s}", types=(1, 1), growth_rate=0),
             species_name=lambda s: f"Species{s}", type_name=lambda t: "Normal",
             move_data=lambda m: N(power=40 if m == 1 else 0))


def _ctx(name="Demo_PokemonCenter_1F", boxes=8, goals=(), members=2):
    snap = _snap(members=members)
    party = tuple(N(**{**vars(m), "hp": 30, "max_hp": 100,
                       "moves": (N(move_id=1, pp=10), N(move_id=2, pp=5)),
                       "held_item": 182 if m.slot == 1 else 0}) for m in snap.party)
    storage = N(boxes=(tuple(N(species=i + 2, experience=(i + 10)**3,
                               is_egg=False) for i in range(boxes)),))
    state = snap.map.model_copy(update={"identity": snap.map.identity.model_copy(
        update={"name": name})})
    snap = snap.model_copy(update={"map": state, "party": party, "storage": storage,
                                  "bag": (N(items=(N(item_id=182, quantity=1),)),)})
    return BuildContext(snapshot=snap, scene=SceneResult(scene_id="field.free", confidence=1),
                        objective_levels=goals)


def _frame(draft):
    return DecisionFrame(decision_id="decision-team-review", run_id="run-team-review",
                         snapshot_seq=1, scene_id="field.free", scene_confidence=1,
                         state_fingerprint=draft.state_fingerprint, context=draft.context,
                         options=draft.options)


def test_center_fact_is_compact_known_and_survives_real_delivery():
    draft = FieldBuilder(tables=_tables()).build(_ctx(members=6))
    frame = _frame(draft)
    review = to_system_one_payload(frame)["state"]["team_review"]
    assert review["party"]["members"][0] == ["Species1", 5, 30, "Normal", 2, 1]
    assert review["exp_share"] == {"in_bag": True, "holder_slots": [1]}
    assert review["box"]["count"] == 8 and review["box"]["truncated"] is True
    assert review["box"]["top"][0] == ["Species9", 17, "Normal"]
    assert review["heal_advice"]["suggest"] == "heal_at_center"
    assert review["training_targets"] == [] and review["unknown"] == []
    assert len(json.dumps(review).encode()) <= 1200
    noisy = frame.model_copy(update={"context": {**frame.context, "noise": "x " * 12000}})
    plan = plan_decision(noisy, QuestionLimits(max_state_tokens=1200))
    assert plan.state["team_review"] == review
    assert not plan.reduction.over_budget
    assert trim_briefing({"team_review": review, "events": ["x" * 5000]},
                         max_bytes=1200)["team_review"] == review


def test_only_verified_center_maps_have_fact_and_choices_and_fingerprint_are_stable(monkeypatch):
    ctx = _ctx()
    builder = FieldBuilder(tables=_tables())
    before = builder.build(ctx)
    monkeypatch.setattr("pokegent.actions.field.builder.team_review", lambda *a: {})
    after = builder.build(ctx)
    assert before.options == after.options
    assert before.state_fingerprint == after.state_fingerprint
    assert "team_review" not in builder.build(_ctx(name="DemoRoute")).context


def test_missing_storage_and_tables_reports_unknown_without_inventing_types():
    ctx = _ctx(boxes=0)
    ctx = replace(ctx, snapshot=ctx.snapshot.model_copy(update={"storage": None}))
    review = FieldBuilder().build(ctx).context["team_review"]
    assert "box" in review["unknown"]
    assert "party.0.types" in review["unknown"]
    assert review["party"]["members"][0][3] is None
    assert "box" not in review


def test_external_agent_briefing_receives_frame_fact():
    frame = _frame(FieldBuilder(tables=_tables()).build(_ctx()))
    external = ExternalDecider.__new__(ExternalDecider)
    external._objective_store = None
    external._condition = threading.Condition()
    external._briefing = {}
    external.update_briefing(N(party=(), bag=()), frame=frame)
    assert json.dumps(external._briefing["team_review"], sort_keys=True) == json.dumps(
        frame.context["team_review"], sort_keys=True)


def test_eggs_are_excluded_and_unverified_center_identity_is_ignored():
    ctx = _ctx()
    ctx.snapshot.party[0].is_egg = True
    review = FieldBuilder(tables=_tables()).build(ctx).context["team_review"]
    assert len(review["party"]["members"]) == 1
    state = ctx.snapshot.map.model_copy(update={"identity":
        ctx.snapshot.map.identity.model_copy(update={"identity_verified": False})})
    draft = FieldBuilder(tables=_tables()).build(replace(
        ctx, snapshot=ctx.snapshot.model_copy(update={"map": state})))
    assert "team_review" not in draft.context


@pytest.mark.parametrize("menu", ["pc_storage", "pc_menu"])
def test_pc_frames_carry_same_fact_without_changing_actions(menu, monkeypatch):
    ctx = _ctx(boxes=0)
    snap = ctx.snapshot.model_copy(update={"storage": None})
    verdict = Verdict("pc.main", 0.95, evidence={"menu": menu})
    options = SystemFlowOptions(tables=_tables())
    before = build_pc.pc_main(ctx, snap, verdict, options)
    assert "team_review" in before.context
    monkeypatch.setattr(build_pc, "team_review", lambda *a: {})
    after = build_pc.pc_main(ctx, snap, verdict, options)
    assert before.options == after.options
    assert before.state_fingerprint == after.state_fingerprint


def test_damaging_count_works_with_rom_tables_that_only_expose_move():
    from pokegent.actions.team_review import team_review

    tables = N(species=lambda s: N(name=f"Species{s}", types=(1, 1), growth_rate=0),
               species_name=lambda s: f"Species{s}", type_name=lambda t: "Normal",
               move=lambda m: N(power=40 if m == 1 else 0))
    review = team_review(_ctx(members=2), tables)
    assert review["party"]["members"][0][-1] == 1
    assert "party.0.damaging" not in review["unknown"]


def test_exp_share_held_by_a_boxed_mon_is_reported_with_its_box():
    """Live-1105: the player looked at exp_share.holder_slots, read [] and concluded
    nothing held it, while the Golbat in BOX3 slot 16 carried item 182 in the PC."""
    from pokegent.actions.team_review import team_review

    ctx = _ctx(boxes=0)
    boxed = tuple(None if i != 15 else N(species=42, experience=1000, is_egg=False,
                                          held_item=182) for i in range(30))
    storage = N(boxes=(boxed,), names=("BOX1",))
    ctx = replace(ctx, snapshot=ctx.snapshot.model_copy(update={"storage": storage}))
    review = team_review(ctx, _tables())
    assert review["exp_share"]["boxed_holders"] == [
        {"box": "BOX1", "slot": 16, "species": "Species42"}]
    # A boxed mon without the item adds nothing, so the fact stays small.
    plain = N(boxes=((N(species=7, experience=1000, is_egg=False, held_item=0),),),
              names=("BOX1",))
    ctx = replace(ctx, snapshot=ctx.snapshot.model_copy(update={"storage": plain}))
    assert "boxed_holders" not in team_review(ctx, _tables())["exp_share"]
