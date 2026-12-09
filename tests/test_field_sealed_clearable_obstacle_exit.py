"""Sealed verdict must require a TARGET-SPECIFIC obstacle recovery proof.

Regression rework (live-0677, One Island Kindle Road, WARP_PINGPONG + reviewer
evidence): the FIRST version of this fix un-sealed the map on ANY legal
(chooseable) field-move obstacle anywhere, even one that does not gate an exit.
This prematurely suppressed ``sealed:true`` / ``no_reachable_exit:true`` and
over-rode the fail-closed legality invariant.

The correct rule (reviewer): a blocked exit is only a *recovery*, not a seal,
when BOTH hold --
  (1) the blocked exit itself carries a relaxed-route proof that a field move
      unblocks it (``facts.reason == "needs_field_move"`` -- chosen by the
      builder because clearing gates THAT exit), AND
  (2) the clearing move is selectable NOW (a LEGAL/CONDITIONAL obstacle option
      with a field-move requirement).
An unrelated field-move obstacle (a rock gating no exit, or one the party
cannot clear) must NOT suppress sealed/no_reachable_exit.

Only invented map data; no ROM layout, save, capture or generated game data is read.
"""

from pokegent.actions.field.builder import _map_is_walk_sealed
from pokegent.options.models import Legality, Option


def _warp_unavailable(*ids, reason="no_path"):
    return [
        Option(
            id=oid,
            label="Step into the warp",
            legality=Legality.UNAVAILABLE,
            facts={"target": {"kind": "warp"}, "reason": reason},
        )
        for oid in ids
    ]


def _edge_unavailable(reason="no_path"):
    return Option(
        id="edge:W:3:12",
        label="Walk off the map edge",
        legality=Legality.UNAVAILABLE,
        facts={"target": {"kind": "edge"}, "reason": reason},
    )


def _legal_smash(oid="smash:19"):
    return Option(
        id=oid,
        label="Rock Smash the breakable rock",
        description="Clear the obstacle; opens the way out.",
        legality=Legality.LEGAL,
        facts={
            "target": {"kind": "obstacle", "role": "rock_smash"},
            "requirement": {"kind": "field_move", "move": "Rock Smash"},
            "capability": "ready",
            "obstacle": "rock_smash",
        },
        executor_ref="field.interact_with",
    )


def _sealed(*options):
    return _map_is_walk_sealed(options)


def test_clearable_field_move_obstacle_unseals_when_it_gates_an_exit():
    # Live 0677 Kindle Road shape: every warp/edge exit is unavailable, but a
    # field-gated exit carries reason needs_field_move AND a LEGAL smash clears it.
    options = _warp_unavailable(
        "warp:3:45:0", "warp:3:45:1", reason="needs_field_move"
    )
    options += [_edge_unavailable(reason="needs_field_move"), _legal_smash()]
    assert _sealed(*options) is False


def test_unrelated_field_move_obstacle_does_not_unseal():
    # Reviewer evidence: an unrelated rock (gating no exit) must NOT suppress
    # sealed.  Exits are no_path (no target-specific recovery proof), so the map
    # stays sealed even though a LEGAL smash exists somewhere on the map.
    options = _warp_unavailable("warp:3:45:0", "warp:3:45:1", reason="no_path")
    options += [_edge_unavailable(reason="no_path"), _legal_smash()]
    assert _sealed(*options) is True


def test_no_clearable_obstacle_keeps_a_truly_sealed_map_sealed():
    options = _warp_unavailable("warp:3:45:0", "warp:3:45:1") + [_edge_unavailable()]
    assert _sealed(*options) is True


def test_obstacle_route_proof_but_unclearable_stays_sealed():
    # The exit is field-gated (needs_field_move) but the clearing obstacle is NOT
    # selectable now (capability missing / UNSUPPORTED): fail closed, stays sealed.
    options = _warp_unavailable("warp:3:45:0", reason="needs_field_move") + [
        Option(
            id="smash:21",
            label="Rock Smash the breakable rock",
            legality=Legality.UNSUPPORTED,
            facts={
                "target": {"kind": "obstacle", "role": "rock_smash"},
                "requirement": {"kind": "field_move", "move": "Rock Smash"},
                "capability": "missing",
                "obstacle": "rock_smash",
            },
            description="Not possible now: missing field move.",
        )
    ]
    assert _sealed(*options) is True


def test_a_legal_exit_alone_keeps_map_unsealed():
    exits = _warp_unavailable("warp:3:45:0")
    exits.append(
        Option(
            id="warp:3:45:2",
            label="Step into the cave warp",
            legality=Legality.LEGAL,
            facts={"target": {"kind": "warp"}},
            executor_ref="field.enter_warp",
        )
    )
    assert _sealed(*exits) is False
