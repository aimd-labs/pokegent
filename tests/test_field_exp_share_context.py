"""The field frame says where the Exp. Share is: the party holder, the bag or the boxes."""

from types import SimpleNamespace as N

from pokegent.actions.field.builder import _exp_share_context


class _Tables:
    def species_name(self, species):
        return {1: "Bulbasaur", 98: "Krabby", 103: "Exeggutor"}[species]


def test_exp_share_boxed_holder_is_named():
    snap = N(
        party=(N(species=1, held_item=None),),
        bag=(),
        storage=N(boxes=((N(species=98, held_item=182),),)),
    )
    assert _exp_share_context(snap, _Tables()) == {
        "boxed_holders": [{"box": 1, "slot": 1, "species": "Krabby"}]
    }


def test_exp_share_party_holder_is_named_by_slot():
    # #1058: the field frame names the party holder (live-1182: the Share sat on Exeggutor
    # while the Player believed Arcanine was receiving it).
    snap = N(
        party=(N(species=1, held_item=None), N(species=103, held_item=182)),
        bag=(),
        storage=N(boxes=()),
    )
    assert _exp_share_context(snap, _Tables()) == {
        "party_holder": {"slot": 2, "species": "Exeggutor"}
    }


def test_exp_share_party_holder_wins_over_a_boxed_holder():
    snap = N(
        party=(N(species=1, held_item=182),),
        bag=(),
        storage=N(boxes=((N(species=98, held_item=182),),)),
    )
    assert _exp_share_context(snap, _Tables()) == {
        "party_holder": {"slot": 1, "species": "Bulbasaur"}
    }


def test_exp_share_in_the_bag_is_reported():
    pocket = N(items=(N(item_id=182, quantity=1),))
    snap = N(party=(N(species=1, held_item=None),), bag=(pocket,), storage=N(boxes=()))
    assert _exp_share_context(snap, _Tables()) == {"in_bag": True}


def test_no_exp_share_anywhere_is_none():
    snap = N(
        party=(N(species=1, held_item=None),),
        bag=(),
        storage=N(boxes=((N(species=1, held_item=None),),)),
    )
    assert _exp_share_context(snap, _Tables()) is None


def test_train_battle_frame_names_the_boxed_holder(monkeypatch):
    from pokegent.actions.battle import builder as B
    from pokegent.options.models import Legality, Option
    from pokegent.options.registry import BuildContext

    def opt(oid):
        return Option(id=oid, label=oid, description="d.", legality=Legality.UNAVAILABLE, verb="V")

    b = B.BattleBuilder()
    monkeypatch.setattr(b, "_move_options", lambda *a, **k: [opt("move:0")])
    monkeypatch.setattr(b, "_switch_options", lambda *a, **k: [])
    monkeypatch.setattr(b, "_item_options", lambda *a: [])
    monkeypatch.setattr(b, "_ball_options", lambda *a: [])
    monkeypatch.setattr(b, "_escape_option", lambda v: None)
    monkeypatch.setattr(b, "_context", lambda v, extra=None: dict(extra or {}))
    monkeypatch.setattr(b, "_fight_context", lambda *a: {})
    monkeypatch.setattr(b, "_fp", lambda *a, **k: "fp")
    monkeypatch.setattr(B, "foe_facts", lambda *a: {})
    monkeypatch.setattr(B, "_training_targets", lambda *a, **k: [])
    party = (N(level=12, fainted=False, is_egg=False, hp_percent=9, slot=1, name="m"),)
    view = N(kind="wild", opponent=N(species=1, hp_percent=100), tables=None, party=party)
    snapshot = N(
        pokedex=None,
        party=(N(species=1, held_item=None),),
        bag=(),
        storage=N(boxes=((N(species=98, held_item=182),),)),
    )
    ctx = BuildContext(
        scene=N(scene_id="s"),
        snapshot=snapshot,
        objective=None,
        objective_kind="train",
        objective_levels=((None, None, 20),),
    )
    draft = b._action(ctx, view, "p")
    row = draft.context["exp_share"]["boxed_holders"][0]
    assert row["box"] == 1 and row["slot"] == 1
