"""Synthetic: in a double battle each of your two Pokemon has its own name, choice and proof."""

import struct
from types import SimpleNamespace as NS

import pytest

from pokegent.actions.battle import legality as L
from pokegent.actions.battle import state as S
from pokegent.actions.battle.verifiers import switch_done
from pokegent.actions.battle.view import make_view
from pokegent.games.gen3.firered.reader.battle_reader import BattleReader

NAMES = ("CHARMELEON", "PARASECT", "RATTATA", "GRAVELER")


def _battler(index, slot, *, switching_to=None):
    raw = bytearray(S.BM_SIZE)
    struct.pack_into("<H", raw, 0, slot + 1)
    raw[0x18:0x20] = bytes([6] * 8)
    struct.pack_into("<H", raw, 0x28, 20)
    raw[0x2A] = 10 + slot
    struct.pack_into("<H", raw, 0x2C, 20)
    fields = {**S.decode_battle_mon(bytes(raw)), "personality": 100 + slot}
    return S.Battler(battler=index, side="opponent" if index & 1 else "player", present=True,
                     status3=0, switching_to=switching_to, chosen_action=2, **fields)


def _snapshot(left=0, right=1, *, chosen=(None, None), asking=2, marker=1):
    battlers = (_battler(0, left, switching_to=chosen[0]), _battler(1, 10),
                _battler(2, right, switching_to=chosen[1]), _battler(3, 11))
    block = S.BattleBlock(active=True, kind="double", battlers_count=4, battlers=battlers,
                          input_battlers=(asking,), turn_marker=marker)
    party = tuple(
        NS(slot=slot, species=slot + 1, nickname=name, level=10 + slot, hp=20, max_hp=20,
           status=0, is_egg=False, moves=(), personality=100 + slot, held_item=0, ability_num=0,
           friendship=70,
           stats=NS(attack=9, defense=9, speed=9, sp_attack=9, sp_defense=9))
        for slot, name in enumerate(NAMES))
    return NS(battle=block, party=party, bag=(), player=NS(badges=()), usable=True)


@pytest.mark.parametrize("asking,name,level", [(0, "CHARMELEON", 10), (2, "PARASECT", 11)])
def test_the_pokemon_that_must_choose_keeps_its_own_name(asking, name, level):
    snapshot = _snapshot(asking=asking)
    player = make_view(snapshot, snapshot.battle).player
    assert (player.name, player.level) == (name, level)


def test_the_partners_replacement_cannot_be_chosen_twice():
    snapshot = _snapshot(chosen=(103, None))
    view = make_view(snapshot, snapshot.battle)
    assert L.switch_verdict(view, 3, forced=False).reason == "already_chosen_for_your_other_battler"
    assert L.switch_verdict(view, 2, forced=False).chooseable
    assert not L.switch_verdict(view, 0, forced=False).chooseable  # still in battle


@pytest.mark.parametrize("after,done", [
    ({"right": 3, "marker": 1}, True),  # it stands on the field, on the right side
    ({"chosen": (None, 103)}, True),  # chosen; the turn has not started
    ({"chosen": (103, None)}, False),  # only the partner chose it: refused on the party screen
    ({}, False),
])
def test_a_switch_of_the_second_pokemon_is_proven_by_its_own_choice(after, done):
    ctx = NS(before=_snapshot(), after=_snapshot(**after), args={"_done": True, "personality": 103})
    assert switch_done(ctx) is done


def _with_battle(block):
    after = _snapshot()
    return NS(battle=block, party=after.party, bag=after.bag, player=after.player, usable=True)


def test_a_switch_committed_before_a_wild_flee_is_not_a_failed_action():
    """live-1228 07:46Z/07:51Z/07:57Z: switch:5 to Raichu against a wild Abra; the Abra used
    Teleport and fled on the turn the switch was committed, and battle.switch_done waited the
    whole frame limit (3 x E_POSTCONDITION_NOT_MET).  A finished battle cannot show the sent-out
    mon: the confirmed switch plus a VALID inactive battle block is the outcome, not a failure."""
    after = _with_battle(S.BattleBlock(active=False, valid=True))
    ctx = NS(before=_snapshot(), after=after, args={"_done": True, "personality": 103})
    assert switch_done(ctx) is True


