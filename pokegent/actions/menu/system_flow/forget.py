"""Open mode: "Which move should be forgotten?" outside battle and evolution (Rare Candy, TM, HM).

The game shows it with the summary screen, and A replaces the move at once: it does not ask again.
Re-ordering the moves of an ordinary summary runs another task and loses nothing.
"""

from __future__ import annotations

from typing import Any

from pokegent.actions._exec.models import Advance, ExecutionKind, Tap
from pokegent.actions._exec.registry import (
    Arg,
    ExecutorSpec,
    StepContext,
    VerifierSpec,
    VerifyContext,
)
from pokegent.actions.menu.dialog.evidence import animation_message_waiting
from pokegent.games.gen3.firered.reader.screen_text import FORGET_TASK
from pokegent.games.gen3.firered.rom.move_mappings import HM_MOVE_IDS
from pokegent.options.models import Legality, Option, Risk, fingerprint
from pokegent.options.registry import FrameDraft

REF_FORGET, POST_FORGOTTEN = "summary.forget", "summary.move_forgotten"


def is_open(ui: Any) -> bool:
    return ui is not None and ui.valid and any(
        task.func.ptr & ~1 == FORGET_TASK for task in ui.tasks.active)  # fmt: skip


def _moves(snapshot: Any) -> tuple[int, ...]:
    menu = snapshot.ui.menu.party if snapshot.ui is not None else None
    slot = menu.slot_id if menu is not None else None
    member = next((mon for mon in snapshot.party if mon.slot == slot), None)
    return tuple(move.move_id for move in member.moves) if member is not None else ()


def frame(snapshot: Any, cancel: Option, tables: Any) -> FrameDraft:
    question = "Which move should be forgotten?"

    def name(move: int) -> str:
        return tables.move_name(move) if tables is not None else f"move {move}"

    moves = _moves(snapshot)
    options = tuple(
        Option(
            id=f"forget_move:{row}",
            label=f"Forget {name(move)}",
            description=f"{name(move)} is lost and the new move takes its place."
            if move not in HM_MOVE_IDS else "The game refuses to forget an HM move.",
            legality=Legality.UNAVAILABLE if move in HM_MOVE_IDS else Legality.LEGAL,
            executor_ref=None if move in HM_MOVE_IDS else REF_FORGET,
            executor_args={} if move in HM_MOVE_IDS else {"slot": row, "move": move},
            postcondition_ref=None if move in HM_MOVE_IDS else POST_FORGOTTEN,
            risk=Risk.HIGH,
            irreversible=move not in HM_MOVE_IDS,
            verb="REPLACE_MOVE",
            semantic_prompt=question,
            effect_description="lost for good" if move not in HM_MOVE_IDS else None,
        )
        for row, move in enumerate(moves)
        if move
    )  # fmt: skip
    keep = cancel.model_copy(update={
        "label": "Forget nothing",
        "description": "Press B: all moves stay; the game asks whether to stop learning.",
    })  # fmt: skip
    return FrameDraft(
        options=(*options, keep),
        state_fingerprint=fingerprint("party.summary", asks="forget", moves=moves),
        context={"summary": question},
    )


def _forget(ctx: StepContext):
    """Walk to the row the screen reports, check that the move is still there, press A once."""
    slot, move = int(ctx.args["slot"]), int(ctx.args["move"])
    obs = yield Advance(2)
    for _ in range(40):  # buttons are ignored while the screen opens
        snapshot = obs.snapshot
        moves, cursor = _moves(snapshot), snapshot.ui.menu.summary_cursor
        if not is_open(snapshot.ui) or cursor is None or moves[slot : slot + 1] != (move,):
            raise RuntimeError("the move list is not the one that was read; A not pressed")
        if cursor == slot:
            obs = yield Tap("a", hold_frames=4, wait_frames=4)
            break
        obs = yield Tap("down" if cursor < slot else "up", hold_frames=4, wait_frames=12)
    else:
        raise RuntimeError(f"the cursor did not reach row {slot}; A not pressed")
    # "1, 2, and... Poof!": the game writes the new move only after its messages were read.
    for _ in range(1200 // 8):
        if _moves(obs.snapshot)[slot : slot + 1] not in ((), (move,)):
            return
        ready = animation_message_waiting(obs.snapshot.ui)
        obs = yield Tap("a", hold_frames=4, wait_frames=4) if ready else Advance(8)


def _forgotten(ctx: VerifyContext) -> bool:
    slot, move = int(ctx.option.executor_args["slot"]), int(ctx.option.executor_args["move"])
    now = _moves(ctx.after)
    return not is_open(ctx.after.ui) and len(now) > slot and now[slot] not in (0, move)


EXECUTOR = ExecutorSpec(
    REF_FORGET, ExecutionKind.MACRO, _forget,
    args={"slot": Arg(int, min=0, max=3), "move": Arg(int, min=1, max=1000)},
    # The screens between the list and the message; A is pressed only on a message that waits.
    allowed_scenes=frozenset({"party.summary", "dialog.printing", "dialog.advance",
                              "scene.unknown"}),
    max_inputs=60, max_frames=2000, settle_frames=900, settle_wall_s=60.0,
)  # fmt: skip
VERIFIER = VerifierSpec(POST_FORGOTTEN, _forgotten, max_frames=900, max_wall_s=30.0)
