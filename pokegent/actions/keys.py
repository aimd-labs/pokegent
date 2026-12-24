"""The buttons themselves, next to the typed options of a menu, dialog or unknown screen.

The open mode (``field.open``) lets the agent do what a person with the pad can do. Typed options
stay the better choice: they say what they do and are verified by their effect. The keys make sure
that a screen, a menu entry or an amount no typed option covers is never a dead end. The free
field has the same buttons as ``ctl:*``. Every readable row of an open menu is also one choice,
``pick:<n>``: the cursor is walked there under RAM control and A pressed on the proven row.

One thing is not a key's to do: confirm something that cannot be undone. A is withheld while a
yes/no question is open or cannot be ruled out, and while the typed builder knows an irreversible
choice on the screen. Those answers are typed options with their own rules (CONTEXT.md).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pokegent.actions import Registries
from pokegent.actions._exec.models import Advance, ExecutionKind, Tap, Terminal
from pokegent.actions._exec.registry import (
    Arg,
    ExecutorRegistry,
    ExecutorSpec,
    StepContext,
    VerifierSpec,
    runs_itself,
)
from pokegent.errors import ErrorCode
from pokegent.games.gen3.firered.reader.screen_text import (
    CONFIRM_TASK,
    FORGET_TASK,
    PARTY_YES_NO_TASKS,
    UNREADABLE,
    plain,
)
from pokegent.games.gen3.firered.reader.ui_schemas import UiEvidence, stale_yes_no_window
from pokegent.options.models import DecisionFrame, FrozenDict, Legality, Option, Risk, fingerprint
from pokegent.options.registry import BuildContext, BuilderRegistry, FrameDraft

if TYPE_CHECKING:
    from pokegent.pipeline import Observation

logger = logging.getLogger(__name__)

REF_TAP, REF_WAIT, REF_PICK = "keys.tap", "keys.wait", "keys.pick"
POST_PRESSED = "keys.pressed"
MenuReader = Callable[[Any], "dict[str, Any] | None"]
BUTTONS = ("A", "B", "UP", "DOWN", "LEFT", "RIGHT", "START", "SELECT")
TAP_FRAMES = 3
WAIT_FRAMES = 30
#: The game answers a press within this many frames; a screen fade may take longer.
ANSWER_FRAMES, FADE_FRAMES = 20, 240
#: A picture that stays the same this long is finished; one that never does is simply animated.
MOMENT, ANIMATED_FRAMES = 30, 120
SCREEN = "No typed option fits this screen. Take a screenshot and use the key:* options."
#: What the game writes on the row that closes a list, whatever the typed option calls it.
WAYS_OUT = ("cancel", "see ya!")
#: Tasks that wait for an answer without the yes/no box of the field.
ASKING = frozenset((CONFIRM_TASK, FORGET_TASK, *PARTY_YES_NO_TASKS))
NO_A = "key:a is withheld: something that cannot be undone may be waiting for a yes."


def _or_none(read: Callable[..., Any], *args: Any) -> Any:
    """What the picture shows is a help; a fault in reading it must not end the run."""
    try:
        return read(*args)
    except Exception:
        logger.warning("the picture could not be read", exc_info=True)
        return None


def question_ruled_out(ui: UiEvidence | None) -> bool:
    """RAM shows that no yes/no box waits for an answer. Unreadable evidence is not proof."""
    if ui is None or not ui.valid or not ui.menu.valid:
        return False
    box, menu = ui.menu.yes_no, ui.menu.menu
    if any(task.func.ptr & ~1 in ASKING or "YesNo" in (task.func.name or "")
           for task in ui.tasks.active):
        return False
    if (ui.menu_type == "start_menu_subprompt" and menu is not None and menu.window_in_use
            and menu.max_cursor_pos == 1):
        return False  # START > SAVE
    if box is None or menu is None or box.task_active is not False:
        return False
    # The box is a two-entry menu on its own window. The window id alone says nothing: it stays
    # behind when a box closes, and the next menu reuses that window.
    two_entries = menu.window_id == box.window_id and menu.max_cursor_pos == 1
    return not (box.window_in_use and two_entries) or stale_yes_no_window(ui)


def may_press_a(ui: UiEvidence | None, typed: DecisionFrame | None) -> bool:
    if not question_ruled_out(ui):
        return False
    if typed is None or not typed.options:
        # Battle questions use neither the yes/no window nor its task, so only a builder that
        # understands the battle screen can rule one out.
        return ui.main.valid and ui.main.in_battle is False
    return not any(
        option.irreversible or option.risk is Risk.HIGH
        for option in (*typed.options, *typed.all_options, *typed.diagnostics)
    )


def is_key(option: Option | None) -> bool:
    return option is not None and option.executor_ref in (REF_TAP, REF_WAIT, REF_PICK)


def refusal(option: Option, snapshot: Any) -> tuple[ErrorCode, str] | None:
    """The one thing a button of a handed-over screen still has to respect."""
    confirms = option.executor_ref == REF_PICK or option.executor_args.get("button") == "A"
    if confirms and not may_press_a(snapshot.ui, None):
        return ErrorCode.E_NOT_CHOOSEABLE, NO_A
    return None


def _nothing_to_decide(frame: DecisionFrame, executors: ExecutorRegistry) -> bool:
    """Only text to page through or a wait. A single *answer* is still the agent's to give."""
    only = frame.forced_option()
    return only is not None and not frame.diagnostics and runs_itself(executors, only)


