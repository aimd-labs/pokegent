"""A field swap option says whether it brings a below-goal member to the lead slot."""

from test_field_start_menu_entry import _snap
from test_party_swap_species_labels import _members, _swap

from pokegent.actions.field import builder as B
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult

SPECIES = (25, 1, 1, 1, 6, 6)


def _facts(levels, objective_levels, key="brings_training_target_to_lead", hp=None, eggs=()):
    hp = hp or {}
    party = tuple(
        type(m)(
            **{
                **vars(m),
                "level": level,
                "hp": hp.get(m.slot, m.hp),
                "is_egg": m.slot in eggs,
            }
        )
        for m, level in zip(_members(SPECIES), levels, strict=True)
    )
    snapshot = _snap(members=6).model_copy(update={"party": party})
    options = B.FieldBuilder(field_menu=True).build(
        BuildContext(
            snapshot=snapshot,
            scene=SceneResult(scene_id="field.free", confidence=1),
            goal_id=None,
            objective_levels=objective_levels,
        )
    ).options
    return {slot: _swap(options, slot).facts.get(key) for slot in (1, 2, 5)}


def test_weak_member_swapped_in_for_a_strong_lead_is_a_training_target():
    facts = _facts((60, 50, 56, 56, 56, 40), ((None, None, 55),))
    assert facts == {1: True, 2: False, 5: True}


def test_false_when_the_lead_is_also_below_goal():
    assert set(_facts((50, 50, 56, 56, 56, 40), ((None, None, 55),)).values()) == {False}


def test_absent_without_a_level_goal():
    assert _facts((60, 50, 56, 56, 56, 40), ()) == {1: None, 2: None, 5: None}


def test_fainted_target_is_not_described_as_a_lead_even_when_the_lead_meets_its_goal():
    # Issue #581: a 0-HP below-goal member was offered as the training lead.
    facts = _facts((60, 50, 56, 56, 56, 40), ((None, None, 55),), hp={1: 0})
    assert facts == {1: False, 2: False, 5: True}


def test_fainted_target_stays_a_training_target_that_cannot_battle():
    key = "training_target_cannot_battle"
    facts = _facts((60, 50, 56, 56, 56, 40), ((None, None, 55),), key=key, hp={1: 0})
    assert facts == {1: True, 2: None, 5: None}


def test_the_same_member_alive_is_a_training_lead():
    facts = _facts((60, 50, 56, 56, 56, 40), ((None, None, 55),), hp={1: 1})
    assert facts == {1: True, 2: False, 5: True}


def test_an_egg_below_goal_is_not_described_as_a_lead():
    facts = _facts((60, 50, 56, 56, 56, 40), ((None, None, 55),), eggs=(5,))
    assert facts == {1: True, 2: False, 5: False}
    key = "training_target_cannot_battle"
    assert _facts((60, 50, 56, 56, 56, 40), ((None, None, 55),), key=key, eggs=(5,))[5] is True


def test_no_cannot_battle_fact_without_a_level_goal():
    key = "training_target_cannot_battle"
    assert _facts((60, 50, 56, 56, 56, 40), (), key=key, hp={1: 0}) == {1: None, 2: None, 5: None}
