"""Reviewer rework regression tests using REAL builder/target output.

These pin the executor-args contract and the sealed-verdict recovery proof against
the builder's actual output for genuine targets (not invented facts):

  (a) a field-obstacle that actually gates an exit -> a LEAD clearing is offered and
      the gated exit stays blocked (non-chooseable), never promoted to CONDITIONAL.
  (b) an unrelated field-move obstacle (gating no exit) must NOT suppress
      sealed/no_reachable_exit.
  (c) an uncleared / failed obstacle keeps the map sealed (fail closed).
  (e) edge _target_facts carry the exact seam coords, and executor args carry the
      same seam plus the real destination for travel_edge.
  (f) two same-heading seam exits are distinguishable in FACTS by their seam coords.

The exact warp/edge facts and executor args below are captured from the real
builder methods on real targets of the seam-edge WaterPath fixture, so the test
guards the contract the runtime actually relies on.
"""

import test_field_edge_seam_disambiguation as edge_fix

from pokegent.actions.field.builder import FieldBuilder, _map_is_walk_sealed
from pokegent.actions.field.targets import edge_targets
from pokegent.options.models import Legality, Option

RUIN_VALLEY = edge_fix.RUIN_VALLEY  # (3, 61) offset 80
SIX_ISLAND = edge_fix.SIX_ISLAND  # (3, 18) offset 40


# -- (b)/(c): sealed verdict is not suppressed by an unrelated or an uncleared obstacle ----

def _unrelated_unclearable_obstacle():
    """A field-move obstacle that is NOT selectable (capability missing)."""
    return Option(
        id="smash:21",
        label="Rock Smash the breakable rock",
        legality=Legality.UNSUPPORTED,
        facts={
            "target": {"kind": "obstacle", "role": "rock_smash"},
            "requirement": {"kind": "field_move", "move": "Rock Smash"},
            "capability": "missing",
            "obstacle": "rock_smash",
        },
    )


def _unrelated_obstacle_on_dead_end():
    """A LEGAL smash that gates NO exit (player dead-end): must not unseal."""
    return Option(
        id="smash:19",
        label="Rock Smash the dead-end rock",
        legality=Legality.LEGAL,
        facts={
            "target": {"kind": "obstacle", "role": "rock_smash"},
            "requirement": {"kind": "field_move", "move": "Rock Smash"},
            "capability": "ready",
            "obstacle": "rock_smash",
        },
        executor_ref="field.interact_with",
    )


def _blocked_exit(oid, reason):
    return Option(
        id=oid,
        label="Step into the warp",
        legality=Legality.UNAVAILABLE,
        facts={"target": {"kind": "warp"}, "reason": reason},
    )


def test_unrelated_legal_obstacle_does_not_unseal():
    # Kindle-Road false-positive shape WITHOUT a target-specific proof: all exits are
    # plain no_path (no needs_field_move on any exit) and the smash gates no exit.
    exits = [
        _blocked_exit("warp:3:45:0", "no_path"),
        _blocked_exit("warp:3:45:1", "no_path"),
    ]
    assert _map_is_walk_sealed(exits + [_unrelated_obstacle_on_dead_end()]) is True


def test_unclearable_obstacle_keeps_even_a_field_gated_exit_sealed():
    # Field-gated exit (needs_field_move proves the route) BUT the clearing move is
    # not actionable now -> fail closed, stays sealed (reviewer concern (c)).
    exits = [_blocked_exit("warp:3:45:0", "needs_field_move")]
    assert _map_is_walk_sealed(exits + [_unrelated_unclearable_obstacle()]) is True


def test_field_gated_exit_with_actionable_clearing_unseals():
    # Reviewer concern (a): the gated exit itself carries needs_field_move AND a
    # LEGAL clearing obstacle is choosable -> the map is a recovery, not a seal.
    exits = [
        _blocked_exit("warp:3:45:0", "needs_field_move"),
        _blocked_exit("warp:3:45:1", "needs_field_move"),
    ]
    legal_smash = Option(
        id="smash:19",
        label="Rock Smash the gating rock",
        legality=Legality.LEGAL,
        facts={
            "target": {"kind": "obstacle", "role": "rock_smash"},
            "requirement": {"kind": "field_move", "move": "Rock Smash"},
            "capability": "ready",
            "obstacle": "rock_smash",
        },
        executor_ref="field.interact_with",
    )
    assert _map_is_walk_sealed(exits + [legal_smash]) is False


# -- (e)/(f) real edge facts / executor contract (real seam-edge WaterPath targets) --------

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
    # Facts expose the seam so downstream consumers can tell this exit apart (e/f).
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
