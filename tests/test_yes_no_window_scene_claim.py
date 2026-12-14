"""A drawn yes/no window is the scene, not only a hidden blocker (live-0765 frame 424).

live-0765 (2026-12-13 03:35, Route 15 gatehouse): the runner served ``field.free`` with
talk/warp/sign/swap options while every field macro refused to run, because the field gate named
"yes/no window open": ``sYesNoWindowId`` pointed at an allocated window, but
``Task_YesNoMenu_HandleInput`` was not resolvable on those frames, so the yes/no
``field_prompt_open`` was ``None`` and the dialog family had no claim at all.  Scene and withheld
controls disagreed for 35 frames and the decider got field verbs that could not execute.

One raw fact has to decide both layers: the window ``sYesNoWindowId`` names is in use AND carries
the consistent two-entry ``sMenu`` the prompt draws AND something owns it -- a live yes/no task, a
live field message box, or a printer drawing the prompt text on that window.  Then the dialog
family claims dialog.yes_no (so the answer verbs are served) and the field gate stops calling a
bare stale ``sYesNoWindowId`` a prompt.  A pair whose owner cannot be read is not a prompt either:
it is ambiguous, and an ambiguous frame serves neither family (no answer, no walk).

Synthetic RAM only: no ROM, no save.
"""

from types import SimpleNamespace

from test_field_start_menu_entry import _snap, _ui

from pokegent.actions.field import evidence as FE
from pokegent.actions.field import macros as M
from pokegent.actions.menu.dialog import evidence as D
from pokegent.actions.menu.dialog.builder import DialogBuilder
from pokegent.games.gen3.firered.reader.ui_schemas import PrinterInfo, SMenuInfo, YesNoInfo
from pokegent.state.scenes import SceneResult


def _yes_no_ui(*, window_id=0, in_use=True, menu_window=0, menu_in_use=True, min_cursor=0,
               max_cursor=1, consistent=True, menu_present=True, task_active=None,
               message_task=None, printers=()):
    """A controllable overworld whose ``sYesNoWindowId`` names ``window_id``."""
    ui = _ui()
    smenu = (
        SMenuInfo(
            left=1,
            top=1,
            cursor_pos=0,
            min_cursor_pos=min_cursor,
            max_cursor_pos=max_cursor,
            window_id=menu_window,
            font_id=1,
            option_width=1,
            option_height=1,
            columns=1,
            rows=2,
            window_in_use=menu_in_use,
            consistent=consistent,
        )
        if menu_present
        else None
    )
    prompt = YesNoInfo(
        window_id=window_id,
        window_in_use=in_use,
        task_active=task_active,
        input_ready=None,
        field_prompt_open=(task_active and in_use) if task_active is not None else None,
    )
    field = ui.field.model_copy(update={"forced_movement": False, "warp_pending": False})
    text = ui.text.model_copy(update={"field_message_task": message_task, "printers": printers})
    return ui.model_copy(
        update={
            "menu": ui.menu.model_copy(update={"menu": smenu, "yes_no": prompt}),
            "field": field,
            "text": text,
        }
    )


def _printer(window_id=0):
    """A text printer putting the prompt on ``window_id``: an owner the task symbols miss."""
    return PrinterInfo(
        window_id=window_id,
        state=2,
        state_name="scroll",
        waiting_for_button=True,
        text_speed=0,
        delay_counter=0,
        font_id=1,
        current_char_ptr=0,
    )


def _scene(name="dialog.yes_no"):
    return SceneResult(scene_id=name, confidence=0.9, detector="synthetic")


def _free(ui) -> bool:
    """Does the field family call this frame a free overworld?"""
    return M._free_field_observation(
        SimpleNamespace(snapshot=_snap(ui=ui), scene=_scene(FE.FREE))
    )


