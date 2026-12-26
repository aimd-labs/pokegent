"""Synthetic unknown screens through the real perception, hybrid, runner and executor."""

import struct
from types import SimpleNamespace

import pytest

from addons.system_one.hybrid import HybridDecider
from pokegent.actions import Registries
from pokegent.actions._exec.executor import Executor
from pokegent.actions.unknown import UnknownBuilder, register_unknown_recovery
from pokegent.app import AppConfig, build_runner
from pokegent.errors import ErrorCode
from pokegent.events import EventType, MemoryEventLog
from pokegent.games.gen3.firered.reader import ui_symbols as U
from pokegent.games.gen3.firered.reader.memory_port import SnapshotMemoryReader
from pokegent.games.gen3.firered.reader.schemas import (
    FlagSet,
    Health,
    Player,
    ReadError,
    StateSnapshot,
    VarTable,
)
from pokegent.games.gen3.firered.reader.ui import UiEvidenceReader
from pokegent.games.gen3.firered.reader.ui_schemas import (
    FieldEvidence,
    MainEvidence,
    MenuEvidence,
    ScriptEvidence,
    TaskEvidence,
    TextEvidence,
    UiEvidence,
)
from pokegent.games.gen3.firered.rom.dialog_text import DialogText, text_buffer_address
from pokegent.games.gen3.firered.rom.rom_data import load_profiles
from pokegent.loop import EscalationKind, Runner, RunnerConfig, RunStatus
from pokegent.options.models import ChoiceResult, DeciderTimeout, to_system_one_payload
from pokegent.pipeline import Perceiver, PerceptionKind
from pokegent.state.scenes import FunctionDetector, PriorityClass, SceneResult
from pokegent.user_config import load_user_config


