"""Inventory controls for #480; absent stock is not a capture producer defect."""

from types import SimpleNamespace as NS

import pytest

from pokegent.actions.battle.builder import BattleBuilder


def _options(quantity, *, trainer=False, flags=0):
    bag = {} if quantity is None else {4: quantity}
    view = NS(bag=bag, bag_pocket={4: "poke_balls"},
              block=NS(lookups=NS(items={}), type_flags=flags), is_trainer=trainer, kind="wild",
              opponent=NS(name="Authored foe", level=10, hp_percent=1, status=()), tables=None)
    return BattleBuilder()._ball_options(view)


def test_positive_stock_preserves_existing_throw_executor():
    option, = _options(2)
    assert option.id == "ball:4"
    assert option.chooseable
    assert option.executor_ref == "battle.throw_ball"
    assert option.executor_args == {"item_id": 4}


@pytest.mark.parametrize("quantity", [None, 0])
def test_absent_or_zero_stock_never_offers_a_throw(quantity):
    assert not any(option.chooseable for option in _options(quantity))


def test_trainer_capture_is_never_offered_with_positive_stock():
    assert _options(2, trainer=True) == []


def test_an_unveiled_ghost_still_dodges_every_ball():
    option, = _options(2, flags=1 << 15 | 1 << 13)
    assert not option.chooseable
