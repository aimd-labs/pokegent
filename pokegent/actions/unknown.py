"""Conservative recovery primitives for an unclassified screen (issue #934).

Owner decision 2026-12-25 (Carlos, @carlos in pokejev/infrastruktur): on a screen the engine
cannot classify, offer ONE B press when it is provably low-risk, then run detection again on
the next frame. If the screen is still unknown afterwards, escalation behaves exactly as
before (the run stops for review).

Conditions (Carlos, verbatim intent):
- only ONE B press per incident; after it, re-detect; still unknown -> escalate as before
- only press when the image has been unchanged for a few seconds (stability gate)
- never in battle, during evolution, while saving, or during name entry; if it cannot be
  ruled out, do not press
- log every case with a screenshot so the screen can be named afterwards (the child is told
  to inspect the current screenshot before choosing; the runner keeps the frame captures)
- tests for the success case and for every exception, then normal review and deployment

Directional taps are NOT offered: on an unknown screen a D-pad press may move a cursor the
engine does not model. B is the safest generic input (cancel/back on nearly every FireRed
non-field screen); A is withheld because it confirms selections the engine cannot read.
"""

from __future__ import annotations

from collections.abc import Generator

from pokegent.actions import Registries
from pokegent.actions._exec.models import Advance, ExecutionKind, Step, Tap, Terminal
from pokegent.actions._exec.registry import Arg, ExecutorSpec, VerifierSpec
from pokegent.games.gen3.firered.reader.schemas import StateSnapshot
from pokegent.options.models import Legality, Option, fingerprint
from pokegent.options.registry import BuildContext, FrameDraft

WAIT_FRAMES = 30
#: the screen must be unchanged this long (game frames, ~2 s) before B may be pressed
STABILITY_FRAMES = 120
TAP_FRAMES = 3
BUTTONS = ("B",)  # recovery input is B only (owner decision)

#: callbacks that must never receive a blind B even if nothing claimed them. Name entry and
#: the evolution scene are normally claimed by system_flow; the set stays as a hard insurance
#: layer (raw pointers, thumb bit included).
DENY_CALLBACKS: frozenset[int] = frozenset()

#: task signatures that mean "evolution in progress": a blind B could confirm/advance it
DENY_TASK_TOKENS: tuple[str, ...] = ("evolution",)
#: same for saving: only the explicit dialog text and the busy/task gates normally cover it
DENY_SAVE_TOKENS: tuple[str, ...] = ("save",)
#: callback labels that mean "evolution / name entry / saving machinery is running"
DENY_CALLBACK_TOKENS: tuple[str, ...] = ("evolution", "naming", "name_", "save")
#: UiEvidence sections that must have been READ before a blind B may go out. A missing section
#: means "not read", which is never safe; ``valid=False`` means unreadable, also never safe
#: (owner review 2026-12-25: "nur anbieten, wenn Text, Skript, Menü und Tasks wirklich gelesen
#: wurden"). battle is excluded: None is the legitimate "no battle" state.
REQUIRED_SECTIONS = ("text", "tasks", "script", "menu", "main")
#: sections that are optional but, once present, must be readable
_OPTIONAL_SECTIONS = ("battle",)


class UnknownIncidentState:
    """Run-scoped memory of which unknown callbacks already received the single B press."""

    def __init__(self) -> None:
        self.tried: set[int] = set()

    def mark(self, callback: int | None) -> None:
        if callback is not None:
            self.tried.add(callback)

    def already_tried(self, callback: int | None) -> bool:
        return callback is not None and callback in self.tried


def main_callback(snapshot: StateSnapshot) -> int | None:
    """The raw callback2 pointer of the snapshot, or None when it cannot be read."""
    ui = snapshot.ui
    if ui is None or not ui.valid:
        return None
    main = getattr(ui, "main", None)
    cb = getattr(main, "callback2", None) if main is not None else None
    return getattr(cb, "ptr", None)


def _b_press_is_risky(snapshot: StateSnapshot, ctx: BuildContext) -> bool:
    """True when a blind B could act on something the engine does not model (do NOT press).

    Implements Carlos's exceptions: battle, evolution, saving and name entry are all ruled out
    from RAM evidence (an active battle block, printing text, a running script, locked controls,
    a busy scene or an open menu). If any check cannot be satisfied or any UiEvidence section is
    unreadable (``valid=False``), ``True`` is returned so the press is withheld.
    """
    return _b_press_risky(snapshot, getattr(ctx.scene, "busy", False))