@pytest.fixture
def harness(monkeypatch):
    def build(*, enabled=True, hybrid=True, valid_ui=True, locked=False, choices=("tap:b",),
              invalid_after=None, progress_at=(), busy=False, stop_wait=False,
              no_progress_enabled=True, oscillate=False, ui_from_ram=None,
              typed_choice="wait:30", max_steps=30):
        state = SimpleNamespace(frame=0, seq=0, actions=0, money=0, cursor=0, valid=True)
        buttons_pressed = []
        calls, offers, results = [], [], []
        events = MemoryEventLog("synthetic")

        class Source:
            def read_snapshot(self):
                state.seq += 1
                section = dict(valid=True, confidence=1)
                ui = ui_from_ram.read(state.actions) if ui_from_ram is not None else UiEvidence(
                    valid=valid_ui, main=MainEvidence(**section, state=state.cursor),
                    tasks=TaskEvidence(**section), text=TextEvidence(**section),
                    script=ScriptEvidence(**section), menu=MenuEvidence(**section),
                    field=FieldEvidence(**section), controls_locked=locked,
                )
                snapshot = StateSnapshot.create(
                    rom_profile=ui_from_ram.profile.profile_id if ui_from_ram else "synthetic",
                    snapshot_seq=state.seq, emulator_frame=state.frame,
                    health=Health(valid=state.valid, read_errors=() if state.valid else (
                        ReadError(subsystem="test", code="corrupt", message="synthetic failure"),
                    )),
                    player=Player(name="Test", gender="male", tid=0, sid=0, map_group=0,
                                  map_num=0, map_layout_id=0, x=state.cursor, y=0,
                                  money=state.money, coins=0) if state.valid else None,
                    flags=FlagSet() if state.valid else None,
                    vars=VarTable() if state.valid else None,
                ).with_ui(ui)
                if ui_from_ram is not None and ui_from_ram.text is not None:
                    app.bundle.sidecar.put(snapshot, ui_from_ram.text)
                return snapshot

        class Actor:
            def advance_frames(self, frames):
                state.frame += frames
                return frames

            def tap(self, buttons, hold_frames=2, wait_frames=1):
                state.actions += 1
                buttons_pressed.append(buttons)
                state.frame += hold_frames + wait_frames
                if state.actions in progress_at:
                    state.money += 1
                if invalid_after == state.actions:
                    state.valid = False
                if oscillate:
                    state.cursor = 1 - state.cursor
                return hold_frames

            def release_all(self):
                pass

        class Bridge:
            port = 19760

            def __init__(self, *args, **kwargs):
                pass

            def bind_agent_request(self, callback):
                self.callback = callback

            def offer(self, frame, **kwargs):
                offers.append((frame, kwargs))
                self.callback("synthetic-frame", frame)
                if stop_wait:
                    raise DeciderTimeout("interrupted")
                return ChoiceResult(option_id=choices[(len(offers) - 1) % len(choices)],
                                    provider_id="agent")

            def record_action_result(self, frame, result, **kwargs):
                results.append(result)

            def update_briefing(self, *args, **kwargs):
                pass

            def bind_pending_frame(self, refresh):
                pass

            def take_decided_frame(self):
                return None

            def clear_autoplay_pending(self):
                pass

            def mark_autoplay(self, *args, **kwargs):
                pass

        monkeypatch.setattr("addons.system_one.hybrid.ExternalDecider", Bridge)
        system1 = SimpleNamespace(
            decide=lambda frame: calls.append(frame) or ChoiceResult(option_id=typed_choice),
        )
        decider = HybridDecider(
            system1, port=19760, external_timeout=1, events=events,
            escalate_unknown_scene=enabled, escalate_on_no_progress=no_progress_enabled,
        ) if hybrid else system1
        if ui_from_ram is not None:
            # Exercise the actual assembly even if a caller still carries the old opt-in.
            decider.controller_recovery = True
            monkeypatch.setattr("pokegent.app.CompositeSnapshotSource", lambda *a, **k: Source())
            app = build_runner(
                actor=Actor(), profile=ui_from_ram.profile, events=events, decider=decider,
                config=AppConfig(
                    max_steps=max_steps, save_final_state=False,
                    runner={"no_progress_limit": 3, "confirm_scenes": False},
                ),
            )
            return SimpleNamespace(
                runner=app.runner, executor=app.executor, perceiver=app.perceiver, state=state,
                offers=offers, results=results, calls=calls, buttons_pressed=buttons_pressed,
                registries=app.bundle.registries, events=events,
            )
        registries = Registries.new()
        if hybrid and enabled:
            register_unknown_recovery(registries)
        if busy:
            registries.detectors.register(FunctionDetector(
                "busy-unknown", PriorityClass.UNKNOWN,
                lambda s: SceneResult(scene_id="scene.unknown", confidence=1, busy=True),
            ))
        perceiver = Perceiver(Source(), registries.detectors, registries.builders,
                              allow_unknown_scene=hybrid and enabled)
        executor = Executor(Actor(), registries.executors, registries.verifiers, perceiver)
        runner = Runner(decider=decider, executor=executor, perceiver=perceiver, events=events,
                        config=RunnerConfig(max_steps=30, no_progress_limit=3,
                                            invalid_retries=0))
        return SimpleNamespace(runner=runner, decider=decider, executor=executor,
                               perceiver=perceiver, state=state, offers=offers,
                               results=results, calls=calls, events=events, registries=registries)
    return build


@pytest.fixture
def field_message_ram():
    profile = load_profiles().get("firered-us-rev0")
    port = SnapshotMemoryReader({0x02000000: bytes(0x40000), 0x03000000: bytes(0x8000)})

    def addr(symbol):
        return profile.symbol(symbol).address

    def callback(name):
        port.poke_u32(addr("gMain") + U.MAIN_CALLBACK2, addr(name) | 1)

    def task(slot, name, *, data=()):
        raw = struct.pack("<I4B16h", addr(name) | 1, 1, 0xFE, 0xFF, 80,
                          *data, *([0] * (16 - len(data))))
        port.poke(addr("gTasks") + slot * U.TASK_SIZE, raw)

    def printer(window_id):
        window = addr("gWindows") + window_id * U.WINDOW_SIZE
        port.poke(window, bytes(U.WINDOW_SIZE))
        port.poke(window + U.WIN_WIDTH, bytes((27, 4)))
        printer = addr("sTextPrinters") + window_id * U.TEXT_PRINTER_SIZE
        port.poke(printer + U.TP_WINDOW_ID, bytes((window_id,)))
        port.poke(printer + U.TP_ACTIVE, b"\x01")
        wait = next(state for state, name in U.RENDER_STATE_NAMES.items() if name == "wait")
        port.poke(printer + U.TP_STATE, bytes((wait,)))
        port.poke_u32(printer + U.TP_CURRENT_CHAR, text_buffer_address(profile))

    def native(name):
        port.poke(addr("sGlobalScriptContext") + U.SCTX_MODE, b"\x02")
        port.poke_u32(addr("sGlobalScriptContext") + U.SCTX_NATIVE_PTR, addr(name) | 1)

    callback("CB2_Overworld")
    port.poke(addr("gMain") + U.MAIN_FLAGS, b"\x00")
    for window_id in range(U.NUM_WINDOWS):
        port.poke(addr("gWindows") + window_id * U.WINDOW_SIZE + U.WIN_BG, b"\xff")
    port.poke(addr("sMenu") + U.SMENU_WINDOW_ID, b"\xff")
    port.poke(addr("sYesNoWindowId"), b"\xff")
    port.poke(addr("sStartMenuWindowId"), b"\xff")
    task(0, "Task_DrawFieldMessageBox", data=(2,))
    printer(0)
    native("IsFieldMessageBoxHidden")
    ram = SimpleNamespace(
        profile=profile, addr=addr, callback=callback, task=task, printer=printer,
        native=native, port=port, text=None,
    )
    ram.read = lambda _actions: UiEvidenceReader(port, ram.profile).read()
    return ram


