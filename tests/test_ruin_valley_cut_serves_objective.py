"""RED test: the resolve-time Cut-gate gate must not depend on the numeric map_key.

PR #667 corrected ``DOTTED_HOLE_MAP`` from ``(3, 67)`` to the pret-proven ``(1, 115)``
(``SIX_ISLAND_DOTTED_HOLE_1F``).  A ``ResolvedObjective`` built while the constant was
``(3, 67)`` (as the live objective store does, resolving the Dotted Hole target to
``(3, 67)``) stopped matching ``cut_door.serves_objective``, which compared the resolved
``target.map_key`` against the corrected numeric constant.  That silently turned off the
whole #634 cut-gate path: ``cut_gate``/``needs_cut`` stayed False, so ``field.teach_hm``
(``test_cut_gate_offers_typed_hm01_teaching_as_the_next_objective_step``),
``serves_goal`` on the braille-door option
(``test_after_teaching_cut_the_braille_door_serves_the_objective``) and the boulder-plan
serving facts all disappeared.

The objective is *identified by its target map name* — ``SixIsland_DottedHole_1F`` — which
is stable across the numeric correction.  ``serves_objective`` must match the resolved
objective by that normalized name (as the plain-objective branch already does), not by a
numeric key that PR #667 churned.
"""

from pokegent.actions.field.cut_door import serves_objective
from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget

DOTTED_HOLE = "SixIsland_DottedHole_1F"


def _resolved(group: int, number: int) -> ResolvedObjective:
    return ResolvedObjective(
        objective=Objective(
            objective_id="id", revision=1, kind="reach", target=Target(map=DOTTED_HOLE),
        ),
        target=ResolvedTarget(group=group, number=number, map_name=DOTTED_HOLE),
        probes=(),
    )


def test_serves_objective_matches_by_target_map_name_not_numeric_key():
    # The regression: a resolved objective whose map_key predates PR #667's correction
    # to (1, 115) must still count as serving the Dotted Hole objective, just as it did
    # before the constant changed.
    assert serves_objective(_resolved(3, 67)) is True
    # And the corrected resolution still works.
    assert serves_objective(_resolved(1, 115)) is True


def test_serves_objective_rejects_an_unrelated_reach_objective():
    other = ResolvedObjective(
        objective=Objective(
            objective_id="id", revision=1, kind="reach", target=Target(map="ViridianCity"),
        ),
        target=ResolvedTarget(group=1, number=1, map_name="ViridianCity"),
        probes=(),
    )
    assert serves_objective(other) is False
