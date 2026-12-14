"""A field move whose only carrier has fainted is not available.

Synthetic party/player documents only: nothing here is native evidence.
The engine refuses to use a field move from a fainted party member but still
reports the move as *known*, so ``available`` has to look at usable carriers.
"""

from types import SimpleNamespace as NS

import pytest

from pokegent.actions.field.fly import carrier_slots
from pokegent.actions.field.surf.rules import SURF_BADGE, surf_capability
from pokegent.games.gen3 import mechanics_ids as I
from pokegent.games.gen3.firered.reader.capabilities import field_capability

CUT_BADGE = 2  # Cascade
CUT = I.MOVE_CUT
SURF = I.MOVE_SURF
LAPRAS = 131
FARFETCHD = 83


def _mon(move_id, *, species=LAPRAS, hp=20, slot=0):
    return NS(
        species=species,
        slot=slot,
        hp=hp,
        max_hp=20,
        moves=[NS(move_id=move_id)],
    )


def _snapshot(party, badges=(SURF_BADGE, CUT_BADGE)):
    return NS(usable=True, player=NS(badges=badges), party=tuple(party))


def test_surf_unavailable_when_only_carrier_has_fainted():
    cap = surf_capability(_snapshot([_mon(SURF, hp=0)]))
    assert cap.known is True
    assert cap.available is False
    assert cap.carrier_species == ()


def test_surf_available_when_a_carrier_is_conscious():
    cap = surf_capability(_snapshot([_mon(SURF, hp=20)]))
    assert cap.available is True
    assert cap.carrier_species == (LAPRAS,)


def test_surf_ignores_the_fainted_member_and_keeps_the_conscious_one():
    party = [_mon(SURF, hp=0), _mon(SURF, species=FARFETCHD, hp=7, slot=1)]
    cap = surf_capability(_snapshot(party))
    assert cap.available is True
    assert cap.carrier_species == (FARFETCHD,)


def test_surf_still_fails_closed_without_the_soul_badge():
    cap = surf_capability(_snapshot([_mon(SURF, hp=20)], badges=()))
    assert cap.available is False


@pytest.mark.parametrize("hp, expected", [(0, False), (1, True)])
def test_cut_capability_follows_the_carrier_hp(hp, expected):
    cap = field_capability(_snapshot([_mon(CUT, species=FARFETCHD, hp=hp)]), "cut")
    assert cap.known is True
    assert cap.available is expected


def test_cut_capability_reports_no_usable_carrier_when_fainted():
    cap = field_capability(_snapshot([_mon(CUT, species=FARFETCHD, hp=0)]), "cut")
    assert cap.carrier_species == ()


@pytest.mark.parametrize("hp, expected", [(0, ()), (20, (0,))])
def test_fly_carrier_slots_skip_a_fainted_flyer(hp, expected):
    assert carrier_slots(_snapshot([_mon(I.MOVE_FLY, species=FARFETCHD, hp=hp)])) == expected


def test_a_party_double_without_hp_is_not_treated_as_fainted():
    """The schema makes hp mandatory; absent hp means a hand-built double, not a faint."""
    mon = _mon(SURF)
    del mon.hp
    assert surf_capability(_snapshot([mon])).available is True