def test_firered_field_message_advances_via_typed_dialog(harness, field_message_ram):
    ram = field_message_ram
    ram.port.poke(ram.addr("sLockFieldControls"), b"\x01")
    read = ram.read

    def read_after_action(actions):
        if actions:
            ram.port.poke(ram.addr("gTasks") + U.TASK_IS_ACTIVE, b"\x00")
            ram.port.poke(ram.addr("sTextPrinters") + U.TP_ACTIVE, b"\x00")
            ram.native("WaitForAorBPress")
        return read(actions)

    ram.read = read_after_action
    h = harness(ui_from_ram=ram, typed_choice="advance_text", max_steps=1)
    before = h.perceiver.perceive("before")
    assert before.scene.scene_id == "dialog.advance"
    assert before.frame.chooseable_ids() == ("advance_text",)
    h.runner.run()
    assert [b.upper() for b in h.buttons_pressed] == ["A"]
    assert not h.offers
    assert len(h.events.of_type(EventType.ACTION_VERIFIED)) == 1
    after = h.perceiver.perceive("after")
    assert after.scene.scene_id == "dialog.end"
    assert after.frame.chooseable_ids() == ("close_dialog",)


@pytest.mark.parametrize("case", [
    "foreign-printer", "multiple-printers", "invalid-tasks", "missing-owner",
    "missing-menu-symbol", "foreign-task", "invalid-field", "fade", "forced-movement", "battle",
])
def test_uncertain_firered_text_cannot_confirm(harness, field_message_ram, case):
    ram = field_message_ram
    if case == "foreign-printer":
        ram.port.poke(ram.addr("sTextPrinters") + U.TP_ACTIVE, b"\x00")
        ram.printer(1)
    if case == "multiple-printers":
        ram.printer(1)
    if case == "invalid-tasks":
        ram.port.poke(ram.addr("gTasks") + U.TASK_IS_ACTIVE, b"\x02")
    if case == "missing-owner":
        ram.port.poke(ram.addr("gTasks") + U.TASK_IS_ACTIVE, b"\x00")
    if case == "missing-menu-symbol":
        ram.profile = ram.profile.model_copy(update={
            "symbols": {name: symbol for name, symbol in ram.profile.symbols.items()
                        if name != "sStartMenuCursorPos"},
        })
    if case == "invalid-field":
        ram.port.poke(ram.addr("gPlayerAvatar") + U.AVATAR_RUNNING_STATE, b"\xff")
    if case == "fade":
        ram.port.poke(ram.addr("gPaletteFade") + U.PF_ACTIVE_WORD,
                      struct.pack("<H", U.PF_ACTIVE_MASK))
    if case == "forced-movement":
        ram.port.poke(ram.addr("gPlayerAvatar") + U.AVATAR_FLAGS, b"\x40")
    if case == "battle":
        ram.port.poke(ram.addr("gMain") + U.MAIN_FLAGS, bytes((U.MAIN_IN_BATTLE_BIT,)))
    if case not in {"invalid-tasks", "battle"}:
        # A field UI task can own input independently of the message printer.
        ram.task(1, "Task_ShopMenu")
    h = harness(ui_from_ram=ram, choices=("tap:a",), typed_choice="tap:a")
    frame = h.perceiver.perceive("before").frame
    assert frame.scene_id == "scene.unknown"
    # owner policy (issue #934): with live text on an unknown screen B is withheld too, so
    # no tap of any kind may be offered; the run pauses for review without pressing anything
    assert not any(oid.startswith("tap:") for oid in frame.chooseable_ids())
    result = h.executor.execute(frame, "tap:a")
    assert h.runner.run().status is RunStatus.SAFE_PAUSE
    assert result.error_code is ErrorCode.E_UNKNOWN_OPTION
    assert not result.input_trace and not h.buttons_pressed
    assert not any(oid.startswith("tap:") for f, _ in h.offers for oid in f.chooseable_ids())