def key_options(confirm: bool) -> tuple[Option, ...]:
    facts = {"core_control": True}
    keys = [
        Option(
            id=f"key:{button.lower()}",
            label=f"Press {button} once",
            description=f"Press {button} once.",
            legality=Legality.LEGAL,
            executor_ref=REF_TAP,
            executor_args={"button": button},
            postcondition_ref=POST_PRESSED,
            facts=facts,
        )
        for button in BUTTONS
        if confirm or button != "A"
    ]
    keys.append(
        Option(
            id="key:wait",
            label="Wait half a second",
            description="Let the game run for half a second without a button.",
            legality=Legality.LEGAL,
            executor_ref=REF_WAIT,
            postcondition_ref=POST_PRESSED,
            facts=facts,
        )
    )
    return tuple(keys)


def _stands_for(typed: str, row: str) -> bool:
    """Strict on purpose: a row offered twice is noise, a row hidden by mistake is a lost choice."""
    name = plain(row.split("  ")[0])
    return typed in (name, f"buy {name}", f"sell {name}")


def pick_options(menu: dict[str, Any], typed: DecisionFrame | None) -> tuple[Option, ...]:
    """One option per readable row that no typed option already stands for."""
    options = typed.options if typed is not None else ()
    named = [plain(option.label) for option in options]
    if any(option.id.rpartition(":")[2] in ("cancel", "quit") for option in options):
        named += WAYS_OUT
    first = menu.get("above", 0)
    return tuple(
        Option(
            id=f"pick:{first + row}",
            label=f"Choose {label}",
            legality=Legality.LEGAL,
            executor_ref=REF_PICK,
            executor_args={"row": first + row},
            postcondition_ref=POST_PRESSED,
            facts={"core_control": True, "row": label},
        )
        for row, label in enumerate(menu["rows"])
        if label != UNREADABLE and not any(_stands_for(text, label) for text in named)
    )


def _pick(ctx: StepContext, read_menu: MenuReader) -> Generator[Any, Observation, None]:
    """Walk the cursor to the row, check that it is still that row, press A.

    A list that does not react has a message in front of it: B, which decides nothing, reads on."""
    label, target = ctx.option.facts["row"], ctx.args["row"]
    snapshot, stuck, dismissed, previous = ctx.snapshot, 0, 0, None
    while True:
        menu = read_menu(snapshot)
        if menu is None:
            yield Terminal("the menu closed before the row was reached")
            return
        rows, at = menu["rows"], menu["cursor"]
        if "above" in menu:  # RAM numbers the whole list
            first = menu["above"]
            goal = target - first if 0 <= target - first < len(rows) else None
            step = target - first - at
        else:  # the picture only has what is visible, and that scrolls
            goal = min((i for i, row in enumerate(rows) if row == label),
                       key=lambda i: abs(i - target), default=None)
            target = goal if goal is not None else target
            step = target - at
        if goal is None and "above" not in menu or goal is not None and rows[goal] != label:
            yield Terminal(f"{label} is no longer there")
            return
        if step == 0:
            if not question_ruled_out(snapshot.ui):
                yield Terminal("a question opened")
                return
            yield Tap("A", hold_frames=TAP_FRAMES, wait_frames=8)
            return
        here = menu.get("above", 0) + at, tuple(rows)
        stuck = stuck + 1 if here == previous else 0
        if stuck > 2:
            if dismissed == 3:
                yield Terminal("the cursor does not move")
                return
            # Something was said over the list ("It can't be used now.") and waits to be read.
            stuck, previous, dismissed = 0, None, dismissed + 1
            snapshot = (yield Tap("B", hold_frames=TAP_FRAMES, wait_frames=24)).snapshot
            continue
        previous = here
        snapshot = (yield Tap("DOWN" if step > 0 else "UP", hold_frames=TAP_FRAMES,
                              wait_frames=8)).snapshot


@dataclass(frozen=True)
class _Screen:
    """Builder for a screen that has no typed frame."""

    confirm: bool

    def build(self, ctx: BuildContext) -> FrameDraft:
        ui = ctx.snapshot.ui
        return FrameDraft(
            options=key_options(self.confirm),
            state_fingerprint=fingerprint(
                ctx.scene.scene_id,
                core=ctx.snapshot.state_hash,
                ui=ui.scene_digest() if ui is not None else None,  # not its animation counters
            ),
        )


