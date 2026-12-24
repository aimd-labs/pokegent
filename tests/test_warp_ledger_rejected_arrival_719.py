"""A rejected warp arrival must not clear prior failures on the warp key (Refs #719).

The field macro used to call ``ledger.record_success`` the moment a planned warp's map key
matched the destination -- before the executor's destination-tile verifier ran.  A warp that
landed on the destination map but on the wrong tile then reported ``E_POSTCONDITION_NOT_MET``
while every prior failure for that option had already vanished.

These tests drive the actual runner/ledger contract: one shared ``AttemptLedger`` is wired to a
real ``Perceiver``/``FieldBuilder`` and to a real ``Executor`` running the real field executor
specs and verifiers, so the success/failure decision that retires the shared row is the
executor's verdict, not an assumed one.

Invented map data only: no ROM tables, names or captured snapshots.
"""

from types import SimpleNamespace

from test_field_warp_trigger_seam import DEST, SOURCE, _player, _state, _warp
from test_lorelei_cave_door_walk_reach import _execution_snapshot

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus
from pokegent.actions._exec.registry import ExecutorRegistry, VerifierRegistry
from pokegent.actions.field.attempts import AttemptLedger, capability_signature
from pokegent.actions.field.builder import FieldBuilder
from pokegent.actions.field.macros import executor_specs
from pokegent.actions.field.verify import verifier_specs
from pokegent.errors import ErrorCode
from pokegent.events import MemoryEventLog
from pokegent.games.gen3.firered.maps.map_behaviors import MB
from pokegent.goals.source import GoalView
from pokegent.loop import Runner, RunnerConfig
from pokegent.options.registry import BuilderRegistry
from pokegent.pipeline import Perceiver
from pokegent.state.scenes import DetectorRegistry, FunctionDetector, PriorityClass, SceneResult

WARP_ID = f"warp:{SOURCE[0]}:{SOURCE[1]}:1"
FIELD = SceneResult(scene_id="field.free", confidence=1)


class _LandingIO:
    """A ladder two tiles north of the player; one press lands on the destination map.

    ``landing_warp`` is the destination map's own warp row: ``(2, 2)`` matches the player's
    arrival tile (a verified landing), anything else puts the row elsewhere so the
    destination-tile verifier rejects the arrival (``arrival_tile_mismatch``).
    """

    def __init__(self, *, landing_warp=(2, 2)):
        ladder = _warp(1, 2, 0, 0, behavior=MB["MB_LADDER"], kind="ladder", trigger="step")
        self.map_state = _state((ladder,), (((2, 0), 2),))
        self.map_state = self.map_state.model_copy(update={"player": _player(2, 2)})
        self.landing_warp = landing_warp
        self.frames = 0
        self.taps = []
        self.warped = False

    def bind_settle(self, _settle):
        pass  # pragma: no cover - executor hook, nothing to do

    def bind_goal(self, _goal):
        pass  # pragma: no cover - executor hook, nothing to do

    def release_all(self):
        pass  # pragma: no cover - executor hook, nothing to do

    def tap(self, buttons, hold, wait):
        self.taps.append(buttons)
        self.frames += hold + wait
        if self.warped:
            return
        player = self.map_state.player
        if player is None:
            return
        if player.facing != "N":
            # A turn, not a step: the game only walks on a facing that matches the press.
            self.map_state = self.map_state.model_copy(
                update={"player": player.model_copy(update={"facing": "N"})}
            )
            return
        self.warped = True
        # The destination map's own warp row; the player lands at the default tile (2, 2).
        warps = (
            _warp(
                0, self.landing_warp[0], self.landing_warp[1], 0,
                behavior=MB["MB_LADDER"], kind="ladder", trigger="step", dest=SOURCE,
            ),
        )
        self.map_state = _state(warps, identity=DEST)

    def advance_frames(self, frames):
        self.frames += frames


def _runner(ledger, landing_warp):
    """A real runner/ledger contract fixture: shared ledger, real builders and executors."""
    io = _LandingIO(landing_warp=landing_warp)
    source = SimpleNamespace()
    source.snapshot = _execution_snapshot(io.map_state, sequence=1, frames=0)
    source.read_snapshot = lambda: _execution_snapshot(
        io.map_state, sequence=io.frames + 1, frames=io.frames
    )
    goals = SimpleNamespace(view=GoalView("invented_goal", revision=1))
    goals.current = lambda: goals.view
    builders = BuilderRegistry()
    builders.register_family("field", FieldBuilder(ledger, field_menu=False))
    verifiers = VerifierRegistry()
    for spec in verifier_specs():
        verifiers.register(spec)
    builders.bind_verifiers(verifiers)
    detectors = DetectorRegistry([
        FunctionDetector("synthetic", PriorityClass.FIELD, lambda _: FIELD),
    ])
    perceiver = Perceiver(source, detectors, builders, goal=goals)
    executors = ExecutorRegistry()
    for spec in executor_specs(ledger=ledger):
        executors.register(spec)
    executor = Executor(
        io, executors, verifiers, perceiver=perceiver, interrupt_requested=lambda: False,
    )
    runner = Runner(
        perceiver=perceiver,
        executor=executor,
        decider=SimpleNamespace(),
        events=MemoryEventLog("synthetic"),
        config=RunnerConfig(no_progress_window=64),
    )
    return runner, io


def _seed_failures(ledger, snapshot, count=2):
    state = snapshot.map
    key = ledger.key(
        WARP_ID,
        (state.identity.group, state.identity.number),
        capability_signature(snapshot),
    )
    for _ in range(count):
        ledger.record_failure(key, "prior_warp_failure")
    assert ledger.failures(key) == count
    return key


def test_a_rejected_arrival_keeps_prior_failures_on_the_warp_key():
    """Landing on the destination map at the *wrong* tile must not retire earlier failures."""
    ledger = AttemptLedger()
    runner, io = _runner(ledger, landing_warp=(0, 4))
    frame = runner._perceive().frame
    warp = frame.get(WARP_ID)
    assert warp is not None and warp.chooseable, [o.id for o in frame.options]

    key = _seed_failures(ledger, runner._last_snapshot, count=2)

    result = runner.executor.execute(frame, WARP_ID)
    assert io.taps  # the macro really ran through the executor
    assert result.status is ActionStatus.UNCERTAIN
    assert result.error_code is ErrorCode.E_POSTCONDITION_NOT_MET
    assert "arrival_tile_mismatch" in ((result.failure_reason or "") or "")

    runner._record_result(frame, WARP_ID, result)

    # The rejected arrival is NOT a success: both prior failures must survive.
    assert ledger.failures(key) == 2


def test_a_verified_landing_still_retires_prior_failures():
    """Landing on the right tile verifies APPLIED and clears the shared row as before."""
    ledger = AttemptLedger()
    runner, io = _runner(ledger, landing_warp=(2, 2))
    frame = runner._perceive().frame
    warp = frame.get(WARP_ID)
    assert warp is not None and warp.chooseable, [o.id for o in frame.options]

    key = _seed_failures(ledger, runner._last_snapshot, count=2)

    result = runner.executor.execute(frame, WARP_ID)
    assert io.taps
    assert result.status is ActionStatus.APPLIED

    runner._record_result(frame, WARP_ID, result)

    # A verified warp landing is a success: prior failures are retired.
    assert ledger.failures(key) == 0
