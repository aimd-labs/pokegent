"""A battle episode owes exactly one outcome row, whatever the frames in between look like.

The exit frame carries ``gBattleOutcome`` (``BattleBlock.last_outcome``), but only a frame that
positively read the battle gate can say the battle is over. The reader reports a failed gate read
as ``valid=False``; that frame has no evidence either way, and treating it as an exit both loses
the row (the debt is spent) and lets the ROM byte of a LATER battle close an EARLIER episode. The
latch below therefore survives uncertain observations, is bounded so a stale debt cannot outlive
the frame window, and is invalidated by a frame that predates the battle (a restored state).

Both emission paths share the same latch: the sampled ``battle.ended`` scene and the exit frame.
``battle.ended`` -> ``battle.message`` -> ``battle.ended`` inside one battle is one row.

Synthetic snapshots only: nothing here is native evidence.
"""

from types import SimpleNamespace
from typing import Any, cast

from pokegent.actions.battle.state import BattleBlock
from pokegent.events import EventType, MemoryEventLog
from pokegent.games.gen3.firered.reader.battle_reader import BattleSnapshot
from pokegent.games.gen3.firered.reader.schemas import (
    FlagSet,
    Health,
    Player,
    StateSnapshot,
    VarTable,
)
from pokegent.loop import Runner, RunnerConfig
from pokegent.pipeline import Perception, PerceptionKind
from pokegent.state.scenes import SceneResult

WON, LOST = 1, 2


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
    scene_id: str,
    *,
    active: bool = False,
    valid: bool = True,
    outcome: int = 0,
    last_outcome: int = 0,
    seq: int = 0,
    kind: PerceptionKind = PerceptionKind.READY,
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
    block = BattleBlock(
        active=active,
        valid=valid,
        read_errors=() if valid else ("battle gate unknown: no UI evidence",),
        outcome=outcome,
        last_outcome=last_outcome,
    )
    return Perception(
        kind,
        BattleSnapshot.attach(core, block),
        SceneResult(scene_id=scene_id, confidence=1),
    )


def _bound() -> int:
    from pokegent.actions.battle.state import BATTLE_EPISODE_MAX_UNRESOLVED

    return BATTLE_EPISODE_MAX_UNRESOLVED


def _exit_frame(seq: int, last_outcome: int) -> Perception:
    """The overworld frame right after a battle: the gate reads False, the byte is still there."""
    return _perception("field.free", last_outcome=last_outcome, seq=seq)


def test_an_unreadable_exit_frame_does_not_consume_the_episode():
    runner, events = _runner()
    runner._note_scene(_perception("battle.entering", active=True, seq=0))
    runner._note_scene(
        _perception(
            "unknown",
            valid=False,
            kind=PerceptionKind.UNSUPPORTED,
            last_outcome=LOST,  # the byte a failed gate read happens to carry: not evidence
            seq=1,
        )
    )
    runner._note_scene(_exit_frame(2, WON))

    rows = events.of_type(EventType.BATTLE_WON, EventType.BATTLE_LOST)
    assert [row.details["battle_outcome"] for row in rows] == ["won"]
    assert rows[0].details["after_battle"] is True


def test_the_debt_survives_a_bounded_run_of_unreadable_frames():
    limit = _bound()
    runner, events = _runner()
    runner._note_scene(_perception("battle.entering", active=True, seq=0))
    for seq in range(1, limit):
        runner._note_scene(
            _perception("unknown", valid=False, kind=PerceptionKind.UNSUPPORTED, seq=seq)
        )
    runner._note_scene(_exit_frame(limit, WON))

    assert len(events.of_type(EventType.BATTLE_WON)) == 1


def test_past_the_bound_the_debt_is_dropped_instead_of_borrowing_a_later_label():
    limit = _bound()
    runner, events = _runner()
    runner._note_scene(_perception("battle.entering", active=True, seq=0))
    for seq in range(1, limit + 1):
        runner._note_scene(
            _perception("unknown", valid=False, kind=PerceptionKind.UNSUPPORTED, seq=seq)
        )
    runner._note_scene(_exit_frame(limit + 1, WON))

    assert events.of_type(EventType.BATTLE_WON) == []


def test_the_unresolved_bound_is_eight():
    assert _bound() == 8


def test_a_repeated_ended_frame_reports_the_episode_once():
    runner, events = _runner()
    runner._note_scene(_perception("battle.entering", active=True, seq=0))
    runner._note_scene(_perception("battle.ended", active=True, outcome=WON, seq=1))
    runner._note_scene(_perception("battle.message", active=True, seq=2))
    runner._note_scene(_perception("battle.ended", active=True, outcome=WON, seq=3))

    rows = events.of_type(EventType.BATTLE_WON)
    assert len(rows) == 1
    assert "after_battle" not in rows[0].details


def test_unknown_between_active_scenes_does_not_double_report():
    # artguerilla QA counterexample (#747, #868): battle.ended (valid WON, emits) ->
    # unknown (invalid gate, same episode) -> battle.message (active) -> battle.ended
    # (same outcome). The unreadable frame must not retire the spent episode, or the
    # tail re-opens it and the same outcome emits twice.
    runner, events = _runner()
    runner._note_scene(_perception("battle.entering", active=True, seq=0))
    runner._note_scene(_perception("battle.ended", active=True, outcome=WON, seq=1))
    runner._note_scene(
        _perception("unknown", valid=False, kind=PerceptionKind.UNKNOWN, seq=2)
    )
    runner._note_scene(_perception("battle.message", active=True, seq=3))
    runner._note_scene(_perception("battle.ended", active=True, outcome=WON, seq=4))

    rows = events.of_type(EventType.BATTLE_WON)
    assert len(rows) == 1
    assert "after_battle" not in rows[0].details


