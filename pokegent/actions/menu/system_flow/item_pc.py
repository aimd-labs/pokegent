"""Open mode: the item storage of the player's own PC, any item and any amount.

Every submenu shows only its own ways; its rows are on the screen and one ``pick:<n>`` each. The
two forms are the short way through all of them: item storage, the item, the amount, the message.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from pokegent.actions._exec.menu_executor import select_menu_entry
from pokegent.actions._exec.models import Advance, ExecutionKind, Tap, WaitUntil
from pokegent.actions._exec.registry import (
    Arg,
    ExecutorSpec,
    StepContext,
    VerifierSpec,
    VerifyContext,
)
from pokegent.actions.menu import amount
from pokegent.actions.menu.system_flow import evidence as E
from pokegent.actions.menu.system_flow import refs as R
from pokegent.options.models import Form, Legality, Option, Risk, fingerprint
from pokegent.options.registry import FrameDraft

REF_TRANSFER, POST_TRANSFERRED = "item_pc.transfer", "item_pc.transferred"
TOP, ITEMS = "player_pc_menu", "player_pc_item_menu"
MOST = 999


def _stored(snapshot: Any) -> tuple[Any, ...]:
    return tuple(snapshot.storage.pc_items) if snapshot.storage is not None else ()


def _in_bag(snapshot: Any) -> tuple[Any, ...]:
    """DEPOSIT ITEM opens the bag on this pocket, and there it cannot be turned to another."""
    return next((tuple(p.items) for p in snapshot.bag if p.pocket == "items"), ())


def _count(items: Iterable[Any], item_id: int) -> int:
    return sum(int(item.quantity) for item in items if item.item_id == item_id)


def _forms(snapshot: Any, named: Callable[[int], str]) -> tuple[Form, ...]:
    def form(direction: str, items: tuple[Any, ...]) -> Form:
        blank = f"{direction}_item:<item>:<n>"

        def make(text: str) -> Option | str:
            parts = text.split(":")
            good = all(part.isascii() and part.isdigit() and len(part) < 5 for part in parts)
            if len(parts) != 2 or not good:
                return f"{blank} takes the number of the item and an amount"
            item_id, value = map(int, parts)
            most = min(_count(items, item_id), MOST)
            place = "the PC" if direction == "withdraw" else "the ITEMS pocket"
            if not 1 <= value <= most:
                return f"{named(item_id)}: {most or 'none'} to take out of {place}"
            return Option(
                id=f"{direction}_item:{text}",
                label=f"{direction.title()} {value} {named(item_id)}",
                description=f"Out of {most} in {place}.",
                legality=Legality.LEGAL,
                risk=Risk.LOW,
                executor_ref=REF_TRANSFER,
                executor_args={"direction": direction, "item": item_id, "amount": value},
                postcondition_ref=POST_TRANSFERRED,
            )

        way = "out of the PC into the bag" if direction == "withdraw" else "from the bag to the PC"
        return Form(blank, f"move any amount of an item {way}; the numbers are in the lists", make)

    given = (("withdraw", _stored(snapshot)), ("deposit", _in_bag(snapshot)))
    return tuple(form(direction, items) for direction, items in given if items)


def frame(snapshot: Any, phase: str, item_name: Callable[[int], str]) -> FrameDraft:
    def option(key: str, label: str, text: str, ref: str, post: str, **more: Any) -> Option:
        return Option(id=key, label=label, description=text, legality=Legality.LEGAL,
                      risk=Risk.LOW, executor_ref=ref, postcondition_ref=post, **more)  # fmt: skip

    def listed(items: Iterable[Any]) -> str:
        return ", ".join(f"{i.item_id} {item_name(i.item_id)} x{i.quantity}" for i in items)

    asked = fingerprint(R.PC_MAIN, menu="item_pc", phase=phase, pc=listed(_stored(snapshot)))
    if phase not in (TOP, ITEMS):
        back = option("cancel", "Back", "Press B: one step back.", R.REF_PRESS_B, R.POST_MOVED_ON,
                      verb="CANCEL", facts={"escape": True})  # fmt: skip
        return FrameDraft((back,), asked, {"summary": "The items in the PC."}, deadline_ms=10000)
    if phase == TOP:
        options = (
            option("player_pc:mailbox", "MAILBOX", "Mail that is kept in the PC.",
                   R.REF_PC_PLAYER, R.POST_INPUT_PROCESSED,
                   executor_args={"stable_key": "player_pc:mailbox"}),
            option("player_pc:cancel", "TURN OFF", "Leave this PC.", R.REF_PC_PLAYER,
                   R.POST_PC_PLAYER_EXIT, executor_args={"stable_key": "player_pc:cancel"},
                   verb="LOG_OFF", facts={"escape": True}),
        )  # fmt: skip
    else:
        options = (option("player_pc:item_cancel", "CANCEL", "Back to the menu of the PC.",
                          R.REF_PRESS_B, R.POST_PC_PREVIOUS_MENU, verb="LOG_OFF",
                          facts={"escape": True}),)  # fmt: skip
    return FrameDraft(
        options=options,
        state_fingerprint=asked,
        context={
            "summary": "The player's own PC: item storage and mail.",
            "items_in_the_pc": listed(_stored(snapshot)) or "none",
            "items_pocket": listed(_in_bag(snapshot)) or "none",
        },
        forms=_forms(snapshot, item_name),
        deadline_ms=10000,
    )


def _tap(button: str) -> Tap:
    return Tap(button, hold_frames=4, wait_frames=12)


def _phase(snapshot: Any) -> str | None:
    verdict = E.classify(snapshot)
    return verdict and verdict.evidence.get("phase")


def _at(snapshot: Any) -> int | None:
    listing = snapshot.ui.menu.list_menu if snapshot.ui and snapshot.ui.valid else None
    return listing.scroll_offset + listing.cursor_row if listing and listing.window_in_use else None


def _wait(ready: Callable[[Any], bool], reason: str) -> WaitUntil:
    return WaitUntil(lambda now: ready(now.snapshot), max_frames=600, failure_reason=reason)


def _transfer_for(menus: Any):
    from pokegent.actions.menu.system_flow.macros import _cursor_model

    def model(rows: Callable[[int], Any]) -> Callable[[Any], Any]:
        def read(snapshot: Any) -> Any:
            menu = snapshot.ui.menu.menu if snapshot.ui else None
            count = menu.max_cursor_pos - menu.min_cursor_pos + 1 if menu else 0
            return _cursor_model(snapshot, rows(count), "player.pc")

        return read

    def transfer(ctx: StepContext):
        direction, item_id = ctx.args["direction"], ctx.args["item"]
        obs: Any = ctx
        if _phase(obs.snapshot) == TOP:
            yield from select_menu_entry(obs, "player_pc:item_storage", model(menus.player_pc_top),
                                         tap=_tap, readback_retries=2)  # fmt: skip
            obs = yield _wait(lambda now: _phase(now) == ITEMS, "item storage did not open")
        yield from select_menu_entry(obs, f"player_pc:{direction}_item",
                                     model(menus.player_pc_items), tap=_tap,
                                     readback_retries=2)  # fmt: skip
        obs = yield _wait(lambda now: _at(now) is not None, "the list did not open")
        items = (_stored if direction == "withdraw" else _in_bag)(ctx.snapshot)
        yield from _choose(obs, next(i for i, item in enumerate(items) if item.item_id == item_id))
        obs = yield Advance(10)
        for _ in range(12):
            if _moved(ctx.snapshot, obs.snapshot, ctx.args) or amount.open_dial(obs.snapshot.ui):
                break
            menu = obs.snapshot.ui.menu.menu if obs.snapshot.ui else None
            if menu is not None and menu.window_in_use and menu.consistent:
                yield _tap("a")  # the item's own menu opens on WITHDRAW
            obs = yield Advance(10)
        if not _moved(ctx.snapshot, obs.snapshot, ctx.args):
            if not amount.open_dial(obs.snapshot.ui):
                raise RuntimeError("the game did not ask how many")
            yield from amount.turn(obs.snapshot, ctx.args["amount"])
            obs = yield Advance(20)
        for _ in range(6):  # the bag gives a stored item away only behind its message
            if _moved(ctx.snapshot, obs.snapshot, ctx.args):
                break
            obs = yield Tap("a", hold_frames=4, wait_frames=40)
        else:
            raise RuntimeError("nothing was moved")
        for _ in range(8):  # the message, the list
            obs = yield Tap("b", hold_frames=4, wait_frames=40)
            if _phase(obs.snapshot) == ITEMS:
                return
        yield _wait(lambda now: _phase(now) == ITEMS, "the list did not close")

    return transfer


def _choose(obs: Any, row: int):
    lost = 0
    while (at := _at(obs.snapshot)) != row:
        if at is None or lost > 3:
            raise RuntimeError(f"the cursor of the list reads {at}, wanted {row}; A not pressed")
        obs = yield _tap("down" if at < row else "up")
        lost = lost + 1 if _at(obs.snapshot) == at else 0
    yield _tap("a")


def _moved(before: Any, after: Any, args: Any) -> bool:
    if not after.usable or after.storage is None or before.storage is None:
        return False
    change = args["amount"] * (1 if args["direction"] == "withdraw" else -1)
    bag, pc = (_count(items(after), args["item"]) - _count(items(before), args["item"])
               for items in (_everything, _stored))  # fmt: skip
    return (bag, pc) == (change, -change)


def _everything(snapshot: Any) -> tuple[Any, ...]:
    return tuple(item for pocket in snapshot.bag for item in pocket.items)


def executor_specs(menus: Any) -> tuple[ExecutorSpec, ...]:
    return (ExecutorSpec(
        REF_TRANSFER, ExecutionKind.MACRO, _transfer_for(menus),
        args={"direction": Arg(str, choices=("withdraw", "deposit")),
              "item": Arg(int, min=1, max=65535), "amount": Arg(int, min=1, max=MOST)},
        allowed_scenes=frozenset({R.PC_MAIN, "menu.open", "bag.items", "scene.unknown",
                                  "field.map_transition", "dialog.printing", "dialog.message"}),
        max_inputs=260, max_frames=9000, settle_frames=600, settle_wall_s=60.0,
        macro_manages_busy=True,
    ),)  # fmt: skip


def _transferred(v: VerifyContext) -> bool:
    return _moved(v.before, v.after, v.args)


VERIFIER = VerifierSpec(POST_TRANSFERRED, _transferred, max_frames=240)
