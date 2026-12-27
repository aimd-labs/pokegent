"""The field state fingerprint must be independent of the ORDER of the
chooseable options.

Live regression (24.12., Route 10 Pokemon Center 1F): walking NPCs change path
costs every step, which reorders the chooseable option list (sorted by
``_order_key`` = steps). The fingerprint hashed the ordered list, so between
frame build and the child's apply the digest changed and EVERY legal choice was
rejected as ``E_FINGERPRINT_CHANGED`` — a livelock in any room with walkers.
What is decision-relevant is the SET of (id, executor_args); the display order
must not leak into the digest.
"""

from pokegent.actions.field.builder import _fingerprint_options
from pokegent.options.models import Option


def _opt(option_id: str, **args) -> Option:
    return Option(
        id=option_id,
        label=option_id,
        legality="LEGAL",
        executor_ref=f"field.{option_id.split(':')[0]}",
        executor_args=args,
    )


def test_reordered_chooseable_options_do_not_change_fingerprint_part():
    base = [
        _opt("tile:7:6", x=7, y=6),
        _opt("talk:1", npc=1),
        _opt("warp:21:0:1", warp=1),
        _opt("tile:7:5", x=7, y=5),
        _opt("talk:2", npc=2),
    ]
    # An NPC step reorders the display list (path costs change) but the SET is
    # identical.
    reordered = [
        _opt("tile:7:5", x=7, y=5),
        _opt("talk:2", npc=2),
        _opt("tile:7:6", x=7, y=6),
        _opt("warp:21:0:1", warp=1),
        _opt("talk:1", npc=1),
    ]
    assert _fingerprint_options(base) == _fingerprint_options(reordered)
    # tile:* walk options and talk:* NPC options are excluded: only the warp remains.
    assert len(_fingerprint_options(base)) == 1


def test_changed_option_set_changes_fingerprint_part():
    before = [_opt("tile:7:5", x=7, y=5), _opt("warp:21:0:1", warp=1)]
    after = [_opt("tile:7:5", x=7, y=5)]  # a stable option (warp) left the set
    assert _fingerprint_options(before) != _fingerprint_options(after)


def test_talk_options_are_excluded_from_fingerprint():
    # Issue #1009: on NPC-dense outdoor maps talk:<local_id> entries appear and disappear as
    # NPCs walk in and out of talk range.  A pending warp/walk choice must not go stale
    # because a walker stepped nearby; a stale talk choice is caught by E_OPTION_GONE.
    before = [
        _opt("warp:3:12:0", warp=0),
        _opt("talk:9", npc=9),
        _opt("talk:10", npc=10),
    ]
    after = [_opt("warp:3:12:0", warp=0), _opt("talk:10", npc=10)]  # talk:9 walked away
    assert _fingerprint_options(before) == _fingerprint_options(after)
    assert all(not row[0].startswith(("tile:", "talk:")) for row in _fingerprint_options(before))
    assert _fingerprint_options(before) == [["warp:3:12:0", {"warp": 0}]]


def test_executor_args_are_part_of_fingerprint():
    a = [_opt("warp:21:0:1", warp=1)]
    b = [_opt("warp:21:0:1", warp=2)]  # same id, different args
    assert _fingerprint_options(a) != _fingerprint_options(b)


def test_tile_walk_options_are_excluded_from_fingerprint():
    # The path-derived tile:<x>:<y> walk options are re-picked from live path costs on
    # every NPC step (live: Route 10 Pokemon Center, tile:8:4 -> tile:9:4 -> tile:8:5
    # under walkers).  Their coords are not decision-relevant; a choice of the nurse must
    # not be rejected because a walker reordered/re-picked the offered tiles.  The
    # executor revalidates a stale tile choice per-option (E_OPTION_GONE) instead.
    before = [
        _opt("tile:8:4", x=8, y=4),
        _opt("tile:7:4", x=7, y=4),
        _opt("warp:21:0:1", warp=1),
    ]
    after_npc_step = [
        _opt("tile:9:4", x=9, y=4),
        _opt("tile:7:4", x=7, y=4),
        _opt("warp:21:0:1", warp=1),
    ]
    assert _fingerprint_options(before) == _fingerprint_options(after_npc_step)
    # A stable option still counts: dropping the warp changes the digest.
    dropped_warp = [_opt("tile:9:4", x=9, y=4), _opt("tile:7:4", x=7, y=4)]
    assert _fingerprint_options(before) != _fingerprint_options(dropped_warp)
    assert all(not row[0].startswith("tile:") for row in _fingerprint_options(before))
