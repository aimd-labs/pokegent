"""A battle that ends without a sampled ``battle.ended`` frame must still report its outcome.

The live runs prove the gap: ``live-0764`` entered 18 battles and never landed a frame on
``battle.ended``, so ``battle.won|lost|fled`` stayed at zero although the battles ended. The
outcome byte is set by the ROM when the battle ends and cleared only when the NEXT battle starts,
so it is still readable on the exit frame: the block carries it as ``last_outcome`` (``outcome``
stays the in-battle field) and the runner closes the episode from it once, the first time the
scene family leaves ``battle.*``.
"""

from types import SimpleNamespace
from typing import Any, cast

from pokegent.actions.battle.state import BattleBlock
from pokegent.events import EventType, MemoryEventLog
from pokegent.games.gen3.firered.reader.battle_reader import BattleReader, BattleSnapshot
from pokegent.games.gen3.firered.reader.schemas import (
    FlagSet,
    Health,
    Player,
    StateSnapshot,
    VarTable,
)
from pokegent.games.gen3.firered.reader.ui_schemas import (
    FieldEvidence,
    MainEvidence,
    MenuEvidence,
    ScriptEvidence,
    TaskEvidence,
    TextEvidence,
    UiEvidence,
)
from pokegent.games.gen3.firered.rom.rom_data import load_profiles
from pokegent.loop import Runner, RunnerConfig
from pokegent.pipeline import Perception, PerceptionKind
from pokegent.state.scenes import SceneResult

WON, LOST = 1, 2


def _ui() -> UiEvidence:
    return UiEvidence(
        valid=True,
        main=MainEvidence(valid=True, confidence=1.0, in_battle=False),
        tasks=TaskEvidence(valid=True, confidence=1.0, active=(), signatures=(), count=0),
        text=TextEvidence(valid=True, confidence=1.0),
        script=ScriptEvidence(valid=True, confidence=1.0),
        menu=MenuEvidence(valid=True, confidence=1.0),
        field=FieldEvidence(valid=True, confidence=1.0),
    )


def _runner() -> tuple[Runner, MemoryEventLog]:
    events = MemoryEventLog("synthetic")
    runner = Runner(
        decider=cast(Any, SimpleNamespace(decide=lambda frame: None)),
        executor=cast(
            Any,
            SimpleNamespace(perceiver=True, last_emulator_frame=None, execute=lambda *a, **k: None),
        ),
        events=events,
        perceiver=cast(Any, SimpleNamespace(perceive=lambda *a, **k: None)),
        config=RunnerConfig(max_steps=1),
    )
    return runner, events


def _perception(
    scene_id: str, *, active: bool = False, outcome: int = 0, last_outcome: int = 0, seq: int = 0
) -> Perception:
    core = StateSnapshot.create(
        rom_profile="synthetic",
        snapshot_seq=seq,
        health=Health(valid=True),
        player=Player(
            name="Test",
            gender="male",
            tid=0,
            sid=0,
            map_group=0,
            map_num=0,
            map_layout_id=0,
            x=0,
            y=0,
            money=0,
            coins=0,
        ),
        flags=FlagSet(),
        vars=VarTable(),
    )
    block = BattleBlock(active=active, outcome=outcome, last_outcome=last_outcome)
    return Perception(
        PerceptionKind.READY,
        BattleSnapshot.attach(core, block),
        SceneResult(scene_id=scene_id, confidence=1),
    )


def test_battle_never_sampled_as_ended_still_reports_its_outcome():
    runner, events = _runner()
    runner._note_scene(_perception("battle.animation", active=True, seq=0))
    runner._note_scene(_perception("battle.message", active=True, seq=1))
    runner._note_scene(_perception("field.free", last_outcome=WON, seq=2))

    rows = events.of_type(EventType.BATTLE_WON)
    assert len(rows) == 1
    assert rows[0].details["battle_outcome"] == "won"
    assert rows[0].details["after_battle"] is True
    assert rows[0].outcome == "won"


def test_each_battle_reports_its_own_outcome_from_the_exit_frame():
    runner, events = _runner()
    runner._note_scene(_perception("battle.faint", active=True, seq=0))
    runner._note_scene(_perception("field.free", last_outcome=LOST, seq=1))
    runner._note_scene(_perception("battle.entering", active=True, seq=2))
    runner._note_scene(_perception("field.free", last_outcome=WON, seq=3))

    assert len(events.of_type(EventType.BATTLE_LOST)) == 1
    assert len(events.of_type(EventType.BATTLE_WON)) == 1


def test_a_sampled_battle_ended_row_is_not_reported_twice():
    runner, events = _runner()
    runner._note_scene(
        _perception("battle.ended", active=True, outcome=WON, last_outcome=WON, seq=0)
    )
    runner._note_scene(_perception("field.free", last_outcome=WON, seq=1))

    rows = events.of_type(EventType.BATTLE_WON)
    assert len(rows) == 1
    assert "after_battle" not in rows[0].details


def test_an_unlabelled_battle_ended_frame_still_reports_from_the_exit_frame():
    runner, events = _runner()
    runner._note_scene(_perception("battle.entering", active=True, seq=0))
    runner._note_scene(_perception("battle.ended", active=True, outcome=0, seq=1))
    runner._note_scene(_perception("field.free", last_outcome=LOST, seq=2))

    rows = events.of_type(EventType.BATTLE_LOST)
    assert len(rows) == 1
    assert rows[0].details["after_battle"] is True


def test_a_label_left_over_from_before_the_run_reports_nothing():
    runner, events = _runner()
    runner._note_scene(_perception("field.free", last_outcome=WON, seq=0))
    runner._note_scene(_perception("field.scripted_movement", last_outcome=WON, seq=1))

    assert events.of_type(EventType.BATTLE_WON, EventType.BATTLE_LOST) == []


def test_the_reader_carries_the_last_outcome_outside_a_battle():
    profile = load_profiles().get("firered-us-rev0")
    assert profile is not None

    class Port:
        def read_u8(self, addr: int) -> int:
            return WON

        def read_u16(self, addr: int) -> int:
            return WON

        def read_u32(self, addr: int) -> int:
            return WON

        def read_range(self, addr: int, size: int) -> bytes:
            return bytes([WON] * size)

    block = BattleReader(cast(Any, Port()), profile).read(_ui())

    assert block.active is False
    assert block.outcome == 0  # no in-battle claim is fabricated
    assert block.last_outcome == WON
