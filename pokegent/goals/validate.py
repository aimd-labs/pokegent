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
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any, Protocol

from pydantic import ValidationError

from pokegent.games.gen3.firered.maps import map_names
from pokegent.games.gen3.firered.rom import constants as C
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
    species: int | None = None
    count: int | None = None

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

_NORM = re.compile(r"[^a-z0-9]")


def normalize_map_name(name: str) -> str:
    text = name.strip().lower()
    if text.startswith("map_"):
        text = text[4:]
    return _NORM.sub("", text)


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
    """``(group, number)`` of a pret map name; case, ``MAP_`` prefix and separators are ignored."""
    return _name_index().get(normalize_map_name(name))


@lru_cache(maxsize=1)
def known_map_names() -> tuple[str, ...]:
    """Every pret map name this build's map index knows, in table order."""
    names: list[str] = []
    for group, size in enumerate(map_names.group_sizes()):
        for number in range(size):
            name = map_names.map_name(group, number)
            if name:
                names.append(name)
    return tuple(names)


_TOKEN = re.compile(r"[^a-z0-9]+")


def map_name_hints(name: str, limit: int = 3) -> tuple[str, ...]:
    """Real pret names ``name`` is probably meant to be: a typo, a wrong suffix or a wrong island.

    "no map named 'OneIsland_Mart'" is a dead end for a caller who does not know the table; the
    nearest real names tell it what the game calls the place. Written names only -- an unrelated
    token yields nothing rather than an invented guess.
    """
    wanted = normalize_map_name(name)
    if not wanted:
        return ()
    try:
        candidates = known_map_names()
    except Exception:
        return ()  # no readable table: no suggestion, and never an exception out of a rejection
    tokens = {token for token in _TOKEN.split(name.casefold()) if token and token != "map"}
    scored: list[tuple[float, str]] = []
    for candidate in candidates:
        key = normalize_map_name(candidate)
        if not key:
            continue
        shared = tokens & {token for token in _TOKEN.split(candidate.casefold()) if token}
        overlap = len(shared) / len(tokens) if tokens else 0.0
        score = SequenceMatcher(None, wanted, key).ratio() + 0.5 * overlap
        if score >= 0.55:
            scored.append((score, candidate))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return tuple(candidate for _, candidate in scored[:limit])


def unknown_map_detail(name: str) -> str:
    """Rejection text for a map name that does not resolve, naming the real names it is near."""
    hints = map_name_hints(name)
    if not hints:
        return f"no map named {name!r}"
    return f"no map named {name!r}; nearest real names: {', '.join(hints)}"


def normalize_item_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.casefold())


# -- validation ------------------------------------------------------------------------------------

_ALLOWED_TARGET_FIELDS: dict[str, frozenset[str]] = {
    "reach": frozenset({"map", "warp", "x", "y"}),
    "talk": frozenset({"map", "npc"}),
    "fight": frozenset({"map", "npc"}),
    "collect": frozenset({"map", "item", "quantity", "species"}),
    "shop": frozenset({"map", "item", "quantity"}),
    "heal": frozenset({"map"}),
    "dex": frozenset({"map", "species", "count", "encounter_method", "x", "y"}),
    "train": frozenset({"map"}),
    "hold": frozenset(),
    "team-prep": frozenset(),
}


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
                f"{err['type']}: {err['msg']}"[:300],
            )
            for err in exc.errors()
        )
        return None, reasons


def validate(
    data: Mapping[str, Any] | Objective,
    *,
    now: datetime | None = None,
    directory: MapDirectory | None = None,
    observation: Callable[[], ShopObservation | None] | None = None,
) -> Validation:
    """Schema, names, target shape, probes, events and (optionally) deep map facts."""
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
    if (
        current is None
        or not current.usable
        or current.quantity(target.item) >= (target.quantity or 1)
    ):
        return None
    try:
        facts = stock(*target.map_key)
    except Exception:  # optional admission fact: never suppress ordinary validation
        return None
    detail = absent_from_possible_stock(
        map_key=target.map_key,
        item_id=target.item,
        quantity=target.quantity or 1,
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
        for name in ("map", "warp", "x", "y", "npc", "item", "quantity", "species", "count",
                     "encounter_method")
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
            out.append(Reason("missing_target", "target.npc", f"{kind} needs an npc local id"))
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
            out.append(Reason("unknown_map", "target.map", unknown_map_detail(t.map)))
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
                out.append(Reason("unknown_item", "target.item", f"no ROM item named {t.item!r}"))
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
            out.append(Reason("unknown_npc", "target.npc", f"no person {t.npc} on that map"))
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
        species=t.species,
        count=t.count,
    )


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
                out.append(Reason("unknown_map", where, unknown_map_detail(probe.map)))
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
            probes.append(ResolvedProbe("map_arrival", map_key=target.map_key, derived=True))
        elif kind == "heal":
            probes.append(ResolvedProbe("party_healed", derived=True))
        elif kind in ("collect", "shop") and target.item is not None:
            probes.append(
                ResolvedProbe(
                    "item",
                    item=target.item,
                    min_quantity=target.quantity or 1,
                    derived=True,
                )
            )
        elif kind == "collect" and target.species is not None:
            probes.append(ResolvedProbe("dex_owned", species=target.species, derived=True))
        elif kind == "dex" and target.species is not None:
            probes.append(ResolvedProbe("dex_owned", species=target.species, derived=True))
        elif kind == "dex" and target.count is not None:
            probes.append(ResolvedProbe("dex_count", min_count=target.count, derived=True))
        elif kind == "train":
            out.append(
                Reason(
                    "bad_probe",
                    "success_probes",
                    "train needs a party_level or party_healthy success probe",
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
            out.append(
                Reason(
                    "bad_probe",
                    "success_probes",
                    f"{kind} needs a flag, var or trainer probe so completion can be verified",
                )
            )
    return tuple(probes)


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
