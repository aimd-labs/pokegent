"""A moving avatar legitimately has pos != objectEvent coords; the save check must not refuse it.

live-0732 (and live-0730 before it) stopped inside a warp fade, and ``_StateWriter.finish()`` then
refused its own ``final.state``: ``StateRefused: reader refused newly written final.state:
pos (6,9) != object event coords-7 (24,24)``.  ``state_ok=False`` made the supervisor block the
lane, so every escalation cost the whole run plus a manual recovery.

The invariant "SaveBlock1.pos == objectEvent coords - MAP_OFFSET" only holds while the avatar is
settled: ``gPlayerAvatar.tileTransitionState`` / ``runningState`` move the object event while
SaveBlock1 keeps the last finished tile (``src/field_player_avatar.c``, ``MovementType_Player``).
"""

import struct

import pytest

from pokegent.games.gen3.firered.reader import ui_symbols as U
from pokegent.games.gen3.firered.rom import constants as C
from pokegent.games.gen3.firered.rom.conformance import check_port

POS_FAILURE = "object event coords-7"


def _player_object(profile, port, *, coords):
    """Author the active player object event at ``coords`` (raw, MAP_OFFSET not applied)."""
    avatar = profile.symbol("gPlayerAvatar").address
    port.poke(avatar + C.AVATAR_OBJECT_EVENT_ID_OFFSET, b"\x00")
    obj = profile.symbol("gObjectEvents").address
    port.poke(obj, bytes((C.OBJ_EVENT_ACTIVE_BIT,)))
    port.poke(obj + 2, bytes((C.OBJ_EVENT_IS_PLAYER_BIT,)))
    port.poke(obj + 0x10, struct.pack("<hh", *coords))
    return avatar


def _avatar_state(port, avatar, *, running, transition):
    port.poke(avatar + U.AVATAR_RUNNING_STATE, bytes((running,)))
    port.poke(avatar + U.AVATAR_TILE_TRANSITION, bytes((transition,)))


def test_settled_avatar_with_matching_coords_passes(ram):
    profile, port, _, _ = ram
    avatar = _player_object(profile, port, coords=(7, 7))
    _avatar_state(port, avatar, running=0, transition=0)
    result = check_port("settled", port, profile)
    assert result["ok"], result["failures"]


@pytest.mark.parametrize("running,transition", [(0, 2), (0, 1), (2, 0)])
def test_mid_step_avatar_is_not_a_coordinate_failure(ram, running, transition):
    profile, port, _, _ = ram
    avatar = _player_object(profile, port, coords=(31, 31))
    _avatar_state(port, avatar, running=running, transition=transition)
    result = check_port("mid-step", port, profile)
    assert not [f for f in result["failures"] if POS_FAILURE in f], result["failures"]
    assert result["ok"], result["failures"]


def test_settled_avatar_with_diverging_coords_still_fails(ram):
    profile, port, _, _ = ram
    avatar = _player_object(profile, port, coords=(31, 31))
    _avatar_state(port, avatar, running=0, transition=0)
    result = check_port("settled-mismatch", port, profile)
    assert not result["ok"]
    assert [f for f in result["failures"] if POS_FAILURE in f], result["failures"]
