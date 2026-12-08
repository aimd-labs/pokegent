"""Exercise a typed warp through the runner, field builder and executor without a ROM."""

import pytest
from test_field_warp_trigger_seam import DEST, SOURCE, _player, _state, _warp
from test_lorelei_cave_door_walk_reach import _execution_snapshot

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ExecutionKind, Tap
from pokegent.actions._exec.registry import ExecutorRegistry, ExecutorSpec, VerifierRegistry
from pokegent.actions.field.builder import FieldBuilder
from pokegent.actions.field.macros import executor_specs
from pokegent.actions.field.verify import verifier_specs
from pokegent.events import EventType, MemoryEventLog
from pokegent.games.gen3.firered.maps.map_behaviors import MB
from pokegent.loop import Runner, RunnerConfig
from pokegent.options.models import ChoiceResult, DecisionFrame, Legality, Option
from pokegent.options.registry import BuildContext
from pokegent.pipeline import Observation, Perception, PerceptionKind
from pokegent.state.scenes import SceneResult

WARP_ID = f"warp:{SOURCE[0]}:{SOURCE[1]}:1"
BATTLE_ID = "battle_continue"


class _Approach:
    def __init__(self, *, land_after, change_goal):
        ladder = _warp(1, 2, 0, 0, behavior=MB["MB_LADDER"], kind="ladder", trigger="step")
        self.source = _state((ladder,), (((2, 0), 2),))
        self.state = self.source
        self.land_after = land_after
        self.change_goal = change_goal
        self.frames = 0
        self.battles = 0
        self.in_battle = False
        self.taps = []
        self.builder = FieldBuilder(field_menu=False)

    def bind_settle(self, _settle):
        pass

    def observe(self):
        snap = _execution_snapshot(self.state, sequence=self.frames + 1, frames=self.frames)
        # Clearing an encounter can change progress evidence independently of the warp.
        player = snap.player.model_copy(update={"money": self.battles})
        snap = snap.model_copy(
            update={
                "player": player,
                "map": None if self.in_battle else self.state,
            }
        )
        scene_id = "battle.message" if self.in_battle else "field.free"
        scene = SceneResult(scene_id=scene_id, confidence=1)
        return Observation(snap, scene)

    def perceive(self, decision_id, previous=None, recent_failed=(), *, confirm=True):
        obs = self.observe()
        if self.in_battle:
            options = (
                Option(
                    id=BATTLE_ID,
                    label="Continue",
                    legality=Legality.LEGAL,
                    executor_ref="test.finish_battle",
                ),
            )
            fingerprint = "sha256:" + f"{self.frames:064x}"
        else:
            draft = self.builder.build(BuildContext(snapshot=obs.snapshot, scene=obs.scene))
            options = draft.options
            fingerprint = draft.state_fingerprint
        frame = DecisionFrame.from_options(
            options,
            decision_id=decision_id,
            run_id="synthetic",
            snapshot_seq=obs.snapshot.snapshot_seq,
            goal_id="reach",
            goal_revision=2 if self.change_goal and self.battles >= 2 else 1,
            scene_id=obs.scene.scene_id,
            scene_confidence=1,
            state_fingerprint=fingerprint,
        )
        return Perception(PerceptionKind.READY, obs.snapshot, obs.scene, frame)

    def tap(self, buttons, hold, wait):
        self.taps.append(buttons)
        self.frames += hold + wait
        if self.in_battle:
            assert buttons == "a"
            self.battles += 1
            self.in_battle = False
            if self.battles == self.land_after:
                self.state = self.source.model_copy(update={"player": _player(2, 1)})
            return
        assert buttons == "up"
        if self.state.player.y == 1:
            self.state = _state((), identity=DEST)
        else:
            self.in_battle = True

    def release_all(self):
        pass

    def decide(self, frame):
        option_id = BATTLE_ID if self.in_battle else WARP_ID
        assert option_id in frame.chooseable_ids()
        return ChoiceResult(option_id=option_id)


@pytest.mark.parametrize(
    ("land_after", "change_goal"),
    [(None, False), (1, False), (3, True)],
    ids=["repeated", "transient", "new_objective_revision"],
)
def test_typed_warp_replans_after_battle_but_bounded_on_repeat(land_after, change_goal):
    io = _Approach(land_after=land_after, change_goal=change_goal)
    events = MemoryEventLog("synthetic")
    executors, verifiers = ExecutorRegistry(), VerifierRegistry()
    for spec in executor_specs():
        executors.register(spec)
    for spec in verifier_specs():
        verifiers.register(spec)
    executors.register(
        ExecutorSpec(
            "test.finish_battle",
            ExecutionKind.ATOMIC,
            lambda _ctx: Tap("a"),
            allowed_scenes=frozenset({"battle.message", "field.free"}),
        )
    )
    runner = Runner(
        decider=io,
        executor=Executor(io, executors, verifiers, perceiver=io),
        events=events,
        perceiver=io,
        config=RunnerConfig(
            no_progress_limit=2, max_steps=8 if land_after is None else 2 * land_after + 1
        ),
    )

    summary = runner.run()

    interrupts = events.of_type(EventType.ACTION_INTERRUPTED)
    assert interrupts[0].details["option_id"] == WARP_ID
    assert (
        interrupts[0].details["reason"].startswith("field approach interrupted by 'battle.message'")
    )
    if land_after is None:
        assert summary.stop_reason == "no_progress"
        assert summary.stop_details["reason"] == "warp_battle_retry_limit"
        assert summary.stop_details["option_id"] == WARP_ID
        assert len(interrupts) == io.battles == 2
        assert io.taps == ["up", "a", "up", "a"]
        rejected = events.of_type(EventType.OPTION_REJECTED)
        assert [e.details["reason"] for e in rejected] == ["warp_battle_retry_limit"]
    else:
        assert len(interrupts) == io.battles == land_after
        assert io.taps == ["up", "a"] * land_after + ["up"]
        assert any(
            e.details["option_id"] == WARP_ID and e.details["verified"] is True
            for e in events.of_type(EventType.ACTION_VERIFIED)
        )
