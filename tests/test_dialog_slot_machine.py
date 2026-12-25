"""The Celadon Game Corner slot machine screen is a named scene, not scene.unknown.

live-1047 (2026-12-25): the child read a slot machine sign in the Game Corner, the engine
offered the generic scripted YES, the child answered YES, and the game switched to the slot
machine screen (gMain.callback2 == MainTask_SlotsGameLoop, pret pokefirered src/slot_machine.c).
That callback is not in the profile and not in FIELD_CALLBACKS, so no detector claimed the
screen: the frame was scene.unknown and the run escalated, stopped and churned on rollover.

The screen IS playable: B quits the machine (a confirm yes/no follows; the dialog family
already handles that). So the dialog family claims ``dialog.slot_machine`` and offers exactly
two options: leave (B) or wait. A is never offered: on this screen it bets Coins.

The scripted yes/no that leads here (Celadon Game Corner, unclassifiable text) is annotated
so the decider declines the offer instead of gambling Coins.

Synthetic RAM only: no ROM, no save.
"""

from test_field_start_menu_entry import _snap
from test_field_targets_hidden_flags import _state
from test_yes_no_window_scene_claim import _yes_no_ui

from pokegent.actions.menu.dialog import evidence as D
from pokegent.actions.menu.dialog.builder import DialogBuilder
from pokegent.games.gen3.firered.reader.ui_schemas import UiEvidence
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult

SLOT_CALLBACK = 0x0813F898


def _slot_ui():
    """An otherwise-healthy snapshot whose callback2 is the slot machine main callback."""
    section = {"valid": True, "confidence": 1}
    return UiEvidence.model_validate(
        {
            "valid": True,
            "callback_id": f"fn:0x{SLOT_CALLBACK:08X}",
            "main": {
                **section,
                "callback2": {"ptr": SLOT_CALLBACK, "name": None, "verified": False},
                "in_battle": False,
            },
            "tasks": {**section, "active": []},
            "text": section,
            "script": {**section, "running": False, "controls_locked": False},
            "menu": {**section},
            "field": {
                **section,
                "fade_active": False,
                "moving": False,
                "turning": False,
                "prevent_step": False,
                "forced_movement": False,
            },
        }
    )


def _game_corner_state():
    st = _state(())
    return st.model_copy(
        update={"identity": st.identity.model_copy(update={"group": 10, "number": 14})}
    )


def _ctx(snap, scene_id):
    return BuildContext(
        snapshot=snap,
        scene=SceneResult(scene_id=scene_id, confidence=1, detector="synthetic"),
        goal_id=None,
    )


def test_slot_machine_screen_is_detected():
    verdict = D.classify(_snap(ui=_slot_ui()))
    assert verdict is not None
    assert verdict.scene_id == D.SLOT_MACHINE
    assert not verdict.busy
    assert verdict.evidence["mechanism"] == "game_corner_slot"


def test_slot_machine_screen_offers_leave_and_wait_only():
    draft = DialogBuilder().build(_ctx(_snap(ui=_slot_ui()), D.SLOT_MACHINE))
    assert [option.id for option in draft.options] == ["leave_slot", "wait"]
    leave = draft.options[0]
    # dialog-local primitives, not the field-aware keys (issue #934 portability: the slot
    # screen must stay playable in assemblies without an open field).
    assert leave.executor_ref == "dialog.tap"
    assert leave.executor_args == {"button": "B"}
    assert leave.postcondition_ref == "dialog.advanced"
    # A bets Coins on this screen: no option may press it.
    assert not any(option.executor_args.get("button") == "A" for option in draft.options)
    assert draft.context.get("slot_machine") is True


def test_game_corner_script_yes_no_names_the_slot_machine():
    snap = _snap(ui=_yes_no_ui(task_active=True)).model_copy(update={"map": _game_corner_state()})
    draft = DialogBuilder().build(_ctx(snap, D.YES_NO))
    yes = next(option for option in draft.options if option.id == "yes")
    assert "slot machine" in yes.description
    assert yes.facts.get("prompt_kind") == "game_corner_slot"
