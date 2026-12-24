"""Open mode: the TM CASE. Every TM and HM is an option that says what it teaches and to whom.

Its own menu (USE, GIVE, EXIT; SELL and TOSS where the game has them) and the target in the party
come as in the bag: rows of the screen, and ``party.list`` with the moves to replace.
"""

from __future__ import annotations

from typing import Any

from pokegent.actions._exec.models import Advance, ExecutionKind
from pokegent.actions._exec.registry import Arg, ExecutorSpec, StepContext
from pokegent.actions.menu.system_flow import evidence as E
from pokegent.actions.menu.system_flow import refs as R
from pokegent.actions.menu.system_flow.item_pc import _choose
from pokegent.options.models import Legality, Option, Risk, fingerprint
from pokegent.options.registry import FrameDraft

#: ``src/tm_case.c`` of FireRed Rev0: the screen runs, it is being built, its list takes input.
RUNS, OPENS, LIST = "fn:0x08131864", "fn:0x08131894", 0x081322D4
REF_CHOOSE = "tm_case.choose"


def classify(ui: Any) -> E.Verdict | None:
    callback = E.callback_name(ui)
    if callback not in (RUNS, OPENS):
        return None
    tasks = {task.func.ptr & ~1 for task in ui.tasks.active}
    return E.Verdict(
        R.MENU_OPEN, min(0.85, E.confidence_cap(ui, "main", "tasks")), callback == OPENS,
        {"callback": callback, "menu": "tm_case", "phase": "list" if LIST in tasks else "over_list",
         "task": " ".join(sorted(f"{task:x}" for task in tasks))},
    )  # fmt: skip


def _held(snapshot: Any) -> tuple[Any, ...]:
    return next((tuple(p.items) for p in snapshot.bag if p.pocket == "tms_hms"), ())


def _learners(snapshot: Any, tables: Any, item_id: int) -> str:
    move = tables.tmhm_move(item_id)
    able = [
        tables.species_name(mon.species) for mon in snapshot.party
        if not mon.is_egg and tables.can_learn_tmhm(mon.species, item_id)
        and all(known.move_id != move for known in mon.moves)
    ]  # fmt: skip
    return f"Can learn it now: {', '.join(able)}" if able else "Nobody here can learn it now"


def _printed(name: str) -> str:
    """The number as the list shows it: ``No03`` for TM03, ``No3`` for HM03."""
    return "No" + (name[2:] if name.startswith("TM") else name[2:].lstrip("0"))


def frame(snapshot: Any, verdict: E.Verdict, tables: Any) -> FrameDraft:
    listing = verdict.evidence["phase"] == "list"
    cancel = Option(
        id="cancel", label="Back", description="Press B: one step back.", legality=Legality.LEGAL,
        executor_ref=R.REF_PRESS_B, postcondition_ref=R.POST_MOVED_ON, risk=Risk.LOW,
        verb="CANCEL", facts={"escape": True},
    )  # fmt: skip
    items = _held(snapshot) if listing and tables is not None else ()
    options = tuple(
        Option(
            id=f"tm:{item.item_id}",
            label=_printed(tables.item_name(item.item_id)),
            description=f"{tables.item_name(item.item_id)} (x{item.quantity}). "
            f"{tables.item_text(item.item_id)} "
            f"{_learners(snapshot, tables, item.item_id)}.",
            legality=Legality.LEGAL,
            executor_ref=REF_CHOOSE,
            executor_args={"row": row},
            postcondition_ref=R.POST_MOVED_ON,
            risk=Risk.LOW,
        )
        for row, item in enumerate(items)
    )
    return FrameDraft(
        options=(*options, cancel),
        state_fingerprint=fingerprint(R.MENU_OPEN, menu="tm_case", tasks=verdict.evidence["task"],
                                      items=tuple(i.item_id for i in items)),
        context={"summary": "The TM CASE. A chosen one opens its menu: USE teaches it."
                 if listing else "The TM CASE."},
    )  # fmt: skip


def _open(ctx: StepContext):
    obs = yield Advance(2)  # a fresh look: the list restores its cursor when it opens
    yield from _choose(obs, int(ctx.args["row"]))


EXECUTOR = ExecutorSpec(
    REF_CHOOSE, ExecutionKind.MACRO, _open, args={"row": Arg(int, min=0, max=60)},
    max_inputs=70, max_frames=1800,
)  # fmt: skip
