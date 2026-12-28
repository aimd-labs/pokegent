"""The field frame says where the Exp. Share is when no party member holds it."""

from types import SimpleNamespace as N

from pokegent.actions.field.builder import _exp_share_context


class _Tables:
    def species_name(self, species):
        return {1: "Bulbasaur", 98: "Krabby"}[species]


def test_exp_share_boxed_holder_is_named():
    snap = N(
        party=(N(species=1, held_item=None),),
        bag=(),
        storage=N(boxes=((N(species=98, held_item=182),),)),
    )
    assert _exp_share_context(snap, _Tables()) == {
        "boxed_holders": [{"box": 1, "slot": 1, "species": "Krabby"}]
    }


def test_exp_share_on_a_party_member_is_not_reported():
    snap = N(party=(N(species=1, held_item=182),), bag=(), storage=N(boxes=()))
    assert _exp_share_context(snap, _Tables()) is None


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
