"""Field-move carriers follow the ROM's rule: knows the move, is not an egg.

Synthetic party/player documents only: nothing here is native evidence.

``ScrCmd_checkpartymove`` (``src/scrcmd.c``) scans the party for a member that
knows the move and skips only eggs; ``PartyHasMonWithSurf``
(``src/field_player_avatar.c``) never reads HP.  So a fainted carrier stays
eligible -- removing it would strand the agent or send it on a pointless healing
detour -- while an egg that happens to sit on the move id is not a carrier.
"""

from types import SimpleNamespace as NS

from pokegent.actions.field.fly import carrier_slots
from pokegent.actions.field.surf.rules import SURF_BADGE, surf_capability
from pokegent.games.gen3 import mechanics_ids as I
from pokegent.games.gen3.firered.reader.capabilities import field_capability

CUT_BADGE = 2  # Cascade
CUT = I.MOVE_CUT
SURF = I.MOVE_SURF
LAPRAS = 131
FARFETCHD = 83


def _mon(move_id, *, species=LAPRAS, hp=20, slot=0, is_egg=False):
    return NS(
        species=species,
        slot=slot,
        hp=hp,
        max_hp=20,
        is_egg=is_egg,
        moves=[NS(move_id=move_id)],
    )


def _snapshot(party, badges=(SURF_BADGE, CUT_BADGE)):
    return NS(usable=True, player=NS(badges=badges), party=tuple(party))


def test_a_fainted_carrier_stays_eligible_for_surf():
    cap = surf_capability(_snapshot([_mon(SURF, hp=0)]))
    assert cap.known is True
    assert cap.available is True
    assert cap.carrier_species == (LAPRAS,)


def test_a_conscious_carrier_is_eligible_for_surf():
    cap = surf_capability(_snapshot([_mon(SURF, hp=20)]))
    assert cap.available is True


def test_an_egg_is_not_a_surf_carrier():
    cap = surf_capability(_snapshot([_mon(SURF, is_egg=True)]))
    assert cap.known is True
    assert cap.available is False
    assert cap.carrier_species == ()


def test_a_hatched_carrier_beside_an_egg_is_enough():
    cap = surf_capability(_snapshot([_mon(SURF, is_egg=True, slot=0), _mon(SURF, slot=1)]))
    assert cap.available is True
    assert cap.carrier_species == (LAPRAS,)


def test_a_fainted_egg_is_not_a_carrier():
    cap = surf_capability(_snapshot([_mon(SURF, hp=0, is_egg=True)]))
    assert cap.available is False


def test_a_party_without_the_move_still_reports_not_known():
    cap = surf_capability(_snapshot([_mon(I.MOVE_FLY)]))
    assert cap.available is False
    assert cap.carrier_species == ()


def test_surf_needs_the_badge_even_with_a_fainted_carrier():
    cap = surf_capability(_snapshot([_mon(SURF, hp=0)], badges=(CUT_BADGE,)))
    assert cap.known is True
    assert cap.available is False
    assert cap.carrier_species == (LAPRAS,)


def test_cut_from_a_fainted_carrier_is_available():
    cap = field_capability(_snapshot([_mon(CUT, species=FARFETCHD, hp=0)]), "cut")
    assert cap.available is True
    assert cap.carrier_species == (FARFETCHD,)


def test_cut_from_an_egg_is_not_available():
    cap = field_capability(_snapshot([_mon(CUT, species=FARFETCHD, is_egg=True)]), "cut")
    assert cap.available is False
    assert cap.carrier_species == ()


def test_fly_slots_include_a_fainted_flyer():
    slots = carrier_slots(_snapshot([_mon(I.MOVE_FLY, hp=0, slot=3)]))
    assert slots == (3,)


def test_fly_slots_skip_an_egg():
    slots = carrier_slots(_snapshot([_mon(I.MOVE_FLY, is_egg=True, slot=1)]))
    assert slots == ()


def test_a_double_without_is_egg_is_still_a_carrier():
    mon = _mon(SURF)
    del mon.is_egg
    cap = surf_capability(_snapshot([mon]))
    assert cap.available is True