def test_callback_change_discards_pending_unknown_input(harness, field_message_ram):
    ram = field_message_ram
    # a clean unknown screen: no live message text, no message box task, no active script
    # -> B is offerable
    ram.port.poke(ram.addr("sTextPrinters") + U.TP_ACTIVE, b"\x00")
    ram.port.poke(ram.addr("gTasks") + U.TASK_IS_ACTIVE, b"\x00")
    ram.port.poke(ram.addr("sGlobalScriptContextStatus"), b"\x02")  # shutdown -> not running
    h = harness(ui_from_ram=ram)
    frame = h.perceiver.perceive("before").frame
    assert frame.scene_id == "scene.unknown" and "tap:b" in frame.chooseable_ids()
    ram.callback("CB2_LoadMap")
    result = h.executor.execute(frame, "tap:b")
    assert result.error_code is ErrorCode.E_SCENE_CHANGED
    assert not result.input_trace and not h.buttons_pressed


@pytest.mark.parametrize("ready", [True, False], ids=["irreversible", "unreadable-menu"])
def test_field_prompt_with_waiting_printer_blocks_unavailable_confirm(
    harness, field_message_ram, ready,
):
    ram = field_message_ram
    ram.task(1, "Task_YesNoMenu_HandleInput", data=(0, 0, 5))
    ram.port.poke(ram.addr("sMenu") + U.SMENU_WINDOW_ID, b"\x01")
    ram.port.poke(ram.addr("sMenu") + U.SMENU_MAX_CURSOR_POS, b"\x01")
    ram.port.poke(ram.addr("sYesNoWindowId"), b"\x01")
    if ready:
        ram.port.poke(ram.addr("gWindows") + U.WINDOW_SIZE + U.WIN_BG, b"\x00")
    ram.text = DialogText(("Release this creature?",), source="synthetic")
    h = harness(ui_from_ram=ram, choices=("tap:a",), typed_choice="yes", max_steps=1)
    before = h.perceiver.perceive("before")
    if ready:
        assert before.scene.scene_id == "dialog.yes_no"
        assert before.frame.chooseable_ids() == ("no",)
        result = h.executor.execute(before.frame, "yes")
        assert result.error_code is ErrorCode.E_NOT_CHOOSEABLE
        assert not result.input_trace
    else:
        assert before.scene.scene_id == "dialog.unknown"
        assert before.frame is None
    h.runner.run()
    assert not h.buttons_pressed


