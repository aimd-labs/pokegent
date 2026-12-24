"""Finished searches are shared by map content; any relevant change must miss the cache."""

import pytest
from test_core_field_controls import _start

from pokegent.actions.field import nav as N
from pokegent.games.gen3.firered.maps import map_constants as K


@pytest.fixture(autouse=True)
def fresh_cache():
    N.SEARCH_CACHE.clear()
    yield
    N.SEARCH_CACHE.clear()


def _shape(search):
    return search.start, search.cost, search.parent, search.terminal


def test_equal_content_shares_one_search_and_changed_content_does_not():
    state = _start().map
    first = N.Navigator(state).search()
    assert N.Navigator(state.model_copy(deep=True)).search() is first
    assert N.Navigator(state).search(ordinary_land=True) is not first
    assert N.Navigator(state, N.Constraints(water=True)).search() is not first

    x, y, _ = next(node for node in first.cost if node != first.start)
    index = (y + K.MAP_OFFSET) * state.grid.columns + x + K.MAP_OFFSET
    blocks = list(state.grid.blocks)
    blocks[index] |= 1 << K.MAPGRID_COLLISION_SHIFT
    walled = state.model_copy(
        update={"grid": state.grid.model_copy(update={"blocks": tuple(blocks)})}
    )
    assert walled.digest != state.digest  # the copy must not inherit the cached identity
    assert not any(node[:2] == (x, y) for node in N.Navigator(walled).search().cost)


def test_every_searched_edge_is_the_public_step():
    """The search drops losing edges early; what it keeps is exactly what ``step`` returns."""
    nav = N.Navigator(_start().map)
    search = nav.search()
    assert _shape(nav._search(20000, False)) == _shape(search)
    edges = [(node, edge) for node, edge in search.parent.items() if edge is not None]
    assert edges
    for node, (previous, move) in edges:
        assert nav.step(previous, move.direction) == (node, move)


def test_the_cache_is_bounded():
    cache = N.SearchCache(size=2)
    for key in "abc":
        cache.put((key,), N.Search(start=(0, 0, 0)))
    assert cache.get(("a",)) is None and cache.get(("c",)) is not None


def test_tile_facts_follow_the_state_they_describe():
    state = _start().map
    player = state.player
    assert state.tile(player.x, player.y) is state.tile(player.x, player.y)
    turned = state.model_copy(update={"seen_tiles": state.seen_tiles + 1})
    assert "_tiles" not in turned.__dict__
