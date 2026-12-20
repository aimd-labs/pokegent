"""START roles resolve from the coherent RAM-backed layout; A only on a verified key.

#836 acceptance (coach workstream): executors must not map POKEMON/BAG to the fixed
national row numbers (POKEMON=1, BAG=2) — early game (FLAG_SYS_POKEDEX_GET unset)
renders POKEMON at row 0 and BAG at row 1 — and must never confirm an unverified row:
the decoded selected key has to equal the requested role before A, and layouts with a
stale/conflicting row count fail closed (no wrong-menu confirmation).

Synthetic RAM only: no ROM, no save.
"""

from types import SimpleNamespace as NS

import pytest

from pokegent.actions._exec.models import Advance, Tap, WaitUntil
from pokegent.actions.field import macros as M
from pokegent.actions.field.macros import START_BAG, START_POKEMON
from pokegent.games.gen3.firered.reader.menu_decoders import decode_start_menu
from pokegent.games.gen3.firered.rom import constants as C

NATIONAL_ROWS = 7  # START_LABELS incl. POKEDEX
EARLY_ROWS = 6  # START_LABELS[1:]


def _ui(*, start_cursor: int, rows: int, task_active: bool = True, bag=None, party=None):
    start = NS(cursor_pos=start_cursor, num_items=rows, task_active=task_active)
    return NS(
        valid=True,
        main=NS(valid=True, callback2=NS(name="CB2_Overworld", verified=True)),
        field=NS(valid=True, fade_active=False, forced_movement=False, prevent_step=False),
        text=NS(valid=True, waiting_for_button=False),
        script=NS(valid=True, controls_locked=False),
        tasks=NS(active=(NS(func=NS(name="Task_HandleStartMenuInput", verified=True)),)),
        menu=NS(start_menu=start, bag=bag, party=party, yes_no=None, list_menu=None),
    )


def _snap(
    *, pokedex: bool, start_cursor: int = 0, rows: int = NATIONAL_ROWS, safari: bool = False, **kw
):
    return NS(
        usable=True,
        state_hash=f"{pokedex}:{start_cursor}:{rows}:{safari}",
        emulator_frame=0,
        ui=_ui(start_cursor=start_cursor, rows=rows, **kw),
        player=NS(map_group=3, map_num=17, money=0),  # Safari Zone Center
        party=(), flags=NS(
            is_set=lambda f: (f == C.FLAG_SYS_POKEDEX_GET and pokedex)
            or (f == C.FLAG_SYS_SAFARI_MODE and safari)
        ),
        bag=(),
        storage=None,
        battle=None,
    )


def _obs(snap, scene_id="menu.start"):
    return NS(snapshot=snap, scene=NS(scene_id=scene_id, busy=False))


# --------------------------------------------------------------------------- role mapping


def test_national_layout_resolves_bag_and_pokemon_rows():
    snap = _snap(pokedex=True)
    assert M.FieldMacros._start_role_cursor(snap, START_BAG) == 2
    assert M.FieldMacros._start_role_cursor(snap, START_POKEMON) == 1


def test_early_game_layout_shifts_rows_down():
    # FLAG_SYS_POKEDEX_GET unset: POKEMON at 0, BAG at 1 — the fixed offsets (1, 2) are wrong.
    snap = _snap(pokedex=False, rows=EARLY_ROWS)
    assert M.FieldMacros._start_role_cursor(snap, START_BAG) == 1
    assert M.FieldMacros._start_role_cursor(snap, START_POKEMON) == 0


def test_role_absent_from_layout_fails_closed():
    snap = _snap(pokedex=True)
    with pytest.raises(RuntimeError, match="not present"):
        M.FieldMacros._start_role_cursor(snap, "start:never")


def test_shortened_row_count_fails_closed():
    # A stale/conflicting count never decodes as a valid START layout.
    snap = _snap(pokedex=True, rows=4)
    assert decode_start_menu(snap) is None
    with pytest.raises(RuntimeError, match="not readable or is conflicting"):
        M.FieldMacros._start_role_cursor(snap, START_BAG)


def test_row_count_must_match_the_flag_derived_layout_exactly():
    assert decode_start_menu(_snap(pokedex=True, rows=NATIONAL_ROWS)) is not None
    assert decode_start_menu(_snap(pokedex=False, rows=EARLY_ROWS)) is not None
    assert decode_start_menu(_snap(pokedex=True, rows=EARLY_ROWS)) is None
    assert decode_start_menu(_snap(pokedex=False, rows=NATIONAL_ROWS)) is None


def test_selected_key_reflects_the_ram_cursor():
    snap = _snap(pokedex=True, start_cursor=2)
    assert M.FieldMacros._selected_start_key(snap) == "start:bag"
    snap2 = _snap(pokedex=False, rows=EARLY_ROWS, start_cursor=1)
    assert M.FieldMacros._selected_start_key(snap2) == "start:bag"


def test_safari_layout_shifts_bag_to_row_3_and_has_no_save():
    snap = _snap(pokedex=True, safari=True, rows=7)
    model = decode_start_menu(snap)
    assert model is not None
    keys = [entry.stable_key for entry in model.entries]
    assert keys == [
        "start:retire",
        "start:pokedex",
        "start:pokemon",
        "start:bag",
        "start:player",
        "start:options",
        "start:exit",
    ]
    assert all("save" not in key for key in keys)
    assert M.FieldMacros._start_role_cursor(snap, START_BAG) == 3
    assert M.FieldMacros._start_role_cursor(snap, START_POKEMON) == 2


