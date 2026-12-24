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
    assert len(_fingerprint_options(base)) == 5


def test_changed_option_set_changes_fingerprint_part():
    before = [_opt("tile:7:5", x=7, y=5), _opt("talk:1", npc=1)]
    after = [_opt("tile:7:5", x=7, y=5)]  # talk:1 dropped (NPC walked out of reach)
    assert _fingerprint_options(before) != _fingerprint_options(after)


def test_executor_args_are_part_of_fingerprint():
    a = [_opt("tile:7:5", x=7, y=5)]
    b = [_opt("tile:7:5", x=7, y=6)]  # same id, different args
    assert _fingerprint_options(a) != _fingerprint_options(b)
