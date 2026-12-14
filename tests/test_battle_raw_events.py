"""Raw battle HP belongs only in operator events, never in the model's frame."""

import json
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


def _battler(index, hp, max_hp, species, moves=(), last_move=0, chosen_move=0,
             status1=0, status2=0, types=(0, 0), protect_uses=0):
    raw = bytearray(S.BM_SIZE)
    struct.pack_into("<H", raw, 0, species)
    raw[0x18:0x20] = bytes([6] * 8)
    struct.pack_into("<H", raw, 0x28, hp)
    raw[0x2A] = 50
    struct.pack_into("<H", raw, 0x2C, max_hp)
    struct.pack_into("<I", raw, S.BM_STATUS1, status1)
    struct.pack_into("<I", raw, S.BM_STATUS2, status2)
    raw[S.BM_TYPE1], raw[S.BM_TYPE2] = types
    if moves:
        ids = [move_id for move_id, _ in moves] + [0] * (S.MOVE_SLOTS - len(moves))
        pps = [pp for _, pp in moves] + [0] * (S.MOVE_SLOTS - len(moves))
        struct.pack_into("<4H", raw, S.BM_MOVES, *ids)
        raw[S.BM_PP : S.BM_PP + S.MOVE_SLOTS] = bytes(pps)
    return S.Battler(
        battler=index, side="opponent" if index & 1 else "player", present=True,
        status3=0, last_move=last_move, chosen_move=chosen_move,
        disable=S.DisableInfo(protect_uses=protect_uses),
        **S.decode_battle_mon(bytes(raw)),
    )


def _perception(flags=0, scene_id="battle.action", hp=137, player=(), foe=(), bag=()):
    block = S.BattleBlock(
        active=True, type_flags=flags, kind="wild", battlers_count=2,
        input_battlers=(0,),
        battlers=(
            _battler(0, 81, 123, 6, moves=((89, 15), (33, 20)), last_move=89, chosen_move=89,
                     **dict(player)),
            _battler(1, hp, 197, 145, last_move=65, chosen_move=65, **dict(foe)),
        ),
    )
    snapshot = NS(
        battle=block, snapshot_seq=42, party=(), bag=bag, player=NS(badges=()),
    )
    scene = SceneResult(scene_id=scene_id, confidence=1)
    draft = BattleBuilder().build(BuildContext(snapshot=snapshot, scene=scene))
    frame = DecisionFrame.from_options(
        draft.options, decision_id="synthetic-42", run_id="synthetic", snapshot_seq=42,
        scene_id=scene_id, scene_confidence=1, state_fingerprint=draft.state_fingerprint,
        context=draft.context,
    )
    return Perception(PerceptionKind.READY, snapshot, scene, frame)


def _emit(perception):
    events = MemoryEventLog("synthetic")
    runner = Runner(
        decider=NS(), executor=NS(perceiver=object()), perceiver=NS(), events=events,
    )
    runner._emit_options_built(perception)
    return events.of_type(EventType.OPTIONS_BUILT)[0].model_dump(mode="json")


@pytest.mark.parametrize("flags", [0, 0x1000], ids=["wild", "scripted-legendary"])
@pytest.mark.parametrize("scene_id", ["battle.action", "battle.moves_ui"])
def test_options_event_records_raw_hp_without_exposing_it_in_frame(flags, scene_id):
    perception = _perception(flags, scene_id)
    before = perception.frame.model_dump_json()
    event = _emit(perception)
    assert event["details"]["battle_raw"] == {
        "foe": {"battler": 1, "species": 145, "hp": 137, "max_hp": 197,
                "level": 50, "status1": 0, "status2": 0, "type1": 0, "type2": 0,
                "last_move": 65, "chosen_move": 65, "protect_uses": 0},
        "player_active": {"battler": 0, "hp": 81, "max_hp": 123, "species": 6,
                          "status1": 0, "status2": 0,
                          "moves": [[0, 89, 15], [1, 33, 20]],
                          "last_move": 89, "chosen_move": 89},
        "battle_type_flags": flags, "kind": "wild",
        "bag": [], "bag_pockets": [], "snapshot_seq": 42,
    }
    # Size guard on the operator payload: two move-id lists plus the ran-move ids and status
    # words stay compact (it is emitted on every options build).
    assert len(json.dumps(event["details"]["battle_raw"], separators=(",", ":"))) < 520
    assert event["public_visibility"] is False
    assert perception.frame.model_dump_json() == before
    # Player HP is observable; exact foe HP and maximum are hidden from context and all facts.
    assert "battle_raw" not in before
    assert "137" not in before and "197" not in before


