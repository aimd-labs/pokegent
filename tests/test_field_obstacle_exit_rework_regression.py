"""Seam-coordinate facts: same-heading distinct edges are distinguishable in FACTS.

Six Island Water Path (group 3 num 60) declares three west (left) connections at
different y-offsets.  ``edge_targets`` already surfaces them all as distinct
``edge:W:<g>:<n>`` options and the executor already carries the exact seam tile
(#501, pinning ``edge_targets`` to the seam it must cross off).  What was missing is
that the *facts* also key same-direction edges by their exact seam coordinates:
downstream consumers (route/progress facts, the boulder exit plan) inspect
``facts["target"]`` and must be able to tell ``edge:W:3:18`` (offset 40) apart from
``edge:W:3:61`` (offset 80) instead of only seeing ``direction``.

Test uses real builder + edge_targets output for genuine Edge targets of the
seam-edge WaterPath fixture; no invented facts. The exact seam comes from the same
ROM-fact tables the runtime relies on (matching test_field_edge_seam_disambiguation).

Only invented map data; no ROM layout, save, capture or generated game data is read.
"""

import test_field_edge_seam_disambiguation as edge_fix

from pokegent.actions.field.builder import FieldBuilder
from pokegent.actions.field.targets import edge_targets

RUIN_VALLEY = edge_fix.RUIN_VALLEY  # (3, 61) offset 80


def _edge_target(state, option_id):
    return next(t for t in edge_targets(state) if t.option_id == option_id)


def _facts_n_exec(state, option_id):
    b = FieldBuilder.__new__(FieldBuilder)
    t = _edge_target(state, option_id)
    facts = FieldBuilder._target_facts(b, state, t)
    ref, args = FieldBuilder._executor(t)
    return facts, (ref, args)


def test_real_edge_facts_and_executor_carry_exact_seam():
    state = edge_fix._edge_state()
    facts, (ref, args) = _facts_n_exec(state, "edge:W:3:61")  # Ruin Valley offset 80
    # Facts expose the seam so downstream consumers can tell this exit apart.
    assert facts["target"]["seam_x"] == 0 and facts["target"]["seam_y"] == 80
    assert facts["target"]["direction"] == "W"
    # Executor carries the SAME seam plus the real destination for travel_edge.
    assert ref == "field.travel_edge"
    assert (args["dest_group"], args["dest_number"]) == RUIN_VALLEY
    assert (args["seam_x"], args["seam_y"]) == (0, 80)


def test_two_same_heading_seam_exits_are_distinct_in_facts():
    state = edge_fix._edge_state()  # three west connections at offsets 0/40/80
    b = FieldBuilder.__new__(FieldBuilder)
    seams = {
        (FieldBuilder._target_facts(b, state, t)["target"]["seam_y"])
        for t in edge_targets(state)
        if t.kind == "edge"
    }
    assert seams == {0, 40, 80}
    # Distinct seam exits stay distinct in FACTS (not collapsed to direction alone).
    for oid, expect_seam in (("edge:W:3:18", 40), ("edge:W:3:61", 80)):
        facts, (ref, args) = _facts_n_exec(state, oid)
        assert facts["target"]["seam_x"] == 0 and facts["target"]["seam_y"] == expect_seam
        assert args["seam_y"] == expect_seam
