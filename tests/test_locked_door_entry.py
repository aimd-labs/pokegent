"""A locked door sends the player back from the tile in front of it (Cinnabar's gym)."""

from types import SimpleNamespace

import pytest
from test_barrier_live_evidence import KEY, _graph

from pokegent.games.gen3.firered.maps.obstacles import script_gate
from pokegent.navigation.models import CapabilityState

MAT, DOOR = (2, 1), (2, 0)


def door(needs):
    graph = _graph("flag:900")
    del graph._script_gate_edges
    state = graph.maps[KEY]
    warp = SimpleNamespace(index=1, x=DOOR[0], y=DOOR[1], dynamic=False)
    graph.maps[KEY] = state = SimpleNamespace(
        identity=state.identity, warps=(warp,), elevation=state.elevation)  # fmt: skip
    graph._script_obstacles = {KEY: (script_gate(
        x=MAT[0], y=MAT[1], requirement_key=needs, name="mat", requirement_label="Secret Key"),)}
    graph._script_door_gates = {(KEY, 1): (needs, "Secret Key", ())}
    graph._requirement_context = lambda key: (key, ())
    graph._plain_walkable = lambda _state, x, y: (x, y) != DOOR
    graph._same_mode_step = lambda *_: True
    graph._inside = lambda *_: True
    graph._step_warp_at = lambda *_: None
    return graph, state


@pytest.mark.parametrize("needs", ["flag:424", "flag:424&flag:425"])
def test_the_tile_before_a_locked_door_can_be_entered_with_what_it_needs(needs):
    graph, state = door(needs)
    flags = frozenset({424, 425})
    for facts, opened in ((CapabilityState(), False), (CapabilityState(flags=flags), True)):
        edges = graph._script_gate_edges(graph.node(KEY, 2, 2), state, facts)
        [entry] = [edge for edge in edges if edge.stable_key.startswith("script_gate_entry")]
        assert (entry.destination.x, entry.destination.y) == MAT and entry.kind == "gate"
        assert {need.key for need in entry.requirements} == set(needs.split("&"))
        assert entry.available is opened
