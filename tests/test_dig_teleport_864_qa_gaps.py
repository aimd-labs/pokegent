"""Issue #864 QA gaps (artguerilla review): source-bound prompt ownership + placement conformance.

Two static gaps were called out on the merged fix (#865):

1. ``_exit_yes_no_prompt_verified`` ORed the party-exit prompt owner with generic
   field-script/task YES/NO predicates, so an UNRELATED script yes/no sharing the window
   could be answered as if it were the Dig/Teleport exit prompt.
2. The arrival checks accepted ANY readable avatar integers on a changed map instead of
   the checkpoint-conformance placement test the reader already computes
   (``position_consistent``); the live report was a *populated* mid-fade frame, not an empty
   one.

This file pins the tightened behaviour: unrelated prompts are never verified (YES or NO
cursor), a genuine exit prompt still is, populated-incoherent arrivals keep waiting, and the
macro fails closed at the bounded prompt poll instead of answering an unrelated prompt.
"""

import pytest
from test_field_move_confirm_closes_party import (
    DESTINATION,
    DIG_ACTION,
    DIG_MOVE,
    FLASH_ACTION,
    FLASH_MOVE,
    FLY_ACTION,
    FLY_MOVE,
    _action_view,
    _action_window,
    _closed_view,
    _ctx,
    _dig_verify_ctx,
    _map_state,
    _party,
    _party_open_view,
    _Script,
    _snap,
    _start_view,
    _ui,
)

from pokegent.actions.field import verify as FV
from pokegent.actions.field.macros import (
    FieldMacros,
    _dig_warp_leaving,
    _exit_yes_no_prompt_verified,
)
from pokegent.pipeline import Observation
from pokegent.state.scenes import SceneResult

MOVES = (FLY_MOVE, FLASH_MOVE, DIG_MOVE)


def _generic_yes_no_view(cursor=0):
    """A script-driven two-entry YES/NO on window 1 with NO party/exit-task context: the
    unrelated prompt that the old predicate OR would have answered."""
    return _snap(
        ui=_ui(
            menu=_action_window(cursor=cursor, maximum=1),
            yes_no={
                "window_id": 1,
                "window_in_use": True,
                "task_active": None,
                "input_ready": None,
                "field_prompt_open": True,
            },
        ),
        moves=MOVES,
    )


def _exit_prompt_ui():
    return _snap(
        ui=_ui(
            callback="CB2_UpdatePartyMenu",
            party=_party(action_ids=(FLY_ACTION, FLASH_ACTION, DIG_ACTION), active_hint=True),
            menu=_action_window(cursor=0, maximum=1),
            yes_no={
                "window_id": 1,
                "window_in_use": True,
                "task_active": None,
                "input_ready": None,
                "field_prompt_open": None,
            },
            tasks=((0, "Task_HandleFieldMoveExitAreaYesNoInput"),),
        ),
        moves=MOVES,
    )


def test_unrelated_script_yes_no_never_verified():
    for cursor in (0, 1):  # YES cursor and NO cursor
        ui = _generic_yes_no_view(cursor=cursor).ui
        assert ui.menu.yes_no.field_prompt_open is True
        assert _exit_yes_no_prompt_verified(ui) is False


def test_genuine_party_exit_prompt_still_verified():
    ui = _exit_prompt_ui().ui
    assert _exit_yes_no_prompt_verified(ui) is True


def test_unrelated_unknown_callback_is_not_a_verified_prompt():
    """An UNKNOWN scene may break the poll as a leave clue, but it must never make the
    prompt verified (no input follows from it alone)."""
    obs = Observation(
        _closed_view().model_copy(update={"map": None}),
        SceneResult(scene_id="scene.unknown", confidence=1, detector="invented"),
    )
    before = _map_state()
    assert _dig_warp_leaving(obs, before) is True
    assert _exit_yes_no_prompt_verified(obs.snapshot.ui) is False


def _arrival_snapshot(player_override=None):
    map_state = _map_state(*DESTINATION.map_key)
    if player_override is not None:
        map_state = map_state.model_copy(
            update={"player": map_state.player.model_copy(update=player_override)}
        )
    return _snap(ui=_ui(), moves=(), state=map_state)


