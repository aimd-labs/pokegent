"""Live objective resolution shared by field and scripted navigation scenes."""

from __future__ import annotations

from dataclasses import replace

from pokegent.games.gen3.firered.maps import map_names
from pokegent.games.gen3.firered.maps.world import _commands
from pokegent.games.gen3.firered.rom.rom_cache import RomDataError
from pokegent.games.gen3.firered.rom.wild import ROD_ITEMS
from pokegent.goals.models import probe_leaves
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget, resolve_map

# Land/water are walked/surfed encounter tiles.  Fishing is a task-owned cast from a
# water-adjacent tile (Field: rod -> `field.fish`); it must be routable or every fish-only
# dex species (Gyarados #130, Seadra #117, ...) is reported "not supported" and dex hunting
# through water stalls.  The rod offer/executor/verifier already gate the physical cast.
_SUPPORTED_WILD_METHODS = frozenset({"land", "water", "fishing", "rock_smash", *ROD_ITEMS})

# Static legendaries have no wild-table rows but a fixed ROM map (pret FIRERED keys).
_STATIC_SOURCES: dict[int, tuple[tuple[int, int], str]] = {
    144: ((1, 87), "Seafoam Islands B4F"),  # Articuno
    145: ((1, 95), "Power Plant"),  # Zapdos
    146: ((1, 101), "Mt. Ember Summit"),  # Moltres
    150: ((1, 74), "Cerulean Cave B1F"),  # Mewtwo
    143: ((3, 30), "Route 12"),  # Snorlax; second sleeper in _STATIC_ALTERNATES
}
# Further fixed maps for a species, used once the earlier one's sleeper is gone (hide flag set).
_STATIC_ALTERNATES: dict[int, tuple[tuple[tuple[int, int], str], ...]] = {
    143: (((3, 34), "Route 16"),),
}


# Every map named in an unreachable-target reason costs frame context; four is enough to
# re-target by hand and the count of the remainder stays honest.
ELSEWHERE_HINT_LIMIT = 4


def _elsewhere_hint(sources, pinned: tuple[int, int]) -> str | None:
    """Name where else the species is obtainable, when the pinned map is a dead end.

    ``sources`` is the unresolved (map_key, methods) list for the species, so the rows
    outside ``pinned`` are exactly the re-target options.  Only methods the field lane can
    actually serve count; a species reachable only by trade is not an option here.
    """
    rows = []
    for map_key, methods in sources:
        if map_key == pinned:
            continue
        supported = methods & _SUPPORTED_WILD_METHODS
        if not supported:
            continue
        label = map_names.map_name(*map_key) or str(map_key)
        rows.append((label, ", ".join(sorted(supported))))
    if not rows:
        return None
    rows.sort()
    shown = rows[:ELSEWHERE_HINT_LIMIT]
    text = ", ".join(f"{label} ({methods})" for label, methods in shown)
    extra = len(rows) - len(shown)
    return f"{text} and {extra} more" if extra else text


def _static_source_gone(world, snapshot, map_key: tuple[int, int]) -> bool:
    """True when a ROM sleeper object on the map has its hide flag set in the snapshot."""
    flags = getattr(snapshot, "flags", None)
    reader = getattr(world, "map_reader", None)
    if flags is None or reader is None:
        return False
    result = reader.read_static(*map_key)
    state = result.state if result.usable else None
    return state is not None and any(
        obj.role == "snorlax" and obj.hidden_flag_id and flags.is_set(obj.hidden_flag_id)
        for obj in state.objects
    )



def _probe_map_navigation(snapshot, resolved: ResolvedObjective) -> ResolvedObjective:
    """Issue #1068: a map-less objective that carries a map_arrival probe is a trip there.

    A count-only dex objective names no species and no map, so nothing resolved a
    navigation target and the field builder emitted no route at all (live-1226 on
    Route 9 offered only edge:E back to Route 10 while the objective's success probe
    was Route 2).  The first probe map that is not the map the player stands on
    becomes the navigation target.
    """
    if resolved.objective.target.map is not None:
        return resolved
    state = getattr(snapshot, "map", None)
    here = None
    if state is not None and getattr(state, "identity", None) is not None:
        here = (state.identity.group, state.identity.number)
    for probe in probe_leaves(resolved.objective.success_probes):
        if probe.kind != "map_arrival":
            continue
        name = getattr(probe, "map", None)
        if not name:
            continue
        key = resolve_map(name)
        if key is None or key == here:
            continue
        group, number = key
        target = ResolvedTarget(
            group=group,
            number=number,
            map_name=map_names.map_name(group, number) or str(name),
        )
        return replace(resolved, navigation_target=target, navigation_reason=None)
    return resolved


