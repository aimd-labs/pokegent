"""Open mode: the whole Pokemon storage screen, as a person with the pad has it.

The listed options stay the direct ways (withdraw, deposit, pick up). Beside them every Pokemon's
own menu (summary, mark, release, item) and the box's menu (jump, wallpaper, name) can be opened;
their rows are then on the screen and one ``pick:<n>`` each. pret/pokefirered
``src/pokemon_storage_system_tasks.c``: one task owns the screen at a time, and
``Task_PokeStorageMain`` is the only one in which the cursor moves over the boxes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from pokegent.actions._exec.menu_executor import grid_cursor_button, select_menu_entry
from pokegent.actions._exec.models import Advance, ExecutionKind, Tap, WaitUntil
from pokegent.actions._exec.registry import (
    Arg,
    ExecutorSpec,
    StepContext,
    VerifierSpec,
    VerifyContext,
)
from pokegent.actions.menu.dialog.macros import answer_yes_no_from
from pokegent.actions.menu.system_flow import evidence as E
from pokegent.actions.menu.system_flow import refs as R
from pokegent.actions.menu.system_flow import symbols as S
from pokegent.options.models import Form, Legality, Option, Risk, fingerprint
from pokegent.options.registry import FrameDraft

REF_MENU, REF_GO, REF_MOVE = "storage.open_menu", "storage.go_to_box", "storage.move_over"
REF_ANSWER = "storage.answer"
POST_MENU, POST_BOX, POST_MOVED = "storage.menu_open", "storage.box_shown", "storage.moved_over"
WITHDRAW, DEPOSIT, MOVE, ITEMS = range(4)
GRID, PARTY, TITLE = range(3)
#: What the screen waits for while another task owns it (the pointer is the evidence's ``task``).
MON_MENU, RELEASE = "0x808d878", S.PC_STORAGE_RELEASE
ASKS = {
    "0x808e744": "The menu of the box is open.",
    S.PC_STORAGE_WALLPAPER: "Wallpaper: choose a theme, then a picture.",
    "0x808e9a0": "Jump to which box? key:left and key:right change it, key:a goes there.",
    "0x808dd88": "Into which box? key:left and key:right change it, key:a puts it there.",
    "0x808e0bc": "Marks: key:a turns the one at the cursor on or off; OK at the bottom keeps them.",
    RELEASE: "The game answers the release.",
}


def _option(key: str, label: str, description: str, ref: str, post: str, **fields: Any) -> Option:
    return Option(id=key, label=label, description=description, legality=Legality.LEGAL,
                  executor_ref=ref, postcondition_ref=post,
                  **{"risk": Risk.LOW, **fields})  # fmt: skip


def _numbers(text: str, count: int) -> tuple[int, ...] | None:
    parts = text.split(":")
    good = len(parts) == count and all(p.isascii() and p.isdigit() and len(p) < 11 for p in parts)
    return tuple(map(int, parts)) if good else None


def _at(snapshot: Any, box: int, place: int) -> Any:
    """The Pokemon at a place, both counted from 1 as on the screen; box 0 is the party."""
    if box == 0:
        return next((mon for mon in snapshot.party if mon.slot == place - 1), None)
    return snapshot.storage.boxes[box - 1][place - 1]


def forms(snapshot: Any, mode: int | None) -> tuple[Form, ...]:
    """The direct ways to anything on the screen that would be too long to list."""
    storage = snapshot.storage
    boxes = len(storage.boxes)

    def menu(text: str) -> Option | str:
        found = _numbers(text, 2)
        party = found is not None and found[0] == 0
        if found is None or not (found[0] <= boxes and 1 <= found[1] <= (6 if party else 30)):
            return "menu:<box>:<place> takes a box (0 = the party) and a place in it, from 1 on"
        if party and mode == WITHDRAW or not party and mode == DEPOSIT:
            return "this is not on the screen here; choose MOVE POKEMON in the PC menu for it"
        mon = _at(snapshot, *found)
        if mon is None:
            return "that place is empty"
        return _option(
            f"menu:{text}", f"Open the menu of {mon.nickname or 'this Pokemon'}",
            "Put the cursor on it and press A.", REF_MENU, POST_MENU,
            executor_args={"box": found[0] - 1, "place": found[1] - 1,
                           "pid": int(mon.personality)},
        )  # fmt: skip

    def show(text: str) -> Option | str:
        found = _numbers(text, 1)
        if found is None or not 1 <= found[0] <= boxes:
            return f"box:<n> takes a box from 1 to {boxes}"
        return _option(f"box:{text}", f"Show box {text}", "Turn the pages to this box.",
                       REF_GO, POST_BOX, executor_args={"box": found[0] - 1})  # fmt: skip

    def move(text: str) -> Option | str:
        found = _numbers(text, 2)
        spots = [(b, s) for b, box in enumerate(storage.boxes) for s, mon in enumerate(box)
                 if found and mon is not None and int(mon.personality) == found[0]]  # fmt: skip
        if found is None or not spots or not 1 <= found[1] <= boxes:
            return f"move:<id>:<box> takes the number of a listed move:<id> and a box, 1 to {boxes}"
        free = [s for s, mon in enumerate(storage.boxes[found[1] - 1]) if mon is None]
        if not free:
            return f"box {found[1]} is full"
        (box, slot), *_ = spots
        return _option(
            f"move:{text}", f"Move it to box {found[1]}",
            f"Pick it up and put it down in box {found[1]}, place {free[0] + 1}.",
            REF_MOVE, POST_MOVED,
            executor_args={"pid": found[0], "box": box, "slot": slot,
                           "target_box": found[1] - 1, "target_slot": free[0]},
        )  # fmt: skip

    found = [Form(
        "menu:<box>:<place>",
        "open the game's menu of the Pokemon there: summary, mark, release or its item; "
        "box 0 is the party, places count from 1", menu,
    )]  # fmt: skip
    if mode != DEPOSIT:
        found.append(Form("box:<n>", f"show this box, 1 to {boxes}", show))
    if mode == MOVE:
        found.append(Form("move:<id>:<box>", "move this Pokemon to the first free place of a box",
                          move))  # fmt: skip
    return tuple(found)


def place_form(snapshot: Any, place: Callable[[str, int, int], Option | str]) -> Form:
    """Where to put down the Pokemon that is being carried."""
    boxes = len(snapshot.storage.boxes)

    def make(text: str) -> Option | str:
        found = _numbers(text, 2)
        if found is None or found[0] > boxes or not 1 <= found[1] <= (30 if found[0] else 6):
            return "place:<box>:<place> takes a box (0 = the party) and a place in it, from 1 on"
        made = place("box" if found[0] else "party", found[0] - 1, found[1] - 1)
        return made if isinstance(made, str) else made.model_copy(update={"id": f"place:{text}"})

    return Form("place:<box>:<place>", "put it down there; a Pokemon in that place is picked up "
                "in exchange; box 0 is the party, places count from 1", make)  # fmt: skip


def contents(storage: Any, tables: Any) -> str:
    """The box on the screen in one line, for when none of its Pokemon is an option."""
    return ", ".join(
        f"{place} {tables.species_name(mon.species) if tables is not None else mon.nickname}"
        for place, mon in enumerate(storage.boxes[storage.current_box], 1)
        if mon is not None
    )


BOX_MENU = _option("box_menu", "Open the menu of the box", "Jump to a box, change the wallpaper "
                   "or the name of this box.", REF_MENU, POST_MENU,
                   executor_args={"box": -2, "place": 0})  # fmt: skip


def _pointed_at(snapshot: Any) -> str:
    storage = snapshot.storage
    area, at = storage.cursor_area, storage.cursor_position
    known = at is not None and area in (GRID, PARTY)
    mon = _at(snapshot, storage.current_box + 1 if area == GRID else 0, at + 1) if known else None
    return getattr(mon, "nickname", "") or "this Pokemon"


def question(snapshot: Any, verdict: E.Verdict) -> FrameDraft:
    """Everything that opens over the boxes: menus, a yes/no, a message, the box chooser."""
    task = verdict.evidence.get("task")
    menu = snapshot.ui.menu.menu
    asks = ASKS.get(task, "Something is open over the boxes, or a message is shown.")
    who = _pointed_at(snapshot)
    if verdict.evidence["phase"] == "storage_menu" and task == RELEASE:
        asks, yes = f"Release {who} for good?", "It is gone for good. This cannot be undone."
        options = tuple(
            _option(
                key, key.upper(), text, REF_ANSWER, R.POST_MOVED_ON,
                executor_args={"entry": entry}, semantic_prompt=asks, effect_description=text,
                irreversible=not entry, risk=Risk.LOW if entry else Risk.HIGH,
                verb=key.upper(), facts={"escape": bool(entry)},
            )
            for entry, (key, text) in enumerate((("yes", yes), ("no", "Nothing is done.")))
        )  # fmt: skip
    else:
        if task == MON_MENU:
            asks = f"The menu of {who} is open. RELEASE asks once more."
        options = (_option(
            "cancel", "Back", "Press B: closes what is open, or goes on after a message.",
            R.REF_PRESS_B, R.POST_MOVED_ON, verb="CANCEL", facts={"escape": True},
        ),)  # fmt: skip
    return FrameDraft(
        options=options,
        state_fingerprint=fingerprint(R.PC_MAIN, over=task, cursor=menu and menu.cursor_pos),
        context={"summary": asks},
        deadline_ms=10000,
    )


# -- doing it ------------------------------------------------------------------------------------


def _tap(button: str) -> Tap:
    return Tap(button, hold_frames=4, wait_frames=12)


def _to_box(obs: Any, box: int):
    from pokegent.actions.menu.system_flow.macros import _move_to_box

    storage = obs.snapshot.storage
    if (storage.cursor_area, storage.current_box) == (GRID, box):
        return obs
    return (yield from _move_to_box(obs, box))


def _open_menu(ctx: StepContext):
    from pokegent.actions.menu.system_flow.macros import _move_to_party, _ready_storage_cursor

    box, place, mode = ctx.args["box"], ctx.args["place"], ctx.snapshot.storage.box_option
    obs: Any = ctx
    if box == -2:
        for _ in range(12):
            at = obs.snapshot.storage.cursor_area, obs.snapshot.storage.cursor_position
            if at[0] == TITLE:
                break
            yield _tap("b" if at[0] == PARTY else "up")
            obs = yield WaitUntil(
                lambda now, at=at: (now.snapshot.storage.cursor_area,
                                    now.snapshot.storage.cursor_position) != at,
                failure_reason="the cursor does not move to the name of the box",
            )  # fmt: skip
        yield _tap("a")
    else:
        if box >= 0:
            obs = yield from _to_box(obs, box)
        elif mode != DEPOSIT:
            obs = yield from _move_to_party(obs)
        by_place = box < 0 and mode != DEPOSIT
        yield from select_menu_entry(
            obs, f"party:{place}" if by_place else f"pokemon:{ctx.args['pid']}",
            lambda snapshot: _ready_storage_cursor(snapshot, mode),
            tap=_tap, max_moves=40, readback_retries=2,
            next_button=(lambda now, to: grid_cursor_button(now, to, columns=6)) if box >= 0
            else (lambda now, to: "down" if to > now else "up" if to < now else None),
        )  # fmt: skip
    yield WaitUntil(lambda now: _phase(now.snapshot) == "storage_menu",
                    failure_reason="the menu did not open")  # fmt: skip


def _move_over(ctx: StepContext):
    from pokegent.actions.menu.system_flow.macros import _pc_move, _pc_move_place

    yield from _pc_move(ctx)
    held = yield Advance(2)
    yield from _pc_move_place(replace(ctx, snapshot=held.snapshot, scene=held.scene))


def _answer(ctx: StepContext):
    yield from answer_yes_no_from(ctx, ctx.snapshot, int(ctx.args["entry"]))


def _phase(snapshot: Any) -> str | None:
    verdict = E.classify(snapshot)
    return verdict and verdict.evidence.get("phase")


def _moved(v: VerifyContext) -> bool:
    storage = v.after.storage
    mon = storage and storage.get(v.args["target_box"], v.args["target_slot"])
    return bool(mon and int(mon.personality) == v.args["pid"] and storage.is_holding_mon is False)


_PC = frozenset({R.PC_MAIN})
_BOX, _PLACE, _PID = Arg(int, min=-2, max=13), Arg(int, min=0, max=29), Arg(int, min=0, max=2**32)
EXECUTORS = (
    ExecutorSpec(
        REF_MENU, ExecutionKind.MACRO, _open_menu, allowed_scenes=_PC,
        args={"box": _BOX, "place": _PLACE, "pid": Arg(int, required=False, min=0, max=2**32)},
        max_inputs=80, max_frames=3600,
    ),
    ExecutorSpec(
        REF_GO, ExecutionKind.MACRO, lambda ctx: _to_box(ctx, ctx.args["box"]),
        allowed_scenes=_PC, args={"box": _BOX}, max_inputs=30, max_frames=3600,
    ),
    ExecutorSpec(
        REF_MOVE, ExecutionKind.MACRO, _move_over, allowed_scenes=_PC,
        args={"pid": _PID, "box": _BOX, "slot": _PLACE, "target_box": _BOX, "target_slot": _PLACE},
        max_inputs=160, max_frames=4800,
    ),
    ExecutorSpec(
        REF_ANSWER, ExecutionKind.MACRO, _answer, allowed_scenes=_PC,
        args={"entry": Arg(int, min=0, max=1)}, max_inputs=2, max_frames=240,
    ),
)  # fmt: skip
VERIFIERS = (
    VerifierSpec(POST_MENU, lambda v: _phase(v.after) == "storage_menu", max_frames=120),
    VerifierSpec(POST_BOX, lambda v: v.after.storage is not None
                 and v.after.storage.current_box == v.args["box"], max_frames=240),
    VerifierSpec(POST_MOVED, _moved, max_frames=240),
)  # fmt: skip
