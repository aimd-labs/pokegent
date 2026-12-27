"""The confirming A of a party field move may close the party menu before the readback.

Live: ``fly:ViridianCity`` failed with ``RuntimeError: party menu is not active`` right after
the FLY confirmation, leaving the game on ``menu.fly_map`` with no destination picked.  The
confirmation readback re-decodes the party action list; once the menu is gone that decode must
report "no model" (a closed menu) instead of raising.  The same readback exists for Flash and
Dig/Teleport.

A model that is unreadable *before* the confirmation still fails the action: no confirming
input is sent into a menu the agent cannot prove.
"""

from types import SimpleNamespace

import pytest
from test_field_targets_hidden_flags import _state
from test_probe_primitives import snapshot

from pokegent.actions._exec.menu_executor import CursorExecutionError
from pokegent.actions._exec.models import Advance, Interrupt, Tap, WaitUntil
from pokegent.actions._exec.registry import VerifyContext
from pokegent.actions.field import fly
from pokegent.actions.field import verify as FV
from pokegent.actions.field.macros import FieldMacros
from pokegent.games.gen3.firered.reader.schemas import FlagSet
from pokegent.games.gen3.firered.reader.ui_schemas import UiEvidence
from pokegent.games.gen3.firered.rom import constants as C
from pokegent.pipeline import Observation
from pokegent.state.scenes import SceneResult

SECTION = {"valid": True, "confidence": 1}
FLY_MOVE, FLASH_MOVE, DIG_MOVE = 19, 148, 91
#: The ROM action id of a field move: CURSOR_OPTION_FIELD_MOVES + FIELD_MOVE_IDS index.
FLY_ACTION = 18 + 2
FLASH_ACTION = 18 + 0
DIG_ACTION = 18 + 8
DESTINATION = fly.FlyDestination(
    mapsec=7,
    name="DemoExit",
    map_key=(3, 9),
    landing=(1, 1),
    visited_flag=20,
    cell=(1, 1),
)


def _fn(name):
    return {"ptr": 0x08000101, "name": name, "verified": True}


def _task(name, slot=0):
    return {
        "slot": slot,
        "func": _fn(name),
        "priority": 0,
        "prev": 0,
        "next": 0,
        "data": [0] * 16,
    }


def _start_menu(cursor=1):
    # Real national START layout (POKEDEX flag set): 7 rows, POKEMON at 1.
    return {"cursor_pos": cursor, "num_items": 7, "window_id": 0, "task_active": True}


def _action_window(cursor=0, maximum=1):
    # SMenuInfo: the action list window the game draws over the party menu.
    return {
        "left": 0,
        "top": 0,
        "cursor_pos": cursor,
        "min_cursor_pos": 0,
        "max_cursor_pos": maximum,
        "window_id": 1,
        "font_id": 0,
        "option_width": 1,
        "option_height": 1,
        "columns": 1,
        "rows": maximum + 1,
        "window_in_use": True,
        "consistent": True,
    }


def _party(*, action_ids, slot_id=0, active_hint=True, action_name="field_move"):
    return {
        "exit_callback": _fn("CB2_UpdatePartyMenu"),
        "task": _fn("Task_HandleChooseMonInput"),
        "menu_type": 0,
        "layout": 0,
        "slot_id": slot_id,
        "slot_id2": slot_id,
        "action": 0,
        "action_name": action_name,
        "bag_item": 0,
        "active_hint": active_hint,
        "item_id": None,
        "action_ids": tuple(action_ids),
        "action_num": len(action_ids),
        "forced_send_out": False,
    }


def _fly_map(input_ready=True, cursor=(1, 1), mapsec=DESTINATION.mapsec, state=4):
    return {
        "state": state,
        "cursor_x": cursor[0],
        "cursor_y": cursor[1],
        "move_counter": 0,
        "input_handler": None,
        "selected_mapsec": mapsec,
        "selected_type": 2,  # MAPSECTYPE_VISITED
        "region": 0,
        "input_ready": input_ready,
    }


