"""Conservative, hybrid-only primitives for an unclassified screen.

No game-specific effect is inferred from an unknown scene. The optional controller-recovery
profile adds one confirm (A) tap only when RAM evidence says a text box is waiting and no prompt
or selection UI is open. The normal executor still owns revalidation, input budgets and the final
RAM read; one option is always exactly one bounded input.
"""

from __future__ import annotations

from pokegent.actions import Registries
from pokegent.actions._exec.models import Advance, ExecutionKind, Tap
from pokegent.actions._exec.registry import Arg, ExecutorSpec, VerifierSpec
from pokegent.options.models import Legality, Option, fingerprint
from pokegent.options.registry import BuildContext, FrameDraft

WAIT_FRAMES = 30
TAP_FRAMES = 3
BUTTONS = ("B", "UP", "DOWN", "LEFT", "RIGHT")
#: Additive, explicit opt-in. ``A`` is never a general unknown-scene input.
CONFIRM_BUTTON = "A"


def confirm_eligible(snapshot, scene) -> bool:
    """Whether one A tap is a bounded text confirmation, not an unknown prompt answer.

    Fail closed on missing evidence. A is offered only while the text printer is provably waiting
    and no menu/prompt/selection UI is open. That covers ordinary A-required dialogue without
    assuming that A is safe on a YES/NO, multichoice, list, shop, party, bag, PC or storage screen.
    """
    ui = snapshot.ui
    if ui is None or not ui.valid or scene.busy or ui.controls_locked is not False:
        return False
    text = ui.text
    if not text.valid or text.waiting_for_button is not True:
        return False
    # The box must have a current owner. A printer struct can outlive the task or script that
    # drew it; the dialog family refuses that residue rather than sending a blind A.
    script = ui.script
    corroborated = text.field_message_task is True or (
        script.running is True and script.mode_name in ("bytecode", "native")
    )
    if not corroborated:
        return False
    menu = ui.menu
    if not menu.valid:
        return False
    if menu.yes_no is not None and (
        menu.yes_no.window_in_use is not False
        or menu.yes_no.task_active is not False
        or menu.yes_no.field_prompt_open is not False
    ):
        return False
    if menu.multichoice is not None and menu.multichoice.window_in_use is not False:
        return False
    if menu.menu is not None and menu.menu.window_in_use is not False:
        return False
    if menu.list_menu is not None and menu.list_menu.window_in_use is not False:
        return False
    if menu.start_menu is not None and (
        menu.start_menu.window_id != 0xFF or menu.start_menu.task_active is not False
    ):
        return False
    if menu.party is not None and menu.party.active_hint is not False:
        return False
    if menu.bag is not None and (
        menu.bag.bag_open is not False or menu.bag.active_hint is not False
    ):
        return False
    if menu.summary_screen_open is not False:
        return False
    if menu.quest_log_state != 0:
        return False
    return True


class UnknownBuilder:
    def __init__(self, *, controller_recovery: bool = False) -> None:
        if not isinstance(controller_recovery, bool):
            raise ValueError("controller_recovery must be a boolean")
        self.controller_recovery = controller_recovery

    def build(self, ctx: BuildContext) -> FrameDraft:
        snapshot = ctx.snapshot
        ui = snapshot.ui
        options = [
            Option(
                id="wait:30", label="Wait 30 frames", legality=Legality.LEGAL,
                description="Observe for 30 frames without pressing a button.",
                executor_ref="unknown.wait", postcondition_ref="unknown.observed",
            ),
        ]
        # Missing/invalid UI evidence authorizes observation only. A reported input lock or
        # busy scene also withholds buttons, rather than interpreting unknown as unlocked.
        if ui is not None and ui.valid and not ctx.scene.busy and ui.controls_locked is not True:
            options.extend(
                Option(
                    id=f"tap:{button.lower()}", label=f"Press {button} once",
                    description="One short button press; no game-specific outcome is assumed.",
                    legality=Legality.LEGAL, executor_ref="unknown.tap",
                    executor_args={"button": button}, postcondition_ref="unknown.observed",
                )
                for button in BUTTONS
            )
        if self.controller_recovery and confirm_eligible(snapshot, ctx.scene):
            options.append(Option(
                id="tap:a", label="Press A once",
                description=(
                    "One text confirmation while the game is provably waiting on a message; "
                    "no prompt answer or game-specific outcome is assumed."
                ),
                legality=Legality.LEGAL, executor_ref="unknown.tap",
                executor_args={"button": CONFIRM_BUTTON},
                postcondition_ref="unknown.observed",
            ))
        limits = (
            "Only wait, B, and single direction taps are available. Confirmation inputs are "
            "withheld because their effects cannot be established. A screen requiring "
            "confirmation may need supervisor review after the bounded recovery window."
        )
        if self.controller_recovery:
            limits = (
                "Wait, B, single direction taps and, only while a text box is waiting with no "
                "prompt or selection UI open, one A confirmation are available. No semantic "
                "outcome is assumed; every action must be followed by a fresh observation."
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
                "screen": "Unclassified screen. Inspect the current screenshot before choosing.",
                "limits": limits,
                "ui_valid": bool(ui is not None and ui.valid),
                "menu": ui.menu_type if ui is not None and ui.valid else None,
                "printer": ui.text_printer if ui is not None and ui.valid else None,
                "controls_locked": ui.controls_locked if ui is not None and ui.valid else None,
            },
        )


def register_unknown_recovery(
    registries: Registries, *, controller_recovery: bool = False
) -> None:
    """Only the opted-in hybrid assembly calls this; no detector claims are added."""
    registries.builders.register_scenes(
        ("scene.unknown",), UnknownBuilder(controller_recovery=controller_recovery),
    )
    # A is a registry argument only in the opted-in profile, so the default assembly has no
    # executor path that could press it even from a hand-built frame.
    buttons = (*BUTTONS, CONFIRM_BUTTON) if controller_recovery else BUTTONS
    registries.executors.register(ExecutorSpec(
        "unknown.tap", ExecutionKind.ATOMIC, lambda ctx: Tap(ctx.args["button"]),
        args={"button": Arg(str, choices=buttons)},
        max_frames=TAP_FRAMES, settle_frames=30, settle_wall_s=2.0,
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
