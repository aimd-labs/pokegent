"""The bounded fishing flow: the rod is used from the bag, then the game owns the cast.

Source: pret/pokefirered @ 037335f4 ``src/item_use.c`` (``CanFish`` / ``StartFishing``) and
``src/field_player_avatar.c`` (``Task_Fishing``).  Every result -- bite ("A POKeMON's on the
hook!"), nibble and got-away -- is a ``{PAUSE_UNTIL_PRESS}`` box (``src/strings.c:1059-1061``);
``Task_Fishing`` gates both the bite battle (Fishing11 -> ``FishingWildEncounter``) and the
no-bite avatar release (Fishing16) on ``!IsTextPrinterActive(0)``, so the cast only reaches its
real terminal after the box is dismissed with A.  There is no prompt to parse and no task symbol
to guess: the cast is observed by the reader's existing ``prevent_step`` fact (``Fishing1``),
dismissed via one ``Tap`` on the result box, and resolves at the battle family's ``battle.*``
claim or at a settled ``field.free``/``field.darkness``.
"""

from __future__ import annotations

from typing import Any, Generator

from pokegent.actions._exec.models import Tap, WaitUntil

BATTLE_PREFIX = "battle."
FREE_SCENES = frozenset({"field.free", "field.darkness"})

#: ``Task_Fishing`` dot rounds are 20 frames per dot; the terminal wait spans all of them.
CAST_FRAMES = 300
#: A no-bite cast holds the avatar for the whole roll and delivers the result as a button-wait
#: dialog box, which can appear at the old 2400 boundary; give it real margin.
TERMINAL_FRAMES = 3600
#: A bite unlocks the controls and starts the wild battle in the same step.  Requiring the free
#: field to stay settled rejects that one-frame window; the no-bite/got-away path is stable.
FREE_SETTLE_FRAMES = 120


def _ui(obs: Any) -> Any:
    ui = getattr(getattr(obs, "snapshot", None), "ui", None)
    return ui if ui is not None and getattr(ui, "valid", False) else None


def cast_started(obs: Any) -> bool:
    """``Task_Fishing`` step 1: the avatar refuses ordinary steps while the rod task runs."""
    ui = _ui(obs)
    field = None if ui is None else ui.field
    return bool(field is not None and field.valid is True and field.prevent_step is True)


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


def _waiting_result_box(obs: Any) -> bool:
    """A post-cast result box the game is PAUSE_UNTIL_PRESS-waiting on; it needs an A to dismiss.

    All three Gen 3 fishing result strings carry ``{PAUSE_UNTIL_PRESS}``
    (``src/strings.c:1059-1061``): "A POKeMON's on the hook!", "Not even a nibble..", and
    "It got away..".  ``Task_Fishing`` gates BOTH the bite battle (Fishing11 ->
    ``FishingWildEncounter``) and the no-bite avatar release (Fishing16) on
    ``!IsTextPrinterActive(0)``, so the game only reaches its real terminal AFTER the box is
    dismissed with A.  While the box is up the avatar is still held (``prevent_step`` True).

    This is NOT a terminal: a dismissed "on the hook" box then starts the wild battle, so calling
    this box a settled no-battle would drop the bite (the #614 / PR #625 objection).  It is a
    handoff that must be advanced with a Tap before the battle XOR settled-field terminal decides.
    The mid-reel "dots" dialog is a pure printing box (``waiting_for_button`` False), never this.
    """
    scene = getattr(obs, "scene", None)
    if scene is None or getattr(scene, "scene_id", "").startswith(BATTLE_PREFIX):
        return False
    if not getattr(scene, "scene_id", "").startswith("dialog."):
        return False
    ui = _ui(obs)
    if ui is None or ui.field is None or ui.text is None:
        return False
    if not (ui.field.valid is True and ui.text.valid is True):
        return False
    return bool(ui.field.fade_active is False and ui.text.waiting_for_button is True)


def _auto_dismiss_no_battle_box(obs: Any) -> bool:
    """A post-cast no-bite box that has already released the avatar and auto-dismisses.

    A released (``prevent_step`` False) result box is a genuine no-battle result the game has
    already moved past -- treat it as the no-battle terminal.  The mid-reel "dots" box and the
    held-avatar waiting box (task still owns the cast) are never terminal, so requiring
    ``prevent_step`` False keeps those two out of a naive no-battle settle.
    """
    scene = getattr(obs, "scene", None)
    if scene is None or getattr(scene, "scene_id", "").startswith(BATTLE_PREFIX):
        return False
    if not getattr(scene, "scene_id", "").startswith("dialog."):
        return False
    ui = _ui(obs)
    if ui is None or ui.field is None or ui.text is None:
        return False
    if not (ui.field.valid is True and ui.text.valid is True):
        return False
    return bool(
        ui.field.prevent_step is False
        and ui.field.fade_active is False
        and ui.text.any_active is True
        and ui.text.waiting_for_button is False
    )


def _frame(snapshot: Any) -> int | None:
    value = getattr(snapshot, "emulator_frame", None)
    return value if isinstance(value, int) else None


def battle_started(obs: Any) -> bool:
    return getattr(getattr(obs, "scene", None), "scene_id", "").startswith(BATTLE_PREFIX)


class TerminalTracker:
    """The fishing terminal after the cast: a battle, or a settled no-battle field.

    The tracker itself only settles on the REAL terminal -- a battle scene or a settled free
    field (or an already-released auto-dismiss no-battle box).  A held ''waiting'' result box is
    NOT settled here; ``drive`` dismisses it with A and re-arms a fresh tracker, so a bite box
    ("on the hook") is never dropped to ``no_battle``.
    """

    def __init__(self) -> None:
        self._free_frame: int | None = None
        self.outcome: str | None = None

    def __call__(self, obs: Any) -> bool:
        if battle_started(obs):
            self.outcome = "battle"
            return True
        if _auto_dismiss_no_battle_box(obs):
            self.outcome = "no_battle"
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
    """Wait for the cast, dismiss any PAUSE_UNTIL_PRESS result box, then reach the terminal.

    The Gen 3 rod cast is NOT input-free: the result box (bite / nibble / got-away) carries
    ``{PAUSE_UNTIL_PRESS}`` and ``Task_Fishing`` only proceeds -- to ``FishingWildEncounter`` on a
    bite or to avatar release on no-bite -- once that box is dismissed with A.  ``drive`` therefore
    sends one A tap when a waiting result box appears (clearing the held PAUSE), then re-arms the
    terminal wait.  Because the bite box ("A POKeMON's on the hook!") is dismissed too and the
    result is only decided by what follows (battle XOR settled field), a bite is never reported as
    a settled no-battle.
    """
    if not cast_started(obs):
        obs = yield WaitUntil(
            cast_started,
            max_frames=CAST_FRAMES,
            failure_reason="fishing cast was not observed (prevent_step never set)",
        )
    while True:
        tracker = TerminalTracker()
        obs = yield WaitUntil(
            lambda o: tracker(o) or _waiting_result_box(o),
            max_frames=TERMINAL_FRAMES,
            failure_reason="fishing attempt neither entered battle nor returned to a settled field",
        )
        if _waiting_result_box(obs) and tracker.outcome is None:
            # Dismiss the held PAUSE_UNTIL_PRESS result box, then let the terminal decide.
            obs = yield Tap("a", hold_frames=2, wait_frames=2)
            continue
        break
    if tracker.outcome is None:
        if battle_started(obs):
            tracker.outcome = "battle"
        elif free_field_settled(obs):
            tracker.outcome = "no_battle"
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
    if _auto_dismiss_no_battle_box(_Obs(ctx)):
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
