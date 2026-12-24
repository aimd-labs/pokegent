"""Regression: a field macro's OWN typed terminal cause names itself in action.failed.

The executor's zero-input failure path used to fall through to the postcondition verifier,
which then waited out its whole window and reported only the generic ``field.interaction_started
not met (frame_limit)`` (live-0790 surf: inputs 0, elapsed 60).  The macro's local reason
(``target_gone``, ``planned_seam_unavailable``, ``blocked``, ``step_failed``) named the cause
nowhere on the outcome.  With the ``Terminal`` step the macro yields its typed cause; the
executor reports it on the ActionResult instead of burning the verifier window (#795).
"""
from types import SimpleNamespace

from test_lorelei_cave_door_walk_reach import _builder_state, _execution_snapshot

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus, ExecutionKind, Terminal
from pokegent.actions._exec.registry import (
    ExecutorRegistry,
    ExecutorSpec,
    VerifierRegistry,
    VerifierSpec,
)
from pokegent.actions.field.attempts import capability_signature
from pokegent.actions.field.macros import FieldMacros
from pokegent.errors import ErrorCode
from pokegent.options.models import DecisionFrame, Legality, Option
from pokegent.pipeline import Observation, Perception, PerceptionKind
from pokegent.state.scenes import SceneResult


def _option(*, executor_ref="test.terminal", postcondition_ref="test.never", option_id="t:1"):
    return Option(
        id=option_id,
        label="terminal test",
        legality=Legality.LEGAL,
        executor_ref=executor_ref,
        executor_args={},
        postcondition_ref=postcondition_ref,
    )


def _frame(state, *, sequence=1, option=None):
    return DecisionFrame(
        decision_id=f"terminal-{sequence}", run_id="synthetic", snapshot_seq=sequence,
        scene_id="field.free", scene_confidence=1, state_fingerprint="sha256:" + "0" * 64,
        options=(option or _option(),),
    )


class _IO:
    """Minimal invented input/observation port: the macro never presses anything here."""

    def __init__(self, state):
        self.state = state
        self.frames = 0
        self.taps = []
        self.observes = 0
        self.scene = SceneResult(scene_id="field.free", confidence=1, detector="synthetic")

    def bind_settle(self, settle):
        pass

    def perceive(self, *, decision_id, confirm):
        obs = self.observe()
        return Perception(
            PerceptionKind.READY, obs.snapshot, obs.scene,
            _frame(self.state, sequence=2),
        )

    def observe(self):
        self.observes += 1
        return Observation(_execution_snapshot(self.state, sequence=2, frames=self.frames),
                           self.scene)

    def tap(self, buttons, hold, wait):
        self.taps.append(buttons)
        self.frames += hold + wait

    def advance_frames(self, frames):
        self.frames += frames

    def release_all(self):
        pass


def _execute(terminal_reason="planned_seam_unavailable"):
    """Run the executor on a synthetic spec that yields ``Terminal`` after zero inputs, with a
    verifier that would burn its whole window if the executor wrongly continued to it."""
    state = _builder_state()
    io = _IO(state)
    verifier_calls = {"n": 0}

    def never_predicate(vctx):
        verifier_calls["n"] += 1
        return False

    executors, verifiers = ExecutorRegistry(), VerifierRegistry()
    executors.register(ExecutorSpec(
        ref="test.terminal", kind=ExecutionKind.MACRO,
        fn=lambda ctx: iter((Terminal(terminal_reason),)),
    ))
    verifiers.register(VerifierSpec(
        ref="test.never", predicate=never_predicate, max_frames=120, max_wall_s=0.5,
    ))
    executor = Executor(io, executors, verifiers, perceiver=io)
    frame = _frame(state, option=_option())
    result = executor.execute(frame, frame.options[0].id)
    return result, io, verifier_calls["n"]


def test_terminal_step_names_itself_and_skips_verifier_window():
    result, io, verifier_calls = _execute()
    assert result.status == ActionStatus.UNCERTAIN, result
    assert result.error_code == ErrorCode.E_POSTCONDITION_NOT_MET, result
    assert result.reason == "planned_seam_unavailable", result.reason
    assert result.failure_reason == "planned_seam_unavailable", result.failure_reason
    assert result.inputs_applied is False
    assert result.elapsed_frames == 0, result.elapsed_frames  # no verifier burn
    assert io.taps == [] and io.frames == 0
    assert verifier_calls == 0, verifier_calls  # the verifier never ran


def test_macro_yields_terminal_on_target_gone():
    state = _builder_state()
    macros = FieldMacros()
    ctx = SimpleNamespace(
        option=_option(executor_ref="field.tile", option_id="tile:4:1"),
        args={},
        frame=SimpleNamespace(decision_id="terminal-tg", goal_id="g"),
        snapshot=_execution_snapshot(state, sequence=1, frames=0),
        scene=SceneResult(scene_id="field.free", confidence=1, detector="synthetic"),
    )
    steps = list(macros._run(ctx, lambda st, nav: None))
    assert steps == [Terminal("target_gone")], steps
    # The zero-input end must land in the ledger under the typed cause, not be dropped.
    key = macros.ledger.key(
        ctx.option.id, (state.identity.group, state.identity.number),
        capability_signature(ctx.snapshot),
    )
    attempt = macros.ledger.entries[key]
    assert attempt.failures == 1, attempt
    assert attempt.last_reason == "target_gone", attempt.last_reason
