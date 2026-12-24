"""Where an objective ends: at the nurse, at the clerk who sells the thing, in the right grass.

An objective names what is wanted, not always who gives it. This turns "heal", "shop" and "collect"
into the person or the maps to go to; the route search and the options do the rest.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from functools import cached_property
from typing import Any

from pokegent.games.gen3.firered.maps import map_constants as K
from pokegent.games.gen3.firered.maps import map_names
from pokegent.games.gen3.firered.maps.world import _commands
from pokegent.goals.directory import nearest
from pokegent.goals.models import readable_map
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget

MapKey = tuple[int, int]
SPECIAL_HEAL_PARTY = 0
#: the link counters of a Pokémon Center run the same special after a battle, not on request
_LINK_COUNTERS = frozenset({65, 66})
_GONE = frozenset({"used", "locked"})


@dataclass(frozen=True)
class Service:
    map_key: MapKey
    local_id: int
    heals: bool
    sells: frozenset[int]


def _place(key: MapKey) -> str:
    """The house, tower or town a map belongs to: its name without the floor or the room."""
    return (map_names.map_name(*key) or str(key)).split("_")[0]


def places(keys: Iterable[MapKey], limit: int = 6) -> str:
    names = [readable_map(map_names.map_name(*key) or str(key)) for key in sorted(keys)]
    return ", ".join(names[:limit]) + (" and others" if len(names) > limit else "")


class Errands:
    def __init__(self, world: Any) -> None:
        self.world = world

    @cached_property
    def services(self) -> tuple[Service, ...]:
        """Everybody in the game who heals or sells, read once from the scripts."""
        found = []
        for group, size in enumerate(map_names.group_sizes()):
            for number in range(size):
                state = self._static((group, number))
                for obj in state.objects if state is not None else ():
                    if obj.script_ptr is None:
                        continue
                    commands = _commands(self.world.rom, obj.script_ptr)
                    sells = frozenset(i for row in self.world._mart_lists(commands) for i in row)
                    heals = obj.graphics_id == K.OBJ_EVENT_GFX_NURSE or (
                        obj.graphics_id not in _LINK_COUNTERS
                        and any(cmd.name == "special" and cmd.u16(0) == SPECIAL_HEAL_PARTY
                                for cmd in commands))  # fmt: skip
                    if heals or sells:
                        found.append(Service((group, number), obj.local_id, heals, sells))
        return tuple(found)

    def _static(self, key: MapKey) -> Any:
        result = self.world.map_reader.read_static(*key)
        return result.state if result.usable else None

    def resolve(self, snapshot: Any, resolved: ResolvedObjective) -> ResolvedObjective:
        """``resolved`` with the person to go to on this map, or the maps which have one."""
        kind, target = resolved.objective.kind, resolved.target
        if kind == "heal":
            return self._serve(snapshot, resolved, [s for s in self.services if s.heals], "")
        if kind == "shop":
            return self._serve(snapshot, resolved,
                               [s for s in self.services if target.item in s.sells],
                               f"No shop sells {resolved.objective.target.item}.")  # fmt: skip
        holders = [(source.map_key, source.object_id)
                   for source in self.world.collect_sources(snapshot, target.item)
                   if source.status not in _GONE
                   ] if kind == "collect" and target.item is not None else []  # fmt: skip
        if target.map_key is not None and target.npc is None and target.x is None:
            # "The key in the mansion" names the house and not the floor: go where it lies.
            house = _place(target.map_key)
            floors = [row for row in holders if _place(row[0]) == house]
            if floors and all(key != target.map_key for key, _ in floors):
                (group, number), who = nearest(self._static, target.map_key, floors)[0]
                name = map_names.map_name(group, number)
                return replace(
                    resolved, navigation_reason=None, navigation_map_keys=frozenset(),
                    target=replace(target, group=group, number=number, map_name=name),
                    navigation_target=ResolvedTarget(group, number, name, npc=who))  # fmt: skip
        if resolved.navigation_reason is None or resolved.navigation_target is not None:
            return resolved
        if kind == "collect" and target.item is not None:
            if holders:
                return self._toward(snapshot, resolved, holders)
            name = resolved.objective.target.item
            return self._serve(snapshot, resolved,
                               [s for s in self.services if target.item in s.sells],
                               f"Nobody is known to give or sell {name}.")  # fmt: skip
        if kind in ("collect", "dex") and target.species is not None:
            return replace(resolved, navigation_reason=self._habitat(resolved))
        return resolved

    def _toward(
        self, snapshot: Any, resolved: ResolvedObjective, holders: list[tuple[MapKey, int]]
    ) -> ResolvedObjective:
        """To the one in the named place, or on this map, else to the nearest."""
        if resolved.target.map_key is not None:
            holders = nearest(self._static, resolved.target.map_key, holders)
        ident = snapshot.map.identity
        here = next((who for key, who in holders if key == (ident.group, ident.number)), None)
        if here is None:
            return replace(resolved, navigation_target=None, navigation_reason=None,
                           navigation_map_keys=frozenset(key for key, _ in holders))  # fmt: skip
        person = ResolvedTarget(ident.group, ident.number, ident.name, npc=here)
        return replace(resolved, navigation_target=person, navigation_reason=None)

    def _serve(
        self, snapshot: Any, resolved: ResolvedObjective, services: list[Service], nobody: str
    ) -> ResolvedObjective:
        if not services:
            return replace(resolved, navigation_target=None, navigation_reason=nobody)
        return self._toward(snapshot, resolved, [(s.map_key, s.local_id) for s in services])

    def _habitat(self, resolved: ResolvedObjective) -> str:
        target = resolved.target
        number, name = target.species, target.what or f"species {target.species}"
        internal = number if number <= 151 else self.world.tables.species_for_dex(number)
        maps = [key for key, _ in self.world.wild_encounter_sources(internal)]
        here = f" in {readable_map(target.map_name)}" if target.map_name else ""
        if not maps:
            return f"{name} does not live in the wild; it is evolved, given or traded."
        return f"{name} does not live{here}. It lives in: {places(maps)}."
