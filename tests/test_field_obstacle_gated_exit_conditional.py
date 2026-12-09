"""A field-obstacle-gated exit must ALSO be offered as a CONDITIONAL route exit.

Follow-up to PR #648 (live-0677, One Island Kindle Road, WARP_PINGPONG): #648 fixed the
``sealed`` flag so a map whose only exit is gated by a CLEARABLE field obstacle (Rock Smash /
Strength / Cut) is no longer reported ``sealed:true``, and the legal ``smash:*`` option IS
surfaced.  But the un-gated exit itself was still emitted only as an UNSUPPORTED diagnostic
(``reason = needs_field_move``): the child was handed the smash option with no explicit
CONDITIONAL exit telling it the way out opens once the rocks clear, so it could still fail to
connect clearing the rocks to leaving the map.

When a selectable clearable field-move obstacle option exists, the gated ``warp``/``edge`` exit
must be offered as a CONDITIONAL route exit with a typed reason naming the move to clear first
('clear the Rock Smash rocks first').  No legality check loosened: the exit stays out of the
LEGAL set, and the smash option remains the immediate action.

Only invented map data; no ROM layout, save, capture or generated game data is read.
"""

from pokegent.actions.field.builder import _gated_exit_conditional_options
from pokegent.options.models import Legality, Option


def _gated_exit(oid, kind="warp", reason="needs_field_move", dest="Kindle Road"):
    facts = {
        "target": {"kind": kind, "dest": dest},
        "reason": reason,
    }
    if kind == "warp":
        facts["target"].update(warp=2, dest_warp=5)
    elif kind == "edge":
        facts["target"].update(direction="W")
    return Option(
        id=oid,
        label="Step into the cave warp" if kind == "warp" else "Walk off the map edge",
        legality=Legality.UNSUPPORTED,
        facts=facts,
        verb="ENTER_WARP" if kind == "warp" else "TRAVEL_TO_CONNECTED_MAP",
    )


def _legal_smash(oid="smash:19"):
    """A LEGAL (chooseable) Rock-Smash obstacle option the party can execute."""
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


def test_gated_warp_exit_presented_as_conditional_when_smash_selectable():
    # Kindle Road shape: a selectable Rock-Smash option clears the exit.
    options = [_gated_exit("warp:3:45:2"), _legal_smash()]
    conditional = _gated_exit_conditional_options(options)
    assert conditional, "expected the gated exit to be offered as a CONDITIONAL option"
    exit_option = conditional[0]
    assert exit_option.id == "warp:3:45:2"
    assert exit_option.legality is Legality.CONDITIONAL
    assert "Rock Smash" in exit_option.facts["typed_reason"]
    assert "clear the Rock Smash rocks first" in exit_option.facts["typed_reason"]
    # the upgraded exit must remain executable (a CONDITIONAL option needs an executor).
    assert exit_option.executor_ref == "field.enter_warp"
    assert exit_option.executor_args["warp"] == 2
    assert exit_option.executor_args["dest_warp"] == 5
    assert exit_option.verb == "ENTER_WARP"


def test_gated_edge_exit_presented_as_conditional_with_smash():
    options = [_gated_exit("edge:W:3:12", kind="edge"), _legal_smash()]
    conditional = _gated_exit_conditional_options(options)
    assert conditional
    assert conditional[0].legality is Legality.CONDITIONAL
    assert conditional[0].executor_ref == "field.travel_edge"
    assert conditional[0].executor_args["heading"] == "W"
    assert conditional[0].verb == "TRAVEL_TO_CONNECTED_MAP"


def test_no_selectable_obstacle_keeps_exit_unsupported():
    # All warp/edge exits gated by an obstacle the party cannot clear: no CONDITIONAL exit.
    options = [_gated_exit("warp:3:45:2")]
    assert _gated_exit_conditional_options(options) == []


def test_missing_capability_obstacle_does_not_upgrade_exit():
    """An obstacle the party cannot clear (capability missing) must not produce a CONDITIONAL."""
    options = [
        _gated_exit("warp:3:45:2"),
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
        ),
    ]
    assert _gated_exit_conditional_options(options) == []


def test_reachable_exit_is_not_retyped():
    """A LEGAL exit is already offered; it must not be duplicated as a CONDITIONAL."""
    options = [
        Option(
            id="warp:3:45:0",
            label="Step into the cave warp",
            legality=Legality.LEGAL,
            facts={"target": {"kind": "warp"}},
            executor_ref="field.enter_warp",
        ),
        _legal_smash(),
    ]
    assert _gated_exit_conditional_options(options) == []


def test_boulder_strength_arm_does_not_upgrade_exit():
    """Reconcile with the merged #637 Cut slice: a bare Strength ARM (a pushable boulder, not a
    breakable rock) must not upgrade the warp to CONDITIONAL -- the corridor's exit is already
    served by the boulder_plan (or demoted by the unsolvable-gate contract).  This is the exact
    unrelated-pushable-boulder false positive the review rejected."""
    options = [
        _gated_exit("warp:3:45:2"),
        Option(
            id="strength:1",
            label="Use Strength to move the boulder",
            legality=Legality.LEGAL,
            facts={
                "target": {"kind": "obstacle", "role": "boulder"},
                "requirement": {"kind": "field_move", "move": "Strength", "badge": "Rainbow"},
                "capability": "ready",
                "obstacle": "boulder",
            },
            executor_ref="field.interact_with",
        ),
    ]
    assert _gated_exit_conditional_options(options) == []
