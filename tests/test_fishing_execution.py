"""Drive the registered fishing macro with invented menu and gameplay observations."""

from types import SimpleNamespace

import pytest
from test_field_bag_detector import _fn, _snapshot, _task, _ui
from test_field_fishing import _Catalog, _map_state

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus
from pokegent.actions._exec.registry import ExecutorRegistry, VerifierRegistry
from pokegent.actions.field.detect import build_detectors as field_detectors
from pokegent.actions.field.macros import executor_specs
from pokegent.actions.field.verify import verifier_specs
from pokegent.actions.items.options import ItemOptionBuilder
from pokegent.actions.menu.dialog.detect import build_detectors as dialog_detectors
from pokegent.errors import ErrorCode
from pokegent.games.gen3.firered.reader.schemas import BagItem, BagPocket, FlagSet
from pokegent.games.gen3.firered.reader.ui import UiEvidenceReader
from pokegent.games.gen3.firered.reader.ui_schemas import (
    MenuEvidence,
    PrinterInfo,
    SMenuInfo,
    StartMenuInfo,
)
from pokegent.games.gen3.firered.rom import constants as C
from pokegent.games.gen3.firered.rom.rom_data import load_profiles
from pokegent.options.models import DecisionFrame
from pokegent.pipeline import Observation, Perception, PerceptionKind
from pokegent.state.catalog import default_catalog
from pokegent.state.scenes import DetectorRegistry, SceneResult

BAG_INPUTS = ["start", "a", "a", "a"]


class _FishingIO:
    def __init__(self, path):
        profile = load_profiles().get("firered-us-rev0")
        # Decode the CPU's Thumb pointer using the same profile lookup as the task reader.
        self.rod_task = UiEvidenceReader(None, profile)._fn(SimpleNamespace(used=set()), 0x0805D305)
        self.detectors = DetectorRegistry(
            [*dialog_detectors(), *field_detectors()], catalog=default_catalog(),
        )
        self.path = path
        self.frames = 0
        self.phase = "field"
        self.taps = []
        self.cast_frame = None
        self.ack_frame = None
        self.prompt_reads = 0
        self.free_frame = None

    def bind_settle(self, _settle):
        pass

    def tap(self, button, hold, wait):
        self.taps.append(button)
        if self.phase == "cast":
            assert button == "a" and self.path in {"bite", "no_bite", "stuck_after_ack"}
            assert self.frames >= self.cast_frame + 80
            assert self.ack_frame is None
            self.ack_frame = self.frames
            self.frames += hold + wait
            return
        assert button == ("start" if self.phase == "field" else "a")
        self.frames += hold + wait
        self.phase = {"field": "start", "start": "bag", "bag": "use", "use": "cast"}[self.phase]
        if self.phase == "cast":
            self.cast_frame = self.frames

    def advance_frames(self, frames):
        self.frames += frames

    def release_all(self):
        pass

    def _cast_ui(self):
        elapsed = self.frames - self.cast_frame
        if self.ack_frame is not None and self.path != "stuck_after_ack":
            since_ack = self.frames - self.ack_frame
            if since_ack < 28:
                return self._field_ui(locked=True), "scene.unknown"
            if self.path == "no_bite":
                self.free_frame = self.free_frame or self.frames
                return self._field_ui(), "field.free"
            if since_ack < 30:
                return self._field_ui(), "field.free"
            return self._field_ui(), "battle.entering"
        if self.path == "auto_dismiss" and elapsed >= 110:
            self.free_frame = self.free_frame or self.frames
            return self._field_ui(), "field.free"

        # Both outcomes use the same window and wait state. The unowned-printer
        # fallback can call the preceding printing dots dialog.advance too.
        show_prompt = elapsed >= 80 and self.path not in {"dots", "timeout"}
        if show_prompt:
            self.prompt_reads += 1
        foreign = self.path == "foreign" or (
            self.path == "foreign_on_boundary" and self.prompt_reads > 1
        )
        auto_dismiss = show_prompt and self.path == "auto_dismiss"
        waiting = show_prompt and not auto_dismiss
        printer = None
        if elapsed >= 40 and self.path != "timeout":
            printer = PrinterInfo(
                window_id=0, state=1 if waiting else 0,
                state_name="wait" if waiting else "handle_char",
                waiting_for_button=waiting, text_speed=1, delay_counter=0,
                font_id=2, current_char_ptr=0x08001000,
            )
        task_step = 4
        if show_prompt and self.path != "wrong_phase":
            task_step = 10 if self.path == "bite" else 15
        field_message = show_prompt and (foreign or auto_dismiss)
        task_fn = _fn("Task_DrawFieldMessageBox") if field_message else self.rod_task
        task = _task(3, task_fn).model_copy(update={"data": (task_step,) + (0,) * 15})
        ui = self._field_ui(locked=not auto_dismiss, printer=printer, tasks=(task,))
        return ui, "scene.unknown"

    @staticmethod
    def _field_ui(*, locked=False, printer=None, tasks=()):
        ui = _ui(callback=_fn("CB2_Overworld"), input_task=False, list_task=False)
        return ui.model_copy(update={
            "menu": MenuEvidence(valid=True, confidence=1.0, quest_log_state=0),
            "field": ui.field.model_copy(update={"prevent_step": locked}),
            "script": ui.script.model_copy(update={
                "status_name": "shutdown", "controls_locked": locked,
            }),
            "tasks": ui.tasks.model_copy(update={"active": tasks}),
            "text": ui.text.model_copy(update={
                "printers": (printer,) if printer is not None else (),
                "any_active": printer is not None,
                "waiting_for_button": printer is not None and printer.waiting_for_button,
                "field_message_task": any(t.func.name == "Task_DrawFieldMessageBox" for t in tasks),
            }),
        })

    def observe(self):
        if self.phase == "cast":
            ui, scene = self._cast_ui()
        elif self.phase == "field":
            ui, scene = self._field_ui(), "field.free"
        elif self.phase == "start":
            ui, scene = self._field_ui(), "menu.start"
            ui = ui.model_copy(update={"menu": ui.menu.model_copy(update={
                "start_menu": StartMenuInfo(
                    cursor_pos=2, num_items=7, window_id=1, task_active=True,
                ),
            })})
        else:
            ui, scene = _ui(pocket=1, context_task=self.phase == "use"), "bag.key_items"
            menu = ui.menu.model_copy(update={
                "bag": ui.menu.bag.model_copy(update={"active_hint": True}),
                "menu": SMenuInfo(
                    left=0, top=0, cursor_pos=0, min_cursor_pos=0, max_cursor_pos=1,
                    window_id=2, font_id=2, option_width=8, option_height=2,
                    columns=1, rows=2, window_in_use=True, consistent=True,
                ) if self.phase == "use" else None,
            })
            ui = ui.model_copy(update={"menu": menu})
        snapshot = _snapshot(ui=ui).model_copy(update={
            "map": _map_state(),
            "bag": (BagPocket(
                pocket="key_items", capacity=1, items=(BagItem(item_id=100, quantity=1),),
            ),),
            "snapshot_seq": self.frames + 1,
            "emulator_frame": self.frames,
            # The START stage resolves the Bag row from the RAM layout: national
            # rows need the Pokedex flag (BAG = row 2).
            "flags": (
                FlagSet(set_ids=(C.FLAG_SYS_POKEDEX_GET,)) if self.phase == "start" else FlagSet()
            ),
        })
        if self.phase == "cast" and scene != "battle.entering":
            return Observation(snapshot, self.detectors.detect(snapshot))
        return Observation(snapshot, SceneResult(scene_id=scene, confidence=1.0))

    def perceive(self, decision_id, *, confirm=True):
        obs = self.observe()
        frame = DecisionFrame.from_options(
            ItemOptionBuilder(_Catalog()).build(obs.snapshot, context="field"),
            decision_id=decision_id, run_id="synthetic", snapshot_seq=obs.snapshot.snapshot_seq,
            scene_id=obs.scene.scene_id, scene_confidence=1.0,
            state_fingerprint="sha256:" + "0" * 64,
        )
        return Perception(PerceptionKind.READY, obs.snapshot, obs.scene, frame)