def test_battle_raw_names_the_move_that_ran_so_a_null_turn_is_attributable():
    """Slot ids alone (`move:0`) cannot name the move; a nullified turn needs move identity."""
    event = _emit(_perception())
    raw = event["details"]["battle_raw"]
    # `gChosenMoveByBattler` / `gLastMoves` for both battlers: the move the game actually ran.
    assert raw["player_active"]["last_move"] == 89
    assert raw["player_active"]["chosen_move"] == 89
    assert raw["foe"]["last_move"] == 65
    # The player's slot -> move mapping makes `option_id="move:N"` resolvable after the fact.
    assert raw["player_active"]["moves"] == [[0, 89, 15], [1, 33, 20]]
    # Unused slots are omitted rather than emitted as move 0.
    assert all(move_id for _, move_id, _ in raw["player_active"]["moves"])


def test_battle_raw_carries_the_actor_status_so_a_null_turn_is_attributable():
    """A committed `move:N` that changed nothing needs the actor's own status words.

    Move verification is commit-only, so "0 damage" and "could not act" look identical in the
    trace. The player's status1/status2 (asleep, paralysed, frozen, flinched, confused) and the
    foe's type pair (move immunity) plus its Protect counter are what separate a damage
    application bug from a turn the cartridge never let the mon take.
    """
    perception = _perception(
        player={"status1": 7, "status2": 0x10},  # sleep counter 7, confused
        foe={"types": (7, 3), "status2": 0, "protect_uses": 1},  # Gastly: ghost/poison, Protects
    )
    before = perception.frame.model_dump_json()
    raw = _emit(perception)["details"]["battle_raw"]
    assert raw["player_active"]["status1"] == 7
    assert raw["player_active"]["status2"] == 0x10
    assert (raw["foe"]["type1"], raw["foe"]["type2"]) == (7, 3)
    assert raw["foe"]["status2"] == 0
    assert raw["foe"]["protect_uses"] == 1
    # A sensitive status read must stay out of the model's frame, like the HP it accompanies.
    assert perception.frame.model_dump_json() == before
    assert "status1" not in before and "protect" not in before


def test_battle_raw_tracks_each_new_snapshot():
    first = _perception()
    second = _perception(hp=1)
    second.snapshot.snapshot_seq = 43
    second = Perception(
        second.kind, second.snapshot, second.scene,
        second.frame.model_copy(update={"snapshot_seq": 43}),
    )
    assert _emit(first)["details"]["battle_raw"]["foe"]["hp"] == 137
    raw = _emit(second)["details"]["battle_raw"]
    assert raw["foe"]["hp"] == 1 and raw["snapshot_seq"] == 43


@pytest.mark.parametrize("scene_id,missing_block", [("field.free", False), ("battle.action", True)])
def test_no_raw_payload_for_field_scene_or_missing_battle_block(scene_id, missing_block):
    perception = _perception()
    if missing_block:
        del perception.snapshot.battle
    perception = Perception(
        perception.kind, perception.snapshot, perception.scene,
        perception.frame.model_copy(update={"scene_id": scene_id}),
    )
    assert "battle_raw" not in _emit(perception)["details"]


def test_battle_raw_records_the_bag_so_a_missing_ball_option_is_explainable():
    """No `ball:` option is ambiguous: empty poke_balls pocket, a pocket misdecode, filtered out."""
    bag = (
        NS(pocket="items", items=(NS(item_id=23, quantity=2), NS(item_id=15, quantity=0))),
        NS(pocket="poke_balls", items=(NS(item_id=2, quantity=7),)),
        NS(pocket="key_items", items=()),
    )
    raw = _emit(_perception(bag=bag))["details"]["battle_raw"]
    assert raw["bag"] == [[2, 7, "poke_balls"], [23, 2, "items"]]
    # An empty stake list must not read as "bag unknown": the pockets are named separately.
    assert raw["bag_pockets"] == ["items", "key_items", "poke_balls"]