def resolve_collect_navigation(snapshot, resolved: ResolvedObjective | None, world):
    """Resolve item and Pokemon acquisition objectives from the shared ROM index."""
    if resolved is not None and resolved.objective.target.encounter_method is not None:
        key = resolved.target.map_key
        method = resolved.objective.target.encounter_method
        return replace(
            resolved,
            navigation_map_keys=frozenset({key}),
            navigation_map_methods=((key, frozenset({method})),),
        ), ()
    if world is None or resolved is None:
        return resolved, ()
    is_collect_item = (
        resolved.objective.kind == "collect"
        and resolved.target.item is not None
    )
    dex_probe = next(
        (probe for probe in probe_leaves(resolved.objective.success_probes)
         if probe.kind == "dex_owned"), None
    )
    species = (
        resolved.target.species
        if resolved.objective.kind in {"collect", "dex"}
        else None
    )
    if dex_probe is not None:
        species = dex_probe.species
    if resolved.objective.kind == "dex" and species is not None and species > 151:
        species = world.tables.species_for_dex(species)
        if species is None:
            return replace(resolved, navigation_reason="national species mapping unavailable"), ()
    state = getattr(snapshot, "map", None)
    if (
        species is not None
        and resolved.objective.kind in {"collect", "dex"}
        and state is not None
        and resolved.target.map_key in (None, (state.identity.group, state.identity.number))
        and hasattr(world, "static_encounter_object")
    ):
        local_id = world.static_encounter_object(snapshot, species)
        if local_id is not None:
            target = ResolvedTarget(
                group=state.identity.group, number=state.identity.number,
                map_name=state.identity.name, npc=local_id, species=species,
            )
            return replace(resolved, navigation_target=target, navigation_reason=None), ()
    static_source = _STATIC_SOURCES.get(species) if species is not None else None
    if static_source is not None and species in _STATIC_ALTERNATES:
        remaining = [
            source
            for source in (static_source, *_STATIC_ALTERNATES[species])
            if not _static_source_gone(world, snapshot, source[0])
        ]
        if not remaining:
            name = world.tables.species_name(species)
            reason = f"no remaining static source for {name} ({species})"
            return replace(resolved, navigation_target=None, navigation_reason=reason), ()
        static_source = remaining[0]
    if static_source is not None:
        (group, number), map_name = static_source
        gone = getattr(world, "static_encounter_gone", None)
        if gone is not None and gone(snapshot, species, (group, number)):
            name = world.tables.species_name(species)
            reason = f"no remaining static source for {name} ({species})"
            return replace(resolved, navigation_target=None, navigation_reason=reason), ()
        target = ResolvedTarget(group=group, number=number, map_name=map_name, species=species)
        return replace(resolved, navigation_target=target, navigation_reason=None), ()
    is_wild = (
        species is not None
        and resolved.objective.kind in {"collect", "dex"}
        and hasattr(world, "wild_encounter_sources")
    )
    all_sources: tuple = ()
    if is_wild:
        all_sources = sources = world.wild_encounter_sources(species)
        if resolved.target.map_key is not None:
            sources = tuple(
                (map_key, methods)
                for map_key, methods in sources
                if map_key == resolved.target.map_key
            )
        supported_sources = tuple(
            (map_key, methods & _SUPPORTED_WILD_METHODS)
            for map_key, methods in sources
            if methods & _SUPPORTED_WILD_METHODS
        )
        maps = frozenset(map_key for map_key, _methods in supported_sources)
        if maps:
            return replace(
                resolved,
                navigation_map_keys=maps,
                navigation_map_methods=tuple(
                    (map_key, methods) for map_key, methods in supported_sources
                ),
                navigation_reason=None,
            ), ()
        name = world.tables.species_name(species)
        unsupported = tuple(
            (map_key, methods - _SUPPORTED_WILD_METHODS)
            for map_key, methods in sources
            if methods - _SUPPORTED_WILD_METHODS
        )
        if unsupported:
            methods = ", ".join(sorted({method for _, rows in unsupported for method in rows}))
            locations = ", ".join(
                map_names.map_name(*map_key) or str(map_key) for map_key, _ in unsupported
            )
            return replace(
                resolved,
                navigation_map_keys=frozenset(),
                navigation_reason=(
                    f"{name} ({species}) only via {methods} on {locations}: not supported"
                ),
            ), ()
        if resolved.target.map_key is None:
            reason = f"no ROM wild encounter table contains {name} ({species})"
        else:
            reason = (
                f"{name} ({species}) is not in the ROM wild table "
                f"for {resolved.target.map_name}"
            )
            # A pinned map that cannot serve the species is a dead end; naming the maps
            # that can turns it into a one-step re-target instead of a hunt.
            elsewhere = _elsewhere_hint(all_sources, resolved.target.map_key)
            if elsewhere:
                reason = f"{reason}; obtainable on {elsewhere}"
        if resolved.target.map_key is not None or not hasattr(world, "pokemon_gift_sources"):
            return replace(resolved, navigation_map_keys=frozenset(), navigation_reason=reason), ()
        # No wild table row at all: a gift-only species falls through to the gift scan below.
    is_pokemon = (
        species is not None
        and hasattr(world, "pokemon_gift_sources")
        and resolved.target.map_key is None
    )
    if not is_collect_item and not is_pokemon:
        return _probe_map_navigation(snapshot, resolved), ()
    if is_pokemon:
        sources = world.pokemon_gift_sources(snapshot, species)
        routable = tuple(source for source in sources if source.status not in {"used", "locked"})
        targets = {(source.map_key, source.object_id): source for source in routable}
        if len(targets) == 1:
            source = next(iter(targets.values()))
            target = ResolvedTarget(
                group=source.map_key[0],
                number=source.map_key[1],
                map_name=source.map_name,
                npc=source.object_id,
                species=source.species,
            )
            return replace(resolved, navigation_target=target, navigation_reason=None), sources
        reason = (
            f"Pokemon gift has {len(targets)} routable ROM targets"
            if sources
            else "no remaining ROM source for Pokemon gift"
        )
        return replace(resolved, navigation_target=None, navigation_reason=reason), sources
    sources = world.collect_sources(snapshot, resolved.target.item)
    if resolved.target.map_key is not None:
        further = tuple(s for s in sources if s.map_key == resolved.target.map_key)
        if not further:
            # The target names a map but no collect source for this item lives on it
            # (the source is elsewhere in the ROM). Leave routing unchanged rather than
            # emit a misleading "no source" reason for a legitimately off-map objective.
            return resolved, sources
        sources = further
    if len(sources) == 1:
        source = sources[0]
        locked_to_spawner = source.status == "locked" and source.spawned_by is not None
        # Scripted pedestal/trigger, not a talking NPC.  A locked collect source with no
        # spawner (spawned_by is None) is a hide-flag-hidden object (e.g. the Mt Ember Ruby
        # Path B5F gem, item 373, object 1 @(7,7), hide flag 138 SET): it is genuinely absent
        # from the live object list in-game, so an adjacent ``talk`` against it fires nothing
        # (before_hash==after_hash).  Resolve it to a TILE/trigger target (npc=None, stand on
        # the trigger tile) so the planner routes to the scripted interaction, never to ``talk``.
        scripted_trigger = (
            source.status == "locked"
            and source.spawned_by is None
            and source.kind == "npc"
            and source.x is not None
            and source.y is not None
        )
        if scripted_trigger:
            trigger = ResolvedTarget(
                group=source.map_key[0],
                number=source.map_key[1],
                map_name=source.map_name,
                x=source.x,
                y=source.y,
                npc=None,
                item=resolved.target.item,
            )
            return replace(resolved, navigation_target=trigger, navigation_reason=None), sources
        target_map = (
            source.spawner_map_key or source.map_key if locked_to_spawner else source.map_key
        )
        # Item balls are collected by standing on a neighbouring tile (abs delta 1) and
        # pressing A; the ball's own tile is blocked and not walkable. Resolve every
        # item_ball source to its local-id (npc) target with NO exact x/y, so the adapter
        # builds local_id and the planner's adjacent-tile matcher routes to a stand tile
        # instead of labelling the ball's tile a static wall.
        item_ball = source.kind == "item_ball"
        target = ResolvedTarget(
            group=target_map[0],
            number=target_map[1],
            map_name=(
                source.spawner_map_name or source.map_name if locked_to_spawner else source.map_name
            ),
            x=(
                None
                if locked_to_spawner or item_ball
                else source.x if source.x is not None else None
            ),
            y=(
                None
                if locked_to_spawner or item_ball
                else source.y if source.y is not None else None
            ),
            npc=(
                source.spawned_by
                if locked_to_spawner
                else source.object_id
                if source.kind in ("npc", "item_ball")
                else None
            ),
            item=resolved.target.item,
        )
        return replace(resolved, navigation_target=target, navigation_reason=None), sources
    reason = (
        f"collect item has {len(sources)} remaining ROM sources"
        if sources
        else "no remaining ROM source for collect item"
    )
    return replace(resolved, navigation_target=None, navigation_reason=reason), sources


