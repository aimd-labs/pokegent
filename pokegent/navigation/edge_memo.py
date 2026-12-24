"""Outgoing edges of static-map nodes, remembered together with the facts they depend on.

Without a live map, a node's edges are a pure function of the ROM world and the capability state.
The planner asks for tens of thousands of nodes per route and plans again after every step, while
the facts almost no edge looks at (step counters, bag contents) are the ones that keep changing.
So each result is stored with the exact facts its evaluation read, and is served again only while
every one of them still has the same value.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable

from pokegent.games.gen3.firered.maps.map_schema import MapObject, MapState
from pokegent.navigation.models import CapabilityState, NavigationEdge, NavigationNode

#: edges, and the position in them which the builder marked
Edges = tuple[tuple[NavigationEdge, ...], int]
#: (every edge, available edges)
EdgePair = tuple[Edges, Edges]
#: (kind, identifier, observed value)
Fact = tuple[str, object, object]


def _object_contents(obj: MapObject) -> tuple[object, ...]:
    live = obj.live
    fixed = tuple(value for name, value in obj.__dict__.items() if name != "live")
    return (*fixed, None if live is None else (live.prev_x, live.prev_y))


def live_contents(state: MapState) -> tuple[object, ...]:
    """What a live map holds, apart from the player and the camera.

    Objects count with every field and the tile they are leaving; their facing and animation do
    not decide where one can walk.
    """
    fields = type(state).model_fields
    return tuple(
        tuple(_object_contents(obj) for obj in state.objects)
        if name == "objects"
        else getattr(state, name)
        for name in fields
        if name not in ("player", "view")
    )


class _RecordedSet:
    """A read-only set that supports membership tests only, and notes each one."""

    __slots__ = ("_facts", "_kind", "_values")

    def __init__(self, kind: str, values: frozenset, facts: dict[Fact, None]) -> None:
        self._kind = kind
        self._values = values
        self._facts = facts

    def __contains__(self, item: object) -> bool:
        found = item in self._values
        self._facts[(self._kind, item, found)] = None
        return found


class RecordingCapabilities:
    """A :class:`CapabilityState` look-alike which notes every fact read through it.

    Reads it cannot note precisely (iterating a set, for example) fail loudly instead of
    producing an edge whose dependencies are unknown.
    """

    __slots__ = ("_source", "_vars", "capabilities", "facts", "flags", "items", "visited_maps")

    def __init__(self, source: CapabilityState) -> None:
        self._source = source
        self._vars = dict(source.vars)
        self.facts: dict[Fact, None] = {}
        self.capabilities = _RecordedSet("capabilities", source.capabilities, self.facts)
        self.items = _RecordedSet("items", source.items, self.facts)
        self.flags = _RecordedSet("flags", source.flags, self.facts)
        self.visited_maps = _RecordedSet("visited_maps", source.visited_maps, self.facts)

    def __getattr__(self, name: str) -> object:
        # Only the plain values are left: flags_known, vars_known, biking, ...
        value = getattr(self._source, name)
        self.facts[("value", name, value)] = None
        return value

    def var(self, ident: int) -> int:
        value = self._vars.get(ident, 0)
        self.facts[("var", ident, value)] = None
        return value

    has = CapabilityState.has


class _View:
    """One capability state, and which fact groups were already compared with it."""

    __slots__ = ("recording", "source", "variables", "verdicts")

    def __init__(self, source: CapabilityState) -> None:
        self.source = source
        self.variables = dict(source.vars)
        self.verdicts: dict[int, bool] = {}
        self.recording = RecordingCapabilities(source)

    def holds(self, facts: tuple[Fact, ...]) -> bool:
        source = self.source
        for kind, ident, value in facts:
            if kind == "value":
                current = getattr(source, ident)
            elif kind == "var":
                current = self.variables.get(ident, 0)
            else:
                current = ident in getattr(source, kind)
            if current != value:
                return False
        return True


class EdgeMemo:
    #: Nodes remembered before starting over; the whole FireRed world has fewer walkable tiles.
    NODES = 150_000
    #: Results remembered per node, one for each combination of facts that was seen.
    VARIANTS = 4
    VIEWS = 32

    def __init__(self) -> None:
        self._nodes: dict[NavigationNode, list[tuple[int, EdgePair]]] = {}
        self._groups: dict[tuple[Fact, ...], int] = {}
        self._facts: list[tuple[Fact, ...]] = []
        self._views: OrderedDict[int, _View] = OrderedDict()
        #: numbers of the flags and variables some result depends on; the two never overlap
        self.asked: set[int] = set()

    def _view(self, capabilities: CapabilityState) -> _View:
        # The view holds a reference to its source, so an id in this table is never reused.
        key = id(capabilities)
        view = self._views.get(key)
        if view is None:
            view = self._views[key] = _View(capabilities)
            if len(self._views) > self.VIEWS:
                self._views.popitem(last=False)
        return view

    def edges(
        self,
        node: NavigationNode,
        capabilities: CapabilityState,
        build: Callable[[NavigationNode, RecordingCapabilities], Edges],
    ) -> EdgePair:
        view = self._view(capabilities)
        verdicts = view.verdicts
        variants = self._nodes.get(node)
        if variants is not None:
            for group, pair in variants:
                holds = verdicts.get(group)
                if holds is None:
                    holds = verdicts[group] = view.holds(self._facts[group])
                if holds:
                    return pair
        recording = view.recording
        recording.facts.clear()
        built = build(node, recording)
        # Facts often change without changing the result; then the old objects stay in use.
        pair = next((old for _group, old in variants or () if old[0] == built), None)
        if pair is None:
            every, split = built
            available = tuple(edge for edge in every if edge.available)
            if len(available) == len(every):
                pair = built, built
            else:
                pair = built, (available, sum(edge.available for edge in every[:split]))
        facts = tuple(recording.facts)
        if variants is None:
            if len(self._nodes) >= self.NODES:
                self._nodes.clear()
            variants = self._nodes[node] = []
        elif len(variants) >= self.VARIANTS:
            variants.pop(0)
        group = self._groups.get(facts)
        if group is None:
            group = self._groups[facts] = len(self._facts)
            self._facts.append(facts)
            self.asked.update(ident for kind, ident, _value in facts if kind in ("var", "flags"))
        variants.append((group, pair))
        return pair
