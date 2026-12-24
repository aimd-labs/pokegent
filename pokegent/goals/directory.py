"""``RomMapDirectory``: the deep checks of objective validation, from the ROM alone.

Implements :class:`~pokegent.goals.validate.MapDirectory` with static map reads (no emulator,
no RAM). A target person is checked against the object events of that map (templates), a warp index
against the map's warp table, coordinates against the layout size.
"""

from __future__ import annotations

import re
import struct
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import cached_property
from types import SimpleNamespace
from typing import Any

from pokegent.games.gen3.firered.events import resolve_event
from pokegent.games.gen3.firered.maps import looks, map_names
from pokegent.games.gen3.firered.maps.map_data import MapReader, RomMapCache
from pokegent.games.gen3.firered.maps.world import WorldAdapter, _commands, own_battle_flag
from pokegent.games.gen3.firered.reader.battle_reader import decode_battle_string
from pokegent.games.gen3.firered.reader.memory_port import SnapshotMemoryReader
from pokegent.games.gen3.firered.rom.rom_tables import GameTables
from pokegent.games.gen3.firered.rom.script_scan import text_pointers
from pokegent.games.gen3.firered.rom.trainer import TrainerTable
from pokegent.goals import names
from pokegent.goals.models import EventProof
from pokegent.goals.shop_stock import ShopStockFacts, StockCoverage, stock_from_sources
from pokegent.goals.validate import MapFacts

_SPEAKER = re.compile(r"([A-Z][A-Z0-9é.' ]{1,14}): ")


class RomTablesUnavailable(RuntimeError):
    """The ROM exists, but its static tables could not be read."""


def title(name: str) -> str:
    """``POKé BALL`` -> ``Poké Ball``; ``TM01`` and ``HP UP`` stay as they are."""
    return " ".join(
        word if len(word) <= 2 or "." in word[:-1] or any(ch.isdigit() for ch in word)
        else word.capitalize()
        for word in name.split()
    )


@dataclass(frozen=True)
class Person:
    """Somebody (or something) on a map, by every name one could call it."""

    look: str
    names: tuple[str, ...] = ()
    #: every battle its script can start (a rival has one per starter)
    trainer_ids: tuple[int, ...] = ()
    #: of a Pokémon that stands on the map: the flag that takes it away after its battle
    gone_flag: int | None = None
    #: the flag its script itself keeps for "beaten" (the Elite Four), instead of the trainers'
    beaten_flag: int | None = None


Place = tuple[tuple[int, int], int]


def nearest(
    state_of: Callable[[tuple[int, int]], Any], start: tuple[int, int], holders: list[Place]
) -> list[Place]:
    """The (map, who) rows of the map nearest to ``start``, by doors and borders.

    A place means everything behind its doors, so all of that comes before the next open map.
    """
    maps = {key for key, _ in holders}
    inside, outside, known = deque([start]), deque(), {start}
    while inside or outside:
        at = inside.popleft() if inside else outside.popleft()
        if at in maps:
            return [row for row in holders if row[0] == at]
        if (state := state_of(at)) is None:
            continue
        ways = [(w.dest_group, w.dest_number) for w in state.warps if not w.dynamic]
        ways += [(c.dest_group, c.dest_number) for c in state.connections]
        for way in dict.fromkeys(ways):
            if way not in known:
                known.add(way)
                there = state_of(way)
                (outside if there is not None and there.connections else inside).append(way)
    return holders


