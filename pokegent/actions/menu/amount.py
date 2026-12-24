"""How many, and are you sure: the two questions of the bag, its pouches and the player's PC.

Any amount the game allows can be chosen: one form for it, one way to turn the game's dial to it.

``AdjustQuantityAccordingToDPadInput`` (pret/pokefirered ``src/menu_helpers.c``) is the dial of
every "how many" question: UP and DOWN change it by one, RIGHT and LEFT by ten. The shop family
owns the dials of buying and of selling from the bag; all others are read here.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from typing import Any

from pokegent.actions._exec.models import ExecutionKind, Tap, WaitUntil
from pokegent.actions._exec.registry import (
    Arg,
    ExecutorSpec,
    StepContext,
    VerifierSpec,
    VerifyContext,
)
from pokegent.actions.menu.dialog.macros import answer_yes_no_from
from pokegent.games.gen3.firered.reader.schemas import StateSnapshot
from pokegent.games.gen3.firered.reader.screen_text import CONFIRM_TASK, DIAL_TASKS
from pokegent.games.gen3.firered.reader.ui_schemas import UiEvidence
from pokegent.options.models import Form, Legality, Option, Risk

REF_AMOUNT, REF_ANSWER, POST_ANSWERED = "menu.amount", "menu.answer", "menu.question_answered"
REF_SAVE = "menu.answer_save"


def amount_form(maximum: int, make: Callable[[int], Option]) -> Form:
    def parse(text: str) -> Option | str:
        value = int(text) if text.isascii() and text.isdigit() and len(text) < 4 else 0
        if value < 1 or value > maximum or str(value) != text:
            return f"quantity:<n> takes a whole number from 1 to {maximum}"
        return make(value)

    return Form("quantity:<n>", f"any amount from 1 to {maximum}", parse)


def dial(
    snapshot: StateSnapshot,
    read: Callable[[StateSnapshot], int | None],
    target: int,
    press: Callable[[StateSnapshot, str], Generator],
) -> Generator[Any, Any, StateSnapshot]:
    """Turn the dial to ``target``; every press is read back. A lost press is pressed again."""
    missed = 0
    while (current := read(snapshot)) != target:
        if current is None or missed > 3:
            raise RuntimeError(f"the quantity reads {current}, wanted {target}; A not pressed")
        step = target - current
        small, large = ("up", "right") if step > 0 else ("down", "left")
        snapshot = (yield from press(snapshot, large if abs(step) >= 10 else small)).snapshot
        missed = missed + 1 if read(snapshot) == current else 0
    return snapshot


def open_dial(ui: UiEvidence | None) -> tuple[str, int, int] | None:
    """(what for, amount now, most allowed) of the "how many" question on the screen."""
    for task in ui.tasks.active if ui is not None and ui.valid else ():
        verb = DIAL_TASKS.get(task.func.ptr & ~1)
        if verb is not None and len(task.data) > 8 and 1 <= task.data[8] <= task.data[2]:
            return verb, task.data[8], task.data[2]
    return None


def open_confirm(ui: UiEvidence | None) -> bool:
    menu = ui.menu.menu if ui is not None and ui.valid else None
    return (
        menu is not None and menu.window_in_use and menu.consistent and menu.max_cursor_pos == 1
        and any(task.func.ptr & ~1 == CONFIRM_TASK for task in ui.tasks.active)
    )  # fmt: skip


def confirm_options() -> tuple[Option, Option]:
    asked = "Really do it with the chosen amount?"
    return tuple(
        Option(
            id=answer,
            label=answer.upper(),
            description=effect,
            legality=Legality.LEGAL,
            executor_ref=REF_ANSWER,
            executor_args={"entry": entry},
            postcondition_ref=POST_ANSWERED,
            risk=Risk.LOW if entry else Risk.HIGH,
            verb=answer.upper(),
            semantic_prompt=asked,
            effect_description=effect,
            irreversible=not entry,
            facts={"prompt_kind": "yes_no", "affirmative": not entry, "escape": bool(entry)},
        )
        for entry, (answer, effect) in enumerate((
            ("yes", "The chosen amount of the item leaves the bag. This cannot be undone."),
            ("no", "Nothing happens; back to the list."),
        ))
    )  # fmt: skip


def amount_option(verb: str, value: int) -> Option:
    return Option(
        id=f"quantity:{value}",
        label=f"{verb.title()} {value}",
        description=f"Set the amount to {value} and confirm it with A.",
        legality=Legality.LEGAL,
        executor_ref=REF_AMOUNT,
        executor_args={"amount": value},
        postcondition_ref=POST_ANSWERED,
        risk=Risk.LOW,
        verb="SET_QUANTITY",
    )


def turn(snapshot: StateSnapshot, target: int) -> Generator[Any, Any, None]:
    """Turn the open dial to ``target`` and press A."""

    def press(_: StateSnapshot, button: str) -> Generator[Any, Any, Any]:
        return (yield Tap(button, hold_frames=4, wait_frames=6))

    def read(snapshot: StateSnapshot) -> int | None:
        found = open_dial(snapshot.ui)
        return found and found[1]

    snapshot = yield from dial(snapshot, read, target, press)
    yield from press(snapshot, "a")


def _answer_save(ctx: StepContext):
    """Answer the question of START > SAVE. The next one may look the same ("overwrite it?"), so
    the proof is taken here: the game prints or closes the box in answer to the button."""
    yield from answer_yes_no_from(ctx, ctx.snapshot, int(ctx.args["entry"]))

    def took(current: Any) -> bool:
        ui = current.snapshot.ui
        return ui is not None and ui.valid and (
            ui.text.printing is True or ui.menu_type != "start_menu_subprompt")  # fmt: skip

    yield WaitUntil(took, max_frames=120, failure_reason="the answer was not taken")
    ctx.args["_done"] = True


def _answered(ctx: VerifyContext) -> bool:
    now = ctx.after.ui
    return open_confirm(ctx.before.ui) != open_confirm(now) or (
        open_dial(ctx.before.ui) is not None and open_dial(now) is None
    )


EXECUTORS = (
    ExecutorSpec(
        REF_AMOUNT, ExecutionKind.MACRO, lambda ctx: turn(ctx.snapshot, int(ctx.args["amount"])),
        args={"amount": Arg(int, min=1, max=999)}, max_inputs=120, max_frames=2400,
    ),
    ExecutorSpec(
        REF_ANSWER, ExecutionKind.MACRO,
        lambda ctx: answer_yes_no_from(ctx, ctx.snapshot, int(ctx.args["entry"])),
        args={"entry": Arg(int, min=0, max=1)}, max_inputs=2, max_frames=240,
    ),
    ExecutorSpec(
        REF_SAVE, ExecutionKind.MACRO, _answer_save, args={"entry": Arg(int, min=0, max=1)},
        max_inputs=2, max_frames=360, settle_frames=900, settle_wall_s=60.0,
    ),
)  # fmt: skip
VERIFIER = VerifierSpec(POST_ANSWERED, _answered, max_frames=240, max_wall_s=15.0)
