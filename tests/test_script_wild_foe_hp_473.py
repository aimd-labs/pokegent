"""#473 regression: a script-started legendary battle shows the foe's REAL HP, not a stale 100%.

Reported (live-0370, Zapdos): during a ``setwildbattle`` (script-started) legendary fight the
battle frame's foe HP bar stayed at 100% through a False Swipe and four ball throws, so the
coach could not see that Zapdos was already at 1 HP and over-hit it.

Diagnosis (current main): the battle frame reads ``view.opponent.hp_percent`` from
``gBattleMons[foe]`` (the BattlePokemon struct, which ``deal_damage`` writes live), NOT from a
stale ``gEnemyParty`` slot. A script-started battle (type_flags SETWILD, ``0x1000``) is not
special-cased: the same reader path serves wild and scripted battles. A "read the foe HP from
gEnemyParty" override would REGRESS normal wild battles, so no source change is correct here.

These tests guard the exact reported failure mode: a script-started battle whose foe HP has
dropped must show the real percentage in the frame (and the real exact HP in the private
``battle_raw`` operator event -- the redirect that #474 added). They pass GREEN on unmodified
main; that is the point. They pin the correct behaviour so a future stale-HP override is caught.

The catch estimate is computed from the same real ``hp_pct`` (``opponent_battler`` passes
``hp_pct=float(o.hp_percent)`` to the catch math), so a real HP drop yields a matching catch
estimate; the estimate itself needs the ROM species table and is not asserted here.
"""

import struct
from types import SimpleNamespace as NS

import pytest

from pokegent.actions.battle import state as S
from pokegent.actions.battle.builder import BattleBuilder
from pokegent.events import EventType, MemoryEventLog
from pokegent.loop import Runner
from pokegent.options.models import DecisionFrame
from pokegent.options.registry import BuildContext
from pokegent.pipeline import Perception, PerceptionKind
from pokegent.state.scenes import SceneResult

GREAT_BALL = 4


def _battler(index, hp, max_hp, species):
    """One ``gBattleMons`` entry, built from the same byte layout the reader decodes."""
    raw = bytearray(S.BM_SIZE)
    struct.pack_into("<H", raw, 0, species)
    raw[0x18:0x20] = bytes([6] * 8)
    struct.pack_into("<H", raw, 0x28, hp)
    raw[0x2A] = 50
    struct.pack_into("<H", raw, 0x2C, max_hp)
    return S.Battler(
        battler=index, side="opponent" if index & 1 else "player", present=True,
        status3=0, **S.decode_battle_mon(bytes(raw)),
    )


def _perception(flags, foe_hp, foe_max_hp=152):
    block = S.BattleBlock(
        active=True, type_flags=flags, kind="wild", battlers_count=2,
        input_battlers=(0,),
        battlers=(_battler(0, 81, 123, 6), _battler(1, foe_hp, foe_max_hp, 145)),
    )
    bag = (NS(pocket="poke_balls", items=(NS(item_id=GREAT_BALL, quantity=10),)),)
    snapshot = NS(battle=block, snapshot_seq=42, party=(), bag=bag,
                  player=NS(badges=()), pokedex=None)
    scene = SceneResult(scene_id="battle.action", confidence=1)
    draft = BattleBuilder().build(BuildContext(snapshot=snapshot, scene=scene))
    frame = DecisionFrame.from_options(
        draft.options, decision_id="synthetic-42", run_id="synthetic", snapshot_seq=42,
        scene_id="battle.action", scene_confidence=1, state_fingerprint=draft.state_fingerprint,
        context=draft.context)
    return Perception(PerceptionKind.READY, snapshot, scene, frame)


def _emit(perception):
    events = MemoryEventLog("synthetic")
    runner = Runner(decider=NS(), executor=NS(perceiver=object()), perceiver=NS(), events=events)
    runner._emit_options_built(perception)
    return events.of_type(EventType.OPTIONS_BUILT)[0].model_dump(mode="json")


@pytest.mark.parametrize("flags", [0, 0x1000], ids=["wild", "scripted-legendary"])
def test_script_battle_frame_shows_real_foe_hp_not_stale_100(flags):
    """A foe at 3/152 HP reads as 1% in the frame, for wild AND script-started battles."""
    p = _perception(flags, 3)
    assert p.frame.context["foe_hp_percent"] == 1
    # the ball option's model-facing description carries the same real percentage
    ball = next(o for o in p.frame.options if o.id.startswith("ball:"))
    assert "HP 1%" in ball.description
    # and it is not the stale full-HP value the report described
    assert p.frame.context["foe_hp_percent"] != 100


@pytest.mark.parametrize("flags", [0, 0x1000], ids=["wild", "scripted-legendary"])
def test_script_battle_full_hp_reads_100(flags):
    """Control: a full-HP foe reads 100% (the bar never reads empty above 0 HP)."""
    p = _perception(flags, 152)
    assert p.frame.context["foe_hp_percent"] == 100


@pytest.mark.parametrize("flags", [0, 0x1000], ids=["wild", "scripted-legendary"])
def test_script_battle_raw_event_records_real_exact_foe_hp(flags):
    """The private battle_raw operator event (the #474 redirect) records the real exact HP."""
    p = _perception(flags, 3)
    foe = _emit(p)["details"]["battle_raw"]["foe"]
    assert foe["hp"] == 3
    assert foe["max_hp"] == 152
    assert foe["species"] == 145
