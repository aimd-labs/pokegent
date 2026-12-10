"""Cut-gated Dotted Hole door: emit a missing-capability diagnostic only when provable.

Regression for pokegent #634, consolidated per maintainer P1 (#652). The Ruin Valley braille
door is a bespoke one-map offer (cut_door.py), but "missing Cut" must only be claimed when the
door is provably the current blocker. That means ALL three gates must hold together:

- objective gate: the objective actually serves the Dotted Hole door (a closed door elsewhere,
  or no objective, is UNKNOWN, not a proven missing capability);
- missing-flag gate: the door flag was readable (unreadable flags -> UNKNOWN);
- reachable-approach gate: the braille tile's approach is reachable right now (an unreachable
  approach is a reachability blocker, not proof Cut is missing).

This reuses the merged #637 gate/carrier path (``needs_cut`` -> ``cut_door.carrier_offer``) and
emits the same ``missing_capability: cut`` diagnostic it reports for boulder/surf necessities.

The synthetic state reuses the Ruin Valley door fixture from test_ruin_valley_cut_door.
"""

from test_ruin_valley_cut_door import (
    _DOTTED_HOLE_GOAL,
    _blocker,
    _Learnset,
    _snapshot,
)

from pokegent.actions.field.builder import FieldBuilder
from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.options.models import Legality
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult

_UNRELATED_GOAL = ResolvedObjective(
    objective=Objective(
        objective_id="reach_sixisland_another_cave", revision=1, kind="reach",
        target=Target(map="SixIsland_AnotherCave_1F"),
    ),
    target=ResolvedTarget(group=3, number=70, map_name="SixIsland_AnotherCave_1F"),
    probes=(),
)


def _diag_options(snap, goal=_DOTTED_HOLE_GOAL):
    draft = FieldBuilder(
        field_menu=False, tables=_Learnset(), objectives=lambda _: goal,
    ).build(
        BuildContext(
            snapshot=snap,
            scene=SceneResult(scene_id="field.free", confidence=1, detector="synthetic"),
            goal_id=goal.objective.objective_id,
        )
    )
    return draft.options


def _cut_diagnostics(options):
    return [
        o for o in options
        if o.facts.get("reason") == "missing_capability" and o.facts.get("capability") == "cut"
    ]


def test_missing_capability_yields_cut_diagnostic_when_gate_holds():
    # Ruin Valley door with a reachable approach, no Cut carrier and no Cascade badge. All three
    # gates hold (objective serves Dotted Hole, flags readable, tile reachable) -> diagnostic.
    options = _diag_options(_snapshot(carrier=False, badges=()))
    diag = _cut_diagnostics(options)
    assert diag, "expected a missing_capability: cut diagnostic at the Cut-gated door"


def test_diagnostic_is_informational_not_chooseable():
    options = _diag_options(_snapshot(carrier=False, badges=()))
    diag = _cut_diagnostics(options)
    assert diag
    assert all(o.legality == Legality.UNAVAILABLE for o in diag)
    assert all(not o.chooseable for o in diag)


def test_unrelated_objective_no_diagnostic():
    # Carrier AND badge both missing, but the objective does not serve the Dotted Hole door:
    # this is UNKNOWN (some other door), not a proven missing Cut -> no diagnostic.
    options = _diag_options(_snapshot(carrier=False, badges=()), goal=_UNRELATED_GOAL)
    assert _cut_diagnostics(options) == []


def test_unreadable_flags_no_diagnostic():
    # Missing-flag gate: unreadable flags -> gate_closed() is False -> UNKNOWN, no diagnostic.
    snap = _snapshot(carrier=False, badges=(), flags_readable=False)
    assert _cut_diagnostics(_diag_options(snap)) == []


def test_unreachable_approach_no_diagnostic():
    # Reachable-approach gate: an NPC stands on the braille tile, so the approach has no plan.
    # The blocker is reachability, not Cut -> no diagnostic.
    base = _snapshot(carrier=False, badges=())
    snap = base.model_copy(update={
        "map": base.map.model_copy(update={"objects": (_blocker(),)}),
    })
    assert _cut_diagnostics(_diag_options(snap)) == []


def test_open_door_no_diagnostic_even_without_carrier():
    # The door-open flag is set: gate_closed() is False, so even a missing carrier must NOT
    # produce a diagnostic (the path is clear; chasing Cut would be wrong).
    from test_ruin_valley_cut_door import FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE

    options = _diag_options(
        _snapshot(carrier=False, badges=(), flags=(FLAG_USED_CUT_ON_RUIN_VALLEY_BRAILLE,))
    )
    assert _cut_diagnostics(options) == [], (
        "an already-open door must not yield a missing-Cut diagnostic"
    )