class RomMapDirectory:
    def __init__(self, rom: bytes, profile) -> None:
        port = SnapshotMemoryReader(
            {0x0800_0000: rom, 0x0300_0000: bytes(0x8000), 0x0200_0000: bytes(0x4_0000)}
        )
        self._reader = MapReader(port, profile, cache=RomMapCache())
        self._rom = rom
        self._profile = profile
        try:
            self._tables = GameTables.from_port(
                SnapshotMemoryReader({0x0800_0000: self._rom}), self._profile
            )
            self._tables_error: Exception | None = None
        except Exception as exc:
            self._tables = None
            self._tables_error = exc
        self._facts: dict[tuple[int, int], MapFacts | None] = {}
        self._shop_stock: dict[tuple[int, int], ShopStockFacts] = {}
        self._leaders: dict[int, tuple[tuple[int, int], int] | None] | None = None
        self._people: dict[tuple[int, int], dict[int, Person]] = {}
        #: the running game, bound by the store: who is there now, and what is near
        self.live: Callable[[], Any] | None = None

    @property
    def tables(self) -> GameTables:
        if self._tables is None:
            raise RomTablesUnavailable(str(self._tables_error)) from self._tables_error
        return self._tables

    @cached_property
    def item_names(self) -> dict[int, str]:
        return {item.item_id: title(item.name) for item in self.tables.items
                if item.item_id > 0 and names.fold(item.name)}  # fmt: skip

    @cached_property
    def species_names(self) -> dict[int, str]:
        """By national number, which is what an objective counts in."""
        out = {}
        for number in range(1, 387):
            species = self.tables.species_for_dex(number)
            if species is not None:
                out[number] = title(self.tables.species(species).name)
        return out

    @cached_property
    def machines(self) -> dict[str, int]:
        """The TM or HM that teaches a move, by the name of the move."""
        return {names.fold(self.tables.move_name(move)): item for item in reversed(self.item_names)
                if (move := self.tables.tmhm_move(item)) is not None}  # fmt: skip

    def resolve_item(self, name: str) -> int | None:
        index = {names.fold(text): key for key, text in reversed(self.item_names.items())}
        machine = re.match(r"(?:item)?([th]m\d\d)", names.fold(name))  # ITEM_TM39_ROCK_TOMB
        if machine:
            return index.get(machine[1])
        return self.machines.get(names.fold(name)) or names.lookup(name, index, "item")

    def resolve_species(self, name: str) -> int | None:
        index = {names.fold(text): key for key, text in self.species_names.items()}
        return names.lookup(name, index, "species")

    def people(self, group: int, number: int) -> dict[int, Person]:
        """Everybody with a script on that map, by local id."""
        key = (group, number)
        if key not in self._people:
            result = self._world.map_reader.read_static(group, number)
            self._people[key] = {} if not result.usable or result.state is None else {
                npc.local_id: self._person(npc, result.state.object_by_local_id(npc.local_id))
                for npc in self._world._npcs(SimpleNamespace(flags=None, party=()), result.state)
            }
        return self._people[key]

    def _person(self, npc, template) -> Person:
        look = looks.look(template.graphics_id) or "a person"
        called = [look, npc.role.replace("_", " ")]
        script = _commands(self._rom, template.script_ptr)
        if (speaker := self._speaker(script)) is not None:
            called.append(speaker)
        if npc.trainer_id is not None:
            _, kind, name = self._trainers.metadata(npc.trainer_id)
            called += [text for text in (name, f"{kind} {name}".strip()) if text]
            if name:  # the rival's is in the save; there the look says who it is
                look = f"{title(kind)} {title(name)}"
        battles = [cmd.u16(1) for cmd in script
                   if cmd.name == "trainerbattle" and len(cmd.operands) >= 3]
        if npc.trainer_id is not None:
            battles.append(npc.trainer_id)
        wild = look.startswith("the Pokémon ") or look == looks.SNORLAX
        return Person(look, tuple(called), tuple(dict.fromkeys(battles)),
                      template.hidden_flag_id or None if wild else None,
                      own_battle_flag(script))  # fmt: skip

    def _speaker(self, script: Iterable[Any]) -> str | None:
        """The name in front of what somebody says ("WARDEN: Hif fuff!"), when it is only one."""
        texts = (decode_battle_string(self._rom[at : at + 24]) for at in text_pointers([*script]))
        found = {match[1] for text in texts if (match := _SPEAKER.match(text))}
        return found.pop() if len(found) == 1 else None

    def called(self, name: str) -> str:
        """The rival by the name this player gave them; every other name as it is."""
        seen = self.live() if self.live is not None else None
        player = getattr(seen, "player", None)
        rival = getattr(player, "rival", "")
        same = (rival and names.fold(name) == names.fold(rival)
                or name.strip().lower().startswith("rival "))  # as the battle announces them
        return "your rival" if same else name

    def find_person(
        self, name: str, near: tuple[int, int] | None = None
    ) -> list[Place]:
        """Every (map, local id) somebody of that name stands at.

        Of several maps the nearest to ``near``, or to the player while the game runs; and while
        it runs, only who is there now.
        """
        found = []
        for group, size in enumerate(map_names.group_sizes()):
            for number in range(size):
                people = self.people(group, number)
                found += [((group, number), who) for who in names.matching(name, people)]
        seen = self.live() if self.live is not None and len(found) > 1 else None
        if seen is not None and seen.usable:
            flags = seen.flags.set_ids if seen.flags is not None else ()
            found = [row for row in found if self._hidden_by(*row) not in flags] or found
            if near is None and seen.player is not None:
                near = seen.player.map_group, seen.player.map_num
        return found if near is None else nearest(self._static, near, found)

    def _static(self, key: tuple[int, int]) -> Any:
        result = self._reader.read_static(*key)
        return result.state if result.usable else None

    def _hidden_by(self, at: tuple[int, int], who: int) -> int | None:
        return self._static(at).object_by_local_id(who).hidden_flag_id or None

    @cached_property
    def person_names(self) -> list[str]:
        found: dict[str, str] = {}
        for name in (
            name for group, size in enumerate(map_names.group_sizes())
            for number in range(size) for person in self.people(group, number).values()
            for name in (person.look, *map(title, person.names))
        ):
            found.setdefault(names.fold(name), name)
        return list(found.values())

    def describe(self, group: int, number: int) -> MapFacts | None:
        key = (group, number)
        if key not in self._facts:
            result = self._reader.read_static(group, number)
            state = result.state if result.usable else None
            self._facts[key] = (
                None
                if state is None
                else MapFacts(
                    width=state.layout.width,
                    height=state.layout.height,
                    warp_count=len(state.warps),
                    npc_ids=frozenset(
                        o.local_id for o in state.objects if o.script_ptr is not None
                    ),
                    trainer_ids=frozenset(
                        o.local_id for o in state.objects if o.trainer_type in (1, 2)
                    ),
                )
            )
        return self._facts[key]

    def shop_stock(self, group: int, number: int) -> ShopStockFacts:
        """ROM-only merchant evidence for one map; cached per directory instance."""
        key = (group, number)
        if key not in self._shop_stock:
            self._shop_stock[key] = self._read_shop_stock(group, number)
        return self._shop_stock[key]

    def _read_shop_stock(self, group: int, number: int) -> ShopStockFacts:
        identity = (self._profile.profile_id, self._profile.rom.sha1)
        result = self._reader.read_static(group, number)
        if not result.usable or result.state is None:
            reason = result.errors[0].code if result.errors else "map_unreadable"
            return ShopStockFacts(
                (group, number), identity[0], identity[1], StockCoverage.UNKNOWN, reasons=(reason,)
            )
        header = self._reader.rom_header_address(group, number)
        if header is None:
            return ShopStockFacts(
                (group, number), identity[0], identity[1], StockCoverage.UNKNOWN,
                reasons=("map_header_unavailable",),
            )
        offset = header - 0x0800_0000 + self._profile.field("MapHeader", "mapScripts").offset
        if not 0 <= offset <= len(self._rom) - 4:
            return ShopStockFacts(
                (group, number), identity[0], identity[1], StockCoverage.UNKNOWN,
                reasons=("map_scripts_unreadable",),
            )
        scripts_ptr = struct.unpack_from("<I", self._rom, offset)[0]
        state = result.state
        return stock_from_sources(
            self._rom,
            self._profile,
            objects=state.objects,
            coord_events=state.coord_events,
            bg_events=state.bg_events,
            scripts_ptr=scripts_ptr,
            tables=self._tables,
            map_key=(group, number),
        )

    def resolve_event(self, event: str) -> tuple[EventProof, ...] | None:
        """The game adapter's verified saved-state predicates for one event id."""
        return resolve_event(event)

    @cached_property
    def _world(self) -> WorldAdapter:
        return WorldAdapter(self._rom, self._profile, tables=self._tables)

    @cached_property
    def _trainers(self) -> TrainerTable:
        return TrainerTable(self._rom, self._profile)

    def leader_for_badge(self, badge: int) -> tuple[tuple[int, int], int] | None:
        """Find the NPC whose ROM script sets this badge's flag."""
        if self._leaders is None:
            world = self._world
            empty = SimpleNamespace(flags=None, party=())
            leaders: dict[int, tuple[tuple[int, int], int] | None] = {}
            for group, size in enumerate(map_names.group_sizes()):
                for number in range(size):
                    result = world.map_reader.read_static(group, number)
                    if not result.usable or result.state is None:
                        continue
                    for npc in world._npcs(empty, result.state):
                        if npc.trainer_kind == "gym_leader" and npc.leader_badge is not None:
                            leaders.setdefault(npc.leader_badge, ((group, number), npc.local_id))
            self._leaders = leaders
        return self._leaders.get(badge)