def test_a_printing_yes_no_window_is_the_scene():
    """The window-only claim keeps the frames where the prompt text is still being printed.

    The yes/no task is spawned by ``script_menu.c`` after the message box starts drawing, so a
    frame can carry the two-entry pair, a printer that is putting the prompt on that window, and
    no resolvable task.  The printer is the owner: the dialog family claims the scene and the
    field family must not claim the same frames at 0.95.
    """
    ui = _yes_no_ui(printers=(_printer(0),))
    verdict = D.classify(_snap(ui=ui))
    assert verdict is not None
    assert verdict.scene_id == D.YES_NO
    assert not verdict.busy
    # an unreadable prompt is capped at 0.7, below the registry's strong_confidence (0.8), so the
    # field family must not claim the same frames at 0.95: the pair would be scored as
    # contradictory_evidence and the scene would go unknown -- serving no verb at all.
    assert verdict.confidence <= 0.7
    assert FE.classify(_snap(ui=ui)) is None


def test_a_yes_no_task_still_wins_over_the_window_claim():
    # task resolvable: the older, more specific branches keep the call
    verdict = D.classify(_snap(ui=_yes_no_ui(task_active=True)))
    assert verdict is not None
    assert verdict.scene_id == D.YES_NO
    assert verdict.evidence.get("mechanism") != "yes_no_window_only"


def test_the_window_only_claim_serves_both_answers():
    ui = _yes_no_ui(printers=(_printer(0),))
    draft = DialogBuilder().build(
        SimpleNamespace(snapshot=_snap(ui=ui), scene=_scene(), goal_id=None,
                        objective_kind=None)
    )
    assert [option.id for option in draft.options] == ["yes", "no"]


def test_a_bare_stale_window_id_is_not_a_prompt():
    # sYesNoWindowId stays behind after the box closes: with no two-entry sMenu on that window
    # there is no prompt to answer, so the dialog family claims nothing ...
    assert D.classify(_snap(ui=_yes_no_ui(menu_present=False))) is None
    # ... and it must not withhold the walk controls either.
    assert _free(_yes_no_ui(menu_present=False))


def test_a_menu_on_another_window_does_not_corroborate_the_prompt():
    elsewhere = _yes_no_ui(menu_window=5, menu_in_use=False)
    assert D.classify(_snap(ui=elsewhere)) is None
    assert _free(elsewhere)


def test_the_prompt_itself_still_withholds_the_walk_controls():
    assert not _free(_yes_no_ui())


def test_a_recycled_window_pair_without_a_message_box_is_not_a_prompt():
    """live-0769 (2026-12-13 05:20Z, Fuchsia City PC 1F): a closed box left a window pair behind.

    The nurse goodbye box closed and the frame still carried every raw fact the window claim
    reads -- ``sYesNoWindowId`` named an allocated window and ``sMenu`` held the consistent
    two-entry menu on that same window -- while nothing was drawing a prompt: no field message
    box task, no printer, no dialog window on screen.  The decider was offered yes/no against a
    blank overworld for eight answers and the run ended in ``no_progress`` ("repeated action
    without progress: no (8 repeats)").  The prompt a script yes/no belongs to is drawn by the
    field message box, so a window pair that no live message box owns is a stale pair: the
    dialog family must claim nothing and the field family must keep the walk controls.
    """
    # The owner has to be *proven* absent: ``None`` (task unresolvable) is unknown evidence, not
    # evidence of recycling, so only an explicit ``task_active is False`` makes the pair stale.
    ghost = _yes_no_ui(window_id=1, menu_window=1, task_active=False, message_task=False)
    assert D.classify(_snap(ui=ghost)) is None
    assert _free(ghost)

    # With the owner unknown neither family acts: the pair is not provably a prompt, so answering
    # it would press A/B into whatever the script is doing next, and walking past a prompt that
    # may still be live is just as wrong.  The frame stays non-actionable.
    unknown = _yes_no_ui(window_id=1, menu_window=1, task_active=None, message_task=False)
    assert D.classify(_snap(ui=unknown)) is None
    assert not _free(unknown)
