"""A saveblock read that races a map load must not announce a pause.

Live evidence (archived run, 21 reads): the reader can catch the player struct before the
map load rewrites it, so the snapshot fails ``player/position_out_of_range`` alongside the
money/coins/bag validators that are already known transients. Every one of those 21 reads
cleared on the first settle-and-reread, yet each logged ``runtime.paused`` (dashboard state
"paused") before retrying.

Nothing here is native evidence: synthetic snapshots and a stand-in executor, no ROM, save,
network, provider or wall clock. Pinned contracts: the position race is transient exactly
like money, coins and the bag slots, a pause is announced only when the bounded reread
cannot recover, and a read that stays invalid still pauses and escalates.
"""

from types import SimpleNamespace

from pokegent.actions._exec.models import ActionResult
from pokegent.errors import ErrorCode
from pokegent.events import EventType, MemoryEventLog
from pokegent.games.gen3.firered.reader.schemas import (
    FlagSet,
    Health,
    Player,
    ReadError,
    StateSnapshot,
    VarTable,
)
from pokegent.loop import RecordingEscalationSink, Runner
from pokegent.pipeline import (
    TRANSIENT_INVALID_CODES,
    Perception,
    PerceptionKind,
    is_transient_invalid,
)
from pokegent.state.scenes import SceneResult

SCENE = "field.free"
POSITION_RACE = (
    ("player", "position_out_of_range"),
    ("player", "money_out_of_range"),
    ("player", "coins_out_of_range"),
    ("bag", "bag_slot_invalid"),
)


def _race_snapshot(errors=POSITION_RACE):
    return StateSnapshot.create(
        rom_profile="synthetic",
        snapshot_seq=1,
        emulator_frame=0,
        player=None,
        health=Health(
            valid=False,
            read_errors=tuple(
                ReadError(subsystem=subsystem, code=code, message="invented read failure")
                for subsystem, code in errors
            ),
        ),
        flags=None,
        vars=None,
    )


def _settled_snapshot():
    return StateSnapshot.create(
        rom_profile="synthetic",
        snapshot_seq=2,
        emulator_frame=1,
        player=Player(
            name="Test", gender="male", tid=0, sid=0, map_group=3, map_num=18,
            map_layout_id=0, x=12, y=4, money=100, coins=0,
        ),
        health=Health(valid=True, read_errors=()),
        flags=FlagSet(set_ids=()),
        vars=VarTable(nonzero=()),
    )


def _invalid():
    return Perception(
        PerceptionKind.INVALID, _race_snapshot(),
        SceneResult(scene_id=SCENE, confidence=1),
    )


def _ready():
    return Perception(
        PerceptionKind.READY, _settled_snapshot(),
        SceneResult(scene_id=SCENE, confidence=1),
    )


def _runner(events, reread):
    """Runner wired only enough to drive the invalid-read path under test."""
    executor = SimpleNamespace(
        perceiver=True,
        last_emulator_frame=None,
        bind_perceiver=lambda _perceiver: None,
        executors={},
        actor=None,
        settle=lambda frames: None,
        execute=lambda frame, option: ActionResult.rejected(
            ErrorCode.E_EMULATOR, "unused", option_id=option
        ),
    )
    runner = Runner(
        decider=SimpleNamespace(supervisor_control=False, external_control=False),
        executor=executor,
        events=events,
        perceiver=SimpleNamespace(transient_codes=TRANSIENT_INVALID_CODES),
        escalation=RecordingEscalationSink(),
    )
    runner._perceive = reread
    return runner


def test_position_race_is_transient_like_its_siblings():
    assert is_transient_invalid(_race_snapshot())
    assert is_transient_invalid(_race_snapshot((("player", "position_out_of_range"),)))
    # An unrelated read failure still counts as real.
    assert not is_transient_invalid(_race_snapshot((("player", "position_out_of_range"),
                                                    ("species", "unknown_id"))))


def test_recovered_read_race_announces_no_pause():
    events = MemoryEventLog("synthetic")
    result = _runner(events, _ready)._recover_invalid(_invalid())

    assert result is not None and result.kind is PerceptionKind.READY
    assert not events.of_type(EventType.RUNTIME_PAUSED)
    assert events.of_type(EventType.RUNTIME_RECOVERED)


def test_read_that_stays_invalid_still_pauses_and_escalates():
    events = MemoryEventLog("synthetic")
    result = _runner(events, _invalid)._recover_invalid(_invalid())

    assert result is None
    assert events.of_type(EventType.RUNTIME_PAUSED)
    assert events.of_type(EventType.RUNTIME_BLOCKED)