def _ui(*, start=None, party=None, menu=None, fly_map=None, tasks=(), fade=False, yes_no=None,
        callback="CB2_Overworld"):
    return UiEvidence.model_validate(
        {
            "valid": True,
            "callback_id": "CB2_Overworld",
            "main": {**SECTION, "callback2": _fn(callback), "in_battle": False},
            "tasks": {**SECTION, "active": [_task(name, slot) for slot, name in tasks]},
            "text": SECTION,
            "script": {**SECTION, "running": False, "controls_locked": False},
            "menu": {
                **SECTION,
                "start_menu": start,
                "party": party,
                "menu": menu,
                "yes_no": yes_no,
            },
            "fly_map": fly_map,
            "field": {
                **SECTION,
                "fade_active": fade,
                "moving": False,
                "turning": False,
                "forced_movement": False,
            },
        }
    )


def _member(slot, moves):
    return SimpleNamespace(
        slot=slot,
        personality=slot + 1,
        species=1,
        moves=tuple(SimpleNamespace(move_id=move) for move in moves),
        level=5,
        hp=10,
        max_hp=10,
        held_item=0,
        is_egg=False,
        nickname=f"M{slot}",
    )


_UNSET = object()


def _map_state(group=0, number=0, *, heal=_UNSET, escape=_UNSET):
    """A live map snapshot.  By default the save block's warp destinations (Teleport
    lastHealLocation, Dig escapeWarp) point at DESTINATION, the map Dig lands on."""
    state = _state(())
    return state.model_copy(
        update={
            "identity": state.identity.model_copy(update={"group": group, "number": number}),
            "heal_destination": DESTINATION.map_key if heal is _UNSET else heal,
            "escape_destination": DESTINATION.map_key if escape is _UNSET else escape,
        }
    )


def _snap(*, ui, moves, state=None):
    return snapshot().model_copy(
        update={
            "map": _map_state() if state is None else state,
            "party": (_member(0, moves), _member(1, ())),
            "ui": ui,
            # The START stage resolves roles from the RAM layout: national rows
            # require the Pokedex flag so POKEMON stays at row 1.
            "flags": FlagSet(set_ids=(C.FLAG_SYS_POKEDEX_GET,)),
        }
    )


def _ctx(snap, scene_id, args):
    return SimpleNamespace(
        snapshot=snap,
        scene=SceneResult(scene_id=scene_id, confidence=1, detector="invented"),
        option=SimpleNamespace(facts={}, executor_args=dict(args), action_contract=None),
        args=dict(args),
        frame=SimpleNamespace(),
    )


class _Script:
    """Drive one macro generator over a fixed observation sequence.

    Every ``Tap``/``Advance`` consumes the next scripted view; a ``WaitUntil`` consumes views
    until its own predicate holds, so a satisfied gate consumes nothing.
    """

    def __init__(self, views):
        self.views = list(views)
        self.index = 0
        self.taps = []

    def _view(self):
        snap, scene_id = self.views[min(self.index, len(self.views) - 1)]
        return Observation(snap, SceneResult(scene_id=scene_id, confidence=1, detector="invented"))

    def _next(self):
        self.index += 1
        if self.index >= len(self.views):
            raise AssertionError("the macro sent more input than the script allows")
        return self._view()

    def run(self, generator):
        try:
            step = generator.send(None)
            while True:
                if isinstance(step, Tap):
                    buttons = step.buttons if isinstance(step.buttons, str) else step.buttons[0]
                    self.taps.append(buttons)
                    step = generator.send(self._next())
                elif isinstance(step, Advance):
                    step = generator.send(self._next())
                elif isinstance(step, WaitUntil):
                    observation = self._view()
                    for _ in range(step.max_frames):
                        if step.predicate(observation):
                            break
                        observation = self._next()
                    else:
                        raise AssertionError(f"wait never satisfied: {step.failure_reason}")
                    step = generator.send(observation)
                elif isinstance(step, Interrupt):
                    raise AssertionError(f"unexpected interrupt: {step.reason}")
                else:  # pragma: no cover - a new step kind needs a driver branch
                    raise AssertionError(f"unexpected step {step!r}")
        except StopIteration:
            return self.taps


def _party_open_view():
    return _snap(
        ui=_ui(
            party=_party(action_ids=(FLY_ACTION, FLASH_ACTION, DIG_ACTION), action_name="choose"),
            tasks=((0, "Task_HandleChooseMonInput"),),
        ),
        moves=(FLY_MOVE, FLASH_MOVE, DIG_MOVE),
    )


def _start_view():
    return _snap(ui=_ui(start=_start_menu()), moves=(FLY_MOVE, FLASH_MOVE, DIG_MOVE))