class Keys:
    """Adds the keys, and the open menu as text, to a settled screen's typed options."""

    def __init__(
        self,
        executors: ExecutorRegistry,
        read_menu: MenuReader | None = None,
        read_text: Callable[[], list[str]] | None = None,
        picture: Callable[[], bytes | None] | None = None,
    ) -> None:
        self.executors, self.read_text, self.picture = executors, read_text, picture
        self.read_menu = read_menu

    def wait_for_picture(self, frame: DecisionFrame, advance: Callable[[int], Any]) -> bool:
        """Before the agent is asked: let the screen finish drawing. RAM names a new screen long
        before it can be seen. True if the picture changed, so that it must be read again."""
        only = frame.forced_option()
        if (
            self.picture is None
            or frame.scene_id.startswith(("field.", "battle."))
            or only is not None and runs_itself(self.executors, only)
        ):
            return False
        ran, before = 0, _or_none(self.picture)
        while ran < (FADE_FRAMES if before is None else ANIMATED_FRAMES):
            advance(MOMENT)
            ran, shown = ran + MOMENT, _or_none(self.picture)
            if shown is not None and shown == before:
                return ran > MOMENT
            before = shown
        return True

    def frame(
        self,
        builders: BuilderRegistry,
        ctx: BuildContext,
        typed: DecisionFrame | None,
        decision_id: str,
        *,
        ask: bool = False,
    ) -> DecisionFrame | None:
        if typed is not None and not ask and _nothing_to_decide(typed, self.executors):
            return typed
        confirm = may_press_a(ctx.snapshot.ui, typed)
        if typed is None:
            frame = builders.build(ctx, decision_id, builder=_Screen(confirm))
        else:
            frame = typed.model_copy(
                update={"options": (*typed.options, *key_options(confirm))}
            )
        # The typed frames of field and battle say all of it, and more exactly.
        spoken_for = typed is not None and ctx.scene.scene_id.startswith(("field.", "battle."))
        read = self.read_menu is not None and not spoken_for
        menu = _or_none(self.read_menu, ctx.snapshot) if read else None
        if menu is not None and confirm:
            keys = len(key_options(confirm))
            picks = pick_options(menu, typed)
            frame = frame.model_copy(
                update={"options": (*frame.options[:-keys], *picks, *frame.options[-keys:])}
            )
        notes = dict(frame.context)
        if len(frame.options) == len(key_options(confirm)):
            notes["screen"] = SCREEN
        if not confirm:
            notes["keys"] = NO_A
        if menu is not None:
            notes["menu_rows"] = menu
        if self.read_text is not None and not spoken_for and (text := _or_none(self.read_text)):
            notes["screen_text"] = text
        return frame.model_copy(update={"context": FrozenDict(notes)})


def register(
    registries: Registries,
    read_menu: MenuReader | None = None,
    picture: Callable[[], bytes | None] | None = None,
    read_text: Callable[[], list[str]] | None = None,
) -> Keys:
    registries.executors.register(ExecutorSpec(
        REF_TAP, ExecutionKind.ATOMIC, lambda ctx: Tap(ctx.args["button"]),
        args={"button": Arg(str, choices=BUTTONS)}, max_frames=TAP_FRAMES,
        settle_frames=60, settle_wall_s=4.0, sends_only=True,
    ))  # fmt: skip
    # Atomic, not deterministic: waiting is the agent's choice here, never the runner's.
    registries.executors.register(ExecutorSpec(
        REF_WAIT, ExecutionKind.ATOMIC, lambda ctx: Advance(WAIT_FRAMES),
        max_frames=WAIT_FRAMES, settle_frames=60, settle_wall_s=4.0, sends_only=True,
    ))  # fmt: skip

    if read_menu is not None:
        registries.executors.register(ExecutorSpec(
            REF_PICK, ExecutionKind.MACRO, lambda ctx: _pick(ctx, read_menu),
            args={"row": Arg(int, min=0)}, max_inputs=130,
            settle_frames=60, settle_wall_s=4.0,
        ))  # fmt: skip

    def pressed(ctx) -> bool:
        """The game had time to answer."""
        before, after, ui = ctx.before.emulator_frame, ctx.after.emulator_frame, ctx.after.ui
        if not ctx.after.usable or before is None or after is None:
            return False
        fading = ui is not None and ui.field.fade_active is True
        return after - before >= (FADE_FRAMES if fading else ANSWER_FRAMES)

    registries.verifiers.register(VerifierSpec(
        POST_PRESSED, pressed, max_frames=FADE_FRAMES + ANSWER_FRAMES, max_wall_s=10.0,
    ))  # fmt: skip
    return Keys(registries.executors, read_menu, read_text, picture)
