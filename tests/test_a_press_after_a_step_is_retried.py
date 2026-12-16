"""An A press asked for in the tail of a step is dropped by the game; the talk macro must hold.

live-0789 (Dev #418, frame evidence at the Cerulean Cave B1F Mewtwo approach): a ``talk:N`` action
that followed a multi-tile ``ctl:walk:W:8`` reported ``field.interaction_started not met
(frame_limit)`` although the eight steps had landed and the avatar stood on an interaction
approach tile facing the object.  The macro sent one bare 4-frame A press, the game was still
finishing the last step and discarded it, and nothing pressed A again — the same defect
``_LockedAfterStepField`` reproduces for ``ctl:face:*`` (see
``tests/test_face_after_a_step_is_retried.py``), unhandled on the talk path.

Synthetic RAM only: the double drops exactly the presses the live runs lost.
"""

import pytest
from test_core_field_controls import FREE, _Field, _frame_options, _start
from test_field_start_menu_entry import _ScriptedPerceiver

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus
from pokegent.actions._exec.registry import ExecutorRegistry, StepContext, VerifierRegistry
from pokegent.actions.field import macros, verify
from pokegent.errors import ErrorCode
from pokegent.games.gen3.firered.maps.map_schema import LiveObject, MapObject
from pokegent.pipeline import Observation
from pokegent.state.scenes import SceneResult

DIALOG = SceneResult(scene_id="dialog.advance", confidence=1, detector="synthetic")


def _npc(local_id, x, y, facing="S"):
    """A spawned, scripted NPC: exactly the object ``object_targets`` emits ``talk:`` for."""
    return MapObject(
        local_id=local_id, graphics_id=1, template_graphics_id=1, role="npc", x=x, y=y,
        elevation=3, movement_type=0, movement_type_name="none", range_x=0, range_y=0,
        trainer_type=0, trainer_range=0, script_ptr=0x1A0000, hidden_flag_id=0,
        hidden_flag_set=False, source="template+live", blocks_tile=True,
        live=LiveObject(
            slot=1, local_id=local_id, x=x, y=y, prev_x=x, prev_y=y, initial_x=x, initial_y=y,
            facing=facing, elevation=3, invisible=False, off_screen=False, moving=False,
            range_x=0, range_y=0, map_group=3, map_number=61, graphics_id=1, movement_type=0,
        ),
    )  # fmt: skip


def _with_npc(snap, local_id, x, y, facing="S"):
    state = snap.map
    objects = (_npc(local_id, x, y, facing),)
    return snap.model_copy(update={"map": state.model_copy(update={"objects": objects})})


@pytest.fixture
def run(monkeypatch):
    """Execute one offered field option through the real executors and verifiers."""

    def party_cut(_self, _ctx):
        yield macros.Tap("cut")  # stands in for START -> party -> Cut

    monkeypatch.setattr(macros.FieldMacros, "_use_party_field_move", party_cut)
    executors, verifiers = ExecutorRegistry(), VerifierRegistry()
    for spec in macros.executor_specs():
        executors.register(spec)
    for spec in verify.verifier_specs():
        verifiers.register(spec)

    def choose(game, option_id):
        options = {o.id: o for o in _frame_options(game.snap) if o.chooseable}
        assert option_id in options, sorted(options)  # offered on the fresh frame
        option = options[option_id]
        executor = Executor(
            game, executors, verifiers, _ScriptedPerceiver(game.observe),
            clock=lambda: 0.0, interrupt_requested=lambda: False,
        )  # fmt: skip
        ctx = StepContext(option, option.executor_args, None, game.snap, FREE)
        return executor._run(
            executors.get(option.executor_ref), verifiers.get(option.postcondition_ref), ctx, {}
        )

    return choose


class _LockedAfterStepAField(_Field):
    """Gen3 finishes a step before it reads buttons: an A press inside that tail is dropped."""

    LOCK = 12

    def __init__(self, snap, blocked=frozenset()):
        super().__init__(snap, blocked)
        self.last_step_frame = -1000
        self.dropped = []
        self.interacting = False

    def observe(self):
        if self.interacting:
            return Observation(self.snap, DIALOG)
        return Observation(self.snap, FREE)

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        player = self.snap.map.player
        if buttons == "a" and not self.interacting:
            since = (self.snap.emulator_frame or 0) - self.last_step_frame
            if 0 <= since <= self.LOCK:
                # Read and discarded: no script starts, the frame still advances.
                self.dropped.append(buttons)
                self.taps.append(buttons)
                self._tick(hold_frames + wait_frames)
                return hold_frames
            self.interacting = True
        result = super().tap(buttons, hold_frames, wait_frames)
        after = self.snap.map.player
        if (after.x, after.y) != (player.x, player.y):
            self.last_step_frame = self.snap.emulator_frame or 0
        return result


def test_a_press_in_the_tail_of_a_step_still_starts_the_dialog(run):
    game = _LockedAfterStepAField(_with_npc(_start(), 1, 20, 28))
    talked = run(game, "talk:1")
    assert game.dropped, "the double must reproduce at least one dropped press"
    assert talked.status is ActionStatus.APPLIED, talked.reason
    assert talked.verified_outcome is True
    assert game.interacting is True, "the script must own the screen when the action returns"
    assert set(game.dropped) == {"a"}, "only A is repeated, never another button"


def test_a_dropped_a_press_is_never_reported_as_a_failure(run):
    game = _LockedAfterStepAField(_with_npc(_start(), 1, 20, 28))
    talked = run(game, "talk:1")
    assert talked.error_code is not ErrorCode.E_POSTCONDITION_NOT_MET, talked.reason


def test_a_talk_from_a_standstill_is_pressed_once(run):
    game = _LockedAfterStepAField(_with_npc(_start(), 1, 20, 29))
    talked = run(game, "talk:1")
    assert talked.status is ActionStatus.APPLIED, talked.reason
    assert game.dropped == []
    assert game.taps.count("a") == 1, f"an ordinary talk is still one press: {game.taps}"