# --------------------------------------------------------------------------- generator drive


class _Field:
    """Mutable fake overworld that answers the START-opening macros."""

    def __init__(self, snap):
        self.snap = snap
        self.taps = []
        self.bag_open_on_a = False

    def tap(self, button, hold_frames=2, wait_frames=1):
        self.taps.append(button)
        ui = self.snap.ui
        if button == "start":
            if ui.menu.start_menu is not None:
                ui.menu.start_menu.task_active = True
        elif button in ("down", "up"):
            start = ui.menu.start_menu
            if start is not None and start.task_active:
                step = 1 if button == "down" else -1
                start.cursor_pos = min(max(0, start.cursor_pos + step), start.num_items - 1)
        elif button == "a":
            if ui.menu.start_menu is not None and ui.menu.start_menu.task_active:
                # Opening Bag swaps the screen to the bag menu with the input task.
                ui.menu.start_menu = None
                ui.menu.bag = NS(
                    active_hint=True,
                    bag_open=True,
                    pocket=0,
                    items_above=(),
                    cursor_pos=(0, 0),
                    list_menu=NS(window_in_use=False, scroll_offset=0, cursor_row=0),
                )
                ui.tasks.active = (NS(func=NS(name="Task_BagMenu_HandleInput", verified=True)),)
                ui.main.callback2.name = "CB2_BagMenuRun"
                self.bag_open_on_a = True

    def set_rows(self, rows):
        self.snap.ui.menu.start_menu.num_items = rows


def _drive(gen, field, max_wait=60):
    """Run a macro generator against the fake; returns (result, taps)."""
    sent = None
    wait = 0
    while True:
        try:
            step = gen.send(sent)
        except StopIteration:
            return None, field.taps
        sent = None
        if isinstance(step, Advance):
            sent = _obs(field.snap)
            continue
        if isinstance(step, WaitUntil):
            ok = False
            for _ in range(max(1, min(step.max_frames, max_wait) // max(1, step.check_every))):
                if step.predicate(_obs(field.snap)):
                    ok = True
                    break
                wait += 1
                if wait > max_wait:
                    break
            if not ok:
                raise RuntimeError(step.failure_reason or "wait timeout")
            sent = _obs(field.snap)
            continue
        if isinstance(step, Tap):
            field.tap(step.buttons, step.hold_frames, step.wait_frames)
            sent = _obs(field.snap)
            continue
        raise TypeError(type(step).__name__)


def test_select_start_presses_a_only_after_the_key_is_verified():
    field = _Field(_snap(pokedex=True, start_cursor=0, rows=NATIONAL_ROWS))
    ctx = NS(snapshot=field.snap, scene=NS(scene_id="field.free", busy=False))
    _, taps = _drive(M.FieldMacros._select_start(ctx, START_BAG), field)
    # down, down (to row 2), then A: A only after the decoded key is bag and cursor==2.
    assert taps == ["down", "down", "a"], taps
    assert field.bag_open_on_a is True


def test_select_start_converges_on_the_early_game_row():
    field = _Field(_snap(pokedex=False, start_cursor=0, rows=EARLY_ROWS))
    ctx = NS(snapshot=field.snap, scene=NS(scene_id="field.free", busy=False))
    _, taps = _drive(M.FieldMacros._select_start(ctx, START_BAG), field)
    assert taps == ["down", "a"], taps  # BAG is row 1 early game
    assert field.bag_open_on_a is True


def test_safari_select_start_converges_on_the_retire_offset_row():
    # Safari prepends RETIRE: BAG sits at row 3, so two extra down presses.
    field = _Field(_snap(pokedex=True, safari=True, start_cursor=0, rows=7))
    ctx = NS(snapshot=field.snap, scene=NS(scene_id="field.free", busy=False))
    _, taps = _drive(M.FieldMacros._select_start(ctx, START_BAG), field)
    assert taps == ["down", "down", "down", "a"], taps
    assert field.bag_open_on_a is True


def test_select_start_never_presses_a_on_an_unverified_selected_key():
    # The cursor converges to row 2 but the layout evidence becomes conflicting right
    # before the key check: fail closed WITHOUT A (no wrong-menu confirmation).
    field = _Field(_snap(pokedex=True, start_cursor=0, rows=NATIONAL_ROWS))
    original_tap = field.tap

    def corrupt_on_converge(button, hold_frames=2, wait_frames=1):
        if button in ("down", "up"):
            original_tap(button, hold_frames, wait_frames)
            if field.snap.ui.menu.start_menu.cursor_pos == 2:
                field.set_rows(4)  # layout now conflicts with FLAG_SYS_POKEDEX_GET
            return
        original_tap(button, hold_frames, wait_frames)

    field.tap = corrupt_on_converge
    ctx = NS(snapshot=field.snap, scene=NS(scene_id="field.free", busy=False))
    with pytest.raises(RuntimeError, match="not confirming an unverified row"):
        _drive(M.FieldMacros._select_start(ctx, START_BAG), field)
    assert "a" not in field.taps