def test_arrival_rejects_populated_incoherent_placement():
    """The live #864 report: destination key readable AND avatar integers present, but the
    SaveBlock/object-event placement is inconsistent -- must keep waiting, not 'arrive'."""
    snap = _arrival_snapshot({"position_consistent": False})
    assert snap.map.player.avatar_x is not None
    assert (
        FieldMacros()._dig_warp_arrival_placed(snap, _map_state(), DESTINATION.map_key) is False
    )


def test_arrival_accepts_coherent_placement():
    snap = _arrival_snapshot()
    assert FieldMacros()._dig_warp_arrival_placed(snap, _map_state(), DESTINATION.map_key) is True


def test_arrival_rejects_a_foreign_destination_map():
    """A map change during the fade to any key other than the save block's Dig destination
    (escapeWarp) is not the arrival, however coherent its placement (#864 QA)."""
    snap = _arrival_snapshot()
    source = _map_state()
    other = (1, 1)
    assert FieldMacros()._dig_warp_arrival_placed(snap, source, other) is False
    # and the source snapshot's own escapeWarp is what names the destination
    from pokegent.actions.field.macros import DIG_MOVE_ID, _dig_teleport_destination

    assert _dig_teleport_destination(source, DIG_MOVE_ID) == DESTINATION.map_key
    # Teleport reads lastHealLocation, Dig reads escapeWarp
    split = _map_state(heal=(5, 4))
    assert _dig_teleport_destination(split, 100) == (5, 4)
    assert _dig_teleport_destination(split, DIG_MOVE_ID) == DESTINATION.map_key
    assert _dig_teleport_destination(source, 15) is None  # not a warp field move


def test_arrival_without_a_known_destination_is_not_evidence():
    """Profile without the WarpData offsets (destination None): the arrival is uncorroborated
    and the wait keeps going (fail closed), it does not accept any changed map."""
    snap = _arrival_snapshot()
    blind = _map_state(escape=None, heal=None)
    assert FieldMacros()._dig_warp_arrival_placed(snap, blind, None) is False
    assert FieldMacros()._dig_warp_arrival_placed(snap, blind, (1, 1)) is False


def test_verifier_rejects_a_foreign_destination_map():
    """dig_teleport_done: destination key must be the save block's destination, not just a
    different map."""
    source = _map_state()
    foreign = _map_state(1, 1)
    destination = _map_state(*DESTINATION.map_key)
    assert FV.dig_teleport_done(_dig_verify_ctx(source, foreign)) is False
    # Teleport (move id 100) reads lastHealLocation: the Dig destination proves nothing there
    split = _map_state(heal=(5, 4))
    assert FV.dig_teleport_done(_dig_verify_ctx(split, destination, 100)) is False
    assert FV.dig_teleport_done(_dig_verify_ctx(split, _map_state(5, 4), 100)) is True
    blind = _map_state(escape=None, heal=None)
    assert FV.dig_teleport_done(_dig_verify_ctx(blind, destination)) is False


def test_verifier_requires_placement_conformance():
    source = _map_state()
    coherent = _map_state(*DESTINATION.map_key)
    mid_fade = coherent.model_copy(
        update={"player": coherent.player.model_copy(update={"position_consistent": False})}
    )

    assert FV.dig_teleport_done(_dig_verify_ctx(source, coherent)) is True
    assert FV.dig_teleport_done(_dig_verify_ctx(source, mid_fade)) is False


def test_unrelated_prompt_is_never_answered_and_poll_fails_closed():
    """An unrelated script yes/no at the YES cursor: the macro must not press A into it; the
    bounded prompt poll exhausts and raises the typed error."""
    unrelated = _generic_yes_no_view(cursor=0)
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (_party_open_view(), "party.list"),
            (_action_view(DIG_ACTION, MOVES), "party.action"),
        ]
        + [(unrelated, "dialog.yes_no")] * 25
    )
    ctx = _ctx(_start_view(), "menu.start", {"party_slot": 0, "move_id": DIG_MOVE})

    with pytest.raises(RuntimeError, match="exit prompt did not become input-verified"):
        script.run(FieldMacros().use_dig_teleport(ctx))

    assert script.taps == ["a", "a", "a"]  # no fourth A into the unrelated prompt
