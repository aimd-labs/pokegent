"""The training fact must survive the seam the decider actually reads.

``tests/test_battle_training_fact.py`` stubs ``_context``, so it proves the draft only.  The
decider reads ``to_system_one_payload(frame)["state"]``, and that state is built from the real
``_context`` merge plus every ``frame.context`` key (``pokegent/options/models.py:586``).  A fact
that stops at the draft is invisible to the model that picks the action, so pin the whole seam.
"""

from types import SimpleNamespace as NS

from pokegent.actions.battle import builder as B
from pokegent.options.models import DecisionFrame, Legality, Option, to_system_one_payload
from pokegent.options.registry import BuildContext


def _opt(oid):
    return Option(id=oid, label=oid, description="d.", legality=Legality.UNAVAILABLE, verb="V")


def _served_state(monkeypatch, party):
    b = B.BattleBuilder()
    monkeypatch.setattr(b, "_move_options", lambda *a, **k: [_opt("move:0")])
    monkeypatch.setattr(b, "_switch_options", lambda *a, **k: [_opt("switch:1")])
    monkeypatch.setattr(b, "_item_options", lambda *a: [])
    monkeypatch.setattr(b, "_ball_options", lambda *a: [])
    monkeypatch.setattr(b, "_escape_option", lambda v: None)
    monkeypatch.setattr(b, "_fp", lambda *a, **k: "fp")
    monkeypatch.setattr(B, "foe_facts", lambda *a: {})
    view = NS(
        kind="wild",
        player=NS(
            name="MAGIKARP", level=10, hp=0, max_hp=26, status=(), stat_stages={},
            volatile=(),
        ),
        opponent=NS(
            name="RATTATA", level=31, hp_percent=40, status=(), stat_stages={}, species=19,
            volatile=(),
        ),
        block=NS(turn=1),
        tables=None,
        weather=(),
        is_trainer=False,
        enemy_party_alive=None,
        party=party,
    )
    ctx = BuildContext(
        scene=NS(scene_id="battle.wild"),
        snapshot=NS(pokedex=None),
        objective=None,
        objective_kind="train",
        objective_levels=((None, None, 20),),
    )
    draft = b._action(ctx, view, "p")
    frame = DecisionFrame(
        decision_id="d-1",
        run_id="r-1",
        snapshot_seq=0,
        scene_id="battle.wild",
        scene_confidence=1.0,
        state_fingerprint="sha256:" + "0" * 64,
        context=draft.context,
    )
    return to_system_one_payload(frame)["state"]


def test_the_decider_state_names_the_fainted_training_target(monkeypatch):
    """A fainted below-goal member has no switch option, so the state is the only place it can be
    named -- and the state is what the model sees."""
    party = (
        NS(level=10, fainted=True, is_egg=False, hp_percent=0, slot=5, name="MAGIKARP"),
        NS(level=63, fainted=False, is_egg=False, hp_percent=100, slot=2, name="ELECTABUZZ"),
    )
    fact = _served_state(monkeypatch, party)["training_in_battle"]
    rows = {row["slot"]: row for row in fact["targets"]}
    assert rows[5]["level"] == 10
    assert rows[5]["goal_level"] == 20
    assert rows[5]["fainted"] is True
    assert rows[5]["cannot_battle"] is True
    assert "revive" in fact["note"]
