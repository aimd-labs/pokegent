"""A battle switch option names its training goal, level against the foe and current HP."""

from types import SimpleNamespace as NS

from pokegent.actions.battle import builder as B
from pokegent.options.registry import BuildContext


def _mon(slot, personality, level, hp, max_hp=20):
    return NS(
        slot=slot,
        personality=personality,
        species=25 + slot,
        name=f"M{slot}",
        level=level,
        hp=hp,
        max_hp=max_hp,
        hp_percent=(hp * 100) // max_hp if hp else 0,
        status=(),
        is_egg=False,
        fainted=hp == 0,
        active=slot == 0,
        moves=(),
        held_item=0,
    )


def _switch_facts(monkeypatch, party, objective_levels):
    builder = B.BattleBuilder()
    monkeypatch.setattr(builder, "_move_options", lambda *a, **k: [])
    monkeypatch.setattr(builder, "_item_options", lambda *a, **k: [])
    monkeypatch.setattr(builder, "_ball_options", lambda *a, **k: [])
    monkeypatch.setattr(builder, "_escape_option", lambda *a, **k: None)
    monkeypatch.setattr(builder, "_context", lambda *a, **k: {})
    monkeypatch.setattr(builder, "_fp", lambda *a, **k: "fp")
    monkeypatch.setattr(B.L, "switch_verdict", lambda *a, **k: B.L.LEGAL)
    monkeypatch.setattr(B, "foe_facts", lambda *a, **k: {})
    view = NS(
        kind="wild",
        opponent=NS(species=1, level=12, hp_percent=100),
        tables=None,
        party=tuple(party),
        mon=lambda slot: next((m for m in party if m.slot == slot), None),
    )
    ctx = BuildContext(
        snapshot=NS(pokedex=None, party=tuple(party)),
        scene=NS(scene_id="battle.action"),
        objective=None,
        objective_kind="train",
        objective_levels=objective_levels,
    )
    draft = builder._action(ctx, view, "")
    return {option.id: option.facts for option in draft.options}


def test_training_target_switch_carries_goal_level_and_foe_comparison(monkeypatch):
    lead = _mon(0, 0x10, 28, 18, 76)
    trainee = _mon(1, 0x20, 4, 5, 17)
    facts = _switch_facts(monkeypatch, [lead, trainee], ((0x20, None, 14),))

    target = facts["switch:1"]
    assert target["is_training_target"] is True
    assert target["training_target_goal_level"] == 14
    assert target["training_target_level_gap"] == 10
    assert target["target_level"] == 4
    assert target["target_hp"] == 5
    assert target["foe_level"] == 12
    assert target["level_vs_foe"] == -8
    assert target["target_level_vs_foe"]["level_difference"] == -8
    assert facts["switch:0"]["is_training_target"] is False


def test_fainted_training_target_carries_its_zero_hp_and_cannot_battle(monkeypatch):
    lead = _mon(0, 0x10, 28, 18, 76)
    trainee = _mon(1, 0x20, 4, 0, 17)
    facts = _switch_facts(monkeypatch, [lead, trainee], ((0x20, None, 14),))

    target = facts["switch:1"]
    assert target["is_training_target"] is True
    assert target["target_hp"] == 0
    assert target["hp"] == 0
    assert target["training_target_cannot_battle"] is True


def test_switch_facts_have_no_training_target_without_a_level_goal(monkeypatch):
    lead = _mon(0, 0x10, 28, 18, 76)
    member = _mon(1, 0x20, 4, 5, 17)
    facts = _switch_facts(monkeypatch, [lead, member], ())

    assert "is_training_target" not in facts["switch:1"]
    assert facts["switch:1"]["level_vs_foe"] == -8


def test_training_target_switch_text_names_goal_comparison_and_hp(monkeypatch):
    from pokegent.options.render import render_facts

    lead = _mon(0, 0x10, 28, 18, 76)
    trainee = _mon(1, 0x20, 4, 5, 17)
    facts = _switch_facts(monkeypatch, [lead, trainee], ((0x20, None, 14),))
    text = render_facts(facts["switch:1"])

    assert "training target (Lv 4 vs foe Lv 12, HP 5/17)" in text
    assert "not a training target" in render_facts(facts["switch:0"])
