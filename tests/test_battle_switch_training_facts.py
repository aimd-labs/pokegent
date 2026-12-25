"""A battle switch option names its training goal, level and current HP."""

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
    monkeypatch.setattr(builder, "_fight_context", lambda *a: {})
    monkeypatch.setattr(builder, "_context", lambda *a, **k: {})
    monkeypatch.setattr(builder, "_fp", lambda *a, **k: "fp")
    monkeypatch.setattr(B.L, "switch_verdict", lambda *a, **k: B.L.LEGAL)
    monkeypatch.setattr(B, "foe_facts", lambda *a, **k: {})
    view = NS(
        kind="wild",
        opponent=NS(species=1, level=12, hp_percent=100, name="BULBASAUR"),
        block=NS(next_opponent=None),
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
    return {option.id: option for option in draft.options}


def test_training_target_names_its_goal_level(monkeypatch):
    party = [_mon(0, 0x10, 28, 18, 76), _mon(1, 0x20, 4, 5, 17)]
    options = _switch_facts(monkeypatch, party, ((0x20, None, 14),))
    assert options["switch:1"].facts["is_training_target"] is True
    assert "Lv4, HP 5/17" in options["switch:1"].description
    assert "training goal Lv14" in options["switch:1"].description
    assert options["switch:0"].facts["is_training_target"] is False
    assert "training" not in options["switch:0"].description


def test_training_target_names_level_gap_vs_foe(monkeypatch):
    party = [_mon(0, 0x10, 28, 18, 76), _mon(1, 0x20, 4, 5, 17)]
    options = _switch_facts(monkeypatch, party, ((0x20, None, 14),))
    facts = options["switch:1"].facts
    assert facts["foe_level"] == 12
    assert facts["training_level_gap_vs_foe"] == -8
    assert "-8 Lv vs foe Lv12" in options["switch:1"].description
    # non-targets still carry the foe level but never the gap
    assert "training_level_gap_vs_foe" not in options["switch:0"].facts
    assert options["switch:0"].facts["foe_level"] == 12


def test_no_training_target_without_a_level_goal(monkeypatch):
    party = [_mon(0, 0x10, 28, 18, 76), _mon(1, 0x20, 4, 5, 17)]
    options = _switch_facts(monkeypatch, party, ())
    assert "is_training_target" not in options["switch:1"].facts


def test_exp_share_holder_named_on_switch_option(monkeypatch):
    holder = _mon(1, 0x20, 4, 5, 17)
    holder.held_item = 182  # EXP Share
    party = [_mon(0, 0x10, 28, 18, 76), holder]
    options = _switch_facts(monkeypatch, party, ())
    assert options["switch:1"].facts["exp_share_held"] is True
    assert "EXP Share" in options["switch:1"].description
    assert options["switch:0"].facts["exp_share_held"] is False
    assert "EXP Share" not in options["switch:0"].description
