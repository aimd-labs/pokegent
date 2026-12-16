"""The bounded fishing flow after the rod is used from the bag.

Source: pret/pokefirered @ 037335f4 ``src/item_use.c`` (``CanFish`` / ``StartFishing``) and
``src/field_player_avatar.c`` (``Task_Fishing``). The bite, no-bite and got-away messages
all pause for acknowledgment in window 0. After the printer finishes, the task either
starts a wild encounter or releases the field.
"""

from __future__ import annotations

from typing import Any, Generator

from pokegent.actions._exec.models import Tap, WaitUntil
from pokegent.actions.menu.dialog.evidence import ADVANCE, callback_name, window0_printer
from pokegent.games.gen3.firered.reader.ui_symbols import FIELD_CALLBACKS

BATTLE_PREFIX = "battle."
FREE_SCENES = frozenset({"field.free", "field.darkness"})

#: ``Task_Fishing`` dot rounds are 20 frames per dot; the terminal wait spans all of them.
CAST_FRAMES = 300
#: The result printer can appear at the old 2400-frame boundary.
TERMINAL_FRAMES = 3600
#: Bound the transition after the single acknowledgment, including the free-field settle.
AFTER_ACK_FRAMES = 240
#: Zero-based tStep (data[0]) indexes into sFishingStateFuncs for Fishing11 and Fishing16.
RESULT_STEPS = frozenset({10, 15})
#: A bite unlocks the controls and starts the wild battle in the same step.  Requiring the free
#: field to stay settled rejects that one-frame window; the no-bite/got-away path is stable.
FREE_SETTLE_FRAMES = 120


def _ui(obs: Any) -> Any:
    ui = getattr(getattr(obs, "snapshot", None), "ui", None)
    return ui if ui is not None and getattr(ui, "valid", False) else None


def fishing_task_live(obs: Any) -> bool:
    """``Task_Fishing`` is active in a readable task list.

    The task list is the only positive evidence that a cast is running: ``prevent_step`` is shared
    by every other field lock (a script that locks controls, a strength push, an elevator), so it
    cannot answer who owns the frame.
    """
    ui = _ui(obs)
    tasks = None if ui is None else getattr(ui, "tasks", None)
    if tasks is None or getattr(tasks, "valid", False) is not True:
        return False
    active = getattr(tasks, "active", None)
    if active is None:
        return False
    return any(
        getattr(getattr(task, "func", None), "name", None) == "Task_Fishing" for task in active
    )


def cast_started(obs: Any) -> bool:
    """``Task_Fishing`` step 1: the avatar refuses ordinary steps while the rod task runs.

    The flag is necessary but not sufficient. A frame whose ``prevent_step`` is set by something
    other than the rod task -- or whose task list cannot be read -- is not a cast, so the macro
    never acknowledges it: an A press there would land in whatever script owns the frame.
    """
    ui = _ui(obs)
    field = None if ui is None else ui.field
    if not (field is not None and field.valid is True and field.prevent_step is True):
        return False
    return fishing_task_live(obs)


def free_field_settled(obs: Any) -> bool:
    """A readable field with no owned task, no text box, and no locked controls."""
    scene = getattr(obs, "scene", None)
    if getattr(scene, "scene_id", None) not in FREE_SCENES or getattr(scene, "busy", False):
        return False
    ui = _ui(obs)
    if ui is None or ui.field is None or ui.script is None or ui.text is None:
        return False
    if not (ui.field.valid is True and ui.script.valid is True and ui.text.valid is True):
        return False
    return bool(
        ui.field.prevent_step is False
        and ui.script.controls_locked is False
        and ui.field.fade_active is False
        and ui.text.any_active is False
        and ui.text.waiting_for_button is False
    )


