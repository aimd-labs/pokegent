"""The Game Corner slot machine can be played and left with typed options.

One callback runs the screen; the running task says which buttons it reads (pret/pokefirered
src/slot_machine.c). Synthetic RAM only: no ROM, no save.
"""

import pytest
from test_field_start_menu_entry import _snap
from test_field_targets_hidden_flags import _state
from test_yes_no_window_scene_claim import _yes_no_ui

from pokegent.actions.menu.dialog import evidence as D
from pokegent.actions.menu.dialog.builder import DialogBuilder
from pokegent.actions.menu.dialog.macros import executor_specs
from pokegent.games.gen3.firered.reader.ui_schemas import UiEvidence
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult

RUNNING = 0x0813F94C
SPECS = {spec.ref: spec for spec in executor_specs()}


def _slot_ui(task=None, *, callback=RUNNING, cursor=0):
    """An otherwise healthy snapshot on the slot machine, in the phase ``task`` runs."""
    section = {"valid": True, "confidence": 1}

    def fn(ptr):
        return {"ptr": ptr | 1, "name": None, "verified": False}

    menu = {
        "left": 0, "top": 0, "cursor_pos": cursor, "min_cursor_pos": 0, "max_cursor_pos": 1,
        "window_id": 1, "font_id": 1, "option_width": 1, "option_height": 1, "columns": 1,
        "rows": 2, "window_in_use": True, "consistent": True,
    }  # fmt: skip
    return UiEvidence.model_validate({
        "valid": True,
        "main": {**section, "callback2": fn(callback), "in_battle": False},
        "tasks": {**section, "active": [] if task is None else [
            {"slot": 0, "func": fn(task), "data": [0] * 16, "priority": 0,
             "prev": 0, "next": 0}]},
        "text": section,
        "script": {**section, "running": False, "controls_locked": False},
        "menu": {**section, "menu": menu},
        "field": section,
    })


def _options(ui):
    snap = _snap(ui=ui)
    assert D.classify(snap).scene_id == D.SLOT_MACHINE
    scene = SceneResult(scene_id=D.SLOT_MACHINE, confidence=1, detector="synthetic")
    draft = DialogBuilder().build(BuildContext(snapshot=snap, scene=scene, goal_id=None))
    for option in draft.options:  # what is offered can be carried out
        assert SPECS[option.executor_ref].check_args(option.executor_args) is None
    return {option.executor_args.get("button"): option.label for option in draft.options}


@pytest.mark.parametrize("task, buttons", [
    (D.SLOT_PLAY, {"DOWN", "A", "B", "RIGHT"}),
    (D.SLOT_NO_COINS, {"B"}),
    (D.SLOT_HELP, {"LEFT"}),
    (D.SLOT_QUIT, {"A", "B"}),
    (0x0813FE1C, set()),  # the payout runs by itself
])
def test_each_phase_offers_the_buttons_it_reads(task, buttons):
    assert set(_options(_slot_ui(task))) == buttons | {None}


def test_the_quit_question_says_what_the_marked_row_answers():
    assert "leave" in _options(_slot_ui(D.SLOT_QUIT))["A"]
    marked_no = _options(_slot_ui(D.SLOT_QUIT, cursor=1))
    assert "keep playing" in marked_no["A"] and "leaves" in marked_no["UP"]


def test_the_screen_is_named_while_it_is_set_up():
    assert set(_options(_slot_ui(callback=0x0813F898))) == {None}


def test_a_question_in_the_game_corner_is_a_question_like_any_other():
    def answers(group, number):
        state = _state(())
        identity = state.identity.model_copy(update={"group": group, "number": number})
        snap = _snap(ui=_yes_no_ui(task_active=True)).model_copy(
            update={"map": state.model_copy(update={"identity": identity})})
        scene = SceneResult(scene_id=D.YES_NO, confidence=1, detector="synthetic")
        draft = DialogBuilder().build(BuildContext(snapshot=snap, scene=scene, goal_id=None))
        return [(option.id, option.description) for option in draft.options]

    assert answers(10, 14) == answers(10, 13)
