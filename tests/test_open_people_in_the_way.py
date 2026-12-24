"""Somebody who walks up and down in a passage two tiles wide: go past them where they are not."""

import pytest
from test_field_targets_hidden_flags import _object, _state

from pokegent.actions.field import nav as N
from pokegent.games.gen3.firered.maps.map_schema import LiveObject


def _picnicker(x: int, came_from: int):
    live = LiveObject(
        slot=1, local_id=9, x=x, y=1, prev_x=came_from, prev_y=1, initial_x=x, initial_y=1,
        facing="W", elevation=0, invisible=False, off_screen=False, moving=True, range_x=1,
        range_y=0, map_group=0, map_number=0, graphics_id=1, movement_type=2)  # fmt: skip
    return _object(9, role="npc", x=x, y=1).model_copy(update={
        "live": live, "movement_type_name": sorted(N.MOBILE_MOVEMENT)[0], "range_x": 1})


@pytest.mark.parametrize(("x", "came_from"), [(2, 1), (1, 2)])
def test_the_tile_somebody_is_stepping_off_is_the_way_past_them(x, came_from):
    walls = [_object(i, role="npc", x=i, y=1) for i in (0, 3, 4)]
    state = _state((*walls, _picnicker(x, came_from)))

    def row_one(constraints=None):
        """The tiles of the passage somebody can stand on."""
        search = N.Navigator(state, constraints).search()
        return {node[0] for node in search.cost if node[1] == 1}

    assert row_one() == set()  # as it is this very moment
    assert row_one(N.Constraints(leaving=False)) == {came_from}  # and never into the person
    assert row_one(N.Constraints(wanderers=False)) == {1, 2}
