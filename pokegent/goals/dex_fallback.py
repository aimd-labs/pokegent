"""Opt-in ROM-backed fallback, adapted from the MIT pokevon_agent DexFallback."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pokegent.games.gen3.firered.rom import constants as C
from pokegent.games.gen3.firered.rom.rom_tables import EVOLUTION_ITEM_METHOD
from pokegent.games.gen3.firered.rom.wild import ROD_ITEMS, Encounter
from pokegent.games.gen3.mechanics.team_planning import _mon_level
from pokegent.games.gen3.mechanics_ids import ITEM_RARE_CANDY
from pokegent.goals.shop_stock import StockCoverage
from pokegent.goals.validate import normalize_map_name

if TYPE_CHECKING:
    from pokegent.games.gen3.firered.reader.schemas import StateSnapshot
    from pokegent.games.gen3.firered.rom.rom_tables import GameTables
    from pokegent.goals.directory import RomMapDirectory
    from pokegent.navigation.adapter import NavigationAdapter


MAX_WILD_ATTEMPTS = 12
MAX_FIELD_ROLLS = 6
MAX_TARGET_ACTIONS = 120
#: Bound the fallback's own reachability sweep. It runs on the observation path, outside the
#: objective frame budget, so a huge or disconnected graph must pause for a replan instead of
#: spending the planner's global 250k-expansion default here.
MAX_RANK_EXPANSIONS = 20_000
_ADJACENT = ((0, -1), (0, 1), (-1, 0), (1, 0))
_METHOD_TIME = {"land": 1.0, "water": 1.5, "rock_smash": 3.0, **dict.fromkeys(ROD_ITEMS, 3.0)}
_METHOD_LABEL = {"land": "land", "water": "Surf", "rock_smash": "Rock Smash",
                 **{rod: rod.replace("_", " ").title() for rod in ROD_ITEMS}}


class FallbackUnavailable(ValueError):
    """Current facts cannot support a fallback objective safely."""


@dataclass(order=True)
class _Candidate:
    #: Deterministic ranking heuristic, not a measured expected capture time. It combines route
    #: steps, a per-method roll allowance and the table probability; RNG outcomes stay unknown.
    score: float
    species: int
    proposal: dict[str, Any] = field(compare=False)


@dataclass
class DexFallback:
    """One session's ranking inputs: the table, the live sources, and the retirement ledger.

    :attr:`skipped` holds ``(route map key, species, encounter method, capability signature)``
    entries this session already tried and gave up on. A retirement names one acquisition: the
    exact encounter route and the live capabilities that made it rank. It expires on its own
    terms -- a different route (another map), a different method (another rod, Surf, Rock Smash),
    a different capability signature (a lost or regained move, badge or rod), or an explicit
    :meth:`rearm` makes the entry inactive again, so an uncommitted rotation can never silently
    hide future candidates. The ranking never mutates the ledger; the objective session retires
    an entry only once the replacement actually reached the objective file, and gives it back
    when the file took another writer.
    """

    table: tuple[Encounter, ...]
    navigation: NavigationAdapter | None = None
    tables: GameTables | None = None
    directory: RomMapDirectory | None = None
    skipped: set[tuple[tuple[int, int] | None, int, str | None, frozenset[str]]] = field(
        default_factory=set, init=False,
    )
    #: Set once a ranking pass has observed the live capability signature. A retirement whose
    #: route could not be resolved carries ``None`` and can never match a ranking entry, so it is
    #: rearmed at the next ranking instead of hiding candidates forever.
    _ranked: bool = field(default=False, init=False, repr=False)

    def retire(self, route, species: int, method: str | None, capability: frozenset[str]) -> None:
        """Exclude this one acquisition (route, species, method, capability) for this session.

        ``route`` is the resolved map key of the exhausted target, or ``None`` when the target
        names no resolvable route; a ``None`` route expires at the next ranking or :meth:`rearm`.
        """
        self.skipped.add((tuple(route) if route is not None else None, species, method, capability))

    def release(self, route, species: int, method: str | None, capability: frozenset[str]) -> None:
        """Undo :meth:`retire` when the retirement never reached the objective file."""
        self.skipped.discard((tuple(route) if route is not None else None,
                              species, method, capability))

    def rearm(self) -> None:
        """Clear the whole ledger: an explicit replan (a new objective revision or a cleared file)
        rearms every retired acquisition, including one whose route could not be resolved."""
        self.skipped.clear()

    def _signature(self, caps) -> frozenset[str]:
        """The live capability facts a ranking can see (field moves, Surf, and the rods in bag)."""
        return frozenset(caps.capabilities) | frozenset(
            rod for rod, item in ROD_ITEMS.items() if item in caps.items
        )

    def _ranking_caps(self, snapshot):
        """The live capability state one ranking pass sees; it also rearms expired retirements."""
        from pokegent.navigation.capabilities import from_snapshot

        nav = self.navigation
        assert nav is not None  # only the navigation path ranks
        here = snapshot.map.identity.group, snapshot.map.identity.number
        nav.visited.note(here)
        caps = from_snapshot(snapshot, visited_maps=frozenset(nav.visited.maps))
        if self._ranked:
            # A route-less retirement (``None``) never matches a ranking entry; once a ranking
            # pass has observed the current signature it is obsolete, so rearm it instead of
            # letting it hide future candidates forever.
            self.skipped = {row for row in self.skipped if row[0] is not None}
        self._ranked = True
        return caps

    def from_snapshot(self, snapshot: StateSnapshot) -> dict[str, Any]:
        if not snapshot.usable or snapshot.pokedex is None or not snapshot.party:
            raise FallbackUnavailable("fallback requires usable party and Pokedex RAM")
        party = [member for member in snapshot.party if not member.is_egg]
        healthy = bool(party) and all(member.max_hp > 0 and member.hp >= member.max_hp
                                      for member in party)
        bag: Counter[int] = Counter()
        for pocket in snapshot.bag:
            for item in pocket.items:
                bag[item.item_id] += item.quantity
        balls = sum(bag[item] for item in (2, 3, 4))
        owned = set(snapshot.pokedex.owned)
        state = snapshot.map
        if self.navigation is None:
            current_map = state.identity.name if state is not None else None
            if current_map is None and (player := getattr(snapshot, "player", None)) is not None:
                from pokegent.games.gen3.firered.maps.map_names import map_name

                current_map = map_name(player.map_group, player.map_num)
            return self.source(
                owned, current_map=current_map, party_healthy=healthy, ball_count=balls,
                local_only=True,
            )

        if (
            state is None or not state.identity.identity_verified or state.player is None
            or not state.player.position_consistent
        ):
            raise FallbackUnavailable("fallback requires a usable map and player position")
        national = (
            snapshot.flags is not None and snapshot.flags.is_set(C.FLAG_SYS_NATIONAL_DEX)
            and snapshot.vars is not None
            and snapshot.vars.get(C.VAR_NATIONAL_DEX) == C.NATIONAL_DEX_VAR_VALUE
        )
        caps = self._ranking_caps(snapshot)
        best = self._rank(snapshot, owned, party, bag, caps=caps,
                          capture=healthy and balls >= 10, national=national)
        if best is not None:
            return best.proposal
        if self._encounter_rates(owned, national=national, caps=caps):
            self._check_capture(healthy, balls)
        elif self._retired_only(owned, national=national, caps=caps):
            # Nothing but this session's own retirements is left, so a replan (a new objective
            # revision, a fresh session or a cleared file) is what can unstick the run.
            raise FallbackUnavailable(
                "no alternative left: every unowned species is a target this session retired; "
                "supply an explicit objective"
            )
        else:
            raise FallbackUnavailable(
                "no unowned species with a reachable supported acquisition")

    def _retired_only(self, owned, *, national, caps) -> bool:
        """Whether unowned candidates remain that only this session's retirements excluded.

        Only retirements that still match the live route and capability signature count: a
        stale-signature or route-less entry cannot hide a candidate here.
        """
        return bool(
            self._encounter_rates(owned, national=national, ignoring_retired=True, caps=caps)
        )

    def _dex_number(self, species: int, national: bool) -> int | None:
        if 1 <= species <= 151:
            return species
        return self.tables.national_dex(species) if national and self.tables is not None else None

    def _available(self, species: int | None, owned: set[int]) -> bool:
        """Whether ``species`` is a live evolution candidate, not retired by this session.

        An evolution names no encounter route or method, so the encounter ledger never hides one:
        exhausting a wild acquisition path of a species leaves its evolution open to the ranking.
        """
        return species is not None and species not in owned

    @staticmethod
    def _check_capture(healthy: bool, balls: int) -> None:
        if not healthy:
            raise FallbackUnavailable("heal prerequisite unresolved; supply an explicit objective")
        if balls < 10:
            raise FallbackUnavailable(
                "restock prerequisite unresolved; supply an explicit objective")

    def source(
        self, owned: set[int], *, current_map: str | None = None,
        party_healthy: bool = True, ball_count: int = 10, local_only: bool = False,
    ) -> dict[str, Any]:
        """Land-only entry point for callers without a navigation graph."""
        choices = []
        for (map_name, method, species), (chance, _) in self._encounter_rates(owned).items():
            local = (current_map is not None
                     and normalize_map_name(map_name) == normalize_map_name(current_map))
            if method == "land" and (local or not local_only):
                choices.append(((0 if local else 10) + 1 / chance, species, map_name))
        if not choices:
            raise FallbackUnavailable("no unowned species with a supported land encounter")
        self._check_capture(party_healthy, ball_count)
        _, species, map_name = min(choices)
        return _proposal(species, "train", {"map": map_name},
                         f"Catch species {species} at {map_name} (land).")

    def _encounter_rates(self, owned, *, national=False, ignoring_retired=False, caps=None):
        """Aggregate slot chances per ``(map, method, species)``.

        ``ignoring_retired`` is the diagnostics-only view :meth:`_retired_only` uses: it lists the
        candidates that exist but only this session's retirements hide, and changes no ranking.
        ``caps`` is the live capability state the ledger is matched against; ``None`` (the
        land-only entry point, which has no ranking) applies no retirement at all.
        """
        rates = {}
        for row in self.table:
            species = self._dex_number(row.species, national)
            if row.method not in _METHOD_TIME or not 0 < row.probability <= 1 or not row.map:
                continue
            if species is None or species in owned:
                continue
            key = row.map, row.method, species
            if caps is not None:
                route = _resolve_route(row.map)
                entry = (route, species, row.method, self._signature(caps))
                retired = entry in self.skipped
            else:
                retired = False
            # The candidate view drops what this session retired; the diagnostics view keeps only
            # it, which is what tells "nothing left to try" apart from "nothing unowned".
            if retired != ignoring_retired:
                continue
            chance, _rate = rates.get(key, (0.0, None))
            rates[key] = (min(1.0, chance + row.probability), row.encounter_rate)
        return rates

    def _rank(self, snapshot, owned, party, bag, *, caps, capture, national):
        from pokegent.goals.validate import resolve_map

        state = snapshot.map
        nav = self.navigation
        here = state.identity.group, state.identity.number
        methods = {"land"}
        methods.update(rod for rod, item in ROD_ITEMS.items() if bag[item] > 0)
        if caps.has("surf") or caps.surfing:
            methods.add("water")
        if caps.has("rock_smash"):
            methods.add("rock_smash")

        encounters = defaultdict(dict)
        rates = self._encounter_rates(owned, national=national, caps=caps) if capture else {}
        for (label, method, species), (chance, rate) in rates.items():
            if method not in methods or (method not in ROD_ITEMS and rate == 0):
                continue
            key = resolve_map(label)
            if key is None:
                continue
            # Normalize field actions to roughly the cost of walking tiles. The species chance
            # is conditional on a successful roll. Walking and smashing also use the ROM rate.
            roll_time = _METHOD_TIME[method]
            if method not in ROD_ITEMS and rate is not None:
                roll_time *= max(1.0, 180 / rate)
            score = roll_time / chance
            row = (score, species, label)
            old = encounters[key].get(method)
            if old is None or row < old:
                encounters[key][method] = row

        ready, training, shopping = self._evolutions(
            owned, party, bag, snapshot.player, national=national,
        )
        boxed = self._boxed_ready(snapshot, owned, bag, national)
        best = min(ready, default=None)
        if not (encounters or training or shopping or boxed):
            return best

        # A single graph traversal proves reachability and prices every contender. Once travel
        # alone exceeds the best complete acquisition score, no later result can improve it.
        start = nav.graph.node(here, state.player.avatar_x, state.player.avatar_y)
        shop_maps = {}
        training_maps = {resolve_map(row.map): row.map for row in self.table
                         if training and row.method == "land" and row.encounter_rate != 0}
        explored = 0
        for node, travel, _, explored in nav.planner.reachable_nodes(
            start, caps, live=state, limit=MAX_RANK_EXPANSIONS, phase="dex_rank",
        ):
            if best is not None and travel > best.score:
                break
            key = node.map_key
            if key not in encounters and key not in training_maps and not (shopping or boxed):
                continue
            area = state if key == here else nav.graph.state(key)
            if area is None or not (0 <= node.x < area.layout.width
                                    and 0 <= node.y < area.layout.height):
                continue
            nearby = encounters.get(key, {})
            for method, (cost, species, name) in tuple(nearby.items()):
                if _encounter_site(area, node.x, node.y, method, caps):
                    target = {"map": name, "species": species, "encounter_method": method,
                              "x": node.x, "y": node.y}
                    rationale = f"Catch species {species} using {_METHOD_LABEL[method]}."
                    candidate = _Candidate(travel + cost, species, _proposal(
                        species, "dex", target, rationale,
                    ))
                    best = candidate if best is None else min(best, candidate)
                    nearby.pop(method)
            if not nearby:
                encounters.pop(key, None)
            if key in training_maps and _encounter_site(area, node.x, node.y, "land", caps):
                for cost, species, rationale in training:
                    candidate = _Candidate(travel + cost, species, _proposal(
                        species, "train", {"map": training_maps[key]}, rationale,
                    ))
                    best = candidate if best is None else min(best, candidate)
                training_maps.clear()
            if shopping and area.objects:
                if key not in shop_maps:
                    shop_maps[key] = self._stone_vendors(area, caps, shopping)
                for obj, item, species, rationale in shop_maps[key]:
                    if abs(node.x - obj.x) + abs(node.y - obj.y) != 1:
                        continue
                    target = {"map": area.identity.name, "item": item, "quantity": 1}
                    proposal = _proposal(species, "shop", target, rationale)
                    # Purchasing is a separate verified step. The bag stone is ranked next.
                    proposal["success_probes"] = [{"kind": "item", "item": item, "quantity": 1}]
                    candidate = _Candidate(travel + 10, species, proposal)
                    best = candidate if best is None else min(best, candidate)
            if boxed and _pc_site(area, node.x, node.y):
                cost, species, source = min(boxed)
                name = self.tables.species_name(source)
                target = {"map": area.identity.name, "x": node.x, "y": node.y}
                proposal = _proposal(species, "reach", target, f"Withdraw {name} from the PC.")
                proposal["success_probes"] = [{"kind": "party_species", "species": source}]
                candidate = _Candidate(travel + cost, species, proposal)
                best = candidate if best is None else min(best, candidate)
                boxed.clear()
            if not (encounters or training_maps or boxed or shopping):
                break
        if best is None and explored >= MAX_RANK_EXPANSIONS:
            raise FallbackUnavailable(
                f"target ranking used its {MAX_RANK_EXPANSIONS}-expansion bound; replan required"
            )
        return best

    def _boxed_ready(self, snapshot, owned, bag, national):
        storage = getattr(snapshot, "storage", None)
        if storage is None or len(snapshot.party) >= 6 or self.tables is None:
            return []
        in_party = {mon.species for mon in snapshot.party}
        choices = []
        for box in storage.boxes:
            for mon in box:
                if mon is None or mon.is_egg or mon.species in in_party:
                    continue
                ready, _, _ = self._evolutions(owned, (mon,), bag, None, national=national)
                choices.extend((candidate.score + 10, candidate.species, mon.species)
                               for candidate in ready)
        return choices

    def _evolutions(self, owned, party, bag, player, *, national):
        ready, training, shopping = [], [], defaultdict(list)
        if self.tables is None:
            return ready, training, shopping
        for mon in party:
            if self._dex_number(mon.species, national) not in owned or mon.held_item == 195:
                continue
            name = self.tables.species_name(mon.species)
            for evo in self.tables.evolutions_for(mon.species):
                species = self._dex_number(evo.target_species, national)
                if not self._available(species, owned):
                    continue
                target_name = self.tables.species_name(evo.target_species)
                if evo.method == EVOLUTION_ITEM_METHOD and evo.parameter > 0:
                    item = self.tables.item(evo.parameter)
                    rationale = f"Use {item.name} on {name} to evolve it into {target_name}."
                    if bag[evo.parameter] > 0:
                        ready.append(_Candidate(2, species, _proposal(
                            species, "train", {}, rationale,
                        )))
                    elif (self.directory is not None and player is not None
                          and 0 < item.price <= player.money):
                        shopping[evo.parameter].append((
                            species, f"Buy {item.name} to evolve {name} into {target_name}.",
                        ))
                elif evo.method == 4 or (evo.method == 1 and mon.friendship >= 220):
                    current = _mon_level(mon, self.tables)
                    level = max(current + 1, evo.parameter) if evo.method == 4 else current + 1
                    if not 1 <= current < level <= 100:
                        continue
                    levels = level - current
                    rationale = f"Level {name} to {level} to evolve it into {target_name}."
                    if bag[ITEM_RARE_CANDY] >= levels:
                        rationale = f"Use Rare Candy on {name} until it evolves into {target_name}."
                        ready.append(_Candidate(2 * levels, species, _proposal(
                            species, "train", {}, rationale,
                        )))
                    else:
                        training.append((8 * levels, species, rationale))
        return ready, training, shopping

    def _stone_vendors(self, area, caps, shopping):
        stock = self.directory.shop_stock(area.identity.group, area.identity.number)
        if stock.coverage != StockCoverage.POSSIBLE_CLOSED:
            return ()
        objects = {obj.local_id: obj for obj in area.objects if _visible(obj, caps)}
        return tuple(
            (objects[vendor.local_id], item, species, rationale)
            for vendor in stock.vendors
            if vendor.source == "object" and vendor.local_id in objects
            for item in vendor.item_ids if item in shopping
            for species, rationale in shopping[item]
        )


def _visible(obj, caps):
    return (
        (not obj.hidden_flag_id or (caps.flags_known and obj.hidden_flag_id not in caps.flags))
        and (obj.live is None or not obj.live.invisible)
    )


def _pc_site(area, x, y):
    if "pokemoncenter" not in normalize_map_name(area.identity.name or ""):
        return False
    return area.tile(x, y).walkable and any(
        area.in_grid(x + dx, y + dy) and area.tile(x + dx, y + dy).interactive == "pc"
        for dx, dy in _ADJACENT
    )


def _encounter_site(area, x, y, method, caps):
    tile = area.tile(x, y)
    if method == "land":
        return tile.walkable and (tile.tall_grass or tile.encounter == "land")
    if method == "water":
        return tile.surfable and tile.encounter == "water"
    if method == "rock_smash":
        return tile.walkable and any(
            obj.role == "rock_smash" and _visible(obj, caps)
            and abs(x - obj.x) + abs(y - obj.y) == 1 for obj in area.objects
        )
    for dx, dy in _ADJACENT:
        if not area.in_grid(x + dx, y + dy):
            continue
        front = area.tile(x + dx, y + dy)
        if front.kind == "waterfall" or front.collision:
            continue
        if ((tile.walkable and tile.elevation == 3 and front.elevation not in (0, 3, 15)
             and front.terrain == "water") or (tile.surfable and front.surfable)):
            return True
    return False


def _resolve_route(label):
    """The resolved map key for a table map label, or ``None`` when it cannot be resolved.

    Unresolvable labels (synthetic tables in tests, maps outside the local index) carry no route;
    the ledger still keys them by species and method, and :meth:`DexFallback._ranking_caps` rearms
    the route-less entries once a ranking pass has observed the live signature.
    """
    from pokegent.goals.validate import resolve_map

    try:
        return resolve_map(label)
    except Exception:
        return None


def _proposal(species, kind, target, rationale):
    return {
        "objective_id": f"dex_{species}", "kind": kind, "target": target,
        "success_probes": [{"kind": "dex_owned", "species": species}],
        "rationale": f"Pokedex: {rationale}",
        "set_by": "fallback:dex",
    }
