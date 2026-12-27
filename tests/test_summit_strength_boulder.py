"""Regression: the boulder A-press is the Strength arm, offered only while Strength is not armed.

pret/pokefirered ``data/scripts/field_moves.inc::EventScript_StrengthBoulder``: pressing A on a
boulder with FLAG_SYS_USE_STRENGTH clear asks "Would you like to use STRENGTH?" and, after YES,
only sets the flag ("<MON> used STRENGTH! <MON>'s STRENGTH made it possible to move boulders
around!"). With the flag already set the same press answers "STRENGTH made it possible to move
boulders around." and changes nothing. The boulder itself moves only when the player walks into it
(the map_boulders push edges that ``boulder_plan:*`` plans), never from this interaction.

Live 2026-12-27 (run live-1106, VictoryRoad_2F, main 507af0a0): Strength was armed, the engine still
offered ``strength:12`` as LEGAL because the boulder obstacle was pinned to completion
``object_gone``; the press answered "STRENGTH made it possible to move boulders around." and the
executor waited out its 600-frame budget (E_WAIT_TIMEOUT_FRAMES, 16 s), three times in three
minutes. Pushing must stay reachable while Strength is armed (the Mt Ember Summit lesson): only
the arming option is withheld, the push plans and tiles stay. Synthetic MapState, no ROM.
"""
from types import SimpleNamespace

from test_boulder_plan_cache_geometry import _state
from test_probe_primitives import snapshot

from pokegent.actions.field.builder import FieldBuilder
from pokegent.games.gen3 import mechanics_constants as K
from pokegent.games.gen3 import mechanics_ids as I
from pokegent.games.gen3.firered.maps.obstacles import KINDS
from pokegent.games.gen3.firered.reader.schemas import FlagSet
from pokegent.options.models import Legality
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult


def _armed_snapshot():
    """Player adjacent to one pushable boulder, Strength known+available and already armed."""
    state = _state().model_copy(update={"strength_active": True})
    base = snapshot()
    party = (
        SimpleNamespace(
            slot=0, species=146, moves=(SimpleNamespace(move_id=I.MOVE_STRENGTH, pp=15),),
        ),
    )
    snap = base.model_copy(
        update={
            "map": state,
            "party": party,
            "player": base.player.model_copy(update={"badges": (K.BADGE_RAINBOW,)}),
            "flags": FlagSet(set_ids=(0x82C,)),
        }
    )
    return snap


def _snapshot(armed: bool):
    """Player adjacent to one pushable boulder, Strength known+available, armed or not."""
    snap = _armed_snapshot()
    if armed:
        return snap.model_copy(update={"flags": FlagSet(set_ids=(0x805,))})
    state = _state().model_copy(update={"strength_active": False})
    return snap.model_copy(update={"map": state, "flags": FlagSet(set_ids=())})


def _options(snap):
    return FieldBuilder(field_menu=False).build(
        BuildContext(snapshot=snap, scene=SceneResult(scene_id="field.free", confidence=1))
    ).options


def test_arming_option_is_withheld_once_strength_is_armed():
    boulder = [o for o in _options(_snapshot(True)) if o.id == "strength:1"]
    assert boulder, "the boulder is still listed (diagnostic), never silently dropped"
    option = boulder[0]
    assert not option.chooseable, "arming Strength again changes nothing on the screen"
    assert option.legality is Legality.UNAVAILABLE
    assert option.facts.get("reason") == "strength_already_active"


def test_arming_option_is_legal_while_strength_is_not_armed():
    boulder = [o for o in _options(_snapshot(False)) if o.id == "strength:1"]
    assert boulder and boulder[0].legality is Legality.LEGAL and boulder[0].chooseable


def test_pushing_stays_reachable_when_strength_is_armed():
    options = _options(_snapshot(True))
    assert any(o.chooseable for o in options), "withholding the arm must not empty the frame"
    pushes = [
        o for o in options
        if o.chooseable and o.id.startswith(("boulder_plan:", "tile:"))
    ]
    assert pushes, "a pushable boulder keeps its push plan and walk targets when Strength is armed"


def test_boulder_interaction_completes_on_the_strength_flag():
    """The A-press runs EventScript_StrengthBoulder: it sets the flag, it never moves the object."""
    assert KINDS["boulder"].completion == "strength_active"
