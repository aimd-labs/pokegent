"""A party member that has fainted cannot use a field move, so it is not a carrier.

Live evidence (live-0790, Cerulean Cave 1F): the only Surf user was a fainted Lapras, the field
builder still called Surf ready (``Prerequisites are met: a Pokemon knows the move and the
required badge is present``), offered ``surf:9:10`` as LEGAL, and the executor walked to the shore
four times to press A where the game has no user to answer (``field.interaction_started not met``).

The gate belongs in the capability provider, so Cut / Rock Smash / Strength / Flash / Waterfall /
Fly inherit it.  Unknown party HP stays a carrier: a missing signal is not evidence of absence.
"""

from types import SimpleNamespace

import pytest

from pokegent.actions.field import fly
from pokegent.actions.field.surf.rules import surf_capability
from pokegent.games.gen3 import mechanics_constants as K
from pokegent.games.gen3 import mechanics_ids as I
from pokegent.games.gen3.firered.reader.capabilities import field_capability
from pokegent.navigation.capabilities import missing_field_move_fact
from pokegent.options.render import render_field_criterion

LAPRAS = 131
GYARADOS = 130
ZAPDOS = 145


def _mon(species, move_ids, *, hp=None, is_egg=None, slot=0):
    mon = SimpleNamespace(
        species=species, slot=slot, moves=tuple(SimpleNamespace(move_id=m) for m in move_ids)
    )
    if hp is not None:
        mon.hp = hp
    if is_egg is not None:
        mon.is_egg = is_egg
    return mon


def _snapshot(party, *, badges=(K.BADGE_SOUL,), health=None):
    return SimpleNamespace(
        usable=True,
        player=SimpleNamespace(badges=badges),
        party=tuple(party),
        health=health,
    )


def test_a_conscious_carrier_keeps_surf_available():
    capability = surf_capability(_snapshot([_mon(LAPRAS, [I.MOVE_SURF], hp=52)]))

    assert capability.known
    assert capability.available
    assert capability.carrier_species == (LAPRAS,)
    assert capability.fainted_species == ()


def test_a_fainted_sole_carrier_is_not_a_carrier():
    capability = surf_capability(_snapshot([_mon(LAPRAS, [I.MOVE_SURF], hp=0)]))

    assert not capability.available
    assert capability.carrier_species == ()
    assert capability.fainted_species == (LAPRAS,)


def test_a_conscious_carrier_is_used_after_a_fainted_one():
    capability = surf_capability(
        _snapshot([_mon(LAPRAS, [I.MOVE_SURF], hp=0), _mon(GYARADOS, [I.MOVE_SURF], hp=91)])
    )

    assert capability.available
    assert capability.carrier_species == (GYARADOS,)
    assert capability.fainted_species == (LAPRAS,)


def test_an_egg_is_not_a_carrier():
    capability = surf_capability(_snapshot([_mon(LAPRAS, [I.MOVE_SURF], hp=20, is_egg=True)]))

    assert not capability.available
    assert capability.carrier_species == ()


def test_unknown_party_hp_is_unknown_not_fainted():
    capability = surf_capability(_snapshot([_mon(LAPRAS, [I.MOVE_SURF])]))

    assert capability.available
    assert capability.carrier_species == (LAPRAS,)
    assert capability.fainted_species == ()


@pytest.mark.parametrize(
    "kind,move_id",
    [
        ("cut", I.MOVE_CUT),
        ("smash", I.MOVE_ROCK_SMASH),
        ("strength", I.MOVE_STRENGTH),
        ("flash", I.MOVE_FLASH),
    ],
)
def test_every_field_move_ignores_a_fainted_carrier(kind, move_id):
    entry = {
        "cut": K.BADGE_CASCADE,
        "smash": K.BADGE_THUNDER,
        "strength": K.BADGE_RAINBOW,
        "flash": K.BADGE_BOULDER,
    }[kind]
    fainted = field_capability(_snapshot([_mon(6, [move_id], hp=0)], badges=(entry,)), kind)
    conscious = field_capability(_snapshot([_mon(6, [move_id], hp=17)], badges=(entry,)), kind)

    assert fainted.known
    assert not fainted.available
    assert fainted.carrier_species == ()
    assert fainted.fainted_species == (6,)
    assert conscious.available


READABLE = {"party": 1.0, "player": 1.0}


def test_navigation_proves_the_carrier_gap_when_the_user_has_fainted():
    snapshot = _snapshot(
        [_mon(LAPRAS, [I.MOVE_SURF], hp=0)],
        health=SimpleNamespace(confidence=dict(READABLE)),
    )

    assert missing_field_move_fact(snapshot, "surf") == {
        "move": "Surf",
        "badge": "Soul",
        "carrier_missing": True,
        "badge_missing": False,
        "carrier_fainted": True,
    }


def test_navigation_proves_no_gap_with_a_conscious_carrier_and_the_badge():
    snapshot = _snapshot(
        [_mon(LAPRAS, [I.MOVE_SURF], hp=52)],
        health=SimpleNamespace(confidence=dict(READABLE)),
    )

    assert missing_field_move_fact(snapshot, "surf") is None


def test_fly_slots_skip_a_fainted_user_but_still_report_it():
    fainted = _mon(ZAPDOS, [I.MOVE_FLY], hp=0, slot=2)
    conscious = _mon(ZAPDOS, [I.MOVE_FLY], hp=57, slot=2)

    assert fly.carrier_slots(_snapshot([fainted])) == ()
    assert fly.carrier_slots(_snapshot([fainted]), include_fainted=True) == (2,)
    assert fly.carrier_slots(_snapshot([conscious])) == (2,)


def test_the_surf_diagnostic_says_the_carrier_has_fainted():
    facts = {
        "surf": "start",
        "target": {"kind": "surf", "map": [1, 73], "x": 9, "y": 10},
        "needs": {"move": "Surf", "badge": "Soul"},
        "carrier": [],
        "carrier_fainted": [LAPRAS],
        "capability": "missing",
        "missing": ["a conscious Pokemon that knows Surf (the one that knows it has fainted)"],
        "steps": 3,
    }

    text = render_field_criterion(label="Surf across the water", facts=facts)

    assert text is not None
    assert "Prerequisites: unmet (the party's Surf user has fainted)" in text


def test_the_gap_line_names_a_fainted_carrier_instead_of_a_missing_move():
    facts = {
        "target": {"kind": "obstacle", "x": 9, "y": 10},
        "field_move_gap": {
            "move": "Surf",
            "badge": "Soul",
            "carrier_missing": True,
            "badge_missing": False,
            "carrier_fainted": True,
        },
    }

    text = render_field_criterion(label="Surf across the water", facts=facts)

    assert text is not None
    assert "the party's Surf user has fainted; Soul Badge obtained" in text