def _city_root(key: tuple[int, int]) -> str:
    """The place a map belongs to: its pret name without the floor or the room.

    ``CeladonCity_DepartmentStore_4F`` and ``CeladonCity`` both belong to
    ``CeladonCity``; this is the same root errands uses to walk a named house.
    """
    return (map_names.map_name(*key) or str(key)).split("_")[0]


def _district_maps(city_key: tuple[int, int]) -> frozenset[tuple[int, int]]:
    """Every map id of the same city district as ``city_key``.

    A shop target can name the outdoor city while its goods are sold on a separate
    interior map of the same pret-named place.  CeladonCity (3,6) sells the elemental
    stones only on the Department Store floors (10,0)..(10,6): the district is all
    maps whose pret name root equals the city's, so the offer check and the planner
    both consult the merchants the player can actually reach there (#941).
    """
    try:
        sizes = map_names.group_sizes()
    except RomDataError:  # no local map index: no district is known, behave as before
        return frozenset()
    root = _city_root(city_key)
    return frozenset(
        (group, number)
        for group, size in enumerate(sizes)
        for number in range(size)
        if (_city_root((group, number))) == root
    )


def _mart_item_ids(world, key: tuple[int, int]) -> frozenset[int]:
    """The item ids any merchant on one map can sell, from its object scripts."""
    result = world.map_reader.read_static(*key)
    state = result.state if getattr(result, "usable", False) else None
    if state is None:
        return frozenset()
    return frozenset(
        item
        for obj in state.objects
        if obj.script_ptr
        for row in world._mart_lists(_commands(world.rom, obj.script_ptr))
        for item in row
    )


