"""Core play primitives: what a person can always do from field control.

These options are deliberately independent of the objective planner. The semantic field options
remain the fast path (walk to a named target, talk to a local id, use a field move); when route
search or a target builder cannot produce a fitting option, the same decision still contains the
ordinary controller vocabulary: one bounded step in each direction, a face-only turn and the
A/B/START/SELECT presses. A in front of a cut tree, a boulder, a Surf edge or a talking person is
the game's own field-move/interaction input, so no semantic planner is required to make progress.

Every option is one bounded input. The executor re-reads the frame before pressing and the
verifier requires a fresh, healthy observation after it. Nothing here guesses a game-specific
outcome, so a primitive is never claimed to complete an objective by itself.
"""

from __future__ import annotations

from collections.abc import Iterable

from pokegent.actions._exec.models import ExecutionKind, Tap
from pokegent.actions._exec.registry import (
    Arg,
    ExecutorRegistry,
    ExecutorSpec,
    VerifierRegistry,
    VerifierSpec,
)
from pokegent.options.models import Legality, Option, Risk

TAP = "core.tap"
OBSERVED = "core.observed"

#: One short press of the console's ordinary controls. Directional presses both step and turn:
#: the game decides which one applies from the tile in front of the player.
BUTTONS = ("up", "down", "left", "right", "a", "b", "start", "select")
DIRECTIONS = frozenset({"up", "down", "left", "right"})
STEP_HOLD, STEP_WAIT = 6, 1  # one field step/turn, matching the ordinary walk macro
PRESS_HOLD, PRESS_WAIT = 4, 2  # ordinary A/B/menu press
TAP_SETTLE_FRAMES = 30

_LABELS = {
    "up": "Step north",
    "down": "Step south",
    "left": "Step west",
    "right": "Step east",
    "a": "Press A",
    "b": "Press B",
    "start": "Press START",
    "select": "Press SELECT",
}
_DESCRIPTIONS = {
    "up": "One bounded step north; the game turns instead when that tile is blocked.",
    "down": "One bounded step south; the game turns instead when that tile is blocked.",
    "left": "One bounded step west; the game turns instead when that tile is blocked.",
    "right": "One bounded step east; the game turns instead when that tile is blocked.",
    "a": (
        "One bounded A press. Facing a person, sign, tree, boulder or water edge, this is the "
        "ordinary talk/read/field-move input."
    ),
    "b": "One bounded B press; this is the ordinary cancel/back input.",
    "start": "One bounded START press; this opens or closes the START menu.",
    "select": "One bounded SELECT press.",
}


def options() -> tuple[Option, ...]:
    """The primitive controller vocabulary for a controllable field frame."""
    out: list[Option] = []
    for button in BUTTONS:
        is_direction = button in DIRECTIONS
        out.append(
            Option(
                id=f"tap:{button}",
                label=_LABELS[button],
                description=_DESCRIPTIONS[button],
                legality=Legality.LEGAL,
                facts={
                    "primitive": True,
                    "button": button,
                    "bounded_inputs": 1,
                    "steps": 1 if is_direction else 0,
                    "interaction": button == "a",
                },
                executor_ref=TAP,
                executor_args={"button": button},
                risk=Risk.LOW,
                postcondition_ref=OBSERVED,
                verb="FACE" if is_direction else "INTERACT_WITH",
            )
        )
    return tuple(out)


def register(executors: ExecutorRegistry, verifiers: VerifierRegistry) -> None:
    """Register the one primitive executor and its health/frame verifier."""
    def tap(ctx):
        button = ctx.args["button"]
        if button in DIRECTIONS:
            return Tap(button.upper(), hold_frames=STEP_HOLD, wait_frames=STEP_WAIT)
        return Tap(button.upper(), hold_frames=PRESS_HOLD, wait_frames=PRESS_WAIT)

    executors.register(
        ExecutorSpec(
            TAP,
            ExecutionKind.ATOMIC,
            tap,
            args={"button": Arg(str, choices=BUTTONS)},
            max_inputs=1,
            max_frames=90,
            settle_frames=TAP_SETTLE_FRAMES,
            settle_wall_s=2.0,
        )
    )

    def observed(ctx) -> bool:
        """The press was followed by a fresh, readable observation on a later frame."""
        before = ctx.before.emulator_frame
        after = ctx.after.emulator_frame
        return bool(
            ctx.after.usable
            and before is not None
            and after is not None
            and after > before
        )

    verifiers.register(
        VerifierSpec(OBSERVED, observed, max_frames=60, max_wall_s=3.0)
    )


def primitive_ids(options: Iterable[Option]) -> frozenset[str]:
    """Ids of the primitive rows in ``options`` (diagnostics keep their semantic siblings)."""
    return frozenset(option.id for option in options if option.facts.get("primitive") is True)
