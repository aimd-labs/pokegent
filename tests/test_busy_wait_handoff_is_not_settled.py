"""A busy frame is never proof that a step settled, and the wait starts from the pre-input scene.

Closed PR #716 left two holes in ``Executor.wait_while_busy``.  ``_run`` passed the scene it
saw *after* the input as ``leaving``, so a takeover caused by that very input looked like the
baseline and could never be seen.  ``settled`` then returned True for *any* scene change, so a
game still refusing input was reported as settled, and a scene that moved on while remaining
busy read as the step being over.  live-0753 is the cost of the other direction: an encounter
intro outlasted the settle budget and the step was reported as ``E_WAIT_TIMEOUT_FRAMES`` instead
of as a takeover.

The contract these tests pin: the wait's baseline is the scene the step was issued in; the wait ends
early only when a scene the action does *not* expect took over (and that ends the action as an
interrupt naming the takeover), and a still-busy frame in an expected scene is waited out.

Synthetic RAM only: no ROM, no save, no captured frame.
"""

from types import SimpleNamespace

import pytest
from test_core_field_controls import FREE, _Field, _frame_options, _planner_blind, _start
from test_field_start_menu_entry import _ScriptedPerceiver

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus
from pokegent.actions._exec.registry import ExecutorRegistry, StepContext, VerifierRegistry
from pokegent.actions.field import macros, verify
from pokegent.errors import ErrorCode
from pokegent.pipeline import Observation
from pokegent.state.scenes import SceneResult


def _scene(scene_id, busy):
    return SceneResult(scene_id=scene_id, confidence=1, busy=busy, detector="synthetic")


def _obs(scene_id, busy, frame=0):
    return Observation(SimpleNamespace(emulator_frame=frame), _scene(scene_id, busy))


class _CountingActor:
    """Frames advance, nothing else: the wait only needs a clock that moves."""

    min_fps = 60.0
    wall_slack_s = 5.0

    def __init__(self):
        self.frames = 0

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        return hold_frames

    def advance_frames(self, frames):
        self.frames += frames
        return frames

    def release_all(self):
        return None


class _ScriptedScenes:
    """Report one scene per two frames, so a scene can change while the game stays busy."""

    def __init__(self, actor, scenes):
        self.actor = actor
        self.scenes = scenes

    def bind_settle(self, _settle):
        return None

    def observe(self):
        index = min(self.actor.frames // 2, len(self.scenes) - 1)
        return _obs(*self.scenes[index], frame=self.actor.frames)


def _executor(scenes):
    actor = _CountingActor()
    executor = Executor(
        actor,
        ExecutorRegistry(),
        VerifierRegistry(),
        _ScriptedScenes(actor, scenes),
        clock=lambda: 0.0,
        interrupt_requested=lambda: False,
    )
    return executor, actor


def test_a_still_busy_scene_change_is_not_settled():
    """The frame that took over must not read as the step having settled."""
    busy_p1 = ("field.dialog.p1", True)
    busy_p2 = ("field.dialog.p2", True)
    executor, _actor = _executor([busy_p1, busy_p2, busy_p2])

    outcome = executor.wait_while_busy(
        60, 5.0, initial=_obs(*busy_p1), leaving="field.free"
    )

    assert outcome.satisfied is False, "a still-busy frame was reported as settled"
    assert outcome.reason == "scene_changed"
    assert outcome.last.scene.scene_id == "field.dialog.p1", "the handoff scene is the culprit"


def test_a_genuine_stall_in_the_same_scene_is_still_waited_out():
    """Control: the ordinary settle path keeps working — no takeover, so wait for input."""
    busy = ("field.free", True)
    executor, _actor = _executor([busy, busy, busy, ("field.free", False)])

    outcome = executor.wait_while_busy(60, 5.0, initial=_obs(*busy), leaving="field.free")

    assert outcome.satisfied is True, outcome.reason
    assert outcome.last.scene.busy is False


def test_an_expected_busy_scene_is_waited_out_not_interrupted():
    """Control: a map load the action expects is part of the step, so keep waiting for input."""
    loading = ("field.map_transition", True)
    executor, _actor = _executor([loading, loading, loading, ("field.free", False)])

    outcome = executor.wait_while_busy(
        60,
        5.0,
        initial=_obs(*loading),
        leaving="field.free",
        expected=frozenset({"field.map_transition"}),
    )

    assert outcome.satisfied is True, outcome.reason
    assert outcome.last.scene.scene_id == "field.free"


class _BattleAfterPressField(_Field):
    """Pressing A starts a wild encounter: the intro is busy and never clears on its own."""

    def __init__(self, snap):
        super().__init__(snap)
        self.scene = FREE

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        self.taps.append(buttons)
        self._tick(hold_frames + wait_frames)
        self.scene = _scene("field.battle.intro", True)
        return hold_frames

    def observe(self):
        return Observation(self.snap, self.scene)


@pytest.fixture
def run(monkeypatch):
    def press(_ctx):
        yield macros.Tap("a")

    monkeypatch.setattr(macros.FieldMacros, "_use_party_field_move", press)
    _planner_blind(monkeypatch)
    executors, verifiers = ExecutorRegistry(), VerifierRegistry()
    for spec in macros.executor_specs():
        executors.register(spec)
    for spec in verify.verifier_specs():
        verifiers.register(spec)

    def choose(game, option_id):
        options = {o.id: o for o in _frame_options(game.snap) if o.chooseable}
        assert option_id in options, sorted(options)
        option = options[option_id]
        executor = Executor(
            game,
            executors,
            verifiers,
            _ScriptedPerceiver(game.observe),
            clock=lambda: 0.0,
            interrupt_requested=lambda: False,
        )
        ctx = StepContext(option, option.executor_args, None, game.snap, FREE)
        return executor._run(
            executors.get(option.executor_ref),
            verifiers.get(option.postcondition_ref),
            ctx,
            {},
        )

    return choose


def test_a_takeover_caused_by_the_input_is_named_not_reported_as_a_stall(run):
    """The baseline is the scene the step was issued in, not the one it landed in.

    Pressing A starts an encounter: the intro is busy and never clears.  The press itself did
    happen, so the honest report is the verified step with the takeover scene named — never
    ``E_WAIT_TIMEOUT_FRAMES`` for a game that simply moved on (live-0753: 9).
    """
    game = _BattleAfterPressField(_start())

    result = run(game, "ctl:press:a")

    assert result.status is not ActionStatus.TIMED_OUT, result.reason
    assert result.error_code is not ErrorCode.E_WAIT_TIMEOUT_FRAMES, result.reason
    assert result.interrupted_scene == "field.battle.intro", result.interrupted_scene
    assert "stayed busy" not in result.reason, "a takeover is not a stall"
