"""Validation and name resolution of objectives: every rejection is a typed, machine-readable
reason.

agent may hallucinate a map, a person or a probe (spec 9.3 "agent hallucinated target"); the game
answers with a list of :class:`Reason` and does not move. Resolution maps agent's names to ids with
the pret map-name table; an optional :class:`MapDirectory` adds the deep checks (the warp index and
the person exist on that map).

Reason codes (stable): ``schema_invalid``, ``unknown_map``, ``missing_target``,
``unreachable_target_type``, ``unknown_warp``, ``unknown_npc``, ``out_of_bounds``, ``bad_probe``,
``bad_event``, ``expired``, ``stale_revision``, ``unreadable_file``, ``file_too_large``,
``shop_method_unavailable``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from typing import Any, Protocol

from pydantic import ValidationError

from pokegent.games.gen3.firered.maps import map_names
from pokegent.games.gen3.firered.rom import constants as C
from pokegent.games.gen3.firered.rom.rom_cache import RomDataError
from pokegent.goals import names
from pokegent.goals.models import (
    AnyOfProbe,
    BadgeProbe,
    DexCountProbe,
    DexOwnedProbe,
    EventProbe,
    EventProof,
    FlagProbe,
    GameClear,
    ItemProbe,
    MapArrival,
    MoneyAtLeastProbe,
    MonLevel,
    Objective,
    PartyHealthy,
    PartyKnowsMove,
    PartyLevel,
    PartySpecies,
    Target,
    TrainerDefeated,
    VarProbe,
    readable_map,
)
from pokegent.goals.shop_admission import ShopObservation, absent_from_possible_stock

#: pret ``TRAINER_FLAGS_START``: the flag of trainer ``n`` is ``0x500 + n`` (decompile value; the
#: flag array itself is verified by the reader, this offset is not verified on this ROM)
TRAINER_FLAGS_START = 0x500

#: stable id words that claim a story event outcome (#674). An id is a semantic label, unlike
#: free-text rationale; only id tokens are checked so genuinely ordinary travel prose is accepted.
_EVENT_ID_WORDS = frozenset(
    {"beat", "clear", "cleared", "defeat", "defeated", "done", "rescue", "rescued", "scene"}
)
_EVENT_ID_TOKEN_RE = re.compile(r"[a-z0-9]+")
#: rationale wording that asserts game state was verified (#674).
_VERIFIED_CLAIM_RE = re.compile(r"\bverif\w*", re.IGNORECASE)
#: resolved kinds that read saved game state (not mere position) and can prove a claim.
_STATE_PROOF_KINDS = frozenset(
    {"flag", "var", "var_at_least", "badge", "trainer_defeated"}
)


@dataclass(frozen=True)
class Reason:
    code: str
    field: str = ""
    detail: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "field": self.field, "detail": self.detail}


@dataclass(frozen=True)
class MapFacts:
    """What the deep check needs to know about one map (from the ROM, see ``RomMapDirectory``)."""

    width: int
    height: int
    warp_count: int
    #: local ids of the objects that have a script (the persons one can talk to or fight)
    npc_ids: frozenset[int]
    #: local ids of "trainer type" objects (sight-line trainers); gym leaders and the Elite Four are
    #: NOT among them: their scripts start the battle after a dialog
    trainer_ids: frozenset[int] = frozenset()


class MapDirectory(Protocol):
    def describe(self, group: int, number: int) -> MapFacts | None: ...

    def resolve_item(self, name: str) -> int | None: ...

    def leader_for_badge(self, badge: int) -> tuple[tuple[int, int], int] | None: ...

    def resolve_event(self, event: str) -> tuple[EventProof, ...] | None: ...

    # Optional, read with ``getattr``: item_names, species_names, resolve_species, people and
    # find_person (see ``RomMapDirectory``). Without them only ids and exact names are known.


@dataclass(frozen=True)
class ResolvedTarget:
    group: int | None = None
    number: int | None = None
    map_name: str | None = None
    warp: int | None = None
    x: int | None = None
    y: int | None = None
    npc: int | None = None
    item: int | None = None
    quantity: int | None = None
    until: int | None = None
    species: int | None = None
    count: int | None = None
    level: int | None = None
    #: the person, species or item as a player calls it
    what: str | None = None

    @property
    def map_key(self) -> tuple[int, int] | None:
        if self.group is None or self.number is None:
            return None
        return (self.group, self.number)


@dataclass(frozen=True)
class ResolvedObjective:
    """The objective with every name turned into ids, and the probes the tracker evaluates."""

    objective: Objective
    target: ResolvedTarget
    probes: tuple[ResolvedProbe, ...]
    #: ROM-derived navigation destination for a reach objective with a badge probe.
    navigation_target: ResolvedTarget | None = None
    navigation_reason: str | None = None
    #: ROM-derived maps where a wild target can be encountered.
    navigation_map_keys: frozenset[tuple[int, int]] = frozenset()
    navigation_map_methods: tuple[tuple[tuple[int, int], frozenset[str]], ...] = ()


@dataclass(frozen=True)
class ResolvedProbe:
    kind: str
    flag: int | None = None
    expected: bool = True
    var: int | None = None
    value: int | None = None
    map_key: tuple[int, int] | None = None
    min_fraction: float = 1.0
    min_level: int | None = None
    personality: int | None = None
    slot: int | None = None
    move_id: int | None = None
    item: int | None = None
    min_quantity: int = 1
    amount: int | None = None
    species: int | None = None
    min_count: int | None = None
    x: int | None = None
    y: int | None = None
    npc: int | None = None
    children: tuple[ResolvedProbe, ...] = ()
    derived: bool = False  # added from the target, not written by agent
    #: event id when this probe is a typed event predicate
    event: str | None = None

    def label(self) -> str:
        if self.kind == "event":
            proof = self.children[0].label() if self.children else "missing proof"
            return f"event {self.event} when {proof}"
        if self.kind == "any_of":
            return "any of (" + "; ".join(child.label() for child in self.children) + ")"
        if self.kind == "at_tile":
            return f"standing on ({self.x}, {self.y}) of map {self.map_key}"
        if self.kind == "talked":
            return f"talked to person {self.npc} of map {self.map_key}"
        if self.kind == "fought":
            return f"won against person {self.npc} of map {self.map_key}"
        if self.kind == "map_arrival":
            return f"arrived in map {self.map_key}"
        if self.flag is not None:
            return f"flag 0x{self.flag:X} {'set' if self.expected else 'clear'}"
        if self.var is not None:
            op = ">=" if self.kind == "var_at_least" else "=="
            return f"var 0x{self.var:X} {op} {self.value}"
        if self.kind == "party_healthy":
            return f"party at {self.min_fraction:.0%} health"
        if self.kind == "party_healed":
            return "party fully healed (HP, status and PP)"
        if self.kind == "party_level":
            return f"party members at least level {self.min_level}"
        if self.kind == "mon_level":
            identity = (
                f"personality 0x{self.personality:08X}"
                if self.personality is not None
                else f"party slot {self.slot}"
            )
            return f"{identity} at least level {self.min_level}"
        if self.kind == "party_species":
            return f"party contains species {self.species}"
        if self.kind == "party_knows_move":
            return f"a party member knows move {self.move_id}"
        if self.kind == "item":
            return f"bag holds item {self.item} x{self.min_quantity}"
        if self.kind == "money_at_least":
            return f"money at least {self.amount}"
        if self.kind == "dex_owned":
            return f"Pokedex caught species {self.species}"
        if self.kind == "dex_count":
            return f"Pokedex caught count at least {self.min_count}"
        return self.kind


@dataclass(frozen=True)
class Validation:
    ok: bool
    reasons: tuple[Reason, ...] = ()
    resolved: ResolvedObjective | None = None
    #: the parsed objective even when semantic checks failed (schema errors give ``None``)
    objective: Objective | None = None

    def as_dicts(self) -> list[dict[str, str]]:
        return [r.as_dict() for r in self.reasons]


# -- map names -----------------------------------------------------------------------------------

def normalize_map_name(name: str) -> str:
    return names.fold(re.sub(r"^\s*map_", "", name, flags=re.IGNORECASE))


@lru_cache(maxsize=1)
def _name_index() -> dict[str, tuple[int, int]]:
    index: dict[str, tuple[int, int]] = {}
    for group, size in enumerate(map_names.group_sizes()):
        for number in range(size):
            name = map_names.map_name(group, number)
            if name:
                index.setdefault(normalize_map_name(name), (group, number))
    return index


def resolve_map(name: str) -> tuple[int, int] | None:
    """``(group, number)`` of a map name; case, accents, ``MAP_`` and separators are ignored.

    ``3:2`` names a map by group and number, and a building without its floor is its ground floor.
    """
    pair = re.fullmatch(r"\s*(\d+)\s*[:.]\s*(\d+)\s*", name)
    if pair:
        key = int(pair[1]), int(pair[2])
        return key if map_names.map_name(*key) else None
    index, text = _name_index(), normalize_map_name(name)
    return (index.get(text) or index.get(f"{text}1f")
            or (names.by_words(re.sub(r"^\s*map_", "", name, flags=re.IGNORECASE), _labels())
                if text else None))  # fmt: skip


_FLOOR_TOKEN = re.compile(r"^[a-z]*\d+[a-z]*$", re.I)


def prefer_standing_floor(
    raw: str,
    standing: tuple[int, int] | None,
    standing_name: str | None = None,
) -> tuple[int, int] | None:
    """The ``standing`` floor when a bare ``raw`` map name names it (#945).

    ``resolve_map`` resolves a family name ("Victory Road") to the FIRST indexed map
    (Victory Road 1F) no matter where the player stands.  When the player is on a
    floor whose readable name begins with the same words ("Victory Road 2F") and the
    remaining tokens are floor suffixes, the standing floor is the intended target --
    routing to the lowest floor is often impossible (the frame then reports "no way
    to Victory Road 1F is known from here").  Word-token matching keeps ``"Route 1"``
    from preferring ``"Route 10"`` and an exact "Victory Road 2F" from hijacking a
    different floor.

    ``standing_name`` is the standing map's pret identity name (``VictoryRoad_2F``);
    it is always available offline.  When callers omit it (isolated rule tests), the
    map index is used and its absence fails OPEN (returns ``None``), never raising.
    """
    if not raw or standing is None:
        return None
    if standing_name is None:
        try:
            label = map_names.map_name(*standing)
        except Exception:
            label = None  # no local map index: fail open
    else:
        label = map_names.map_label(standing_name)
    if not label:
        return None
    raw_words = [names.fold(word) for word in raw.split() if word.strip()]
    here_words = [names.fold(word) for word in map_names.map_label(label).split()]
    if (
        not raw_words
        or len(raw_words) >= len(here_words)
        or here_words[: len(raw_words)] != raw_words
    ):
        return None
    if not all(_FLOOR_TOKEN.match(word) for word in here_words[len(raw_words):]):
        return None
    return standing


@lru_cache(maxsize=64)
def _family_floors(raw: str) -> tuple[tuple[int, int], ...]:
    """Every indexed floor whose readable name is ``raw`` plus floor tokens (#945).

    Empty when ``raw`` is not a bare family name or the map index is unavailable
    (fail open: callers then keep the stateless first-floor resolution).
    """
    raw_words = [names.fold(word) for word in raw.split() if word.strip()]
    if not raw_words:
        return ()
    try:
        keys = sorted(set(_name_index().values()))
        labels = {key: map_names.map_name(*key) for key in keys}
    except Exception:  # no local map index: fail open
        return ()
    floors: list[tuple[int, int]] = []
    for key in keys:
        label = labels.get(key)
        if not label:
            continue
        words = [names.fold(word) for word in map_names.map_label(label).split()]
        if (
            len(words) > len(raw_words)
            and words[: len(raw_words)] == raw_words
            and all(_FLOOR_TOKEN.match(word) for word in words[len(raw_words):])
        ):
            floors.append(key)
    return tuple(floors)


def bare_family_name(raw: str) -> bool:
    """True when ``raw`` names a multi-floor map family without its floor ("Victory Road").

    ``resolve_map`` answers a family name with the FIRST indexed floor, wherever the
    player stands.  Admission keeps such a name as written so a later stage that knows
    the standing floor (``prefer_standing_floor``) can pick that floor instead; the
    derived reach probe then accepts any floor of the family (#945).
    """
    return len(_family_floors(raw)) > 1


@lru_cache(maxsize=1)
def _labels() -> dict[str, tuple[int, int]]:
    """The maps by the name the state shows for them."""
    try:
        return {readable_map(map_names.map_name(*key) or ""): key for key in _name_index().values()}
    except RomDataError:  # no local map index
        return {}


def _no_map(name: str) -> str:
    return names.no_such("map", name, names.closest(name, _labels(), "map"))


# -- validation ------------------------------------------------------------------------------------

_ALLOWED_TARGET_FIELDS: dict[str, frozenset[str]] = {
    "reach": frozenset({"map", "warp", "x", "y"}),
    "talk": frozenset({"map", "npc"}),
    "fight": frozenset({"map", "npc"}),
    "collect": frozenset({"map", "item", "quantity", "species"}),
    "shop": frozenset({"map", "item", "quantity", "until"}),
    "heal": frozenset({"map"}),
    "dex": frozenset({"map", "species", "count", "encounter_method", "x", "y"}),
    "train": frozenset({"map", "level"}),
    "hold": frozenset(),
    "team-prep": frozenset(),
}
#: What a target without a key means: ``name`` or a bare text is this field.
_MAIN_FIELD = {"reach": "map", "talk": "npc", "fight": "npc", "collect": "item", "shop": "item",
               "heal": "map", "train": "map", "dex": "species"}  # fmt: skip


#: Everyday words for the kinds, as a player says them.
_SAME_KIND = {"beat": "fight", "battle": "fight", "defeat": "fight", "go": "reach",
              "goto": "reach", "travel": "reach", "visit": "reach", "speak": "talk",
              "catch": "collect", "get": "collect", "buy": "shop", "level": "train"}  # fmt: skip


def _named(kind: object, target: object, directory: Any) -> object:
    """``target`` with its bare text under the key it stands for."""
    if isinstance(target, str):
        target = {"name": target}
    main = _MAIN_FIELD.get(kind) if isinstance(kind, str) else None
    if (main == "npc" and isinstance(target, Mapping) and isinstance(target.get("map"), str)
            and target.get("npc") is None and resolve_map(target["map"]) is None):
        target = {"name": target["map"]}  # "talk to Professor Oak" is a person, not a place
    if not isinstance(target, Mapping) or main is None or "name" not in target or main in target:
        return target
    row = dict(target)
    text = row.pop("name")
    if kind == "collect" and isinstance(text, str) and directory is not None:
        try:
            if directory.resolve_item(text) is None and directory.resolve_species(text):
                main = "species"
        except Exception:  # without its tables the item check says what is missing
            pass
    return {main: text, **row}


def _keys(kind: object) -> str:
    fields = _ALLOWED_TARGET_FIELDS.get(kind, frozenset()) if isinstance(kind, str) else ()
    keys = [name for name in Target.model_fields if name in fields]
    return f"{kind} takes {', '.join(f'{key}=' for key in keys) or 'no target'}"


def parse(data: Mapping[str, Any] | Objective) -> tuple[Objective | None, tuple[Reason, ...]]:
    """Schema validation only: the objective, or ``schema_invalid`` reasons (one per problem)."""
    if isinstance(data, Objective):
        return data, ()
    try:
        return Objective.model_validate(data), ()
    except ValidationError as exc:
        reasons = tuple(
            Reason(
                "schema_invalid",
                ".".join(str(p) for p in err["loc"]),
                (f"unknown key; {_keys(data.get('kind'))}"
                 if err["type"] == "extra_forbidden" and err["loc"][:1] == ("target",)
                 else f"{err['type']}: {err['msg']}")[:300],
            )
            for err in exc.errors()
        )
        return None, reasons


def _spelled(row: Mapping[str, Any], directory: Any, out: list[Reason], at: str) -> dict[str, Any]:
    """``row`` with the names of maps, items, species and people as the schema holds them.

    What is not found stays as it was written; only a name in a field of numbers is refused here,
    because the schema could not say more than "not a number".
    """
    row = dict(row)
    key = resolve_map(row["map"]) if at == "target" and isinstance(row.get("map"), str) else None
    if key is not None and not bare_family_name(row["map"]):
        row["map"] = map_names.map_name(*key) or row["map"]
    for field, prefix in (("species", "species"), ("item", "item"), ("npc", "")):
        if (value := names.number(row.get(field))) is not None:
            row[field] = value
        elif isinstance(row.get(field), str) and field != "item":
            row[field] = _number_of(field, row, directory, out, f"{at}.{field}")
    if isinstance(row.get("item"), int) and not isinstance(row["item"], bool) and at == "target":
        row["item"] = getattr(directory, "item_names", {}).get(row["item"], row["item"])
    if isinstance(row.get("item"), str) and directory is not None:
        try:
            found = directory.resolve_item(row["item"])
        except Exception:  # reported with its own code where the target is checked
            found = None
        if found is not None:
            row["item"] = (found if at != "target"
                           else getattr(directory, "item_names", {}).get(found, row["item"]))
    if isinstance(row.get("proof"), Mapping):
        row["proof"] = _spelled(row["proof"], directory, out, f"{at}.proof")
    if isinstance(row.get("children"), (list, tuple)):
        row["children"] = [_spelled(child, directory, out, f"{at}[{index}]")
                           if isinstance(child, Mapping) else child
                           for index, child in enumerate(row["children"])]  # fmt: skip
    return row


def _number_of(
    field: str, row: dict[str, Any], directory: Any, out: list[Reason], where: str
) -> int | None:
    name = row[field]
    if field == "species":
        resolve = getattr(directory, "resolve_species", None)
        found = resolve(name) if callable(resolve) else None
        if found is None:
            known = getattr(directory, "species_names", {}).values()
            near = names.closest(name, known, "species")
            out.append(Reason("unknown_species", where, names.no_such("Pokémon", name, near)))
        return found
    key = resolve_map(row["map"]) if isinstance(row.get("map"), str) else None
    if key is None and row.get("map") is not None:
        return None  # the map itself is refused, with its own reason
    people = getattr(directory, "people", None)
    here = people(*key) if key is not None and callable(people) else {}
    found = [(key, who) for who in names.matching(name, here)]
    everywhere = getattr(directory, "find_person", None)
    if not found and callable(called := getattr(directory, "called", None)):
        name = called(name)
        found = [(key, who) for who in names.matching(name, here)]
        if not found and names.fold(name) in ("rival", "yourrival"):
            out.append(Reason("unknown_npc", where, "Nobody can look for the rival: you meet on "
                              "the way. Set where you want to go instead, with reach."))
            return None
    if not found and callable(everywhere):
        found = everywhere(name, near=key)  # inside the houses of that place, else elsewhere
    maps = {at: readable_map(map_names.map_name(*at) or "") for at, _ in found}
    if len(maps) == 1:
        at = found[0][0]
        row["map"] = map_names.map_name(*at)
        if len(found) == 1:
            return found[0][1]
        listed = ", ".join(f"npc={who} is {people(*at)[who].look}" for _, who in found)
        detail = f"Several in {maps[at]} are called \"{name}\"; give one number: {listed}."
    elif maps:
        detail = (f"\"{name}\" is on several maps, so add map=: "
                  + "; ".join([*maps.values()][:8]) + ".")  # fmt: skip
    elif callable(everywhere):
        known = getattr(directory, "person_names", ())
        detail = names.no_such("person", name, names.closest(name, known))
    else:
        detail = f"Say who \"{name}\" is by number, like npc=1, with map=."
    out.append(Reason("unknown_npc" if key is not None or not maps else "missing_target",
                      where, detail))  # fmt: skip
    return None


def validate(
    data: Mapping[str, Any] | Objective,
    *,
    now: datetime | None = None,
    directory: MapDirectory | None = None,
    observation: Callable[[], ShopObservation | None] | None = None,
) -> Validation:
    """Schema, names, target shape, probes, events and (optionally) deep map facts."""
    if isinstance(data, Mapping):
        unknown: list[Reason] = []
        data = dict(data)
        if isinstance(data.get("kind"), str):
            data["kind"] = _SAME_KIND.get(names.fold(data["kind"]), data["kind"])
        if "target" in data:
            data["target"] = _named(data.get("kind"), data["target"], directory)
        if isinstance(data.get("target"), Mapping):
            data["target"] = _spelled(data["target"], directory, unknown, "target")
        if isinstance(data.get("success_probes"), (list, tuple)):
            probes = {"children": data["success_probes"]}
            data["success_probes"] = _spelled(
                probes, directory, unknown, "success_probes")["children"]
        if unknown:
            return Validation(False, tuple(unknown))
    objective, reasons = parse(data)
    if objective is None:
        return Validation(False, reasons)
    found: list[Reason] = []
    target = _check_target(objective, directory, found)
    probes = _check_probes(objective, target, directory, found)
    if now is not None and objective.expires_at is not None and objective.expires_at <= now:
        found.append(Reason("expired", "expires_at", "the objective is already expired"))
    found.extend(_check_event_claims(objective, probes))
    if found:
        return Validation(False, tuple(found), None, objective)
    if objective.kind == "shop":
        admission = _shop_admission_reason(target, directory, observation)
        if admission is not None:
            return Validation(False, (admission,), None, objective)
    navigation_target: ResolvedTarget | None = None
    navigation_reason: str | None = None
    badge = next(
        (probe.badge for probe in objective.success_probes if isinstance(probe, BadgeProbe)),
        None,
    )
    if objective.kind == "reach" and badge is not None:
        leader = getattr(directory, "leader_for_badge", None) if directory is not None else None
        found_leader = leader(badge) if callable(leader) else None
        if found_leader is None:
            navigation_reason = f"no ROM gym leader mapping for badge {badge}"
        else:
            (group, number), local_id = found_leader
            navigation_target = ResolvedTarget(
                group=group,
                number=number,
                map_name=map_names.map_name(group, number),
                npc=local_id,
            )
    return Validation(
        True,
        (),
        ResolvedObjective(objective, target, probes, navigation_target, navigation_reason),
        objective,
    )


def _shop_admission_reason(
    target: ResolvedTarget,
    directory: MapDirectory | None,
    observation: Callable[[], ShopObservation | None] | None,
) -> Reason | None:
    """A negative SHOP fact only; every missing or failed input stays UNKNOWN."""
    if observation is None or target.map_key is None:
        return None
    if not isinstance(target.item, int) or isinstance(target.item, bool):
        return None
    stock = getattr(directory, "shop_stock", None) if directory is not None else None
    if not callable(stock):
        return None
    try:
        current = observation()
    except Exception:  # optional admission fact: never suppress ordinary validation
        return None
    if current is None or not current.usable:
        return None
    held = current.quantity(target.item)
    wanted = target.until or held + (target.quantity or 1)
    if held >= wanted:
        return None
    try:
        facts = stock(*target.map_key)
    except Exception:  # optional admission fact: never suppress ordinary validation
        return None
    detail = absent_from_possible_stock(
        map_key=target.map_key,
        item_id=target.item,
        quantity=wanted,
        observation=current,
        facts=facts,
    )
    return Reason("shop_method_unavailable", "target.item", detail) if detail else None


def _check_target(
    objective: Objective, directory: MapDirectory | None, out: list[Reason]
) -> ResolvedTarget:
    t: Target = objective.target
    kind = objective.kind
    present = {
        name
        for name in ("map", "warp", "x", "y", "npc", "item", "quantity", "until", "species",
                     "count", "encounter_method")
        if getattr(t, name) is not None
    }
    extra = present - _ALLOWED_TARGET_FIELDS[kind]
    for name in sorted(extra):
        out.append(
            Reason(
                "unreachable_target_type",
                f"target.{name}",
                f"a {kind!r} objective cannot target {name!r}",
            )
        )
    if kind == "reach":
        if t.map is None:
            out.append(Reason("missing_target", "target.map", "reach needs a map"))
        if t.warp is not None and t.x is not None:
            out.append(
                Reason("unreachable_target_type", "target", "give a warp OR coordinates, not both")
            )
    elif kind in ("talk", "fight"):
        if t.map is None:
            out.append(Reason("missing_target", "target.map", f"{kind} needs a map"))
        if t.npc is None:
            out.append(Reason("missing_target", "target.npc", f"{kind} needs an npc"))
    elif kind in ("collect", "shop"):
        if kind == "collect" and (t.item is None) == (t.species is None):
            out.append(
                Reason("missing_target", "target", "collect needs exactly one of item or species")
            )
        elif kind == "collect" and t.species is not None and t.species > 151:
            out.append(Reason("bad_target", "target.species", "collect supports species 1..151"))
        elif kind == "shop" and t.item is None:
            out.append(Reason("missing_target", "target.item", f"{kind} needs an item id"))
    elif kind == "dex":
        if (t.species is None) == (t.count is None):
            out.append(
                Reason(
                    "missing_target",
                    "target",
                    "dex needs exactly one of species or caught count",
                )
            )

    if kind == "dex" and (t.encounter_method is not None or t.x is not None):
        if not (t.encounter_method and t.map and t.species is not None and t.x is not None):
            out.append(Reason(
                "missing_target", "target.encounter_method",
                "a specific encounter method needs a map, tile and species",
            ))

    key: tuple[int, int] | None = None
    if t.map is not None:
        key = resolve_map(t.map)
        if key is None:
            out.append(Reason("unknown_map", "target.map", _no_map(t.map)))
    facts = directory.describe(*key) if (directory is not None and key is not None) else None
    if key is not None and directory is not None and facts is None:
        out.append(Reason("unknown_map", "target.map", f"map {t.map!r} is not readable"))
    item = t.item
    if isinstance(item, str):
        resolver = getattr(directory, "resolve_item", None) if directory is not None else None
        try:
            item = resolver(item) if callable(resolver) else None
        except Exception as exc:
            code = getattr(exc, "code", "rom_tables_unavailable")
            out.append(Reason(code, "target.item", str(exc) or "ROM item tables unavailable"))
            item = None
        if item is None:
            if not any(
                r.code == "rom_tables_unavailable" and r.field == "target.item" for r in out
            ):
                known = getattr(directory, "item_names", {}).values()
                near = names.closest(t.item, known, "item")
                out.append(Reason("unknown_item", "target.item",
                                  names.no_such("item", t.item, near)))  # fmt: skip
    if facts is not None:
        if t.warp is not None and t.warp >= facts.warp_count:
            out.append(Reason("unknown_warp", "target.warp", f"map has {facts.warp_count} warps"))
        if t.x is not None and t.y is not None:
            if not (0 <= t.x < facts.width and 0 <= t.y < facts.height):
                out.append(
                    Reason(
                        "out_of_bounds",
                        "target",
                        f"({t.x}, {t.y}) is outside the {facts.width}x{facts.height} map",
                    )
                )
        if t.npc is not None and t.npc not in facts.npc_ids:
            out.append(Reason("unknown_npc", "target.npc", f"There is no person {t.npc} on that "
                              f"map, only {', '.join(map(str, sorted(facts.npc_ids)))}."))
    name = map_names.map_name(*key) if key is not None else None
    return ResolvedTarget(
        group=key[0] if key else None,
        number=key[1] if key else None,
        map_name=name,
        warp=t.warp,
        x=t.x,
        y=t.y,
        npc=t.npc,
        item=item if isinstance(item, int) else None,
        quantity=t.quantity,
        until=t.until,
        level=t.level,
        species=t.species,
        count=t.count,
        what=_what(t, key, directory),
    )


def _what(t: Target, key: tuple[int, int] | None, directory: Any) -> str | None:
    if t.species is not None:
        return getattr(directory, "species_names", {}).get(t.species)
    people = getattr(directory, "people", None)
    if t.npc is not None and key is not None and callable(people):
        person = people(*key).get(t.npc)
        return person.look if person is not None else None
    return None


def _check_probes(
    objective: Objective,
    target: ResolvedTarget,
    directory: MapDirectory | None,
    out: list[Reason],
) -> tuple[ResolvedProbe, ...]:
    probes: list[ResolvedProbe] = []
    for index, probe in enumerate(objective.success_probes):
        where = f"success_probes[{index}]"
        if isinstance(probe, AnyOfProbe):
            child_reasons: list[Reason] = []
            children = _check_probes(
                objective.model_copy(update={"success_probes": probe.children}),
                target, directory, child_reasons,
            )
            out.extend(
                Reason(reason.code, f"{where}.children" + reason.field[len("success_probes"):],
                       reason.detail)
                for reason in child_reasons
            )
            probes.append(ResolvedProbe("any_of", children=children))
        elif isinstance(probe, EventProbe):
            allowed = _event_proofs(probe.event, directory)
            if not allowed:
                out.append(
                    Reason(
                        "bad_event",
                        where,
                        f"event {probe.event!r} has no verified adapter/local-data predicate; "
                        "the game adapter must recognise the event id"[:300],
                    )
                )
                continue
            if probe.proof not in allowed:
                out.append(
                    Reason(
                        "bad_event",
                        f"{where}.proof",
                        f"the proof does not match the verified predicate for event "
                        f"{probe.event!r}; an arbitrary flag, var, badge or trainer bit cannot "
                        "assert a story event"[:300],
                    )
                )
                continue
            child_reasons: list[Reason] = []
            children = _check_probes(
                objective.model_copy(update={"success_probes": (probe.proof,)}),
                target, directory, child_reasons,
            )
            out.extend(
                Reason(reason.code, f"{where}.proof" + reason.field[len("success_probes"):],
                       reason.detail)
                for reason in child_reasons
            )
            probes.append(ResolvedProbe("event", event=probe.event, children=children))
        elif isinstance(probe, MapArrival):
            key = resolve_map(probe.map)
            if key is None:
                out.append(Reason("unknown_map", where, _no_map(probe.map)))
                continue
            probes.append(ResolvedProbe("map_arrival", map_key=key))
        elif isinstance(probe, FlagProbe):
            probes.append(ResolvedProbe("flag", flag=probe.flag, expected=probe.expected))
        elif isinstance(probe, VarProbe):
            probes.append(ResolvedProbe(probe.kind, var=probe.var, value=probe.value))
        elif isinstance(probe, BadgeProbe):
            probes.append(ResolvedProbe("flag", flag=C.FLAG_BADGE01_GET + probe.badge - 1))
        elif isinstance(probe, TrainerDefeated):
            probes.append(ResolvedProbe("flag", flag=TRAINER_FLAGS_START + probe.trainer_id))
        elif isinstance(probe, PartyHealthy):
            probes.append(ResolvedProbe("party_healthy", min_fraction=probe.min_fraction))
        elif isinstance(probe, PartyLevel):
            probes.append(ResolvedProbe("party_level", min_level=probe.min_level))
        elif isinstance(probe, MonLevel):
            probes.append(
                ResolvedProbe(
                    "mon_level",
                    min_level=probe.min_level,
                    personality=probe.personality,
                    slot=probe.slot,
                )
            )
        elif isinstance(probe, PartySpecies):
            probes.append(ResolvedProbe("party_species", species=probe.species))
        elif isinstance(probe, PartyKnowsMove):
            probes.append(ResolvedProbe("party_knows_move", move_id=probe.move_id))
        elif isinstance(probe, ItemProbe):
            probes.append(ResolvedProbe("item", item=probe.item, min_quantity=probe.quantity))
        elif isinstance(probe, MoneyAtLeastProbe):
            probes.append(ResolvedProbe("money_at_least", amount=probe.amount))
        elif isinstance(probe, DexOwnedProbe):
            probes.append(ResolvedProbe("dex_owned", species=probe.species))
        elif isinstance(probe, DexCountProbe):
            probes.append(ResolvedProbe("dex_count", min_count=probe.min))
        elif isinstance(probe, GameClear):
            probes.append(ResolvedProbe("flag", flag=C.FLAG_SYS_GAME_CLEAR))
        else:  # pragma: no cover - the discriminated Probe union is exhaustive
            out.append(Reason("bad_probe", where, f"unsupported probe kind {probe.kind!r}"))
    kind = objective.kind
    if not probes:
        if kind == "reach" and target.warp is not None:
            out.append(
                Reason(
                    "bad_probe",
                    "success_probes",
                    "a warp leaves the map: give a map_arrival probe for the destination",
                )
            )
        elif kind == "reach" and target.x is not None and target.map_key is not None:
            probes.append(
                ResolvedProbe(
                    "at_tile", map_key=target.map_key, x=target.x, y=target.y, derived=True
                )
            )
        elif kind == "reach" and target.map_key is not None:
            floors = _family_floors(objective.target.map or "")
            if len(floors) > 1:
                # A bare family name reaches every floor of the family (#945): prefer_standing_floor
                # routes to the standing floor, so completion must accept that floor too.
                probes.append(
                    ResolvedProbe(
                        "any_of",
                        children=tuple(
                            ResolvedProbe("map_arrival", map_key=floor, derived=True)
                            for floor in floors
                        ),
                        derived=True,
                    )
                )
            else:
                probes.append(ResolvedProbe("map_arrival", map_key=target.map_key, derived=True))
        elif kind == "heal":
            probes.append(ResolvedProbe("party_healed", derived=True))
        elif kind in ("collect", "shop") and target.item is not None:
            probes.append(
                ResolvedProbe(
                    "item",
                    item=target.item,
                    min_quantity=target.until or target.quantity or 1,
                    derived=True,
                )
            )
        elif kind == "collect" and target.species is not None:
            probes.append(ResolvedProbe("dex_owned", species=target.species, derived=True))
        elif kind == "dex" and target.species is not None:
            probes.append(ResolvedProbe("dex_owned", species=target.species, derived=True))
        elif kind == "dex" and target.count is not None:
            probes.append(ResolvedProbe("dex_count", min_count=target.count, derived=True))
        elif kind == "train" and target.level is not None:
            probes.append(
                ResolvedProbe("mon_level", slot=0, min_level=target.level, derived=True))
        elif kind == "train":
            out.append(
                Reason(
                    "bad_probe",
                    "success_probes",
                    "train needs a level, the one your first Pokemon is to reach (or a "
                    "party_level or party_healthy success probe)",
                )
            )
        elif kind == "team-prep":
            if not any(probe.kind == "party_species" for probe in objective.success_probes):
                out.append(
                    Reason(
                        "bad_probe",
                        "success_probes",
                        "team-prep needs a party_species success probe",
                    )
                )
        elif kind in ("talk", "fight"):
            if target.map_key is not None and target.npc is not None:
                probes.append(_met(kind, target, directory))
    return tuple(probes)


def _met(kind: str, target: ResolvedTarget, directory: Any) -> ResolvedProbe:
    """``talk``: a dialog with that person was held. ``fight``: the game marked the trainer as
    beaten, or, for a person whose script names no trainer, a battle after meeting them did."""
    people = getattr(directory, "people", None)
    person = people(*target.map_key).get(target.npc) if callable(people) else None
    if kind == "fight" and getattr(person, "beaten_flag", None) is not None:
        return ResolvedProbe("flag", flag=person.beaten_flag, derived=True)
    if kind == "fight" and person is not None and person.trainer_ids:
        flags = tuple(ResolvedProbe("flag", flag=TRAINER_FLAGS_START + trainer, derived=True)
                      for trainer in person.trainer_ids)  # fmt: skip
        return flags[0] if len(flags) == 1 else ResolvedProbe("any_of", children=flags,
                                                              derived=True)  # fmt: skip
    if kind == "fight" and person is not None and person.gone_flag:
        met = ResolvedProbe("fought", map_key=target.map_key, npc=target.npc, derived=True)
        gone = ResolvedProbe("gone", flag=person.gone_flag, derived=True)
        return ResolvedProbe("any_of", children=(met, gone), derived=True)
    return ResolvedProbe("talked" if kind == "talk" else "fought", map_key=target.map_key,
                         npc=target.npc, derived=True)  # fmt: skip


def _check_event_claims(objective: Objective, probes: tuple[ResolvedProbe, ...]) -> list[Reason]:
    """#674: event completion must be an explicit predicate that every success path entails.

    A typed ``event`` probe names the event and carries one saved-state proof (flag, var, badge,
    trainer defeat or game clear) that the game adapter's event contract lists for that exact
    event id; unknown ids and unrelated facts are rejected. An event-claiming objective id must
    also use its own event id, so an already-completed unrelated event cannot satisfy the claim.
    ``any_of`` evaluates alternatives with OR, so an event probe
    inside only one child would let arrival complete an event that never happened. The predicate
    is therefore required at the top-level conjunction or in *every* child of an ``any_of``.
    A bare flag, var, badge, trainer-defeat or game-clear leaf is ordinary state proof, not an
    event claim; it cannot become event proof through lexical matching.

    Only an ``objective_id`` is checked for an implicit event claim. Rationale is prose and is
    never promoted to a completion claim, so ordinary travel may describe a future scene without
    being rejected. A rationale that asserts "verified" still needs a state fact in every success
    path. Other objective kinds already resolve completion from state probes.
    """
    reasons: list[Reason] = []
    event_present = any(_event_evidence(probe) for probe in probes)
    # The outer list is a conjunction: every probe succeeds, so any event guaranteed by one
    # probe is guaranteed by the whole objective. An ``any_of`` contributes only the ids its
    # children all guarantee, so alternatives that prove different events (or one that proves
    # none) cannot pass as the same claim.
    guaranteed: set[str] = set()
    for probe in probes:
        guaranteed |= _guaranteed_events(probe)
    event_ok = bool(guaranteed)
    if event_present and not event_ok:
        reasons.append(
            Reason(
                "bad_probe",
                "success_probes",
                "an event probe must guard every successful alternative with the same event id: "
                "put it in every any_of child, or move it out of the any_of; otherwise arrival "
                "can complete an event that is still false",
            )
        )
    tokens = set(_EVENT_ID_TOKEN_RE.findall(objective.objective_id.lower()))
    implicit_event = objective.kind == "reach" and bool(tokens & _EVENT_ID_WORDS)
    if implicit_event and not event_ok:
        if not (event_present and not event_ok):
            reasons.append(
                Reason(
                    "bad_probe",
                    "success_probes",
                    "an objective id claiming an event outcome needs a typed event probe with "
                    "event-specific saved-state proof (flag, var, badge, trainer_defeated or "
                    "game_clear); a bare flag/badge, map arrival or neutral travel id is not "
                    f"event proof (id {objective.objective_id!r})"[:300],
                )
            )
    elif implicit_event and objective.objective_id not in guaranteed:
        # The adapter binds facts to an event id. A different (even recognised) event id would
        # otherwise let an already-completed unrelated event satisfy this objective's claim.
        reasons.append(
            Reason(
                "bad_event",
                "success_probes",
                f"an event-claiming objective id must use the same event id: expected "
                f"{objective.objective_id!r}, got {', '.join(sorted(guaranteed))!r}"[:300],
            )
        )
    verified_claim = objective.kind == "reach" and bool(
        _VERIFIED_CLAIM_RE.search(objective.rationale)
    )
    if verified_claim and not any(_entails_state_proof(probe) for probe in probes):
        reasons.append(
            Reason(
                "bad_probe",
                "rationale",
                "a rationale asserting verified game state must reference a probe that proves it "
                "in every success alternative (flag, var, badge, trainer or game clear); "
                "otherwise drop the verification claim",
            )
        )
    return reasons


def _event_proofs(
    event: str, directory: MapDirectory | None
) -> tuple[EventProof, ...] | None:
    """The adapter's verified facts for one event, or ``None`` when it is not recognised."""
    resolver = getattr(directory, "resolve_event", None) if directory is not None else None
    if not callable(resolver):
        return None
    try:
        proofs = resolver(event)
    except Exception:  # an optional contract must reject, never crash validation
        return None
    if not isinstance(proofs, tuple) or not proofs:
        return None
    return proofs


def _event_evidence(probe: ResolvedProbe) -> bool:
    """True when this probe subtree contains an explicit event predicate."""
    if probe.kind == "event":
        return True
    if probe.kind == "any_of":
        return any(_event_evidence(child) for child in probe.children)
    return False


def _guaranteed_events(probe: ResolvedProbe) -> set[str]:
    """Event ids that a successful evaluation of this probe necessarily proves.

    A leaf guarantees none. An ``any_of`` succeeds through one child, so it only guarantees the
    ids common to *every* child. The caller unions the guarantees of its top-level conjunction.
    """
    if probe.kind == "event":
        return {probe.event} if probe.event is not None else set()
    if probe.kind == "any_of":
        children = [_guaranteed_events(child) for child in probe.children]
        if not children:
            return set()
        return set.intersection(*children)
    return set()


def _entails_state_proof(probe: ResolvedProbe) -> bool:
    """True when every successful alternative includes a saved-state fact."""
    if probe.kind == "event":
        return True
    if probe.kind == "any_of":
        return bool(probe.children) and all(
            _entails_state_proof(child) for child in probe.children
        )
    return probe.kind in _STATE_PROOF_KINDS
