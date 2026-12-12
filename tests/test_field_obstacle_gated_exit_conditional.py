"""A field-obstacle-gated exit stays a NON-chooseable diagnostic, with advisory prerequisite facts.

PR #648 fixed the ``sealed`` flag so a map whose only exit is gated by a CLEARABLE field obstacle
(Rock Smash / Strength / Cut) is no longer reported ``sealed:true``, and the legal ``smash:*``
option IS surfaced.  Maintainer P1 (#652): that blocked exit must NOT be reconstructed as a
selectable CONDITIONAL route.  CONDITIONAL means "input legal now, outcome uncertain"
(``Legality``), never a future prerequisite; an unrelated breakable obstacle cannot prove it
clears *this* exit (sorting clearable moves cannot establish a causal link to a specific door).
So the exit keeps its UNSUPPORTED legality, gains ADVISORY target-specific facts naming the move
to clear first, and admits NO executor before the obstacle is actually cleared.  The child takes
the legal ``smash:*`` clearing action, re-observes, and the next frame builds the normal typed
exit.

Fixtures use the ACTUAL ``_target_facts`` shape emitted by ``FieldBuilder`` for a ``warp`` target
(``index`` integer, ``dest`` integer tuple, ``dest_warp``, tile ``x``/``y``) and an ``edge``
target (``direction``, ``dest``).  Only invented map data; no ROM layout, save, capture or
generated game data is read.
"""

from pokegent.actions.field.builder import _gated_exit_conditional_options
from pokegent.options.models import Legality, Option


def _gated_warp(oid, dest=(3, 45), index=2, dest_warp=5):
    facts = {
        "target": {"kind": "warp", "index": index, "dest": dest, "dest_warp": dest_warp,
                   "x": 9, "y": 12},
        "reason": "needs_field_move",
        "destination": "some cave warp",
        "trigger": "walk",
    }
    return Option(
        id=oid,
        label="Step into the cave warp",
        legality=Legality.UNSUPPORTED,
        facts=facts,
        verb="ENTER_WARP",
    )


def _gated_edge(oid, dest=(3, 12), direction="W"):
    facts = {
        "target": {"kind": "edge", "dest": dest, "direction": direction},
        "reason": "needs_field_move",
        "destination": "a connected map",
    }
    return Option(
        id=oid,
        label="Walk off the map edge",
        legality=Legality.UNSUPPORTED,
        facts=facts,
        verb="TRAVEL_TO_CONNECTED_MAP",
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


def test_gated_warp_stays_non_chooseable_with_advisory_facts():
    """The gated exit keeps UNSUPPORTED legality, gains advisory prereq facts, NO executor."""
    options = [_gated_warp("warp:3:45:2"), _legal_smash()]
    flagged = _gated_exit_conditional_options(options)
    assert flagged, "expected the gated exit to be flagged with advisory facts"
    exit_option = flagged[0]
    assert exit_option.id == "warp:3:45:2"
    # Legality untouched -> still non-chooseable.
    assert exit_option.legality is Legality.UNSUPPORTED
    assert not exit_option.chooseable
    # Advisory (not legal) facts naming the move to clear first.
    assert len(exit_option.facts["prereq_move"]) == 1
    assert exit_option.facts["prereq_move"] == ["Rock Smash"]
    assert "Rock Smash" in exit_option.facts["typed_reason"]
    assert exit_option.facts["reason"] == "needs_field_move"
    # No executor is admitted before the obstacle clears.
    assert exit_option.executor_ref is None
    assert not exit_option.executor_args
    # The real clearing action is NOT the exit itself: exit carries no interaction executor.
    assert exit_option.executor_ref is None


def test_gated_edge_stays_non_chooseable_with_advisory_facts():
    options = [_gated_edge("edge:W:3:12"), _legal_smash()]
    flagged = _gated_exit_conditional_options(options)
    assert flagged
    exit_option = flagged[0]
    assert exit_option.legality is Legality.UNSUPPORTED
    assert not exit_option.chooseable
    assert exit_option.facts["prereq_move"] == ["Rock Smash"]
    assert exit_option.executor_ref is None
    assert not exit_option.executor_args


def test_unrelated_breakable_obstacle_does_not_admit_executor():
    """An unrelated breakable rock cannot turn a blocked exit into an executable exit."""
    options = [_gated_warp("warp:3:45:2"), _legal_smash("smash:77")]
    flagged = _gated_exit_conditional_options(options)
    assert flagged
    exit_option = flagged[0]
    assert exit_option.legality is Legality.UNSUPPORTED
    assert exit_option.executor_ref is None
    assert not exit_option.executor_args


def test_repeated_call_is_stable_no_escalation():
    """Repeated observation must not escalate the exit chooseable or fabricate an executor."""
    options = [_gated_warp("warp:3:45:2"), _legal_smash()]
    first = _gated_exit_conditional_options(options)
    second = _gated_exit_conditional_options(options)
    assert second
    f, s = first[0], second[0]
    assert all(o.legality is Legality.UNSUPPORTED for o in (f, s))
    assert all(o.executor_ref is None for o in (f, s))
    assert f.facts["prereq_move"] == s.facts["prereq_move"]


def test_two_same_heading_seams_both_stay_advisory_and_distinct():
    """Two same-direction edge seams are independent: both stay non-chooseable, IDs preserved."""
    options = [
        _gated_edge("edge:W:3:12:0", dest=(3, 12)),
        _gated_edge("edge:W:3:12:1", dest=(3, 12)),
        _legal_smash(),
    ]
    flagged = _gated_exit_conditional_options(options)
    assert len(flagged) == 2
    ids = [o.id for o in flagged]
    assert ids == ["edge:W:3:12:0", "edge:W:3:12:1"]
    for exit_option in flagged:
        assert exit_option.legality is Legality.UNSUPPORTED
        assert not exit_option.chooseable
        assert exit_option.executor_ref is None
        # destination integers preserved.
        assert tuple(exit_option.facts["target"]["dest"]) == (3, 12)


def test_no_selectable_obstacle_keeps_exit_unsupported():
    # All warp/edge exits gated by an obstacle the party cannot clear: no advisory, stays blocked.
    options = [_gated_warp("warp:3:45:2")]
    assert _gated_exit_conditional_options(options) == []


def test_missing_capability_obstacle_does_not_flag_exit():
    """An obstacle the party cannot clear (capability missing) must not flag the exit."""
    options = [
        _gated_warp("warp:3:45:2"),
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
    """A LEGAL exit is already offered; it must not be duped into the advisory path."""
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


def test_boulder_strength_arm_does_not_flag_exit():
    """A bare Strength ARM (a pushable boulder, not a breakable rock) must not flag the warp."""
    options = [
        _gated_warp("warp:3:45:2"),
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
