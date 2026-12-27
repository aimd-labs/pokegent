"""Who stands in the way now, and what has to happen for the way to open.

People who do not walk close a door or a narrow passage until the story moves them. The scripts of
the ROM say where each of them stands and on which condition, and which script changes that
condition. Read backwards, that gives the things to do first, and no gate needs a rule of its own.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import cached_property
from types import MappingProxyType
from typing import Any

from pokegent.actions.field.nav import MOBILE_MOVEMENT, is_mobile
from pokegent.games.gen3 import mechanics_constants as MC
from pokegent.games.gen3.firered.maps import looks
from pokegent.games.gen3.firered.maps import map_constants as K
from pokegent.games.gen3.firered.maps.boulder_scan import (
    header_scripts_ptr,
    on_frame_roots,
    script_table,
)
from pokegent.games.gen3.firered.maps.map_names import map_label, map_name
from pokegent.games.gen3.firered.rom.script_effects import Effect, Guard
from pokegent.games.gen3.firered.rom.script_scan import UnknownOpcode, reachable
from pokegent.games.gen3.mechanics_ids import ITEM_POKE_FLUTE
from pokegent.goals.directory import title
from pokegent.goals.validate import ResolvedTarget
from pokegent.navigation.models import (
    CapabilityState,
    NavigationEdge,
    NavigationNode,
    NavigationRequirement,
)
from pokegent.navigation.planner import NavigationPlanner

MapKey = tuple[int, int]
Tile = tuple[int, int]
Wanted = tuple[Guard, ...]
ON_TRANSITION, FRAME_TABLES = 3, (2, 4)
TRAINER_FLAGS, FIRST_BADGE = 0x500, 0x820
#: flags and variables below these are forgotten when the map is left; variables from 0x8000 on
#: belong to one script
FIRST_STORY_FLAG = 0x20
FIRST_STORY_VAR, FIRST_SCRIPT_VAR, ANSWER_VAR = 0x4010, 0x8000, 0x800D
#: field move -> its machine and the badge which allows it
FIELD_MOVES = {
    "cut": (339, MC.BADGE_CASCADE), "fly": (340, MC.BADGE_THUNDER), "surf": (341, MC.BADGE_SOUL),
    "strength": (342, MC.BADGE_RAINBOW), "flash": (343, MC.BADGE_BOULDER),
    "rock_smash": (344, MC.BADGE_MARSH), "waterfall": (345, MC.BADGE_VOLCANO),
}  # fmt: skip
_OPPOSITE = {"eq": "ne", "ne": "eq", "lt": "ge", "ge": "lt", "gt": "le", "le": "gt"}
_COMPARE: dict[str, Callable[[int, int], bool]] = {
    "eq": lambda a, b: a == b, "ne": lambda a, b: a != b, "lt": lambda a, b: a < b,
    "ge": lambda a, b: a >= b, "gt": lambda a, b: a > b, "le": lambda a, b: a <= b,
}  # fmt: skip
#: a chain of things to do longer than this is no hint any more
LONGEST = 8


@dataclass(frozen=True)
class Person:
    map_key: MapKey
    local_id: int
    x: int
    y: int
    name: str
    hidden_flag: int = 0
    placed_by: Wanted = ()

    @property
    def key(self) -> str:
        return "person:{}:{}:{}".format(*self.map_key, self.local_id)

    @property
    def label(self) -> str:
        return f"{self.name} at {self.x},{self.y} stands in the way"

    def stops(self, _edge: NavigationEdge) -> bool:
        return True


@dataclass(frozen=True)
class Turnback:
    """A tile whose script leads the player away again while a variable has this value."""

    x: int
    y: int
    leads: Tile
    var: int
    value: int

    @property
    def key(self) -> str:
        return f"var:{self.var}:ne:{self.value}"

    @property
    def label(self) -> str:
        return f"whoever steps on {self.x},{self.y} is sent back"

    def stops(self, edge: NavigationEdge) -> bool:
        start, end = edge.source, edge.destination
        if start.map_key != end.map_key:
            return True
        return (end.x - start.x) * self.leads[0] + (end.y - start.y) * self.leads[1] <= 0


#: (map, tile) of a thing -> when it was last looked at, counted up
Tried = Mapping[tuple[MapKey, Tile | None], int]


@dataclass(frozen=True)
class Source:
    """One script of a map and what starts it."""

    map_key: MapKey
    kind: str  # person, tile, thing or arrival
    script: int
    local_id: int | None = None
    at: Tile | None = None
    trigger: tuple[int, int] | None = None
    #: what must hold for it to be there at all
    needs: Wanted = ()


@dataclass(frozen=True)
class Deed:
    """Something the player does, and the conditions under which it has the wanted effect."""

    source: Source
    effect: Effect
    needs: Wanted
    gives: tuple[int, ...] = ()
    fights: bool = False
    #: how many things of the map could be the one: searching means trying them in turn
    alike: int = 1


def teachable(facts: CapabilityState) -> frozenset[str]:
    """Field moves nobody knows yet, though the machine is in the bag and the badge is won:
    what they open is open as soon as the player teaches them."""
    return frozenset(
        move for move, (machine, badge) in FIELD_MOVES.items()
        if move not in facts.capabilities and machine in facts.items
        and FIRST_BADGE + badge - 1 in facts.flags)  # fmt: skip


def asks(guard: Guard, facts: CapabilityState) -> bool | None:
    """Whether the condition holds; ``None`` when only the script itself knows."""
    if guard.kind in ("flag", "badge"):
        actual: int = guard.subject in facts.flags
    elif guard.kind == "trainer":
        actual = TRAINER_FLAGS + guard.subject in facts.flags
    elif guard.kind == "item":
        actual = guard.subject in facts.items
    elif guard.kind == "var" and FIRST_STORY_VAR <= guard.subject < FIRST_SCRIPT_VAR:
        actual = facts.var(guard.subject)
    else:
        return None
    return _COMPARE[guard.operator](actual, guard.value)


def _not(guard: Guard) -> Guard:
    return replace(guard, operator=_OPPOSITE[guard.operator])


def _brings(effect: Effect, wanted: Guard) -> bool:
    """Whether the effect makes the condition true, whatever the value was before."""
    compare = _COMPARE[wanted.operator]
    if wanted.kind in ("flag", "badge", "trainer"):
        flag = wanted.subject + TRAINER_FLAGS * (wanted.kind == "trainer")
        if effect.kind == "trainerbattle":
            return effect.value("trainer") == flag - TRAINER_FLAGS and compare(True, wanted.value)
        return (effect.kind in ("setflag", "clearflag") and effect.value("flag") == flag
                and compare(effect.kind == "setflag", wanted.value))  # fmt: skip
    if wanted.kind == "item":
        return effect.kind == "additem" and effect.value("item") == wanted.subject and compare(
            1, wanted.value)  # fmt: skip
    value = effect.value("value")
    return (effect.kind == "setvar" and effect.value("var") == wanted.subject
            and isinstance(value, int) and compare(value, wanted.value))  # fmt: skip


def _undoes(later: Effect, effect: Effect) -> bool:
    """Whether the same script takes the effect back: a guide who leaves and is there again."""
    what = "var" if effect.kind == "setvar" else "flag"
    kinds = ("setvar",) if what == "var" else ("setflag", "clearflag")
    return (effect.kind in kinds and later.kind in kinds
            and later.value(what) == effect.value(what)
            and (later.kind, later.value("value")) != (effect.kind, effect.value("value"))
            and set(later.guards) <= set(effect.guards))  # fmt: skip


class Story:
    """What the scripts of all maps say about people, flags, variables and items."""

    def __init__(self, graph: Any) -> None:
        self.graph = graph
        #: flags and story variables somebody asked for; the others cannot change an answer
        self.asked: set[int] = set()

    def holds(self, guard: Guard, facts: CapabilityState) -> bool | None:
        if guard.kind == "trainer":
            self.asked.add(TRAINER_FLAGS + guard.subject)
        elif guard.kind in ("flag", "badge", "var"):
            self.asked.add(guard.subject)
        return asks(guard, facts)

    # -- people ------------------------------------------------------------------------------------

    def _table(self, key: MapKey) -> dict[int, int]:
        if not self.graph.rom or self.graph._profile is None:
            return {}
        rom, profile = self.graph.rom, self.graph._profile
        try:
            return script_table(rom, header_scripts_ptr(rom, profile, *key))
        except (IndexError, KeyError, ValueError):
            return {}

    def _effects(self, source: Source) -> tuple[Effect, ...]:
        state = self.graph.maps[source.map_key]
        return self.graph._script_interpretation(
            source.script, state, local_id=source.local_id, trigger=source.trigger
        ).effects

    def arrival(self, key: MapKey) -> tuple[Effect, ...]:
        """What happens on every arrival on the map: it puts people in their place."""
        script = self._table(key).get(ON_TRANSITION)
        return self._effects(Source(key, "arrival", script)) if script is not None else ()

    @cached_property
    def _placings(self) -> dict[MapKey, dict[int, list[Effect]]]:
        found: dict[MapKey, dict[int, list[Effect]]] = {}
        for key in self.graph.maps:
            rows: dict[int, list[Effect]] = {}
            for effect in self.arrival(key):
                if effect.kind in ("setobjectxyperm", "setobjectxy", "setobjectmovementtype",
                                   "removeobject"):  # fmt: skip
                    rows.setdefault(effect.value("local_id"), []).append(effect)
            found[key] = rows
        return found

    def standing(
        self, key: MapKey, facts: CapabilityState, live: Any = None
    ) -> dict[Tile, Person]:
        """Everybody who stands still on the map now, by tile."""
        state = live if live is not None else self.graph.maps.get(key)
        found = {}
        for obj in state.objects if state is not None else ():
            if obj.role not in ("npc", "trainer") or is_mobile(obj):
                continue
            at: Tile | None = (obj.x, obj.y)
            because: Wanted = ()
            if obj.hidden_flag_id:
                self.asked.add(obj.hidden_flag_id)
                if obj.hidden_flag_id in facts.flags:
                    continue
            for effect in self._placings.get(key, {}).get(obj.local_id, ()):
                if not all(self.holds(guard, facts) for guard in effect.guards):
                    continue
                if effect.kind == "removeobject":
                    at = None
                elif effect.kind == "setobjectmovementtype":
                    name = K.MOVEMENT_TYPE_NAMES.get(effect.value("movement_type"))
                    at = None if name in MOBILE_MOVEMENT else at
                elif at is not None:
                    at, because = (effect.value("x"), effect.value("y")), effect.guards
            if obj.live is not None:  # on the screen: where it is, whatever the scripts say
                at = None if obj.live.invisible else (obj.live.x, obj.live.y)
            if at is not None:
                found[at] = Person(key, obj.local_id, *at, looks.look(obj.graphics_id)
                                   or "somebody", obj.hidden_flag_id, because)  # fmt: skip
        return found

    @cached_property
    def _turnbacks(self) -> dict[MapKey, tuple[tuple[Turnback, tuple[Wanted, ...]], ...]]:
        """The tiles from which a script moves the player and stays as it is."""
        found = {}
        for key, state in self.graph.maps.items():
            rows = []
            for event in state.coord_events:
                if (not event.script_ptr or event.var_id < FIRST_STORY_VAR
                        or self.graph._script_gate_at(state, event.x, event.y) is not None):
                    continue  # fmt: skip
                trigger = event.var_id, event.var_value
                effects = self._effects(Source(key, "tile", event.script_ptr, trigger=trigger))
                moves = [e for e in effects if self.graph._moves_player(e)]
                if not moves or any(e.kind.startswith("warp") for e in moves) or any(
                    e.kind == "setvar" and e.value("var") == event.var_id
                    and e.value("value") != event.var_value for e in effects
                ):  # fmt: skip
                    continue
                rows.append((Turnback(event.x, event.y, moves[0].value("delta"), *trigger),
                             tuple(e.guards for e in moves)))  # fmt: skip
            found[key] = tuple(rows)
        return found

    def closed(
        self, key: MapKey, facts: CapabilityState, live: Any = None
    ) -> dict[Tile, Person | Turnback]:
        """Every tile of the map which cannot be crossed now, and why."""
        back = {
            (tile.x, tile.y): tile for tile, paths in self._turnbacks.get(key, ())
            if self.holds(Guard("var", tile.var, "eq", tile.value), facts)
            and any(all(self.holds(g, facts) is not False for g in path) for path in paths)
        }  # fmt: skip
        return {**back, **self.standing(key, facts, live)}

    def _leaves_when(self, person: Person, facts: CapabilityState) -> Iterator[Wanted]:
        """Conditions under which this person is not on this tile."""
        if person.hidden_flag:
            yield (Guard("flag", person.hidden_flag, "eq", True),)
        for guard in person.placed_by:
            yield (_not(guard),)
        for effect in self._placings.get(person.map_key, {}).get(person.local_id, ()):
            elsewhere = (effect.value("x"), effect.value("y")) != (person.x, person.y)
            if effect.kind == "removeobject" or effect.kind.startswith("setobjectxy") and elsewhere:
                yield tuple(g for g in effect.guards if self.holds(g, facts) is False)

    # -- which script does it ----------------------------------------------------------------------

    def _scripts(self) -> Iterator[Source]:
        for key, state in self.graph.maps.items():
            for obj in state.objects:
                if obj.script_ptr:
                    there = Guard("flag", obj.hidden_flag_id, "eq", False)
                    yield Source(key, "person", obj.script_ptr, obj.local_id, (obj.x, obj.y),
                                 needs=(there,) if obj.hidden_flag_id else ())  # fmt: skip
            for event in state.coord_events:
                if event.script_ptr:
                    trigger = event.var_id, event.var_value
                    yield Source(key, "tile", event.script_ptr, None, (event.x, event.y), trigger,
                                 (Guard("var", trigger[0], "eq", trigger[1]),))  # fmt: skip
            for event in state.bg_events:
                if event.script_ptr:
                    yield Source(key, "thing", event.script_ptr, None, (event.x, event.y))
            for number, pointer in self._table(key).items():
                if number in FRAME_TABLES:
                    for var, value, script in on_frame_roots(self.graph.rom, pointer):
                        yield Source(key, "arrival", script, trigger=(var, value),
                                     needs=(Guard("var", var, "eq", value),))  # fmt: skip
                else:
                    yield Source(key, "arrival", pointer)

    @cached_property
    def _index(self) -> dict[tuple[str, int], list[Source]]:
        """Which scripts may change a flag, a variable or the bag; the effects prove it later."""
        found: dict[tuple[str, int], list[Source]] = defaultdict(list)
        for source in self._scripts():
            state = self.graph.maps[source.map_key]
            try:
                commands = reachable(self.graph.rom, source.script)
            except (UnknownOpcode, IndexError):
                continue
            changed: dict[tuple[str, int], None] = {}
            ball = state.object_by_local_id(source.local_id or 0)
            if ball is not None and ball.role == "item_ball":  # gone once it is picked up
                changed["flag", ball.hidden_flag_id] = None
            for command in commands:
                if command.name in ("setflag", "clearflag"):
                    changed["flag", command.u16()] = None
                elif command.name == "setvar" or command.name == "setorcopyvar":
                    changed["var", command.u16()] = None
                    if command.u16() == FIRST_SCRIPT_VAR:  # what the shared "receive" script gives
                        changed["item", command.u16(2)] = None
                elif command.name == "additem":
                    changed["item", command.u16()] = None
                elif command.name == "trainerbattle":
                    changed["flag", TRAINER_FLAGS + command.u16(1)] = None
                elif command.name in ("removeobject", "addobject"):
                    who = command.u16()  # a variable: the one the player talks to
                    gone = state.object_by_local_id(
                        source.local_id or 0 if who >= FIRST_SCRIPT_VAR else who)  # fmt: skip
                    if gone is not None and gone.hidden_flag_id:
                        changed["flag", gone.hidden_flag_id] = None
            for what in changed:
                found[what].append(source)
        return found

    def deeds(self, wanted: Guard) -> list[Deed]:
        """What the player can do so that the condition becomes true."""
        known = self.__dict__.setdefault("_deeds", {})
        if wanted not in known:
            known[wanted] = [*self._deeds_for(wanted)]
        return known[wanted]

    @staticmethod
    def _as_flag(effect: Effect, state: Any) -> Effect:
        """Taking somebody off the map sets the flag which keeps them away."""
        if effect.kind not in ("removeobject", "addobject"):
            return effect
        gone = state.object_by_local_id(effect.value("local_id"))
        if gone is None or not gone.hidden_flag_id:
            return effect
        kind = "setflag" if effect.kind == "removeobject" else "clearflag"
        return replace(effect, kind=kind, values=(("flag", gone.hidden_flag_id),))

    def _deeds_for(self, wanted: Guard) -> Iterator[Deed]:
        if wanted.kind not in ("flag", "badge", "trainer", "item", "var"):
            return
        name = wanted.kind if wanted.kind in ("item", "var") else "flag"
        number = wanted.subject + TRAINER_FLAGS * (wanted.kind == "trainer")
        for source in self._index.get((name, number), ()):
            state = self.graph.maps[source.map_key]
            effects = [self._as_flag(effect, state) for effect in self._effects(source)]
            # What follows a won battle in the same script needs no second visit.
            beaten = {e.value("trainer") for e in effects if e.kind == "trainerbattle"}
            done: set[Wanted] = set()
            for index, effect in enumerate(effects):
                if not _brings(effect, wanted) or any(
                    _undoes(later, effect) for later in effects[index + 1:]
                ):
                    continue
                path = effect.guards
                needs = tuple(dict.fromkeys((*source.needs, *(
                    g for g in path if _lasting(g)
                    and not (g.kind == "trainer" and g.value is True and g.subject in beaten)
                ))))  # fmt: skip
                if needs in done:
                    continue
                done.add(needs)
                gives = tuple(dict.fromkeys(
                    other.value("item") for other in effects
                    if other.kind == "additem" and isinstance(other.value("item"), int)
                    and {g for g in other.guards if _lasting(g)} <= set(path)
                ))  # fmt: skip
                fights = effect.kind == "trainerbattle" or any(g.kind == "trainer" for g in path)
                yield Deed(source, effect, needs, gives, fights)

    # -- what to do first --------------------------------------------------------------------------

    def first(
        self, wanted: Iterable[Wanted], facts: CapabilityState, near: MapKey | None = None,
        without: frozenset[Source] = frozenset(), tried: Tried = MappingProxyType({}),
    ) -> list[Deed] | None:  # fmt: skip
        """The shortest chain of things to do, the next one first; ``None`` when nobody knows.

        ``without`` are the scripts out of reach, for example behind the very gate in question.
        ``tried`` orders the things looked at so far: which of several alike is the right one
        only the game knows, so the one that was not looked at for longest comes next.
        """
        wanted = [*wanted]
        for length in range(1, LONGEST + 1):
            chains = [chain for goal in wanted for chain in self._chains(
                goal, facts, length, frozenset(), without)]  # fmt: skip
            if chains:
                def order(chain: list[Deed]) -> tuple[int, int]:
                    source = chain[0].source
                    return self._far(near, chain[0]), tried.get((source.map_key, source.at), 0)

                best = min(chains, key=order)
                alike = {chain[0].source for chain in chains
                         if chain[0].source.map_key == best[0].source.map_key
                         and chain[0].source.kind == best[0].source.kind == "thing"}  # fmt: skip
                return [replace(best[0], alike=max(1, len(alike))), *best[1:]]
        return None

    def _far(self, near: MapKey | None, deed: Deed) -> int:
        way = self.graph.map_route(near, deed.source.map_key) if near is not None else ()
        return len(way) if way else 10_000

    def _chains(
        self, goal: Wanted, facts: CapabilityState, length: int, asked: frozenset[Guard],
        without: frozenset[Source], on: MapKey | None = None,
    ) -> list[list[Deed]]:  # fmt: skip
        """Every chain of at most ``length`` deeds, in the order they have to be done."""
        missing = [guard for guard in goal if self.holds(guard, facts) is False]
        if not missing:
            return [[]] if asked else []
        if len(missing) > length or any(guard in asked for guard in missing):
            return []
        guard, rest = missing[0], tuple(missing[1:])
        chains = []
        for deed in self.deeds(guard):
            there = deed.source.map_key
            passing = guard.kind == "flag" and guard.subject < FIRST_STORY_FLAG
            if deed.source in without or (passing and there != on):
                continue
            now = asked | {guard}
            for before in self._chains(deed.needs, facts, length - 1, now, without, there):
                for after in self._chains(rest, facts, length - 1 - len(before), now, without, on):
                    # One visit does everything a script does under the same conditions.
                    visits = {(one.source, one.needs): one for one in (*before, deed, *after)}
                    chains.append([*visits.values()])
        return chains[:16]

    def hiding_places(self, key: MapKey, flag: int) -> list[Tile]:
        """The things on a map of which one sets the flag, and only the game knows which: the
        script compares with a number the game drew (a switch under one of the gym's bins)."""
        return list(dict.fromkeys(
            deed.source.at for deed in self.deeds(Guard("flag", flag, "eq", True))
            if deed.source.map_key == key and deed.source.kind == "thing"
            and any(guard.kind == "var" and FIRST_SCRIPT_VAR <= guard.subject < ANSWER_VAR
                    for guard in deed.effect.guards)))  # fmt: skip

    def opens(
        self, edge: NavigationEdge, facts: CapabilityState, near: MapKey | None = None,
        without: frozenset[Source] = frozenset(), tried: Tried = MappingProxyType({}),
    ) -> list[Deed] | None:  # fmt: skip
        """What to do so that this step of a route becomes possible."""
        goals: list[Wanted] = []
        for requirement in edge.requirements:
            if requirement.met:
                continue
            key = requirement.key
            if key.startswith("person:"):
                group, number, local_id = map(int, key.split(":")[1:])
                people = self.standing((group, number), facts).values()
                person = next((p for p in people if p.local_id == local_id), None)
                if person is not None:
                    goals += self._leaves_when(person, facts)
            elif key in FIELD_MOVES:
                machine, badge = FIELD_MOVES[key]
                goals.append((Guard("item", machine, "ge", 1),
                              Guard("badge", FIRST_BADGE + badge - 1, "eq", True)))
            elif key == "poke_flute":
                goals.append((Guard("item", ITEM_POKE_FLUTE, "ge", 1),))
            elif (needed := _guards(key)) is not None:
                goals.append(needed)
        return self.first(goals, facts, near, without, tried) if goals else None

    def appears(self, target: Any, facts: CapabilityState) -> list[Deed] | None:
        """What to do so that the person or thing an objective names is there; ``None`` if it is."""
        state = self.graph.maps.get(target.map_key)
        who = state.object_by_local_id(target.npc) if state and target.npc is not None else None
        if who is None or not who.hidden_flag_id:
            return None
        there = Guard("flag", who.hidden_flag_id, "eq", False)
        if self.holds(there, facts) is not False:
            return None
        return self.first([(there,)], facts, target.map_key)

    def errand(self, deed: Deed, resolved: Any) -> Any:
        """The objective ``resolved`` with the place of this deed as its destination."""
        source, state = deed.source, self.graph.maps[deed.source.map_key]
        at = source.at if source.kind == "tile" else None
        if source.kind == "thing":  # one stands in front of it
            x, y = source.at
            at = next(((x + dx, y + dy) for dx, dy in ((0, 1), (0, -1), (-1, 0), (1, 0))
                       if 0 <= x + dx < state.layout.width and 0 <= y + dy < state.layout.height
                       and not state.collision(x + dx, y + dy)), None)  # fmt: skip
        there = ResolvedTarget(
            *source.map_key, state.identity.name, npc=source.local_id,
            x=at and at[0], y=at and at[1])  # fmt: skip
        return replace(
            resolved, objective=resolved.objective.model_copy(update={"kind": "reach"}),
            target=there, navigation_target=None, navigation_reason=None,
            navigation_map_keys=frozenset(),
        )  # fmt: skip

    # -- in words ----------------------------------------------------------------------------------

    def say(self, deed: Deed) -> str:
        source = deed.source
        place = map_label(map_name(*source.map_key) or "")
        names = self.graph._item_names
        gives = [title(names[item].upper()) for item in deed.gives if item in names]
        gift = f" (gives {', '.join(gives)})" if gives else ""
        if source.kind == "arrival":
            return f"go to {place}{gift}"
        if source.kind != "person":
            verb = "look at the spot" if source.kind == "thing" else "walk to"
            others = f" (one of {deed.alike} to try)" if deed.alike > 1 else ""
            return "{} {},{} in {}{}{}".format(verb, *source.at, place, gift, others)
        person = self.graph.maps[source.map_key].object_by_local_id(source.local_id)
        if person.role == "item_ball":
            return f"pick up {', '.join(gives) or 'the item'} in {place}"
        who = looks.look(person.graphics_id) or "the person"
        return f"{'beat' if deed.fights else 'talk to'} {who} in {place}{gift}"


def _lasting(guard: Guard) -> bool:
    return guard.kind in ("flag", "badge", "trainer", "item") or (
        guard.kind == "var" and FIRST_STORY_VAR <= guard.subject < FIRST_SCRIPT_VAR
    )


def _guards(key: str) -> Wanted | None:
    """A requirement of the navigation graph as conditions."""
    found = []
    for part in key.split("&"):
        kind, *rest = part.split(":")
        if kind not in ("flag", "item", "var"):
            return None  # a choice of the player, a state of the avatar
        numbers = [int(text, 0) if text not in _COMPARE else text for text in rest]
        if kind == "flag" and len(numbers) == 1:
            found.append(Guard("flag", numbers[0], "eq", True))
        elif kind == "item" and len(numbers) == 1:
            found.append(Guard("item", numbers[0], "ge", 1))
        elif kind == "var" and len(numbers) in (2, 3):
            operator = numbers[1] if len(numbers) == 3 else "eq"
            found.append(Guard("var", numbers[0], str(operator), numbers[-1]))
        else:
            return None
    return tuple(found)


#: A search counts the closed gates of a way. One that nobody knows how to open weighs as much as
#: this many that can be opened, so it is only taken where there is no other way at all.
HOPELESS = 8


class PeopledGraph:
    """The navigation graph with the people who stand on it.

    A tile with a standing person can be crossed only once that person has left, so it is a gate
    like a tree or a locked door. The graph alone knows people on the screen as walls and nobody
    beyond it.
    """

    def __init__(self, graph: Any, story: Story) -> None:
        self._graph, self.story = graph, story
        self._facts: dict[int, tuple[CapabilityState, dict[Any, Any], dict[Any, Any]]] = {}
        self._live: tuple[Any, Any] = None, None
        #: requirements found to be out of reach: what brings them lies behind them
        self.hopeless: frozenset[str] = frozenset()
        #: field moves that only have to be taught: they close nothing
        self.teachable: frozenset[str] = frozenset()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._graph, name)

    def _without_people(self, live: Any) -> Any:
        """The live map without the standing people: they are gates here, not walls."""
        if live is None:
            return None
        if self._live[0] is not live:
            stay = tuple(obj for obj in live.objects if is_mobile(obj)
                         or obj.role not in ("npc", "trainer")
                         or obj.live is None or obj.live.invisible)  # fmt: skip
            self._live = live, live.model_copy(update={"objects": stay})
        return self._live[1]

    def _closed(self, key: MapKey, facts: CapabilityState, live: Any) -> dict[Tile, Any]:
        known = self._facts[id(facts)][1]
        here = live is not None and (live.identity.group, live.identity.number) == key
        name = (key, id(live)) if here else key
        if name not in known:
            known[name] = self.story.closed(key, facts, live if here else None), live
        return known[name][0]

    def search_edges(
        self, node: NavigationNode, capabilities: CapabilityState, *, live: Any,
        include_unmet: bool,
    ) -> tuple[tuple[NavigationEdge, ...], int, tuple[Any, ...]]:  # fmt: skip
        edges, split, flights = self._graph.search_edges(
            node, capabilities, live=self._without_people(live), include_unmet=include_unmet
        )
        if id(capabilities) not in self._facts:
            if len(self._facts) >= 64:
                self._facts.clear()
            self._facts[id(capabilities)] = capabilities, {}, {}
        # The planner knows a tuple of edges by its identity, so an unchanged one stays the same.
        gated = self._facts[id(capabilities)][2]
        name = id(edges) * 2 + include_unmet, self.hopeless, self.teachable
        known = gated.get(name)
        if known is None:
            known = gated[name] = (
                edges, *self._gate(edges, split, capabilities, live, include_unmet))  # fmt: skip
        return known[1], known[2], flights

    def _gate(
        self, edges: tuple[NavigationEdge, ...], split: int, facts: CapabilityState, live: Any,
        include_unmet: bool,
    ) -> tuple[tuple[NavigationEdge, ...], int]:  # fmt: skip
        out, changed, before = [], False, split
        for index, edge in enumerate(edges):
            if self.teachable and any(
                    need.key in self.teachable and not need.met for need in edge.requirements):
                changed = True
                edge = replace(edge, requirements=tuple(
                    replace(need, met=True) if need.key in self.teachable else need
                    for need in edge.requirements))  # fmt: skip
            end = edge.destination
            closed = self._closed(end.map_key, facts, live).get((end.x, end.y))
            if closed is None or not closed.stops(edge):
                dark = next((need for need in edge.requirements if not need.met and (
                    need.key.startswith("unknown:") or need.key in self.hopeless)), None)
                if include_unmet and dark is not None:
                    changed = True
                    edge = replace(edge, requirements=edge.requirements + (dark,) * HOPELESS)
                out.append(edge)
                continue
            changed = True
            if include_unmet:
                gate = NavigationRequirement(closed.key, closed.label, False, "state")
                ends = closed.key not in self.hopeless and (
                    not isinstance(closed, Person) or any(self.story._leaves_when(closed, facts)))
                gates = (gate,) * (1 if ends else HOPELESS)
                out.append(replace(edge, requirements=gates + edge.requirements))
            elif index < split:
                before -= 1
        return (tuple(out), before) if changed else (edges, split)

    def edges_from(
        self, node: NavigationNode, capabilities: CapabilityState = CapabilityState(), *,
        live: Any = None, include_unmet: bool = False,
    ) -> tuple[NavigationEdge, ...]:  # fmt: skip
        edges, split, flights = self.search_edges(
            node, capabilities, live=live, include_unmet=include_unmet
        )
        if not flights:
            return edges
        flown = self._graph._fly_edges(node, self.state(node.map_key, live), capabilities)
        return edges[:split] + flown + edges[split:]


