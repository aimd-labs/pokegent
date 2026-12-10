"""Cut-gated Dotted Hole door: emit a missing-capability diagnostic when no Cut carrier.

Regression for pokegent #634. The Ruin Valley braille door is a bespoke one-map offer
(cut_door.py). When no party member knows Cut and the Cascade badge is missing, the
option fails closed and the field builder emits nothing about the door, so the decider
keeps replaying the only other reachable action - the Strength boulders of #624 - for an
hour instead of reporting that it cannot open the door.

This test asserts that in exactly that situation the builder now emits a non-chooseable
missing_capability: cut diagnostic that names the missing requirement (Cut move / Cascade
Badge / a compatible carrier), mirroring how boulder/surf diagnostics report necessity.

The synthetic state reuses the Ruin Valley door fixture from test_ruin_valley_cut_door.
"""

from test_ruin_valley_cut_door import _snapshot, _DOTTED_HOLE_GOAL

from pokegent.actions.field.builder import FieldBuilder
from pokegent.options.models import Legality
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult


def _options(snap):
    # main's carrier_offer / _carrier_diagnostic is scoped to gate_closed() AND
    # serves_objective(): the Cut-gated door must be the live objective's forward
    # goal. Supply the Dotted Hole reach objective so the diagnostic fires exactly
    # when the door you are trying to open needs Cut.
    draft = FieldBuilder(
        field_menu=False, objectives=lambda _: _DOTTED_HOLE_GOAL,
    ).build(
        BuildContext(
            snapshot=snap,
            scene=SceneResult(scene_id="field.free", confidence=1, detector="synthetic"),
            goal_id=_DOTTED_HOLE_GOAL.objective.objective_id,
        )
    )
    return draft.options


def _cut_diagnostics(options):
    # main's carrier_offer / _carrier_diagnostic schema: UNAVAILABLE option id
    # "missing_capability:cut" with reason="missing_capability" and a "missing"
    # requirement-fact array (supercedes the older facts["missing_capability"] key).
    return [
        o for o in options
        if o.id == "missing_capability:cut"
        and o.facts.get("reason") == "missing_capability"
    ]


def test_no_cut_carrier_yields_missing_capability_cut_diagnostic():
    # Ruin Valley door with NO Cut carrier and NO Cascade badge (the live #634 case).
    options = _options(_snapshot(carrier=False, badges=()))

    diagnostics = _cut_diagnostics(options)
    assert diagnostics, "expected a missing_capability: cut diagnostic at the Cut-gated door"
    assert diagnostics[0].facts.get("missing"), (
        "diagnostic must name the missing requirements (Cascade badge / HM01 / carrier)"
    )


def test_diagnostic_is_informational_not_chooseable():
    # The diagnostic must never be treated as a legal action.
    options = _options(_snapshot(carrier=False, badges=()))
    diag = _cut_diagnostics(options)
    assert diag
    assert all(o.legality == Legality.UNAVAILABLE for o in diag)
    assert all(not o.chooseable for o in diag)
