from types import SimpleNamespace as NS

import pytest

from pokegent.actions._exec.contracts import MenuEntry
from pokegent.actions.menu.start_party.builder import StartPartyBuilder
from pokegent.games.gen3.firered.reader.schemas import FlagSet
from pokegent.options.models import Legality


@pytest.mark.parametrize("move,map_type,cave,escape,flash,unavailable", [
    (19, 4, 0, True, 0, True), (100, 8, 0, False, 0, True),
    (19, 5, 0, False, 0, True), (100, 9, 0, False, 0, True),
    (19, 1, 0, False, 0, False), (19, 2, 0, False, 0, False),
    (100, 3, 0, False, 0, False), (100, 6, 0, False, 0, False),
    (91, 3, 0, False, 0, True), (91, 4, 0, True, 0, False),
    (91, 4, 0, False, 0, True),
    (148, 4, 0, True, 1, True), (148, 4, 1, True, 0, True),
    (148, 4, 1, True, 1, False), (148, 4, 1, True, None, False),
    (57, 8, 0, False, 0, False), (70, 8, 0, False, 0, True),
    (15, 8, 0, False, 0, True), (15, 1, 0, True, 0, True),
    (249, 8, 0, False, 0, False),
    (127, 8, 0, False, 0, False),
])
def test_party_field_move_option_respects_readable_map(move, map_type, cave, escape,
                                                       flash, unavailable):
    identity = NS(identity_verified=True, map_type=map_type, cave=cave, allow_escaping=escape)
    state = NS(identity=identity, flash_level=flash)
    assert_option(move, state, unavailable)


@pytest.mark.parametrize("move", [19, 100, 91, 148])
@pytest.mark.parametrize("state", [None, NS(identity=NS(identity_verified=False))])
def test_missing_or_unverified_map_does_not_guess_restrictions(move, state):
    assert_option(move, state, False)


def assert_option(move, state, unavailable, flags=None):
    ctx = NS(snapshot=NS(map=state, flags=flags), objective=None)
    entry = MenuEntry(stable_key=f"party_action:field_move:{move}", label="Field move")
    option = StartPartyBuilder()._option(ctx, "party.action", entry, None, None)
    assert option.legality == (Legality.UNAVAILABLE if unavailable else Legality.LEGAL)
    # issue #491 / live-0746: target-dependent moves are unavailable with a route reason,
    # not "cant_use_here" — the map is fine, the party surface is what cannot settle it.
    route_reason = {70: "use_strength_beside_the_boulder", 15: "use_cut_beside_the_tree"}
    expected = route_reason.get(move, "cant_use_here") if unavailable else None
    assert option.facts.get("reason") == (expected if unavailable else None)
    assert (option.executor_ref is None) is unavailable


def test_flash_already_active_is_unavailable_even_before_darkness_updates():
    state = NS(identity=NS(identity_verified=True, cave=1), flash_level=1)
    assert_option(148, state, True, FlagSet(set_ids=(0x806,)))