def test_unproven_controller_recovery_setting_is_rejected(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("hybrid:\n  controller_recovery: true\n")
    with pytest.raises(ValueError, match="unknown hybrid settings: controller_recovery"):
        load_user_config(path, environ={})


def test_unknown_offered_to_agent_with_bounded_real_execution(harness):
    h = harness()
    summary = h.runner.run()
    assert summary.status is RunStatus.SAFE_PAUSE
    assert summary.verdict == "no_progress"
    assert len(h.offers) == h.state.actions == 3
    assert not h.calls
    for frame, request in h.offers:
        assert frame.scene_id == "scene.unknown"
        assert set(frame.chooseable_ids()) == {"wait:30", "tap:b"}
        assert request["metadata"]["escalation_reason"] == "unknown_scene"
        assert request["wait_timeout"] == 300.0 and request["interruptible_wait"]
        assert "screenshot" in str(to_system_one_payload(frame))
    assert all(r.verified_outcome is True and r.progressed is False for r in h.results)
    # the stability-gated macro waits ~2 s (120 frames) before the single B tap (3+8 frames);
    # the trace records the advance step and the one tap step (a single B input)
    assert all(
        r.elapsed_frames == 120 + 3 + 8
        and [s.kind for s in r.input_trace] == ["advance", "tap"]
        for r in h.results
    )
    assert len(h.events.of_type(EventType.DECISION_AGENT_COMPLETED)) == 3
    assert all(e.details["escalation_reason"] == "unknown_scene" for e in
               h.events.of_type(EventType.DECISION_AGENT_REQUESTED))
    assert not h.events.of_type(EventType.DECISION_SYSTEMONE_COMPLETED)


def test_stale_unknown_decisions_cannot_renew_agent_window(harness):
    from contextlib import contextmanager
    from threading import Event

    h = harness()
    h.executor.actor.realtime_idle_while_deciding = True

    @contextmanager
    def stale_wait(guard):
        changed = Event()
        changed.wait = lambda timeout=None: False  # settled when offered, changed during the wait
        changed.set()
        yield SimpleNamespace(changed=changed)

    h.executor.actor.decision_wait = stale_wait
    h.perceiver.source.decision_guard = lambda *args, **kwargs: None
    h.decider.external.discard_stale_decision = lambda: None
    summary = h.runner.run()
    assert summary.status is RunStatus.SAFE_PAUSE
    assert h.state.actions == 3
    assert summary.counters["stale_decisions"] == 9
    assert summary.counters["frozen_decisions"] == 3
    assert len(h.offers) == 12


@pytest.mark.parametrize("kwargs", [{"enabled": False}, {"hybrid": False}])
def test_disabled_and_other_modes_retain_escalation(harness, kwargs):
    h = harness(**kwargs)
    assert h.runner.run().status in {RunStatus.ESCALATED, RunStatus.SAFE_PAUSE}
    assert not h.offers and not h.state.actions
    assert h.events.of_type(EventType.ESCALATION_REQUESTED)[0].outcome == "unknown_scene"


@pytest.mark.parametrize("kwargs", [
    {"valid_ui": False}, {"locked": True}, {"no_progress_enabled": False},
])
def test_wait_only_and_independent_opt_in_remain_agent_bounded(harness, kwargs):
    h = harness(choices=("wait:30",), **kwargs)
    assert h.runner.run().status is RunStatus.SAFE_PAUSE
    assert len(h.offers) == len(h.results) == 3
    assert not h.state.actions
    assert all(r.verified_outcome is True and r.elapsed_frames == 30 for r in h.results)
    if kwargs.get("valid_ui") is False or kwargs.get("locked"):
        assert all(f.chooseable_ids() == ("wait:30",) for f, _ in h.offers)


def test_alternating_options_and_position_changes_cannot_renew_window(harness):
    h = harness(choices=("tap:b", "wait:30"), oscillate=True)
    assert h.runner.run().status is RunStatus.SAFE_PAUSE
    assert len(h.offers) == 3


def test_only_executor_proven_durable_progress_rearms_window(harness):
    h = harness(progress_at=(2,))
    assert h.runner.run().status is RunStatus.SAFE_PAUSE
    assert len(h.offers) == 5
    assert h.results[1].progressed is True


@pytest.mark.parametrize("progress", [False, True])
def test_recognized_scene_does_not_itself_rearm_agent_window(harness, progress):
    h = harness(progress_at=(1,) if progress else ())
    # Synthetic recognized scene: re-use the bounded test primitives to exercise routing.
    h.registries.builders.register_scenes(("dialog.end",), UnknownBuilder())
    h.registries.detectors.register(FunctionDetector(
        "recognized", PriorityClass.FIELD_DIALOG,
        lambda s: SceneResult(scene_id="dialog.end", confidence=1) if h.state.actions else None,
    ))
    assert h.runner.run().status is RunStatus.SAFE_PAUSE
    assert bool(h.calls) is progress
    if not progress:
        assert len(h.offers) == 3
        assert h.offers[1][1]["metadata"]["escalation_reason"] == "no_progress"


def test_invalid_ram_after_input_does_not_authorize_another_press(harness):
    h = harness(invalid_after=1)
    assert h.runner.run().status is RunStatus.SAFE_PAUSE
    assert len(h.offers) == h.state.actions == 1
    assert h.results[0].error_code is ErrorCode.E_SNAPSHOT_INVALID


def test_unsupported_state_during_recovery_still_pauses(harness):
    h = harness()
    h.registries.detectors.register(FunctionDetector(
        "unsupported", PriorityClass.SYSTEM,
        lambda s: SceneResult(scene_id="system.unsupported_rom", confidence=1)
        if h.state.actions else None,
    ))
    assert h.runner.run().status is RunStatus.SAFE_PAUSE
    assert len(h.offers) == h.state.actions == 1


def test_busy_unknown_never_offers_buttons(harness):
    h = harness(busy=True)
    assert h.perceiver.perceive("test").frame is None
    assert h.runner.run().status is RunStatus.SAFE_PAUSE
    assert not h.state.actions and not h.offers


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("settles_needed", [1, 2])
def test_brief_busy_unknown_settles_inside_recovery_window(
    harness, monkeypatch, enabled, settles_needed,
):
    h = harness(enabled=enabled, choices=("wait:30",))
    # Reuse synthetic primitives for a recognized scene, independently of the unknown opt-out.
    if not enabled:
        register_unknown_recovery(h.registries)
    h.registries.builders.register_scenes(("dialog.end",), UnknownBuilder())
    transition_end = settles_needed * h.runner.config.settle_frames
    h.registries.detectors.register(FunctionDetector(
        "transition", PriorityClass.FIELD_DIALOG,
        lambda s: SceneResult(scene_id="scene.unknown", confidence=1, busy=True)
        if h.state.frame < transition_end else SceneResult(scene_id="dialog.end", confidence=1),
    ))
    assert h.runner._escalate(
        EscalationKind.NO_PROGRESS, "dialog.end", ErrorCode.E_NO_PROGRESS, {},
    ) is None
    assert h.runner._hybrid_no_progress_active
    assert h.perceiver.perceive("transition").frame is None
    settles = []
    settle = h.executor.settle

    def record_settle(frames):
        settles.append(frames)
        return settle(frames)

    monkeypatch.setattr(h.executor, "settle", record_settle)
    summary = h.runner.run()
    assert summary.status is RunStatus.SAFE_PAUSE
    assert summary.verdict == "no_progress"
    assert settles == [h.runner.config.settle_frames] * settles_needed
    assert len(h.offers) == len(h.results) == h.runner.config.no_progress_limit
    assert all(frame.scene_id == "dialog.end" for frame, _ in h.offers)
    assert not h.state.actions
    assert not any(e.outcome == "unknown_scene" for e in
                   h.events.of_type(EventType.ESCALATION_REQUESTED))


@pytest.mark.parametrize("change, code", [
    ("cursor", ErrorCode.E_FINGERPRINT_CHANGED),
    ("money", ErrorCode.E_FINGERPRINT_CHANGED),
    ("valid", ErrorCode.E_SNAPSHOT_INVALID),
])
def test_stale_unknown_choice_rejected_without_input(harness, change, code):
    h = harness()
    frame = h.perceiver.perceive("test").frame
    assert frame is not None
    setattr(h.state, change, False if change == "valid" else 1)
    result = h.executor.execute(frame, "tap:b")
    assert result.error_code is code
    assert not result.input_trace and result.elapsed_frames == 0
    assert not h.state.actions


def test_scene_change_before_execution_rejects_unknown_choice(harness):
    h = harness()
    frame = h.perceiver.perceive("test").frame
    h.registries.detectors.register(FunctionDetector(
        "recognized", PriorityClass.FIELD_DIALOG,
        lambda s: SceneResult(scene_id="dialog.end", confidence=1),
    ))
    assert h.perceiver.perceive("fresh").kind is PerceptionKind.NO_BUILDER
    result = h.executor.execute(frame, "tap:b")
    assert result.error_code is ErrorCode.E_SCENE_CHANGED
    assert not result.input_trace and not h.state.actions


def test_unoffered_choice_and_agent_interruption_send_no_input(harness):
    h = harness(choices=("tap:a",))
    assert h.runner.run().status is RunStatus.SAFE_PAUSE
    assert not h.state.actions
    assert h.events.of_type(EventType.OPTION_REJECTED)
    h = harness(stop_wait=True)
    assert h.runner.run().status is RunStatus.INTERRUPTED
    assert not h.state.actions


@pytest.mark.parametrize("value", [0, 1, "true", None])
def test_unknown_config_requires_boolean(harness, tmp_path, value):
    path = tmp_path / "config.yaml"
    path.write_text("hybrid:\n  escalate_unknown_scene: " + repr(value) + "\n")
    with pytest.raises(ValueError, match="escalate_unknown_scene"):
        load_user_config(path, environ={})
    with pytest.raises(ValueError, match="escalate_unknown_scene"):
        harness(enabled=value)


def test_unknown_config_default(tmp_path):
    assert load_user_config(tmp_path / "missing", environ={})["hybrid"]["escalate_unknown_scene"]

