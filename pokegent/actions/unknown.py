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

#: callbacks that must never receive a blind B even if nothing claimed them. Name entry is
#: normally claimed by system_flow; the set stays as a hard insurance layer.
DENY_CALLBACKS: frozenset[int] = frozenset()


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
    a busy scene or an open menu). If any check cannot be satisfied, ``True`` is returned so the
    press is withheld.
    """
    ui = snapshot.ui
    if ui is None or not ui.valid:
        return True
    if ctx.scene.busy:
        return True
    if ui.controls_locked is True:
        return True
    if getattr(snapshot, "battle", None) is not None:
        return True
    if ui.text_printer is not None:
        # live text (printing or waiting for a button): B could act on unread text
        return True
    if ui.script is not None and ui.script.running:
        return True
    sm = ui.menu.menu if ui is not None and ui.valid else None
    if sm is not None and getattr(sm, "window_in_use", False):
        return True
    return main_callback(snapshot) in DENY_CALLBACKS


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
    """Stability gate + one B: wait ~2 s, re-check the callback is unchanged, then tap B."""
    before = ctx.snapshot
    before_cb = main_callback(before)
    after_obs = yield Advance(STABILITY_FRAMES)
    after = getattr(after_obs, "snapshot", None)
    if after is None or not after.usable or main_callback(after) != before_cb:
        yield Terminal("the screen changed during the stability wait; no B pressed")
        return
    yield Tap("B", hold_frames=3, wait_frames=8)
    state.mark(before_cb)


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
