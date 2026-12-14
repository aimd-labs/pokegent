"""A map whose only exit is gated by a CLEARABLE field obstacle must not report sealed.

Regression (live-0677, One Island Kindle Road, WARP_PINGPONG): the builder marked the
map ``sealed:true`` / ``no_reachable_exit:true`` because every ``warp``/``edge`` exit was
UNAVAILABLE (no_path / needs_surf), while the SAME frame offered LEGAL ``smash:*`` options
(Marowak knows Rock Smash) that clear the breakable rocks gating the road out -- so the
real exit WAS reachable by a field move and the map was NOT truly sealed.  The false
sealed flag left the child with only a person-blocked cave warp (``warp:3:45:2``) and it
looped WARP_PINGPONG instead of clearing the rocks to leave.  Same class as the Dotted
Hole boulder gate (#634): a clearable field obstacle un-gates an exit.

The sealed verdict must therefore account for a legal (chooseable) clearable field obstacle
on the map: when all warp/edge exits are UNAVAILABLE but a LEGAL/CONDITIONAL field-move
obstacle option (smash/strength/cut) is present, the map is NOT sealed -- the child should
be steered to clear the obstacle instead of looping a blocked warp.  Only invented data.

Only invented map data; no ROM layout, save, capture or generated game data is read.
"""


from pokegent.actions.field.builder import _map_is_walk_sealed
from pokegent.options.models import Legality, Option


def _warp_unavailable(*ids):
    return [
        Option(
            id=oid,
            label="Step into the warp",
            legality=Legality.UNAVAILABLE,
            facts={"target": {"kind": "warp"}, "reason": "no_path"},
        )
        for oid in ids
    ]


def _edge_unavailable():
    return Option(
        id="edge:W:3:12",
        label="Walk off the map edge",
        legality=Legality.UNAVAILABLE,
        facts={"target": {"kind": "edge"}, "reason": "no_path"},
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


def _sealed(*options):
    return _map_is_walk_sealed(options)


def test_clearable_field_move_obstacle_unseals_an_otherwise_sealed_map():
    # Kindle Road shape: all warp/edge exits UNAVAILABLE but a legal smash clears the exit.
    options = _warp_unavailable("warp:3:45:0", "warp:3:45:1")
    options += [_edge_unavailable(), _legal_smash()]
    assert _sealed(*options) is False


def test_no_clearable_obstacle_keeps_a_truly_sealed_map_sealed():
    options = _warp_unavailable("warp:3:45:0", "warp:3:45:1") + [_edge_unavailable()]
    assert _sealed(*options) is True


def test_missing_capability_obstacle_does_not_unseal():
    """An obstacle the party cannot clear (capability missing) must not un-seal."""
    options = _warp_unavailable("warp:3:45:0") + [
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
    """A single reachable warp/edge exit means the map is not sealed regardless of obstacles."""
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
