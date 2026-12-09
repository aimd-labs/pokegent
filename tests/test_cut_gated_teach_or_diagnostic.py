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

from test_ruin_valley_cut_door import _snapshot

from pokegent.actions.field.builder import FieldBuilder
from pokegent.options.models import Legality
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult


def _options(snap):
    draft = FieldBuilder(field_menu=False).build(
        BuildContext(
            snapshot=snap,
            scene=SceneResult(scene_id="field.free", confidence=1, detector="synthetic"),
        )
    )
    return draft.options


def test_no_cut_carrier_yields_missing_capability_cut_diagnostic():
    # Ruin Valley door with NO Cut carrier and NO Cascade badge (the live #634 case).
    options = _options(_snapshot(carrier=False, badges=()))

    diagnostics = [
        o for o in options
        if (o.facts.get("missing_capability") == "cut"
            or (o.facts.get("needs", {}) or {}).get("move") == "cut")
    ]
    assert diagnostics, "expected a missing_capability: cut diagnostic at the Cut-gated door"


def test_diagnostic_is_informational_not_chooseable():
    # The diagnostic must never be treated as a legal action.
    options = _options(_snapshot(carrier=False, badges=()))
    diag = [
        o for o in options
        if (o.facts.get("missing_capability") == "cut"
            or (o.facts.get("needs", {}) or {}).get("move") == "cut")
    ]
    assert diag
    assert all(o.legality == Legality.UNAVAILABLE for o in diag)
    assert all(not o.chooseable for o in diag)


def test_open_door_no_diagnostic_even_without_carrier():
    # Maintainer P1 (#636): cut_door.offer() fails closed for many reasons, including an
    # already-open door (FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE set). We must NOT claim
    # "missing Cut" against a door that is already opened - that would send the decider
    # chasing Cut despite the path being clear. Rebuild the ruin-valley door fixture with the
    # door-open flag set AND no carrier: the diagnostic must be absent.
    from test_ruin_valley_cut_door import FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE

    options = _options(
        _snapshot(carrier=False, badges=(), flags=(FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE,))
    )
    diag = [
        o for o in options
        if (o.facts.get("missing_capability") == "cut"
            or (o.facts.get("needs", {}) or {}).get("move") == "cut")
    ]
    assert not diag, (
        "an already-open door must not yield a missing-Cut diagnostic "
        "(got missing_capability: cut options)"
    )
