"""The party-action field-move entry for Cut (move 15) must not be executable.

Same class as issue #491 (``tests/test_party_field_move_strength_avoids_boulder_hang.py``)
but for the other target-dependent HM.  ``party_action:field_move:{move}`` entries are driven
by the DETERMINISTIC :func:`~pokegent.actions.menu.start_party.macros.select` selector, which
owns only the menu surface.  Confirming Cut closes the party menu and hands over to the
overworld cut interaction; with no cuttable tree in front the ROM answers with a scripted
message that the selector cannot dismiss, so the post-step busy-wait burns to
``E_WAIT_TIMEOUT_FRAMES`` ``'game stayed busy after a step'``.

Observed symptom: indoors, with no tree in front, selecting ``party_action:field_move:15``
(inputs ``down`` + ``a``) ran the full post-step settle budget to ``E_WAIT_TIMEOUT_FRAMES``
on each attempt, and the repeated identical failure ended the run.  Next to a tree the same
entry settles normally, so the menu surface is only safe when a target exists — and then
the field family owns the action anyway: ``cut:<id>`` is offered from ``field.free`` for the
adjacent tree, exactly like ``strength:<id>`` / ``boulder_plan:<map>:<goal>``.

So on the party-action surface the Cut field-move option must be UNAVAILABLE with an
actionable reason, while target-independent field moves keep their executor reference.
"""

from types import SimpleNamespace as NS

from pokegent.actions._exec.contracts import MenuEntry
from pokegent.actions.menu.start_party.builder import StartPartyBuilder
from pokegent.options.models import Legality

CUT = 15
SURF = 57


def _option(move, *, map_type=8, cave=0):
    identity = NS(identity_verified=True, map_type=map_type, cave=cave, allow_escaping=True)
    state = NS(identity=identity, flash_level=0)
    ctx = NS(snapshot=NS(map=state, flags=None), objective=None)
    entry = MenuEntry(stable_key=f"party_action:field_move:{move}", label="Field move")
    return StartPartyBuilder()._option(ctx, "party.action", entry, None, None)


def test_cut_party_action_option_is_not_executable():
    """The party-action Cut entry must point at the field route, never a settle-budget busy hang."""
    option = _option(CUT)
    assert option.legality is Legality.UNAVAILABLE
    assert option.executor_ref is None  # cannot be chosen: the selector cannot settle the dialog
    assert "tree" in option.facts["reason"]


def test_cut_gate_holds_indoors_where_nothing_else_restricts_the_menu():
    """Indoors no map-legality rule covers Cut, so the surface gate must."""
    option = _option(CUT, map_type=1)
    assert option.legality is Legality.UNAVAILABLE
    assert option.executor_ref is None


def test_surf_party_action_option_stays_executable():
    """Guard against over-gating: a field move the selector can settle keeps its executor."""
    option = _option(SURF)
    assert option.legality is not Legality.UNAVAILABLE
    assert option.executor_ref is not None
