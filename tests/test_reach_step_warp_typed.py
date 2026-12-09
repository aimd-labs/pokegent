"""A reach objective may name a step-trigger cave entrance that cannot be stood on.

The entrance tile is a proven static step warp, so the avatar reaches it from the adjacent
stand: the typed ``field.enter_warp`` option and the objective's coordinate tile option both
finish with the same press onto the door.  Execute both through the real builder/executor
seam without letting the coordinate path smuggle the map change (issue #571).

RED (before the macro fix): after the final press onto the door, ``walk_to`` assigned the
``_adopt`` outcome string to ``walk.obs`` and then dereferenced ``walk.obs.scene`` in
``_wait_out_unknown``, so the executor returned ``E_EMULATOR`` instead of a verified warp.
GREEN: the offered warp at the named step-trigger entrance is chooseable, and both it and
the objective tile option execute to a verified destination-map arrival.
"""
import pytest
from test_lorelei_cave_door_walk_reach import (
    WALL,
    _builder_state,
    _execution_snapshot,
    _obj,
)
from test_probe_primitives import snapshot as base_snapshot

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus
from pokegent.actions._exec.registry import ExecutorRegistry, VerifierRegistry
from pokegent.actions.field import verify as FV
from pokegent.actions.field.builder import FieldBuilder
from pokegent.actions.field.macros import FieldMacros
from pokegent.options.models import DecisionFrame
from pokegent.options.registry import BuildContext
from pokegent.pipeline import Observation, Perception, PerceptionKind
from pokegent.state.scenes import SceneResult


def _impassable_entrance():
    """Lorelei cave-door geometry with collision set on the entrance tile (4,1)."""
    state = _builder_state(warp_xy=(4, 1), player_xy=(4, 2))
    blocks = list(state.grid.blocks)
    blocks[(1 + 7) * 31 + (4 + 7)] = WALL
    state = state.model_copy(
        update={"grid": state.grid.model_copy(update={"blocks": tuple(blocks)})}
    )
    return state.model_copy(
        update={"player": state.player.model_copy(update={"facing": "N"})}
    )


def _draft(state, option_id=None):
    builder = FieldBuilder(field_menu=False, objectives=lambda _g: _obj())
    draft = builder.build(
        BuildContext(
            snapshot=base_snapshot().model_copy(update={"map": state}),
            scene=SceneResult(scene_id="field.free", confidence=1, detector="synthetic"),
            goal_id="reach_lorelei",
        )
    )
    if option_id is None:
        return draft
    option = next(option for option in draft.options if option.id == option_id)
    return option


def _frame(state, option):
    return DecisionFrame(
        decision_id="reach-typed-step-warp",
        run_id="synthetic",
        snapshot_seq=1,
        scene_id="field.free",
        scene_confidence=1,
        state_fingerprint="sha256:" + "0" * 64,
        options=(option,),
    )


class _TypedDoorIO:
    """Revalidate through the production builder, then land on the destination map."""

    def __init__(self, source, landing, *, option_id="warp:13:0:1"):
        self.source = source
        self.landing = landing
        self.option_id = option_id
        self.state = source
        self.frames = 0
        self.taps = []
        self.scene = SceneResult(scene_id="field.free", confidence=1, detector="synthetic")

    def bind_settle(self, settle):
        pass

    def observe(self):
        return Observation(
            _execution_snapshot(self.state, sequence=2 + self.frames, frames=self.frames),
            self.scene,
        )

    def perceive(self, *, decision_id, confirm):
        assert not confirm
        obs = self.observe()
        option = _draft(self.source, self.option_id)
        return Perception(
            PerceptionKind.READY,
            obs.snapshot,
            obs.scene,
            _frame(self.source, option),
        )

    def tap(self, buttons, hold, wait):
        self.taps.append(buttons)
        self.frames += hold + wait
        assert buttons == "up"
        self.state = self.landing

    def advance_frames(self, frames):
        self.frames += frames

    def release_all(self):
        pass


def test_typed_warp_at_a_named_step_entrance_is_offered():
    state = _impassable_entrance()
    draft = _draft(state)
    warp = next(option for option in draft.options if option.id == "warp:13:0:1")

    assert warp.chooseable
    assert warp.executor_ref == "field.enter_warp"
    assert warp.postcondition_ref == "field.warp_done"
    assert warp.executor_args == {
        "warp": 1,
        "dest_group": 1,
        "dest_number": 75,
        "dest_warp": 0,
    }


@pytest.mark.parametrize("option_id", ["tile:4:1", "warp:13:0:1"])
def test_step_entrance_approach_executes_and_verifies_arrival(option_id):
    state = _impassable_entrance()
    warp = _draft(state, option_id)
    landing = _builder_state(player_xy=(4, 2)).model_copy(
        update={
            "identity": state.identity.model_copy(update={"group": 1, "number": 75}),
            "warps": (),
        }
    )
    io = _TypedDoorIO(state, landing, option_id=option_id)
    executors, verifiers = ExecutorRegistry(), VerifierRegistry()
    for spec in FieldMacros().specs():
        executors.register(spec)
    for spec in FV.verifier_specs():
        verifiers.register(spec)
    executor = Executor(io, executors, verifiers, perceiver=io)

    result = executor.execute(_frame(state, warp), warp.id)

    assert result.status == ActionStatus.APPLIED, result
    assert result.verified_outcome is True
    assert result.inputs_applied
    assert io.taps == ["up"]
