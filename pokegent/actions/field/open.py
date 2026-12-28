"""The open field: everything on the map is an option, and any tile is one ``tile:x:y`` away.

The rule is short on purpose. What can be chosen follows from the map in RAM alone; the objective
and the route only *mark* options and add text. So no gap in a route, a goal or a planner can take
an action away from the agent, and none of them needs a fallback of its own.

* doors, map edges, people, items, obstacles, signs, PCs, grass, water: one option each;
* ``tile:<x>:<y>``: walk to any reachable tile, on request (see :mod:`.direct`);
* the core controls (:mod:`.controls`) for single steps, buttons and field moves;
* ``map_view``: the surroundings as text, ``route``: the way to the objective and its next step.

Every option keeps its executor, revalidation against fresh RAM and verifier.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import islice
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from pokegent.actions.field import bike, direct, words
from pokegent.actions.field import evidence as E
from pokegent.actions.field import nav as N
from pokegent.actions.field import targets as T
from pokegent.actions.field.attempts import capability_signature, passing_flags
from pokegent.actions.field.boulder_options import boulder_options
from pokegent.actions.field.surf.options import surf_options
from pokegent.actions.field.surf.rules import surf_capability
from pokegent.games.gen3.firered.maps.map_behaviors import behavior_info
from pokegent.games.gen3.firered.maps.map_schema import MapState
from pokegent.goals import names
from pokegent.goals.validate import prefer_standing_floor
from pokegent.options.models import Form, Option, Risk, fingerprint
from pokegent.options.registry import BuildContext, FrameDraft, relevant_state_signature

if TYPE_CHECKING:
    from pokegent.actions.field.builder import FieldBuilder
    from pokegent.navigation.errands import Errands
    from pokegent.navigation.models import NavigationEdge, NavigationPlan

WALKING = frozenset({"walk", "bike", "ledge", "forced"})
#: tiles shown to each side of the player; the screen itself shows 7 and 5
VIEW_X, VIEW_Y = 12, 9
LEGEND = (
    "@ you, . floor, # blocked, \" tall grass, ~ water, v^<> one-way ledge, D door or exit, "
    "P person, i item, o obstacle, s sign"
)


def draft(builder: FieldBuilder, ctx: BuildContext) -> FrameDraft:
    """The frame of a free field. The caller has checked that map and player are readable."""
    snap, state = ctx.snapshot, ctx.snapshot.map
    player, ident = state.player, state.identity
    here = ident.group, ident.number
    objective, resolved = builder.current_objective(ctx)
    options = _map_options(builder, ctx, state, training=_trains_here(resolved, here, ident.name))
    forms: tuple[Form, ...] = (direct.TILES,)
    if ctx.scene.scene_id == E.FREE and builder.item_options is not None:
        medicine, bag = _bag(
            builder.item_options.build(snap, context="field"),
            lambda: builder.item_options.build(snap, context="field", summarize_teaching=False),
            _idle_machines(builder.item_options.catalog, snap))
        options, forms = options + medicine, forms + bag
    context: dict[str, Any] = {
        "map": T.pretty_map_name(ident.name),
        "map_view": map_view(state),
        "objective": objective.summary(resolved and resolved.target.what) if objective
        else "none set",
    }
    dex_rows = builder.dex_targets(objective, snap)
    if dex_rows:
        context["dex_targets"] = dex_rows
    if player.surfing or player.biking:
        context["mode"] = "surfing" if player.surfing else "biking"
    # What the world decides, not what is offered: a person walking past must not turn the
    # decision stale. The executor checks the chosen option itself against fresh RAM.
    now = fingerprint(
        ctx.scene.scene_id,
        map=list(here),
        at=[player.avatar_x, player.avatar_y, player.elevation],
        facing=player.facing,
        goal=[objective.objective_id, objective.revision] if objective else None,
        cap=capability_signature(snap),
        mode="open",
    )
    if resolved is not None and builder.navigation is not None:
        options, route = _route(builder, ctx, resolved, options)
        options, route = _not_again(ctx, now, options, route)
        if route:
            context["route"] = route
        builder.route.told = (objective and (objective.objective_id, objective.revision)), route
    return FrameDraft(
        options=tuple(sorted(options, key=_order)),
        state_fingerprint=now,
        context=context,
        deadline_ms=3000,
        forms=forms,
    )


def _trains_here(resolved: Any, here: tuple[int, int], here_name: str | None = None) -> bool:
    """A training goal for this map, or for no map in particular."""
    if resolved is None or resolved.objective.kind != "train":
        return False
    end = resolved.navigation_target or resolved.target
    if end.map_key is None or end.map_key == here:
        return True
    raw = getattr(getattr(resolved.objective, "target", None), "map", None)
    return bool(raw) and prefer_standing_floor(str(raw), here, standing_name=here_name) == here

def _map_options(
    builder: FieldBuilder, ctx: BuildContext, state: MapState, *, training: bool = False
) -> list[Option]:
    snap = ctx.snapshot
    nav = N.Navigator(state)
    search = nav.search()
    signature = capability_signature(snap)
    # A cave floor or open water shows no patch, so its run is a target only for a training goal.
    targets = T.enumerate_targets(
        state, nav, surf_capable=surf_capability(snap).available, training=training)  # fmt: skip
    options = builder.target_options(ctx, targets, nav, search, signature)
    if builder.world is not None:
        options = builder.name_options(options, snap)
    graph = builder.navigation.graph if builder.navigation is not None else None
    options = [
        option.model_copy(update={"label": words.label(option, state, snap, graph)})
        for option in options
    ]
    places = {target.option_id: target.at for target in targets if target.at is not None}
    for target in targets:  # a border is long: name the tile where this walk crosses it
        if target.kind == "edge" and (way := T.plan_target(nav, search, target)) is not None:
            places[target.option_id] = way.moves[-1].src
    options = [
        option.model_copy(
            update={"label": "{} at {},{}".format(option.label, *places[option.id])}
        )
        if option.id in places and option.facts["target"]["kind"] != "tile"
        else option
        for option in options
    ]
    options = _one_door(options, places)
    options += surf_options(
        snap, state, nav, search, ledger=builder.ledger, signature=signature,
        objective=None, resolved=None, graph=builder.graph,
    )  # fmt: skip
    options += boulder_options(
        builder.plans, snapshot=snap, state=state, options=options, objective=None,
        graph=builder.graph,
    )  # fmt: skip
    options += builder.travel_options(ctx, state)
    options += bike.options(snap, state, None)
    unique = {option.id: option for option in reversed(options)}
    return [_open(option) for option in unique.values()]


def _one_door(options: list[Option], places: dict[str, Any]) -> list[Option]:
    """Doors side by side into the same place are one entrance: the nearest of them."""
    kept, seen = [], []
    for option in sorted(options, key=_order):
        target = option.facts["target"]
        if target["kind"] == "warp" and option.id in places and not target.get("dynamic"):
            x, y = places[option.id]
            door = tuple(target.get("dest") or ()), option.chooseable
            beside = any(door == other and abs(x - at_x) + abs(y - at_y) == 1
                         for other, at_x, at_y in seen)  # fmt: skip
            seen.append((door, x, y))
            if beside:
                continue
        kept.append(option)
    return kept


_MEDICINE = {"heal_hp", "cure_status", "revive"}


def _idle_machines(catalog: Any, snap: Any) -> dict[str, tuple[str, str]]:
    """The TMs and HMs in the bag that teach nobody anything now: name -> move, and why."""
    out = {}
    for item in (entry.item_id for pocket in snap.bag or () for entry in pocket.items):
        move = catalog.tables.tmhm_move(item)
        if move is None:
            continue
        able = [mon for mon in snap.party if catalog.can_learn(item, mon.species) is True]
        knows = [mon for mon in able if any(known.move_id == move for known in mon.moves)]
        if len(able) == len(knows):
            number = item - 288
            out[f"HM{number - 50:02d}" if number > 50 else f"TM{number:02d}"] = (
                catalog.tables.move_name(move).title(),
                f"{' and '.join(mon.nickname for mon in knows)} already knows it" if knows
                else "nobody in the party can learn it")  # fmt: skip
    return out


def _bag(
    items: list[Option], lessons: Callable[[], list[Option]] = list,
    idle: Mapping[str, tuple[str, str]] = MappingProxyType({}),
) -> tuple[list[Option], tuple[Form, ...]]:
    """What helps a hurt Pokémon is listed; everything else in the bag is asked for by name.

    ``lessons`` gives every way to teach a move: who learns it, and what is forgotten for it.
    ``idle`` are the machines nobody has a use for now, and why.
    """
    teaches = [o for o in items if "teach_move" in o.facts.get("effect_classes", ())]
    items = [o for o in items if o not in teaches]
    usable = [option for option in items if option.chooseable]
    learnable = [option for option in teaches if option.chooseable]
    if not usable and not learnable:
        return [], ()
    useless = "".join(f"; {name} ({move}): {why}" for name, (move, why) in idle.items()
                      if name.startswith("HM") and "knows" not in why)  # fmt: skip
    now = [*dict.fromkeys(option.facts["item_name"] for option in usable)]
    machines = {option.facts["item_name"].upper(): option for option in learnable}
    now += [f"{name} ({one.facts['move_name']})" for name, one in machines.items()
            if name.startswith("HM")]  # fmt: skip
    if tms := sum(name.startswith("TM") for name in machines):
        now.append(f"{tms} TM{'s' * (tms > 1)}")
    now = ", ".join(now)

    def teach(name: str, who: str, move: str) -> Option | str:
        fits = [o for o in lessons() if o.chooseable and "forget_move" in o.facts
                and names.fold(o.facts["item_name"]) == names.fold(name)]  # fmt: skip
        if not fits:
            return f"{name}: nobody in the party can learn it."
        whom = dict.fromkeys(o.facts["target_name"] for o in fits)
        fits = [o for o in fits if _is(o, who)]
        if not fits:
            return f"{name}: who learns it? " + ", ".join(f"item:{name}:{one}" for one in whom)
        if not fits[0].facts["forget_move_name"]:  # there is room, so nothing is lost
            return fits[0]
        gone = {names.fold(o.facts["forget_move_name"]): o for o in fits}
        return gone.get(names.fold(move)) or (
            f"{who} knows four moves; which one does it forget? "
            + ", ".join(f"item:{name}:{who}:{o.facts['forget_move_name']}" for o in fits))

    def use(text: str) -> Option | str:
        name, _, who = re.sub(r" \([^()]*\)", "", text).partition(":")  # HM01 (Cut), as listed
        who, _, move = who.partition(":")
        found = [o for o in items if o.id == f"item:{text}"] or [
            o for o in items if names.fold(o.facts["item_name"]) == names.fold(name)
            and (not names.fold(who) or _is(o, who))
            and names.fold(move) in ("", names.fold(o.facts.get("move_name", "")))
        ]  # fmt: skip
        fits = [option for option in found if option.chooseable]
        if len(fits) == 1:
            return fits[0]
        if fits:
            return f"Which one? {', '.join(f'{o.id} ({o.label})' for o in fits)}"
        if machine := idle.get(name.strip().upper()):
            return f"{name} ({machine[0]}): {machine[1]}."
        why = next((o.facts["reason"] for o in found if o.facts.get("reason")), None)
        whom = [o.facts["target_name"] for o in items if o.facts.get("target_name")
                and names.fold(o.facts["item_name"]) == names.fold(name)]  # fmt: skip
        if not found and whom:
            wanted = f"{who} with {move}" if move else who
            why = f"no {wanted} in the party ({', '.join(dict.fromkeys(whom))})"
        if any(names.fold(o.facts["item_name"]) == names.fold(name) for o in teaches):
            return teach(name, who, move)
        return f"{name or 'That'}: {why or 'not in the bag, or of no use here'}. Usable now: {now}."

    medicine = [o for o in usable if _MEDICINE & set(o.facts.get("effect_classes", ()))]
    return [_open(option) for option in medicine], (
        Form("item:<name>[:<party member>[:<move>]]"
             if learnable or any("move_name" in o.facts for o in usable)
             else "item:<name>[:<party member>]",
             f"use something from the bag, now: {now}{useless}", use),
    )


def _is(option: Option, who: str) -> bool:
    """Whether the item goes to ``who``: by nickname, or by the name of the species."""
    called = (option.facts.get("target_name", ""), option.facts.get("target_species", ""))
    return names.fold(who) in {names.fold(name) for name in called if name}


def _open(option: Option) -> Option:
    """One of the always-available actions: never ranked away, capped or demoted.

    Touching something on the map commits to nothing here. Whatever cannot be undone (a starter,
    a fossil) is asked for by the game itself, and that prompt has its own typed confirmation.
    """
    facts = {k: v for k, v in option.facts.items() if k not in ("serves_goal", "irreversible")}
    update: dict[str, Any] = {"facts": {**facts, "core_control": True}}
    if facts.pop("starter_choice", False):
        name = facts.get("species_name", "a Pokémon")
        update |= {
            "facts": {**facts, "core_control": True},
            "label": option.label.replace("Choose ", "Look at the Poké Ball with ", 1),
            "description": f"Walk to the Poké Ball with {name} and press A.",
            "irreversible": False,
            "semantic_prompt": None,
            "effect_description": None,
            "risk": Risk.NORMAL,
        }
    return option.model_copy(update=update)


def _order(option: Option) -> tuple[bool, int, str]:
    steps = option.facts.get("steps")
    on_route = option.facts.get("next_route_step") is True
    return not on_route, steps if isinstance(steps, int) else 999, option.id


# -- the route is a hint -----------------------------------------------------------------------


@dataclass(frozen=True)
class Detour:
    """Something to do before the objective, because the way there is closed until then."""

    errand: Any
    deed: Any
    label: str
    why: str


#: steps beside the planned way from which somebody simply walks back to it
NEARBY = 8


class Route:
    """The way to the objective, planned once and then followed.

    A step along the route leaves the rest of it as it was, so the plan is only searched again
    when the player left it, an action failed, or something it depends on changed. A plan that
    is out of date costs a detour, never a wrong input: every option is checked on its own.
    """

    def __init__(self) -> None:
        self._key: object = None
        self._asked: frozenset[int] = frozenset()
        self._plan: NavigationPlan | None = None
        self._at: dict[tuple[tuple[int, int], int, int], int] = {}
        self._errands: Errands | None = None
        self._failed: Any = None
        #: what the player looked at so far, and in which order
        #: the objective and the route as last shown on the field
        self.told: tuple[Any, Mapping[str, Any]] = None, {}
        self.looked_at: Mapping[tuple[str, int, int], tuple[int, frozenset[int]]] = {}
        #: what has to be done first, because the way is closed until then
        self.detour: Detour | None = None
        self.ends: str | None = None
        #: field moves the way needs and somebody in the party has yet to learn
        self.lessons: tuple[str, ...] = ()

    def errand(self, world: Any, snapshot: Any, resolved: Any) -> Any:
        """``resolved`` with the person or the maps the objective ends at."""
        if world is None:
            return resolved
        if self._errands is None or self._errands.world is not world:
            from pokegent.navigation.errands import Errands

            self._errands = Errands(world)
        return self._errands.resolve(snapshot, resolved)

    def guide(self, builder: Any, snapshot: Any, resolved: Any) -> NavigationPlan | None:
        """The same route for a screen which opened on the way."""
        if resolved is None or snapshot.map is None or snapshot.map.player is None:
            return None
        resolved = self.errand(builder.world, snapshot, resolved)
        return self.plan(builder.navigation, snapshot, resolved)

    def plan(
        self, navigation: Any, snap: Any, resolved: Any, failed: Any = None
    ) -> NavigationPlan | None:
        self._failed = self._failed if failed is None else failed
        state = snap.map
        map_key = state.identity.group, state.identity.number
        position = map_key, state.player.avatar_x, state.player.avatar_y
        # Late: the navigation package imports this one while it loads.
        from pokegent.navigation.capabilities import from_snapshot
        from pokegent.navigation.story import teachable

        facts = from_snapshot(snap)
        navigation = navigation.among_people
        key = (
            resolved.objective.objective_id,
            resolved.objective.revision,
            resolved.navigation_target,
            resolved.navigation_map_keys,
            facts.capabilities,
            facts.items,
            facts.visited_maps,
            facts.strength_active,
            teachable(facts),
            facts.biking,
            self._failed,
            sum(when for when, _ in self.looked_at.values()),
        )
        if (key, self._answers(facts)) == self._key and self._plan is not None and (
            position in self._at or self._back_on_the_way(navigation.graph, state, facts)
        ):  # fmt: skip
            rest = self._plan.route[self._at[position]:]
            return replace(self._plan, start=rest[0].source, route=rest,
                           cost=sum(edge.cost for edge in rest))  # fmt: skip
        # No budget: a search that gives up half way sends the player in circles, and it runs once.
        # A species goal plans to its wild maps; a count/hunt-all goal standing on its target map
        # (issue #901: a sealed Safari Zone has no reachable exit) must still route to a wild tile
        # inside the zone instead of serving a cost-0 empty plan the agent then bashes borders on.
        # Dex-only: a collect-with-item goal on its target map must keep the item plan, not grass
        # (#917 item 3).
        to_grass = (
            resolved.target.species is not None
            and map_key in resolved.navigation_map_keys
        ) or (
            getattr(resolved.objective, "kind", None) == "dex"
            and resolved.target.species is None
            and resolved.target.map_key is not None
            and map_key == resolved.target.map_key
        )
        search = navigation.plan_to_grass if to_grass else navigation.plan
        navigation.graph.hopeless = frozenset()
        navigation.graph.teachable = missing = teachable(facts)
        absent = navigation.graph.story.appears(resolved.target, facts)
        if absent:  # nobody to walk to yet: first what makes the person appear
            search = navigation.plan
            resolved = navigation.graph.story.errand(absent[0], resolved)
        plan = whole = search(snap, resolved)
        stuck, plan = self._first_things_first(navigation, snap, resolved, plan, facts)
        ends = self.ends
        while stuck - navigation.graph.hopeless and len(navigation.graph.hopeless) < 8:
            # What opens this way lies behind it: is there another one?
            navigation.graph.hopeless |= stuck
            navigation._plan_cache.clear()
            stuck, plan = self._first_things_first(
                navigation, snap, resolved, search(snap, resolved), facts)
        if stuck:
            plan, self.detour, self.ends = whole, None, ends
        if absent:
            first = ", then ".join(map(navigation.graph.story.say, absent))
            why = f"who you look for is not there yet and comes after: {first}"
            then = self.detour
            self.ends = first
            self.detour = Detour(
                then.errand if then else resolved, then.deed if then else absent[0],
                then.label if then else navigation.graph.story.say(absent[0]),
                f"{why}. {then.why}" if then else why)
        self.lessons = tuple(dict.fromkeys(
            need.key for edge in (plan.route if plan is not None else ())
            for need in edge.requirements if need.key in missing))  # fmt: skip
        # The search itself finds out what matters, so that is compared as of now.
        self._asked = navigation.graph.asked() | navigation.graph.story.asked
        self._key, self._plan, self._at = (key, self._answers(facts)), None, {}
        if plan is not None and plan.route:
            self._plan = plan
            self._follow(plan.route)
        return plan

    def _answers(self, facts: Any) -> tuple[frozenset[int], tuple[tuple[int, int], ...]]:
        """The flags and script variables that the remembered route depends on. The game sets
        many others on the way, for the name shown at a border for example."""
        return facts.flags & self._asked, tuple(
            row for row in facts.vars if row[0] in self._asked)

    def _back_on_the_way(self, graph: Any, state: MapState, facts: Any) -> bool:
        """A few steps beside the planned way, as after a border crossed one tile further on:
        walk back to it, where it is shortest, instead of searching the world again."""
        player = state.player
        start = graph.node((state.identity.group, state.identity.number),
                           player.avatar_x, player.avatar_y)  # fmt: skip
        ways: dict[Any, tuple[NavigationEdge, ...]] = {start: ()}
        for node in (queue := [start]):
            for edge in graph.edges_from(node, facts, live=state) if (
                    len(ways[node]) < NEARBY) else ():
                if edge.kind == "walk" and edge.available and edge.destination not in ways:
                    ways[edge.destination] = *ways[node], edge
                    queue.append(edge.destination)
        route = self._plan.route
        joins = [(len(way) + len(route) - at, way, at) for node, way in ways.items()
                 if (at := self._at.get((node.map_key, node.x, node.y))) is not None]  # fmt: skip
        if not joins:
            return False
        _length, way, at = min(joins, key=lambda join: join[0])
        self._follow((*way, *route[at:]))
        return True

    def _follow(self, route: tuple[NavigationEdge, ...]) -> None:
        self._plan, self._at = replace(self._plan, start=route[0].source, route=route), {}
        for index, edge in enumerate(route):
            node = edge.source
            self._at.setdefault((node.map_key, node.x, node.y), index)

    def tried(self, graph: Any, snap: Any) -> dict[tuple[tuple[int, int], tuple[int, int]], int]:
        """What was looked at so far, by its place. A puzzle that moved on starts afresh: where
        the first switch was not, the second may well be."""
        now = passing_flags(getattr(snap, "flags", None))
        return {((group, number), (event.x, event.y)): when
                for (option, group, number), (when, flags) in self.looked_at.items()
                if flags == now
                for event in graph.maps[group, number].bg_events
                if option == f"sign:{event.index}"}  # fmt: skip

    def _first_things_first(
        self, navigation: Any, snap: Any, resolved: Any, plan: NavigationPlan | None, facts: Any
    ) -> tuple[frozenset[str], NavigationPlan | None]:
        """While something is closed on the way: the way to what opens it, as the scripts tell.

        First the requirements nobody can bring from here, when there are any.
        """
        self.detour = self.ends = None
        story, near = navigation.graph.story, plan and plan.start.map_key
        reasons: list[str] = []
        errand = deed = None
        closed: set[str] = set()
        beyond: set[Any] = set()
        known = None  # what would open it, though no way there is known
        tried = self.tried(navigation.graph, snap)
        while plan is not None and len(beyond) < 8:
            at = next(_gates(plan), None)
            if at is None:
                break
            gate = plan.route[at]
            needs = frozenset(need.key for need in gate.requirements if not need.met)
            closed |= needs
            chain = story.opens(gate, facts, near, frozenset(beyond), tried)
            if not chain:
                self.ends = self.ends or known
                return needs, plan
            place = T.pretty_map_name(gate.source.map_key)
            first = ", then ".join(map(story.say, chain))
            next_errand = story.errand(chain[0], resolved)
            way = navigation.plan(snap, next_errand)
            gates = {need.key for i in _gates(way) for need in way.route[i].requirements
                     if not need.met} if way is not None else set()  # fmt: skip
            if way is None or (way.cost is None and not way.route) or gates & closed:
                beyond.add(chain[0].source)  # it lies behind what it would open
                known = known or (first if way is None or not way.route else None)
                continue
            text = navigation.obstacle_text(plan, at, snapshot=snap)
            reasons.append(f"{place}: {text}. This ends after: {first}")
            self.ends = self.ends or first
            errand, deed, plan = next_errand, chain[0], way
        if plan is not None and next(_gates(plan), None) is not None:
            return needs, plan
        if deed is not None:
            self.detour = Detour(errand, deed, story.say(deed), ". ".join(reasons))
        return frozenset(), plan


def _gates(plan: NavigationPlan) -> Iterator[int]:
    """The steps something else has to open first; a choice is made on the spot."""
    from pokegent.navigation.models import CHOICE_REQUIREMENTS

    for index, edge in enumerate(plan.route):
        if any(not need.met and need.key not in CHOICE_REQUIREMENTS for need in edge.requirements):
            yield index


def _route(
    builder: FieldBuilder, ctx: BuildContext, resolved: Any, options: list[Option]
) -> tuple[list[Option], dict[str, Any]]:
    """The way to the objective up to its last action, and the option which goes on with it."""
    snap, state = ctx.snapshot, ctx.snapshot.map
    resolved = builder.route.errand(builder.world, snap, resolved)
    last = _last_action(builder, resolved, options, state)
    if last is not None:
        return _marked(options, last), {"next": last.label, "option": last.id}
    if resolved.navigation_reason is not None and resolved.navigation_target is None:
        return options, {"blocked": resolved.navigation_reason}
    plan = builder.route.plan(builder.navigation, snap, resolved, _newest(ctx.recent_failed))
    if plan is None:
        return options, {}
    detour = builder.route.detour
    if builder.route.lessons:
        options, route = _mark_route(builder, plan, options, state, snap)
        return options, {**route, "first": _lessons(builder, snap)}
    if detour is None:
        return _mark_route(builder, plan, options, state, snap)
    last = _last_action(builder, detour.errand, options, state, detour.deed.source)
    if last is not None:
        return _marked(options, last), {
            "next": last.label, "option": last.id, "why": detour.why}  # fmt: skip
    options, route = _mark_route(builder, plan, options, state, snap)
    return options, {**route, "first": detour.label, "why": detour.why}


def _lessons(builder: FieldBuilder, snap: Any) -> str:
    """What the way still needs somebody to learn, with the options that teach it."""
    from pokegent.navigation.story import FIELD_MOVES

    every = [] if builder.item_options is None else [
        option for option in builder.item_options.build(
            snap, context="field", summarize_teaching=False)
        if option.chooseable and "forget_move" in option.facts]  # fmt: skip
    said = []
    for move in builder.route.lessons:
        machine = FIELD_MOVES[move][0]
        able = [o.facts for o in every if o.facts["item_id"] == machine]
        name = f"HM{machine - 338:02d}"
        who = dict.fromkeys(f"item:{name}:{facts['target_name']}" for facts in able)
        nobody = "nobody in the party can learn it"
        if not who:
            boxed = _boxed_learners(builder, snap, machine)
            nobody += f"; in the PC: {', '.join(boxed)}" if boxed else ", so catch somebody who can"
        said.append(f"teach {move.replace('_', ' ').title()} ({name}, in your bag): "
                    + (" or ".join(who) or nobody))  # fmt: skip
    return "; ".join(said)


def _boxed_learners(builder: FieldBuilder, snap: Any, machine: int, limit: int = 4) -> list[str]:
    """Who in the PC can learn it: a player remembers whom they put there."""
    storage, items = getattr(snap, "storage", None), builder.item_options
    if storage is None or items is None:
        return []
    able = (f"{mon.nickname} (box {number})" for number, box in enumerate(storage.boxes, 1)
            for mon in box if mon is not None
            and items.catalog.can_learn(machine, mon.species) is True)  # fmt: skip
    return list(islice(dict.fromkeys(able), limit))


def _not_again(
    ctx: BuildContext, now: str, options: list[Option], route: dict[str, Any]
) -> tuple[list[Option], dict[str, Any]]:
    """A step that failed here stays choosable, but is not the next one while nothing changed."""
    failed = next((
        row for row in reversed(ctx.recent_failed)
        if row.get("option_id") == route.get("option") and row.get("state_fingerprint") == now
        and not row.get("interrupted_scene")
        and row.get("relevant_state") == relevant_state_signature(ctx.snapshot)
    ), None)  # fmt: skip
    if failed is None or "option" not in route:
        return options, route
    said = f"\"{route['next']}\" just failed here ({failed.get('failure_reason') or 'no effect'})"
    rest = {key: value for key, value in route.items() if key not in ("next", "option")}
    dropped = ("next_route_step", "route_step", "on_route", "route_relation")
    return [
        option if option.id != route["option"] else option.model_copy(update={
            "facts": {key: value for key, value in option.facts.items() if key not in dropped}})
        for option in options
    ], {**rest, "blocked": said}  # fmt: skip


def _last_action(
    builder: FieldBuilder, resolved: Any, options: list[Option], state: MapState,
    source: Any = None,
) -> Option | None:  # fmt: skip
    """The offered option that fulfils the objective: talk to the nurse, walk in the grass."""
    here = state.identity.group, state.identity.number
    here_name = getattr(state.identity, "name", None)
    goal = resolved.target
    end = resolved.navigation_target or goal
    species = goal.species if resolved.objective.kind in ("collect", "dex") else None
    if species is not None and species > 151 and builder.world is not None:
        species = builder.world.tables.species_for_dex(species)

    def fulfils(option: Option) -> bool:
        facts = option.facts
        target = facts.get("target", {})
        kind = target.get("kind")
        if species is not None and here in resolved.navigation_map_keys:
            return species in facts.get("encounter_species", ())
        if resolved.objective.kind == "train":
            return kind == "grass" and _trains_here(resolved, here, here_name)
        if goal.item is not None and kind == "item" and facts.get("item_id") == goal.item:
            return True
        if end.map_key != here:
            return False
        if source is not None and source.kind == "thing":
            at = next(((bg.x, bg.y) for bg in state.bg_events if bg.index == target.get("bg")),
                      (target.get("x"), target.get("y")))  # fmt: skip
            return kind in ("sign", "pc") and at == source.at
        if end.npc is not None:
            return kind in ("npc", "obstacle") and target.get("local_id") == end.npc
        return end.warp is not None and kind == "warp" and target.get("index") == end.warp

    fulfilling = [option for option in options if option.chooseable and fulfils(option)]
    return min(fulfilling, key=_order, default=None)


def _marked(
    options: list[Option], chosen: Option, more: Mapping[str, Any] = MappingProxyType({})
) -> list[Option]:
    marked = chosen.model_copy(update={"facts": {
        **chosen.facts, **more, "next_route_step": True, "route_step": True, "on_route": True,
        "route_relation": "next route step",
    }})  # fmt: skip
    return [marked if option.id == chosen.id else option for option in options]


def _mark_route(
    builder: FieldBuilder,
    plan: NavigationPlan,
    options: list[Option],
    state: MapState,
    snap: Any,
) -> tuple[list[Option], dict[str, Any]]:
    """Mark the option which performs the next step, or offer the walk which leads up to it."""
    navigation = builder.navigation
    here = state.identity.group, state.identity.number
    plan = navigation._use_live_elevator_exit(snap, plan, options)
    steps = plan.route
    at = next((i for i, edge in enumerate(steps) if edge.unmet or edge.kind not in WALKING), None)
    action = None if at is None else steps[at]
    walk = steps[:at]
    chosen = _performing(navigation, plan, action, options, here)
    route: dict[str, Any] = {}
    places = navigation.among_people.graph.story.hiding_places(
        here, action.target_dict()["flag"]
    ) if action is not None and action.kind == "toggle" else ()  # fmt: skip
    if places:
        chosen = _untried(builder, options, places, state, snap) or chosen
        route["why"] = f"one of {len(places)} to try, only the game knows which"
    elif action is not None and action.kind == "toggle" and chosen is not None:
        route["next"] = f"{chosen.label}: a switch, answer YES to press it"
    if plan.cost is None and not steps:
        there = T.pretty_map_name(plan.target.map_key)
        needs = "; ".join(dict.fromkeys(plan.unmet))
        route["blocked"] = f"no way to {there} is known from here" + (f": {needs}" * bool(needs))
    elif action is not None and action.unmet and chosen is None:
        route["blocked"] = _closed(builder, plan, at, snap)
        if any(need.key.startswith("person:") for need in action.requirements if not need.met):
            return options, route  # walking up to somebody who will not move helps nobody
    elif not steps and chosen is None:
        person = plan.target.local_id is not None
        route["blocked" if person else "next"] = (
            "the person cannot be reached from here" if person else "you are there")
    trigger = _stepped_on(action, here) if chosen is None else None
    if trigger is not None:  # who stands in front of it still has the step itself to take
        chosen = next((o for o in options if o.id == "tile:{}:{}".format(*trigger)), None)
        if chosen is None:
            chosen = direct.tile_option(*trigger)
            options = [*options, chosen]
        route["next"] = builder.route_step_label(action)
    elif chosen is None and walk:
        end = walk[-1].destination
        chosen = next((o for o in options if o.id == f"tile:{end.x}:{end.y}"), None)
        if chosen is None and end.map_key == here:
            chosen = direct.tile_option(end.x, end.y)
            options = [*options, chosen]
        if action is not None and not action.unmet:
            route["next"] = builder.route_step_label(action)
        elif action is None and plan.target.local_id is not None and chosen is not None:
            somebody = words.somebody(navigation.graph.state(plan.target.map_key),
                                      plan.target.local_id)  # fmt: skip
            route["next"] = f"{chosen.label}, up to {somebody}"
    if chosen is not None:
        route.setdefault("next", chosen.label)
        if action is not None and chosen.facts.get("target", {}).get("kind") == "item":
            route["why"] = "it lies in the way"
    if action is not None and (ahead := _maps_ahead(navigation, steps)):
        route["then"] = ahead
    later = next((i for i, edge in enumerate(steps) if edge.unmet and i != at), None)
    if later is not None and "blocked" not in route:
        place = T.pretty_map_name(steps[later].source.map_key)
        route["later"] = f"{place}: {_closed(builder, plan, later, snap)}"
    if "counted trainer" in (plan.blocked_route_fact or "") and "blocked" not in route:
        route["why"] = "a door on the way opens once its guards are beaten"
    if chosen is None:
        return options, route
    route["option"] = chosen.id
    return _marked(options, chosen, _shore(action)), route


def _stepped_on(
    action: NavigationEdge | None, here: tuple[int, int]
) -> tuple[int, int] | None:
    """The tile whose script lets the player pass (a guard's line, a gate that asks for a badge)."""
    if action is None or action.kind != "gate" or action.unmet or action.source.map_key != here:
        return None
    target = action.target_dict()
    if target.get("role") != "script_gate" or target.get("local_id"):
        return None  # a person or a door is not walked onto
    line, end = target["at"], action.destination
    if line == (action.source.x, action.source.y):  # already on it
        return (end.x, end.y) if end.map_key == here else None
    return line


def _untried(
    builder: FieldBuilder, options: list[Option], places: list[Any], state: MapState, snap: Any
) -> Option | None:
    """Of the places something may be hidden in: the one not looked at for longest, then nearest."""
    tried = builder.route.tried(builder.navigation.graph, snap)
    here = state.identity.group, state.identity.number
    at = {f"sign:{event.index}": (event.x, event.y) for event in state.bg_events}
    return min(
        (option for option in options if option.chooseable and at.get(option.id) in places),
        key=lambda option: (tried.get((here, at[option.id]), 0), option.facts.get("steps", 999)),
        default=None)  # fmt: skip


def _newest(failed: Sequence[Mapping[str, Any]]) -> tuple[Any, ...] | None:
    """The last failed action: a new one is a reason to look for the way again. The list being
    empty is none, since a screen is also read without it."""
    if not failed:
        return None
    return len(failed), failed[-1].get("option_id"), failed[-1].get("state_fingerprint")


def _shore(action: NavigationEdge | None) -> dict[str, Any]:
    """Where the route enters or leaves the water: at the nearest shore it may lead back out."""
    if action is None or action.stable_key.startswith("edge:"):
        return {}
    if action.kind == "surf":
        at, face = action.source, action.direction
    elif action.kind == "dismount":
        at, face = action.destination, None
    else:
        return {}
    return {"planned_approach": {"stand": [at.x, at.y], "face": face}}


def _closed(builder: FieldBuilder, plan: NavigationPlan, at: int, snap: Any) -> str:
    text = builder.navigation.obstacle_text(plan, at, snapshot=snap)
    first = next((i for i, edge in enumerate(plan.route) if edge.unmet), None)
    return f"{text}. This ends after: {builder.route.ends}" * (
        builder.route.ends is not None and at == first) or text  # fmt: skip


def _performing(
    navigation: Any,
    plan: NavigationPlan,
    action: NavigationEdge | None,
    options: Iterable[Option],
    here: tuple[int, int],
) -> Option | None:
    def performs(option: Option) -> bool:
        if action is not None:
            at = plan.route.index(action)
            return navigation._matches(option, action, plan, gate_index=at)
        return (
            plan.target.local_id is not None
            and plan.target.map_key == here
            and option.facts.get("target", {}).get("local_id") == plan.target.local_id
        )

    return next((option for option in options if option.chooseable and performs(option)), None)


def _maps_ahead(navigation: Any, route: Iterable[NavigationEdge]) -> list[str]:
    names: list[str] = []
    for edge in route:
        if edge.destination.map_key == edge.source.map_key:
            continue
        reached = navigation.graph.state(edge.destination.map_key)
        if reached is not None:
            names.append(T.pretty_map_name(reached.identity.name))
    return names[:6]


# -- the map as text ---------------------------------------------------------------------------


def map_view(state: MapState) -> dict[str, Any]:
    """The tiles around the player, one character each, with the coordinates of the corner."""
    player = state.player
    left = max(0, player.x - VIEW_X)
    top = max(0, player.y - VIEW_Y)
    right = min(state.layout.width, player.x + VIEW_X + 1)
    bottom = min(state.layout.height, player.y + VIEW_Y + 1)
    marks: dict[tuple[int, int], str] = {}
    for event in state.bg_events:
        if event.kind == "sign":  # a hidden item stays hidden
            marks[(event.x, event.y)] = "s"
    for warp in state.warps:
        marks[(warp.x, warp.y)] = "D"
    for obj in state.objects:
        if obj.hidden_flag_set is True or (obj.live is not None and obj.live.invisible):
            continue
        marks[(obj.x, obj.y)] = _OBJECT_MARKS.get(obj.role, "o")
    marks[(player.x, player.y)] = "@"
    rows = [
        "".join(marks.get((x, y)) or _terrain(state, x, y) for x in range(left, right))
        for y in range(top, bottom)
    ]
    drawn = set("".join(rows))
    legend = LEGEND + "".join(f", {text}" for signs, text in _FLOORS if drawn & set(signs))
    return {"left": left, "top": top, "rows": rows, "legend": legend}


_OBJECT_MARKS = {"npc": "P", "trainer": "P", "item_ball": "i"}
_LEDGES = {"S": "v", "N": "^", "W": "<", "E": ">"}
_CARRIES = {"S": "↓", "N": "↑", "W": "←", "E": "→"}
#: floors which move the player on, explained only where there are some
_FLOORS = (
    ("↓↑←→", "↑↓←→ floor that carries you that way until a wall or a stop tile"),
    ("x", "x stop tile"),
    ("=", "= ice, you slide on"),
)


def _terrain(state: MapState, x: int, y: int) -> str:
    info = behavior_info(state.behavior(x, y))
    if info.ledge is not None:
        return _LEDGES[info.ledge]
    if info.forced is not None and not info.waterfall:
        return _CARRIES[info.forced]
    if info.surfable:
        return "~"
    if state.collision(x, y):
        return "#"
    if info.kind == "stop_spin":
        return "x"
    if info.ice:
        return "="
    return '"' if info.tall_grass else "."