def _cast(path):
    io = _FishingIO(path)
    executors, verifiers = ExecutorRegistry(), VerifierRegistry()
    for spec in executor_specs(item_catalog=_Catalog()):
        executors.register(spec)
    for spec in verifier_specs():
        verifiers.register(spec)
    executor = Executor(io, executors, verifiers, perceiver=io, clock=lambda: 0.0)
    frame = io.perceive("cast").frame
    assert len(frame.options) == 1
    result = executor.execute(frame, frame.options[0].id)
    assert io.taps[:4] == BAG_INPUTS, result
    return io, result


def test_locked_bite_is_acknowledged_then_verifies_battle():
    io, result = _cast("bite")
    assert result.status is ActionStatus.APPLIED, result
    assert io.taps == [*BAG_INPUTS, "a"]
    assert result.verified_outcome is True
    assert io.observe().scene.scene_id == "battle.entering"


def test_locked_no_bite_is_acknowledged_then_verifies_settled_field():
    io, result = _cast("no_bite")
    assert result.status is ActionStatus.APPLIED, result
    assert io.taps == [*BAG_INPUTS, "a"]
    assert result.verified_outcome is True
    assert io.observe().scene.scene_id == "field.free"
    assert io.frames - io.free_frame >= 120


def test_auto_dismiss_waits_for_the_settled_field_without_input():
    io, result = _cast("auto_dismiss")
    assert result.status is ActionStatus.APPLIED, result
    assert result.verified_outcome is True
    assert io.taps == BAG_INPUTS
    assert io.free_frame is not None and io.frames - io.free_frame >= 120


@pytest.mark.parametrize(
    "path", ["dots", "foreign", "foreign_on_boundary", "wrong_phase", "timeout"],
)
def test_unowned_or_missing_acknowledgment_times_out_without_input(path):
    io, result = _cast(path)
    assert result.status is ActionStatus.TIMED_OUT, result
    assert result.error_code is ErrorCode.E_WAIT_TIMEOUT_FRAMES
    assert result.verified_outcome is None
    assert io.taps == BAG_INPUTS
    assert io.frames - io.cast_frame <= 3620


def test_stalled_acknowledgment_times_out_after_one_press():
    io, result = _cast("stuck_after_ack")
    assert result.status is ActionStatus.TIMED_OUT, result
    assert result.error_code is ErrorCode.E_WAIT_TIMEOUT_FRAMES
    assert result.verified_outcome is None
    assert io.taps == [*BAG_INPUTS, "a"]
    assert io.frames - io.ack_frame <= 300