def test_unsupported_between_active_scenes_does_not_double_report():
    # Same tail with an UNSUPPORTED perception kind between the ended frames.
    runner, events = _runner()
    runner._note_scene(_perception("battle.entering", active=True, seq=0))
    runner._note_scene(_perception("battle.ended", active=True, outcome=WON, seq=1))
    runner._note_scene(
        _perception("unknown", valid=False, kind=PerceptionKind.UNSUPPORTED, seq=2)
    )
    runner._note_scene(_perception("battle.message", active=True, seq=3))
    runner._note_scene(_perception("battle.ended", active=True, outcome=WON, seq=4))

    rows = events.of_type(EventType.BATTLE_WON)
    assert len(rows) == 1


def test_spent_episode_retires_only_on_corroborated_exit():
    # A spent episode survives unreadable frames and is retired only by a real exit
    # frame, not by the unknown noise in between.
    runner, events = _runner()
    runner._note_scene(_perception("battle.entering", active=True, seq=0))
    runner._note_scene(_perception("battle.ended", active=True, outcome=WON, seq=1))
    for seq in range(2, _bound() + 2):
        runner._note_scene(
            _perception("unknown", valid=False, kind=PerceptionKind.UNKNOWN, seq=seq)
        )
    runner._note_scene(_exit_frame(_bound() + 2, WON))

    # Still exactly one row: the silence never retired the spent episode (so the debt
    # could not be closed by a later battle's byte), and the corroborated exit has
    # nothing left to emit (the latch already produced the row).
    rows = events.of_type(EventType.BATTLE_WON)
    assert len(rows) == 1
    assert rows[0].details.get("after_battle") is None


def test_unknown_after_exit_is_a_new_battle_not_a_second_row_of_the_old():
    # An unreadable frame after a spent episode followed by a fresh battle.entering is
    # explicit session invalidation: the next exit must report the NEW battle once,
    # while the old battle kept its single row.
    runner, events = _runner()
    runner._note_scene(_perception("battle.entering", active=True, seq=0))
    runner._note_scene(_perception("battle.ended", active=True, outcome=WON, seq=1))
    runner._note_scene(
        _perception("unknown", valid=False, kind=PerceptionKind.UNSUPPORTED, seq=2)
    )
    runner._note_scene(_perception("battle.entering", active=True, seq=3))
    runner._note_scene(_exit_frame(4, LOST))

    rows = events.of_type(EventType.BATTLE_WON, EventType.BATTLE_LOST)
    assert [row.details["battle_outcome"] for row in rows] == ["won", "lost"]
    assert rows[1].details["after_battle"] is True


def test_a_frame_older_than_the_battle_cannot_close_it():
    runner, events = _runner()
    runner._note_scene(_perception("battle.entering", active=True, seq=10))
    runner._note_scene(_exit_frame(3, WON))

    assert events.of_type(EventType.BATTLE_WON) == []

    runner._note_scene(_perception("battle.entering", active=True, seq=20))
    runner._note_scene(_exit_frame(21, LOST))

    assert len(events.of_type(EventType.BATTLE_LOST)) == 1
    assert events.of_type(EventType.BATTLE_WON) == []


def test_a_failed_outcome_read_does_not_close_the_episode():
    # The reader returns 0 for last_outcome when the byte could not be read; that zero is not a
    # settled outcome, and the episode must still be there when the real label shows up.
    runner, events = _runner()
    runner._note_scene(_perception("battle.entering", active=True, seq=0))
    runner._note_scene(_exit_frame(1, 0))
    runner._note_scene(_exit_frame(2, WON))

    rows = events.of_type(EventType.BATTLE_WON, EventType.BATTLE_LOST)
    assert [row.details["battle_outcome"] for row in rows] == ["won"]


def test_consecutive_battles_report_once_each():
    runner, events = _runner()
    for seq, label, event in ((0, LOST, EventType.BATTLE_LOST), (3, WON, EventType.BATTLE_WON)):
        runner._note_scene(_perception("battle.entering", active=True, seq=seq))
        runner._note_scene(_exit_frame(seq + 1, label))
        assert len(events.of_type(event)) == 1
    assert len(events.of_type(EventType.BATTLE_WON, EventType.BATTLE_LOST)) == 2


def test_an_unresolved_episode_does_not_take_the_next_battles_label():
    runner, events = _runner()
    runner._note_scene(_perception("battle.entering", active=True, seq=0))
    runner._note_scene(
        _perception("unknown", valid=False, kind=PerceptionKind.UNSUPPORTED, seq=1)
    )
    runner._note_scene(_perception("battle.entering", active=True, seq=2))
    runner._note_scene(_exit_frame(3, WON))
    runner._note_scene(_exit_frame(4, WON))

    rows = events.of_type(EventType.BATTLE_WON)
    assert len(rows) == 1
    assert rows[0].details["after_battle"] is True