def _clerk_local_id(world, key: tuple[int, int], item: int) -> int | None:
    """The local id of the merchant on one map whose mart list carries ``item``."""
    result = world.map_reader.read_static(*key)
    state = result.state if getattr(result, "usable", False) else None
    if state is None:
        return None
    for obj in state.objects:
        if not obj.script_ptr:
            continue
        if any(
            item in row
            for row in world._mart_lists(_commands(world.rom, obj.script_ptr))
        ):
            return obj.local_id
    return None


def resolve_shop_navigation(snapshot, resolved: ResolvedObjective | None, world):
    """Resolve a shop objective to the merchant maps of its city district.

    A shop target names the outdoor city, but the mart can live on a separate
    interior map of the same place (Celadon City's elemental stones are sold by the
    Department Store 4F clerk, not on the city map).  Without district candidates the
    planner routes to the outdoor tile and stops, and the field offer check claims the
    item is not sold there (issue #941).  Mirror the wild/dex ``navigation_map_keys``
    mechanism: the candidates are exactly the district merchants whose ROM mart lists
    carry the item, so the planner routes inside and the offer check stays quiet.
    """
    if world is None or resolved is None or resolved.objective.kind != "shop":
        return resolved
    item = resolved.target.item
    city = resolved.target.map_key
    if not isinstance(item, int) or isinstance(item, bool) or city is None:
        return resolved
    sellers = frozenset(
        key for key in _district_maps(city) if item in _mart_item_ids(world, key)
    )
    if not sellers:
        return resolved  # no district merchant carries it: existing reasons still apply
    here = getattr(getattr(snapshot, "map", None), "identity", None)
    current = (here.group, here.number) if here is not None else None
    if current in sellers:
        clerk = _clerk_local_id(world, current, item)
        if clerk is not None:
            name = map_names.map_name(*current) or str(current)
            return replace(
                resolved,
                navigation_target=ResolvedTarget(
                    current[0], current[1], name, npc=clerk
                ),
                navigation_reason=None,
                navigation_map_keys=sellers,
            )
    return replace(
        resolved, navigation_target=None, navigation_reason=None,
        navigation_map_keys=sellers,
    )


__all__ = ["resolve_collect_navigation", "resolve_shop_navigation"]
