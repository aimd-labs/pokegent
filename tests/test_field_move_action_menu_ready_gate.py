"""The party action menu may still be building when the field-move macro reads it.

Live: ``ctl:field_move:surf`` on Seafoam Islands B4F failed with
``CursorExecutionError: model_unreadable: menu model could not be decoded`` because the
action window was drawn a frame before the RAM party action list (``action_ids``) was
populated.  ``select_menu_entry`` fails model_unreadable on its *first* decode with no
retry, so a one-frame transition kills the whole field move.

The swap and fly paths already gate on an input-ready action list.  `_use_party_field_move`
must use the same gate: wait up to a bound for ``action_ids`` to appear (retrying the A
only while RAM proves the same choose-mon screen owns the party menu), then drive
``select_menu_entry``.  A genuinely absent menu still fails closed.
"""

from test_field_move_confirm_closes_party import (
    FLASH_ACTION,
    FLASH_MOVE,
    _action_view,
    _closed_view,
    _ctx,
    _party,
    _party_open_view,
    _Script,
    _snap,
    _start_view,
    _ui,
)

from pokegent.actions._exec.menu_executor import CursorExecutionError
from pokegent.actions.field.macros import FieldMacros


def _transitional_action_view(moves):
    """The action window is drawn, but the RAM action list has not been filled yet."""
    return _snap(
        ui=_ui(
            party=_party(action_ids=(), active_hint=True, action_name="choose"),
            tasks=((0, "Task_HandleChooseMonInput"),),
        ),
        moves=moves,
    )


def test_flash_survives_the_transitional_action_menu():
    """A one-frame build delay must not kill the field move with model_unreadable."""
    moves = (FLASH_MOVE,)
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (_party_open_view(), "party.list"),
            (_transitional_action_view(moves), "party.action"),
            (_action_view(FLASH_ACTION, moves), "party.action"),
            (_closed_view(), "field.free"),
        ]
    )
    ctx = _ctx(_start_view(), "menu.start", {"party_slot": 0, "move_id": FLASH_MOVE})

    taps = script.run(FieldMacros().use_flash(ctx))

    # START -> Pokemon, party slot, then the field-move confirm; the retry policy may add one
    # safe A into the still-open choose-mon screen while the action list finishes building.
    assert taps in (["a", "a", "a"], ["a", "a", "a", "a"])
    assert script.index == len(script.views) - 1


def test_flash_never_confirms_into_an_unbuilt_action_menu():
    """Fail closed (no confirm into a menu the agent cannot prove) when no action list comes."""
    moves = (FLASH_MOVE,)
    script = _Script(
        [
            (_start_view(), "menu.start"),
            (_party_open_view(), "party.list"),
            (_transitional_action_view(moves), "party.action"),
            (_transitional_action_view(moves), "party.action"),
        ]
    )
    ctx = _ctx(_start_view(), "menu.start", {"party_slot": 0, "move_id": FLASH_MOVE})

    try:
        script.run(FieldMacros().use_flash(ctx))
        raise AssertionError("macro completed over a never-populated action menu")
    except (CursorExecutionError, RuntimeError, AssertionError):
        pass  # fail-closed: a typed failure, a bounded-wait timeout, or a script budget stop.

    # Fail closed without drifting: at most the start open, the party-slot open, and the gate's
    # bounded choose-mon retries (3) are A presses.  Never a confirming A from a menu the agent
    # could not prove.
    assert len(script.taps) <= 5, script.taps