def _b_press_risky(snapshot: StateSnapshot, busy: bool) -> bool:
    """The gate implementation; ``busy`` is the scene's busy flag so the stability macro can
    re-check a post-wait snapshot without a full BuildContext."""
    ui = snapshot.ui
    if ui is None or not ui.valid:
        return True
    # A section that was not read (missing) or that is unreadable (valid=False) is unknown,
    # never safe (owner review 2026-12-25). Required sections must be present and readable;
    # optional sections (battle) must be readable once present.
    for name in REQUIRED_SECTIONS:
        section = getattr(ui, name, None)
        if section is None or getattr(section, "valid", True) is False:
            return True
    for name in _OPTIONAL_SECTIONS:
        section = getattr(ui, name, None)
        if section is not None and getattr(section, "valid", True) is False:
            return True
    if busy:
        return True
    if ui.controls_locked is True:
        return True
    if getattr(snapshot, "battle", None) is not None or ui.main.in_battle is True:
        return True
    if ui.text_printer is not None:
        # live text (printing or waiting for a button): B could act on unread text
        return True
    if ui.script is not None and ui.script.running:
        return True
    sm = ui.menu.menu if ui is not None and ui.valid else None
    if sm is not None and getattr(sm, "window_in_use", False):
        return True
    # Naming screen: any naming field set means the name entry owns the screen (owner review).
    if (getattr(ui.main, "naming_kind", None) is not None
            or getattr(ui.main, "naming_screen_state", None) is not None
            or getattr(ui.main, "naming_text", None) is not None):
        return True
    cb = main_callback(snapshot)
    cb_name = _callback_label(snapshot)
    if any(token in (cb_name or "").lower() for token in DENY_CALLBACK_TOKENS):
        return True
    signatures = tuple(getattr(ui, "task_signatures", ()))
    if any(token in sig.lower() for sig in signatures for token in DENY_TASK_TOKENS):
        return True
    if any(token in sig.lower() for sig in signatures for token in DENY_SAVE_TOKENS):
        return True
    return cb in DENY_CALLBACKS


def _callback_label(snapshot: StateSnapshot) -> str | None:
    """The resolved label of callback2 (``None`` when the profile cannot name the pointer)."""
    ui = snapshot.ui
    if ui is None or not ui.valid:
        return None
    main = getattr(ui, "main", None)
    cb = getattr(main, "callback2", None) if main is not None else None
    return getattr(cb, "name", None)


def _ui_digest(snapshot: StateSnapshot) -> str | None:
    """Stable RAM-level fingerprint of the UI the stability gate compares across the wait.

    ``UiEvidence.scene_digest`` covers the stable scene facts only (no I/O counters), so an
    open dialog, an animation or a changing printer state shows up, while ``state_hash`` noise
    (counters, timers) does not. This is the closest RAM proxy to "the picture did not change";
    the real pixels are bound to the decision by the capture layer, never to the executor.
    """
    ui = snapshot.ui
    if ui is None or not getattr(ui, "valid", False):
        return None
    digest = getattr(ui, "scene_digest", None)
    return None if not callable(digest) else digest()


class UnknownBuilder:
    def __init__(self, state: UnknownIncidentState | None = None) -> None:
        self.state = state or UnknownIncidentState()

    def build(self, ctx: BuildContext) -> FrameDraft:
        snapshot = ctx.snapshot
        ui = snapshot.ui
        cb = main_callback(snapshot)
        options = [
            Option(
                id="wait:30", label="Wait 30 frames", legality=Legality.LEGAL,
                description="Observe for 30 frames without pressing a button.",
                executor_ref="unknown.wait", postcondition_ref="unknown.observed",
            ),
        ]
        # ONE B per incident, only when it is provably low-risk and the screen is stable.
        if not self.state.already_tried(cb) and not _b_press_is_risky(snapshot, ctx):
            options.append(
                Option(
                    id="tap:b", label="Press B once",
                    description=(
                        "A single B press after the screen stayed unchanged; re-detection "
                        "runs before any second input. If the screen is still unknown, the "
                        "run stops for review."
                    ),
                    legality=Legality.LEGAL, executor_ref="unknown.tap_stable",
                    postcondition_ref="unknown.b_pressed",
                )
            )
        return FrameDraft(
            options=tuple(options),
            state_fingerprint=fingerprint(
                ctx.scene.scene_id, core=snapshot.state_hash,
                ui=ui.model_dump(mode="json") if ui is not None else None,
                map=snapshot.map.model_dump(mode="json") if snapshot.map is not None else None,
                battle=(getattr(snapshot, "battle").model_dump(mode="json")
                        if getattr(snapshot, "battle", None) is not None else None),
            ),
            context={
                "screen": (
                    "Unclassified screen. Inspect the current screenshot and record it "
                    "before choosing, so the screen can be named afterwards."
                ),
                "limits": (
                    "Only wait and a single B press are available on an unknown screen. "
                    "Confirmation inputs are withheld because their effects cannot be "
                    "established. After one B press, if the screen is still unknown, the "
                    "run stops for review."
                ),
                "ui_valid": bool(ui is not None and ui.valid),
                "menu": ui.menu_type if ui is not None and ui.valid else None,
                "printer": ui.text_printer if ui is not None and ui.valid else None,
                "controls_locked": ui.controls_locked if ui is not None and ui.valid else None,
            },
        )