def _action_view(action_id, moves):
    return _snap(
        ui=_ui(
            party=_party(action_ids=(action_id,)),
            menu=_action_window(),
            tasks=((0, "Task_HandleSelectionMenuInput"),),
        ),
        moves=moves,
    )


def _closed_view():
    """The party menu is gone right after the confirming A."""
    return _snap(ui=_ui(), moves=(FLY_MOVE, FLASH_MOVE, DIG_MOVE))


def test_use_fly_treats_a_party_menu_that_closed_after_confirm_as_done(monkeypatch):
    monkeypatch.setattr(fly, "DESTINATIONS_BY_KEY", {DESTINATION.map_key: DESTINATION})
    moves = (FLY_MOVE, FLASH_MOVE, DIG_MOVE)
    party_open = _party_open_view()
    action = _action_view(FLY_ACTION, moves)
    fly_map = _closed_view().model_copy(
        update={
            "ui": _ui(
                fly_map=_fly_map(cursor=DESTINATION.cell),
                tasks=((0, "Task_FlyMap"),),
            )
        }
    )
    arrived = _closed_view().model_copy(
        update={
            "map": _map_state(*DESTINATION.map_key),
            "ui": _ui(fly_map=_fly_map(cursor=DESTINATION.cell, input_ready=False, state=5)),
        }
    )
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (party_open, "party.list"),
            (action, "party.action"),
            (fly_map, "menu.fly_map"),
            (fly_map, "menu.fly_map"),
            (arrived, "field.map_transition"),
        ]
    )
    ctx = _ctx(
        _start_view(),
        "menu.start",
        {
            "mapsec": DESTINATION.mapsec,
            "destination_group": DESTINATION.map_key[0],
            "destination_number": DESTINATION.map_key[1],
            "party_slot": 0,
        },
    )

    taps = script.run(FieldMacros().use_fly(ctx))

    # START -> Pokemon, party slot, action confirm, destination confirm.
    assert taps == ["a", "a", "a", "a"]
    assert script.index == len(script.views) - 1


def test_use_flash_treats_a_party_menu_that_closed_after_confirm_as_done():
    moves = (FLY_MOVE, FLASH_MOVE, DIG_MOVE)
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (_party_open_view(), "party.list"),
            (_action_view(FLASH_ACTION, moves), "party.action"),
            (_closed_view(), "field.free"),
        ]
    )
    ctx = _ctx(_start_view(), "menu.start", {"party_slot": 0, "move_id": FLASH_MOVE})

    taps = script.run(FieldMacros().use_flash(ctx))

    assert taps == ["a", "a", "a"]


def test_use_dig_teleport_treats_a_party_menu_that_closed_after_confirm_as_done():
    moves = (FLY_MOVE, FLASH_MOVE, DIG_MOVE)
    arrived = _snap(ui=_ui(), moves=moves, state=_map_state(*DESTINATION.map_key))
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (_party_open_view(), "party.list"),
            (_action_view(DIG_ACTION, moves), "party.action"),
            (arrived, "field.map_transition"),
        ]
    )
    ctx = _ctx(_start_view(), "menu.start", {"party_slot": 0, "move_id": DIG_MOVE})

    taps = script.run(FieldMacros().use_dig_teleport(ctx))

    assert taps == ["a", "a", "a"]


def test_use_dig_teleport_waits_out_an_unknown_fade_to_a_coherent_arrival():
    """A fade frame that no detector names (``scene.unknown``, map unreadable) must not end
    the macro: it waits out the fade with no input and only returns once the destination map
    is readable with avatar placement (#864)."""
    moves = (FLY_MOVE, FLASH_MOVE, DIG_MOVE)
    faded = _closed_view().model_copy(update={"map": None})
    arrived = _snap(ui=_ui(), moves=moves, state=_map_state(*DESTINATION.map_key))
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (_party_open_view(), "party.list"),
            (_action_view(DIG_ACTION, moves), "party.action"),
            (faded, "scene.unknown"),
            (arrived, "field.map_transition"),
        ]
    )
    ctx = _ctx(_start_view(), "menu.start", {"party_slot": 0, "move_id": DIG_MOVE})

    taps = script.run(FieldMacros().use_dig_teleport(ctx))

    assert taps == ["a", "a", "a"]  # no input during the fade
    assert script.index == len(script.views) - 1


