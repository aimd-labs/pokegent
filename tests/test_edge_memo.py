"""Remembered edges equal freshly built ones after every kind of change, within the bounds."""

import pytest
from test_core_field_controls import _object, _start

from pokegent.navigation.edge_memo import EdgeMemo
from pokegent.navigation.graph import NavigationGraph
from pokegent.navigation.models import CapabilityState, NavigationNode, NavigationRequirement

NODE = NavigationNode(1, 2, 3, 4)
BASE = CapabilityState(vars=((0x4050, 1),))


def _build(node, facts):
    """One edge whose requirement reads a flag, a var, an item and a plain value."""
    met = (
        7 in facts.flags or facts.var(0x4050) == 2 or 13 in facts.items or facts.biking
    )
    need = NavigationRequirement("need", "need", met, "state")
    edge = NavigationGraph.flight_edge(node, _FLIGHT, (need,))
    return (edge,), 1


class _Flight:
    name, map_key, destination = "Demo", (1, 3), NavigationNode(1, 3, 0, 0)


_FLIGHT = _Flight()


@pytest.mark.parametrize(
    "change",
    [
        {"flags": frozenset({7})},
        {"vars": ((0x4050, 2),)},
        {"items": frozenset({13})},
        {"biking": True},
    ],
)
def test_a_changed_fact_is_seen_and_changing_back_serves_the_old_result(change):
    memo = EdgeMemo()
    before = memo.edges(NODE, BASE, _build)
    changed = CapabilityState(**{"vars": BASE.vars, **change})
    every, available = memo.edges(NODE, changed, _build)
    assert (every, available) == ((_build(NODE, changed), _build(NODE, changed)))
    assert before[1] == ((), 0) and len(available[0]) == 1
    assert memo.edges(NODE, BASE, _build) is before


def test_a_fact_nothing_read_reuses_the_result_without_building():
    memo = EdgeMemo()
    first = memo.edges(NODE, BASE, _build)
    other = CapabilityState(vars=((0x4000, 9), (0x4050, 1)))
    assert memo.edges(NODE, other, lambda *_args: pytest.fail("rebuilt")) is first
    assert memo.variables == {0x4050}


def test_an_unchanged_result_keeps_its_objects():
    memo = EdgeMemo()
    first = memo.edges(NODE, BASE, _build)
    # The var is read and differs, the edge it produces does not.
    assert memo.edges(NODE, CapabilityState(vars=((0x4050, 3),)), _build) is first


def test_nodes_variants_and_views_stay_bounded(monkeypatch):
    monkeypatch.setattr(EdgeMemo, "NODES", 3)
    monkeypatch.setattr(EdgeMemo, "VIEWS", 2)
    memo = EdgeMemo()
    for value in range(12):
        caps = CapabilityState(vars=((0x4050, value),))
        for x in range(5):
            node = NavigationNode(1, 2, x, 0)
            assert memo.edges(node, caps, _build)[0] == _build(node, caps)
            assert len(memo._nodes) <= 3
            assert all(len(rows) <= EdgeMemo.VARIANTS for rows in memo._nodes.values())
            assert len(memo._views) <= 2


def _fresh(graph, node, caps, live=None):
    return graph._edges_from(node, caps, live=live, include_unmet=True)[0]


def test_a_live_object_change_reaches_the_remembered_edges():
    state = _start().map
    key = state.identity.group, state.identity.number
    graph = NavigationGraph({key: state})
    player = state.player
    # Beside the player, on a tile which is not the player's own.
    node = graph.node(key, player.x, player.y - 1)
    beside = state.model_copy(update={"objects": (_object(9, "npc", node.x - 1, node.y),)})
    away = state.model_copy(update={"objects": (_object(9, "npc", node.x - 6, node.y),)})
    caps = CapabilityState()
    seen = []
    for live in (beside, away, beside):
        edges = graph.edges_from(node, caps, live=live, include_unmet=True)
        assert edges == _fresh(graph, node, caps, live)
        seen.append(edges)
    assert seen[0] != seen[1] and seen[0] is seen[2]