def _tap_b_stable(
    ctx, state: UnknownIncidentState
) -> Generator[Step, object, None]:
    """Stability gate + one B: wait ~2 s, verify the UI did not change, re-check every lock,
    mark the incident BEFORE the press, then tap B exactly once."""
    before = ctx.snapshot
    before_cb = main_callback(before)
    before_digest = _ui_digest(before)
    after_obs = yield Advance(STABILITY_FRAMES)
    after = getattr(after_obs, "snapshot", None)
    if after is None or not after.usable:
        yield Terminal("the screen became unreadable during the stability wait; no B pressed")
        return
    if main_callback(after) != before_cb or _ui_digest(after) != before_digest:
        yield Terminal("the screen changed during the stability wait; no B pressed")
        return
    # Re-check every lock against the post-wait snapshot, exactly like the frame builder:
    # a screen that MAY have become risky (live text started, a menu opened, controls locked)
    # must not receive B, and the incident must stay untried so a later clean frame can retry.
    if not _macro_safe_after(after, ctx.scene):
        yield Terminal("the screen became risky during the stability wait; no B pressed")
        return
    state.mark(before_cb)
    yield Tap("B", hold_frames=3, wait_frames=8)


def _macro_safe_after(snapshot: StateSnapshot, scene) -> bool:
    """``_b_press_is_risky`` for the macro's post-wait snapshot (no BuildContext at hand)."""
    return not _b_press_risky(snapshot, getattr(scene, "busy", False))


def register_unknown_recovery(registries: Registries) -> None:
    """Called by the opted-in hybrid assembly only; no detector claims are added."""
    state = UnknownIncidentState()
    registries.builders.register_scenes(("scene.unknown",), UnknownBuilder(state))
    registries.executors.register(ExecutorSpec(
        "unknown.tap", ExecutionKind.ATOMIC, lambda ctx: Tap(ctx.args["button"]),
        args={"button": Arg(str, choices=BUTTONS)}, max_frames=TAP_FRAMES,
        settle_frames=30, settle_wall_s=2.0,
    ))
    registries.executors.register(ExecutorSpec(
        "unknown.tap_stable", ExecutionKind.MACRO,
        lambda ctx: _tap_b_stable(ctx, state),
        max_inputs=2, max_frames=STABILITY_FRAMES + TAP_FRAMES + 120,
        settle_frames=30, settle_wall_s=4.0,
    ))
    registries.executors.register(ExecutorSpec(
        "unknown.wait", ExecutionKind.DETERMINISTIC, lambda ctx: Advance(WAIT_FRAMES),
        max_frames=WAIT_FRAMES, settle_frames=30, settle_wall_s=2.0,
    ))

    def observed(ctx):
        before, after = ctx.before.emulator_frame, ctx.after.emulator_frame
        frames = WAIT_FRAMES if ctx.option.executor_ref == "unknown.wait" else TAP_FRAMES
        # This verifies the primitive and healthy RAM, not a guessed semantic outcome.
        return (ctx.after.usable and before is not None and after is not None
                and after >= before + frames)

    registries.verifiers.register(VerifierSpec(
        "unknown.observed", observed, max_frames=2, max_wall_s=1.0,
    ))

    def b_pressed(ctx):
        """The B tap ran and the game advanced; the screen may be unknown again (re-detect)."""
        before, after = ctx.before.emulator_frame, ctx.after.emulator_frame
        return (ctx.after.usable and before is not None and after is not None
                and after > before)

    registries.verifiers.register(VerifierSpec(
        "unknown.b_pressed", b_pressed, max_frames=2, max_wall_s=1.0,
    ))