def test_use_dig_teleport_does_not_stop_on_a_mid_fade_destination_key():
    """The checkpoint-resume trap: a snapshot that already carries the destination key while
    the avatar placement is unreadable must not end the macro -- a resume captured there is
    refused at the checkpoint and the agent would pick Dig again into the same loop (#864)."""
    moves = (FLY_MOVE, FLASH_MOVE, DIG_MOVE)
    mid_fade = _snap(
        ui=_ui(),
        moves=moves,
        state=_map_state(*DESTINATION.map_key).model_copy(update={"player": None}),
    )
    arrived = _snap(ui=_ui(), moves=moves, state=_map_state(*DESTINATION.map_key))
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (_party_open_view(), "party.list"),
            (_action_view(DIG_ACTION, moves), "party.action"),
            (mid_fade, "field.map_transition"),
            (arrived, "field.free"),
        ]
    )
    ctx = _ctx(_start_view(), "menu.start", {"party_slot": 0, "move_id": DIG_MOVE})

    taps = script.run(FieldMacros().use_dig_teleport(ctx))

    assert taps == ["a", "a", "a"]
    assert script.index == len(script.views) - 1


def test_use_dig_teleport_answers_the_exit_yes_no_before_waits_out_the_fade():
    """The confirming A can hand the sMenu slot to the exit-area YES/NO prompt while the
    full party action evidence still lags.  Decoding that prompt as the action list looks
    like a cursor that moved away from Dig (cursor 0 vs the confirmed move); the macro must
    refuse that reading, answer YES with a verified cursor, and then wait out the fade to a
    coherent arrival without pressing during the warp (#864)."""
    moves = (FLY_MOVE, FLASH_MOVE, DIG_MOVE)
    prompt = _snap(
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
        moves=moves,
    )
    faded = _closed_view().model_copy(update={"map": None})
    arrived = _snap(ui=_ui(), moves=moves, state=_map_state(*DESTINATION.map_key))
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (_party_open_view(), "party.list"),
            (_action_view(DIG_ACTION, moves), "party.action"),
            (prompt, "dialog.yes_no"),
            (faded, "scene.unknown"),
            (arrived, "field.map_transition"),
        ]
    )
    ctx = _ctx(_start_view(), "menu.start", {"party_slot": 0, "move_id": DIG_MOVE})

    taps = script.run(FieldMacros().use_dig_teleport(ctx))

    # START -> Pokemon, party slot, action confirm, verified YES on the exit prompt.
    assert taps == ["a", "a", "a", "a"]
    assert script.index == len(script.views) - 1


def _dig_verify_ctx(before_map, after_map, move_id=DIG_MOVE):
    return VerifyContext(
        before=_snap(ui=_ui(), moves=(), state=before_map),
        after=_snap(ui=_ui(), moves=(), state=after_map),
        scene=SceneResult(scene_id="field.free", confidence=1, detector="invented"),
        option=SimpleNamespace(id="field.use_dig_teleport", facts={}, executor_args={},
                               action_contract=None),
        frame=SimpleNamespace(),
        args={"move_id": move_id},
    )


def test_dig_teleport_done_requires_coherent_placement():
    """The verifier must keep polling a mid-fade snapshot whose destination key is readable
    but whose avatar placement is not; only a coherent arrival satisfies it (#864)."""
    coherent = _map_state(*DESTINATION.map_key)
    mid_fade = _map_state(*DESTINATION.map_key).model_copy(update={"player": None})
    source = _map_state()

    assert FV.dig_teleport_done(_dig_verify_ctx(source, coherent)) is True
    assert FV.dig_teleport_done(_dig_verify_ctx(source, mid_fade)) is False
    assert FV.dig_teleport_done(_dig_verify_ctx(coherent, mid_fade)) is False  # same map key
    assert FV.dig_teleport_done(_dig_verify_ctx(source, source)) is False  # never left


def test_unreadable_party_menu_before_the_confirmation_still_fails_closed():
    moves = (FLY_MOVE, FLASH_MOVE, DIG_MOVE)
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (_party_open_view(), "party.list"),
            # The action window is drawn but the party model behind it is gone.
            (_snap(ui=_ui(menu=_action_window()), moves=moves), "party.action"),
        ]
    )
    ctx = _ctx(_start_view(), "menu.start", {"party_slot": 0, "move_id": FLASH_MOVE})

    with pytest.raises(CursorExecutionError) as failure:
        script.run(FieldMacros().use_flash(ctx))

    assert failure.value.failure.code == "model_unreadable"
    assert script.taps == ["a", "a"]