def _acknowledgment_ready(obs: Any) -> bool:
    """Fishing11/Fishing16 run the window-0 printer while the field remains locked."""
    scene = getattr(obs, "scene", None)
    if getattr(scene, "scene_id", None) != ADVANCE or scene.busy:
        return False
    ui = _ui(obs)
    if ui is None or not (
        ui.main.valid
        and ui.field.valid
        and ui.text.valid
        and ui.tasks.valid
        and ui.script.valid
        and callback_name(ui) in FIELD_CALLBACKS
        and ui.main.in_battle is False
        and ui.field.prevent_step is True
        and ui.field.fade_active is False
        and ui.script.controls_locked is True
        and ui.script.running is False
        and ui.text.field_message_task is False
    ):
        return False
    printer = window0_printer(ui)
    return bool(
        printer is not None
        and len(ui.text.printers) == 1
        and printer.state_name == "wait"
        and any(
            task.func.name == "Task_Fishing" and task.data and task.data[0] in RESULT_STEPS
            for task in ui.tasks.active
        )
    )


def _frame(snapshot: Any) -> int | None:
    value = getattr(snapshot, "emulator_frame", None)
    return value if isinstance(value, int) else None


def battle_started(obs: Any) -> bool:
    return getattr(getattr(obs, "scene", None), "scene_id", "").startswith(BATTLE_PREFIX)


class TerminalTracker:
    """The fishing terminal after the cast: a battle, or a settled no-battle field."""

    def __init__(self) -> None:
        self._free_frame: int | None = None
        self.outcome: str | None = None

    def __call__(self, obs: Any) -> bool:
        if battle_started(obs):
            self.outcome = "battle"
            return True
        if free_field_settled(obs):
            frame = _frame(getattr(obs, "snapshot", None))
            if frame is None:
                self._free_frame = None
                return False
            if self._free_frame is None:
                self._free_frame = frame
            if frame - self._free_frame >= FREE_SETTLE_FRAMES:
                self.outcome = "no_battle"
                return True
        else:
            self._free_frame = None
        return False


def drive(obs: Any) -> Generator[WaitUntil | Tap, Any, str]:
    """Wait for the cast, acknowledge its owned printer once and verify the terminal."""
    if not cast_started(obs):
        obs = yield WaitUntil(
            cast_started,
            max_frames=CAST_FRAMES,
            failure_reason=(
                "fishing cast was not observed (no live Task_Fishing behind prevent_step)"
            ),
        )
    tracker = TerminalTracker()
    failure = "fishing attempt neither entered battle nor returned to a settled field"
    obs = yield WaitUntil(
        lambda current: tracker(current) or _acknowledgment_ready(current),
        max_frames=TERMINAL_FRAMES,
        failure_reason=failure,
    )
    if tracker(obs):
        return tracker.outcome or "unknown"
    # The executor reobserves at the wait boundary. Only that observation may authorize A.
    if _acknowledgment_ready(obs):
        obs = yield Tap("a", hold_frames=4, wait_frames=2)
    if not tracker(obs):
        yield WaitUntil(tracker, max_frames=AFTER_ACK_FRAMES, failure_reason=failure)
    return tracker.outcome or "unknown"


def resolved(ctx: Any) -> bool:
    """Postcondition: the action ended in a battle or a settled free field after a real attempt.

    The option is only legal while facing fishable water in ``field.free``; the macro can only
    reach its terminal after ``cast_started`` was observed.  A no-battle also has to have spent at
    least the settle window, so a pre-existing free snapshot cannot satisfy it.
    """
    scene = getattr(getattr(ctx, "scene", None), "scene_id", "")
    if scene.startswith(BATTLE_PREFIX):
        return True
    if not free_field_settled(_Obs(ctx)):
        return False
    before_frame = _frame(getattr(ctx, "before", None))
    after_frame = _frame(getattr(ctx, "after", None))
    if before_frame is None or after_frame is None or after_frame < before_frame:
        return False
    return after_frame - before_frame >= FREE_SETTLE_FRAMES


class _Obs:
    def __init__(self, ctx: Any) -> None:
        self.snapshot = getattr(ctx, "after", None)
        self.scene = getattr(ctx, "scene", None)