class PeopledPlanner(NavigationPlanner):
    _now: tuple[CapabilityState, Any] = CapabilityState(), None

    def _search_edges(self) -> Callable[..., tuple]:
        return self.graph.search_edges

    def _expand(self, start: Any, target: Any, capabilities: Any, *, live: Any, **rest: Any) -> Any:
        self._now = capabilities, live
        return super()._expand(start, target, capabilities, live=live, **rest)

    def _matcher(self, target: Any) -> Callable[[NavigationNode], bool]:
        """Next to the person where they stand now, not where the map puts them at first."""
        facts, live = self._now
        here = live is not None and (live.identity.group, live.identity.number) == target.map_key
        tile = target.x is not None and target.y is not None
        people = () if target.local_id is None and not tile else self.graph.story.standing(
            target.map_key, facts, live if here else None).values()  # fmt: skip
        if target.local_id is not None:
            person = next((one for one in people if one.local_id == target.local_id), None)
        elif tile:
            # A tile with a standing person on it is a gate the available search never
            # crosses, so a reach target on that tile can never match and the search
            # runs the whole budget out. Aim next to them, as for a local_id target.
            person = next((one for one in people if (one.x, one.y) == (target.x, target.y)), None)
        else:
            person = None
        if person is None:
            return super()._matcher(target)
        beside = self._beside(live if here else self.graph.maps[target.map_key], person)
        return lambda node: node.map_key == target.map_key and (node.x, node.y) in beside
