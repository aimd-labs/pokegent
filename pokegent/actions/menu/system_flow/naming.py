"""Type any name on the game's keyboard: the hero, the rival, a Pokemon, a box.

pret/pokefirered ``src/naming_screen.c``. SELECT turns the page (upper, lower, symbols), A types the
key under the cursor, B deletes, START goes to OK. Every step is decided from what RAM shows (page,
cursor, typed text), so it does not matter what was on the screen before or whether a press got
lost, and OK is pressed only on exactly the wanted text. An empty field keeps the game's own name.
"""

from __future__ import annotations

from typing import Any

from pokegent.actions._exec.models import Tap, Terminal, WaitUntil
from pokegent.actions._exec.registry import StepContext
from pokegent.actions.menu.system_flow import refs as R
from pokegent.options.models import Form, Legality, Option, Risk

SYMBOLS, UPPER, LOWER = range(3)  # sNamingScreen->currentPage
_ROWS = {
    UPPER: ("ABCDEF .", "GHIJKL ,", "MNOPQRS ", "TUVWXYZ "),
    LOWER: ("abcdef .", "ghijkl ,", "mnopqrs ", "tuvwxyz "),
    SYMBOLS: ("01234 ", "56789 ", "!?♂♀/-", "…“”‘’ "),
}
#: the column with the page, BACK and OK buttons is right of the keys
BUTTON_COLUMN = {page: len(rows[0]) for page, rows in _ROWS.items()}
OK_ROW = 2
KEYS = {
    (page, char): (x, y)
    for page, rows in _ROWS.items()
    for y, row in enumerate(rows)
    for x, char in enumerate(row)
    if char != " " or (x, y) == (6, 0)
}
ALLOWED = "letters, digits, space and . , ! ? ♂ ♀ / - … “ ” ‘ ’"
#: Whose name it is (NAMING_SCREEN_* in include/naming_screen.h).
SUBJECTS = ("your own name", "the name of the PC box", "the nickname of the caught Pokemon",
            "the nickname of the Pokemon", "the rival's name")
_PRESS = {"hold_frames": 4, "wait_frames": 4}


def form(limit: int) -> Form:
    def make(text: str) -> Option | str:
        name = text.replace("'", "’")
        wrong = sorted({c for c in name if not any((page, c) in KEYS for page in _ROWS)})
        if wrong:
            return f"the keyboard has no {' '.join(wrong)}; it has {ALLOWED}"
        if not name.strip() or name != name.strip() or len(name) > limit:
            return f"a name has 1 to {limit} characters and no space at its ends"
        return Option(
            id=f"name:{text}",
            label=f"Type the name {name}",
            description="Clear the field, type this name and confirm it with OK.",
            legality=Legality.LEGAL,
            executor_ref=R.REF_TYPE_NAME,
            executor_args={"name": name},
            postcondition_ref=R.POST_NAME_ACCEPTED,
            risk=Risk.LOW,
        )

    return Form(
        "name:<TEXT>", f"type this name and confirm it: 1 to {limit} characters, {ALLOWED}", make
    )


def _key(main: Any, char: str) -> str:
    """The button that brings the keyboard one step closer to typing ``char``."""
    page = main.naming_screen_page
    at = KEYS.get((page, char))
    if at is None:
        return "select"
    x, y = main.naming_cursor_x, main.naming_cursor_y
    if x == BUTTON_COLUMN[page]:
        return "right"  # wraps to the first column
    if x != at[0]:
        return "right" if x < at[0] else "left"
    return "a" if y == at[1] else "down" if y < at[1] else "up"


def _main(obs: Any) -> Any:
    return obs.snapshot.ui.main


def accept(ctx: StepContext | None, name: str | None = None):
    """START moves to OK, A confirms. With ``name`` the game must also have stored it."""
    yield Tap("start", **_PRESS)
    yield WaitUntil(
        lambda now: now.scene.scene_id == R.NAMING
        and (_main(now).naming_cursor_x, _main(now).naming_cursor_y)
        == (BUTTON_COLUMN.get(_main(now).naming_screen_page), OK_ROW),
        max_frames=300, max_wall_s=30.0,
    )  # fmt: skip
    yield Tap("a", **_PRESS)
    if name is not None:  # readable only until the screen has faded out
        yield WaitUntil(lambda now: _main(now).naming_stored == name,
                        failure_reason="the game did not store the typed name")
    yield WaitUntil(
        lambda now: now.scene.scene_id != R.NAMING, max_frames=900, max_wall_s=60.0, check_every=4
    )


def type_name(ctx: StepContext):
    name, main = ctx.args["name"], ctx.snapshot.ui.main
    while main.naming_text != name:
        typed = main.naming_text
        if typed is None or main.naming_screen_page not in BUTTON_COLUMN:
            yield Terminal("the name field is not readable")
            return
        button = _key(main, name[len(typed)]) if name.startswith(typed) else "b"
        obs = yield Tap(button, **_PRESS)
        if obs.scene.busy:  # the page turns, or the full field sends the cursor to OK
            obs = yield WaitUntil(lambda now: not now.scene.busy)
        main = _main(obs)
    yield from accept(ctx, name)