@pytest.mark.parametrize("label,block", [
    ("missing-block", None),
    ("unreadable-block", S.BattleBlock(active=False, valid=False)),
    ("still-in-battle", S.BattleBlock(active=True, valid=True, turn_marker=1)),
    ("unreadable-active", S.BattleBlock(active=True, valid=False, turn_marker=1)),
])
def test_a_missing_or_unproven_encounter_end_still_waits(label, block):
    """Negative controls for the wild-flee fix: only a valid inactive block proves the encounter
    ended.  A missing battle block, an unreadable block, or a read that still says the battle is
    on must not be accepted as a completed switch (it never shows the sent-out mon)."""
    after = _with_battle(block)
    ctx = NS(before=_snapshot(), after=after, args={"_done": True, "personality": 103})
    assert switch_done(ctx) is False


def test_an_unconfirmed_selection_does_not_accept_a_finished_battle():
    """The final A on the party screen is not a commitment by itself: without _done the shared
    _party_select_and_confirm macro has not confirmed the choice, so an ended encounter is not
    the switch's outcome."""
    after = _with_battle(S.BattleBlock(active=False, valid=True))
    ctx = NS(before=_snapshot(), after=after, args={"personality": 103})
    assert switch_done(ctx) is False


@pytest.mark.parametrize("callback,slots", [
    ("CB2_BattleMain", {0: 100, 1: 101, 2: 102, 3: 103}),
    # Slot 2 fights: the open party screen lists it first and the first one third.
    ("CB2_UpdatePartyMenu", {2: 100, 1: 101, 0: 102, 3: 103}),
])
def test_party_slots_of_the_battle_engine_while_the_party_screen_sorts_the_party(
    callback, slots, monkeypatch
):
    reader = BattleReader.__new__(BattleReader)
    monkeypatch.setattr(reader, "_addr", lambda name: 1, raising=False)
    monkeypatch.setattr(reader, "_read", lambda *a: bytes([0x21, 0x03, 0x45]), raising=False)
    ui = NS(main=NS(callback2=NS(name=callback)))
    assert reader._field_ordered_party(ui, _snapshot()) == slots


@pytest.mark.parametrize("cursor,targets", [
    (0, ["target:1", "target:3"]),  # a normal attack: one of the two foes
    (1, ["target:0", "target:1", "target:2", "target:3"]),  # Helping Hand and the like
])
def test_the_targets_are_those_of_the_move_under_the_cursor(cursor, targets, monkeypatch):
    """gChosenMoveByBattler still names the move of the last turn while the target is chosen."""
    from pokegent.actions.battle import adapter as A

    ally = A.K.MOVE_TARGET_USER_OR_SELECTED | A.K.MOVE_TARGET_FOES_AND_ALLY
    battlers = [
        NS(battler=i, present=True, side="opponent" if i & 1 else "player", species=1, level=9,
           hp_percent=100, chosen_move=99,
           moves=(NS(slot=0, move_id=10), NS(slot=1, move_id=11))) for i in range(4)]
    block = NS(battlers=battlers, battler_at=lambda i: battlers[i], lookups=NS(
        species={}, moves={10: NS(target=0), 11: NS(target=ally), 99: NS(target=ally)}))
    domain = NS(block=block, decision=NS(battler=2))
    ctx = NS(scene=NS(scene_id="battle.double_target"),
             snapshot=NS(ui=NS(battle=NS(move_cursor=(3, 0, cursor, 0)))))
    maker = next(kind for kind in vars(A).values()
                 if isinstance(kind, type) and hasattr(kind, "_targets"))
    monkeypatch.setattr(maker, "_context", lambda *_: {})
    frame = maker.__new__(maker)._targets(ctx, None, domain)
    assert [option.id for option in frame.options] == targets
