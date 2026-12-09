"""The ``boulder_plan:<map>:<goal>`` options of ``field.free`` and the plan cache they share
with the macro.

One option per goal of the current map that the planner (``boulders.py``) can reach:

* ``switch:<x>:<y>``: roll a boulder onto the floor switch (opens the barrier its script opens);
* ``hole:<x>:<y>``: roll a boulder into the hole (it falls to the floor below);
* ``warp:<index>`` / ``edge:<dir>``: clear the way to an exit that the boulders block (a switch
or a few
  pushes make it reachable).

The option stays on ``field.free`` (the field family owns that scene and the arming option
``strength:<id>`` is already there); the catalog scene ``special.strength_puzzle`` is NOT
claimed because
the options need no puzzle UI of their own: the board is the overworld. Facts (also in the English
description, because the model sees nothing else): ``pushes``, ``walk`` (steps between pushes),
``armed``
(Strength is active on this map load), ``activations`` (1 when the macro has to arm Strength
first and
the dialog family has to answer the prompt), ``opens`` / ``drops``, ``unlocks`` (exits that become
reachable), ``depends_on`` (a drop on another floor that a hidden boulder waits for),
``serves_goal``.

An unsolvable goal is a diagnostic with a typed reason, never silently absent: ``no_boulder``
(nothing
movable: all hidden / pinned), ``unsolvable`` (the search space is exhausted), ``search_bound``
(the state
bound was hit), ``missing_capability`` (no Strength carrier or no Rainbow badge).
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping
from typing import Any

from pokegent.actions.field.boulders import BoulderWorld, Goal, NoPlan, Plan
from pokegent.actions.field.capabilities import field_capability
from pokegent.games.gen3.firered.maps.map_boulders import armed, boulders, puzzles
from pokegent.games.gen3.firered.maps.map_schema import MapState
from pokegent.navigation.routing import MapGraph
from pokegent.navigation.serving import serves_goal
from pokegent.options.models import Legality, Option, Risk
from pokegent.options.render import register_fact_renderer, render_facts

PUSH_BOULDERS = "field.push_boulders"
PC_BOULDER = "field.boulder_progress"
VERB = "PUSH_BOULDER"
MAX_CACHE = 48


def _r_boulder(f: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    pushes = f.get("pushes")
    if isinstance(pushes, int) and not isinstance(pushes, bool):
        out.append(f"{pushes} boulder push{'es' if pushes != 1 else ''}")
        if isinstance(f.get("walk"), int):
            out.append(f"{f['walk']} steps of walking between the pushes")
    if f.get("armed") is True:
        out.append("Strength is already active on this floor")
    elif f.get("armed") is False and pushes is not None:
        out.append("arms Strength first (a yes/no question follows)")
    if f.get("opens"):
        out.append("a boulder on the floor switch opens the barrier next to it")
    if f.get("drops"):
        out.append("the boulder falls through the hole to the floor below")
    names = f.get("unlocks_names")
    if isinstance(names, (list, tuple)) and names:
        out.append("makes reachable: " + ", ".join(str(n) for n in names))
    dep = f.get("depends_on")
    if isinstance(dep, str) and dep:
        out.append(f"the boulder it needs only appears after a boulder drops through {dep}")
    return out


register_fact_renderer("boulder", _r_boulder)


class BoulderPlans:
    """Worlds and plans, cached: a plan only changes when the boulders, the opened switches or the
    walkable region of the player change (bounded, deterministic)."""

    def __init__(self, max_entries: int = MAX_CACHE) -> None:
        self.max_entries = max_entries
        self._plans: OrderedDict[tuple, dict[Goal, Plan | NoPlan]] = OrderedDict()
        self._worlds: dict[tuple, BoulderWorld] = {}

    def world(self, state: MapState) -> BoulderWorld:
        """A world for ``state``; the heavy adjacency / push caches are shared per static layout."""
        world = BoulderWorld.from_state(state)
        ident = state.identity
        fixed = tuple(sorted(world.fixed.items()))
        key = (ident.group, ident.number, hash(state.grid.blocks), fixed)
        old = self._worlds.get(key)
        if old is not None:
            world.share_caches(old)
        else:
            if len(self._worlds) >= 8:
                self._worlds.pop(next(iter(self._worlds)))
            self._worlds[key] = world
        return world

    def plans(
        self, state: MapState, world: BoulderWorld, exits: tuple[Goal, ...]
    ) -> dict[Goal, Plan | NoPlan]:
        positions, mask = world.initial()
        region = world.region(mask, positions, world.start_node())
        ident = state.identity
        fixed = tuple(sorted(world.fixed.items()))
        key = (
            ident.group,
            ident.number,
            hash(state.grid.blocks),
            fixed,
            positions,
            mask,
            min(region.dist),
            exits,
        )
        got = self._plans.get(key)
        if got is None:
            got = world.plan_all(exits)
            self._plans[key] = got
            while len(self._plans) > self.max_entries:
                self._plans.popitem(last=False)
        else:
            self._plans.move_to_end(key)
        return got


Tile2 = tuple[int, int]


def _exit_tile(goal: Goal, state: MapState, options: list[Option]) -> Tile2 | None:
    """The overworld tile of the exit ``goal`` (a step-warp door / edge), or ``None`` when unknown.

    A warp/edge option only carries coordinates when the navigation graph resolved its tile.  When
    we cannot locate the exit we must NOT claim its gate is a proven boulder gate: absence of the
    tile is unknown evidence, not proof.
    """
    ident = state.identity
    if goal.kind == "warp":
        oid = f"warp:{ident.group}:{ident.number}:{goal.key[0]}"
    elif goal.kind == "edge":
        conn = next((c for c in state.connections if c.direction == goal.key[0]), None)
        oid = f"edge:{goal.key[0]}:{conn.dest_group}:{conn.dest_number}" if conn else ""
    else:
        return None
    for o in options:
        if o.id != oid:
            continue
        t = o.facts.get("target", {})
        if isinstance(t, dict) and "x" in t and "y" in t:
            try:
                return (int(t["x"]), int(t["y"]))
            except (TypeError, ValueError):
                return None
    return None


def _exit_gating_boulder(
    goal: Goal,
    state: MapState,
    world: Any,
    positions: tuple[int, ...] | None,
    mask: int | None,
    start: Any,
    options: list[Option],
) -> bool:
    """Whether ``goal`` is a *proven* boulder gate: a movable boulder on the live reachable
    frontier, close to the exit approach, between the player and the door.

    ``NoPlan(reason="unsolvable")`` is NOT by itself proof that the gate is a boulder puzzle: an
    open step-warp, a Cut-only door, or an unrelated displaced boulder can all return the same
    verdict from the solver.  We therefore only treat a goal-serving warp as a proven-unavailable
    boulder gate when a pushable boulder actually stands between the player's walkable region and
    the door.  Otherwise the evidence is unknown/conflicting and the warp must stay legal
    (preserve independently-verified legal exits).
    """
    if goal.kind not in ("warp", "edge"):
        return False
    if positions is None or mask is None or start is None:
        return False  # no region geometry -> evidence unknown, not proven
    tile = _exit_tile(goal, state, options)
    if tile is None:
        return False
    region = world.region(mask, positions, start)
    reached = {(n[0], n[1]) for n in region.dist}
    if tile in reached:
        return False  # the exit is already reachable: not a boulder gate
    for b in boulders(state):
        if b.hidden:
            continue
        bx, by = b.xy
        near = abs(bx - tile[0]) + abs(by - tile[1]) <= 2  # hugs the door approach
        if not near or (bx, by) in reached:
            continue
        on_frontier = any(abs(bx - rx) + abs(by - ry) == 1 for rx, ry in reached)
        if on_frontier:
            return True
    return False


def _exit_goals(options: list[Option], state: MapState, objective: Any) -> tuple[Goal, ...]:
    """Current warp/edge goals that may need a boulder plan.

    The navigation graph plans boulder edges from the live map independently of whether the
    ordinary exit option is already marked unavailable.  Restricting this list to the
    ``needs_field_move`` diagnostic therefore drops plans for exits that are still chooseable in
    the field frame.
    """
    out: list[Goal] = []
    for o in options:
        t = o.facts.get("target", {})
        # The objective's own tile or person that the boulders cut off: a "reach" goal. Found live
        # (Mt Ember Summit, Moltres): no plan was offered because only exits were goals.
        if o.facts.get("reason") == "needs_field_move" and t.get("kind") in ("tile", "npc"):
            at = _objective_target_xy(t, state, objective)
            if at is not None:
                out.append(Goal("reach", at))
            continue
        if t.get("kind") == "warp":
            out.append(Goal("warp", (int(t["index"]),)))
        elif t.get("kind") == "edge":
            out.append(Goal("edge", (str(t["direction"]),)))
    return tuple(sorted(set(out)))


def _objective_target_gn(obj: Any) -> tuple[int, int] | None:
    """The ``(group, number)`` of ``obj``'s target map, or ``None`` when unreadable.

    Accepts both ``navigation_target`` and ``target``, and both the ``map_key=(g, n)`` and the
    resolved ``group``/``number`` attr shapes (a plain ``Objective`` vs a ``ResolvedTarget``).
    """
    key = getattr(obj, "map_key", None)
    if key is not None and len(key) == 2:
        try:
            return (int(key[0]), int(key[1]))
        except (TypeError, ValueError, IndexError):
            pass
    grp = getattr(obj, "group", None)
    num = getattr(obj, "number", None)
    if grp is not None and num is not None:
        try:
            return (int(grp), int(num))
        except (TypeError, ValueError):
            return None
    return None


def _objective_target_xy(
    target: Mapping[str, Any], state: MapState, objective: Any
) -> Tile2 | None:
    """The tile of ``target`` when it is the objective's own tile / person on this map."""
    goal = getattr(objective, "navigation_target", None) or getattr(objective, "target", None)
    key = getattr(goal, "map_key", None)
    ident = state.identity
    if goal is None or key != (ident.group, ident.number):
        return None
    if target.get("kind") == "tile":
        x, y = int(target["x"]), int(target["y"])
        return (x, y) if (goal.x, goal.y) == (x, y) else None
    local_id = target.get("local_id")
    if goal.npc is None or goal.npc != local_id:
        return None
    obj = state.object_by_local_id(local_id)
    return (obj.x, obj.y) if obj is not None else None


def depends_on(state: MapState) -> str | None:
    """A hidden boulder of this map waits for a drop elsewhere: ``<Map>:hole:<x>:<y>`` of that
    drop."""
    hidden = [b for b in boulders(state) if b.hidden and b.hide_flag]
    for b in hidden:
        for data in puzzles(allow_empty=True).values():
            for other in data.boulders:
                if other.reveal_flag == b.hide_flag and data.holes:
                    return f"{data.name} ({data.holes[0].tile[0]}, {data.holes[0].tile[1]})"
    return None


def _warp_serves_cross_map_goal(
    goal: Goal, options: list[Option], state: MapState, objective: Any
) -> bool:
    """True when ``goal`` is a warp whose destination is the objective's cross-map target.

    The Dotted Hole / Ruin Valley hole: the objective is on the map the warp leads TO (a
    different map from where the player stands).  Only such a goal-serving warp is demoted when
    its boulder gate is unsolvable, so unrelated warps (and same-map objectives) keep theirs.
    """
    if objective is None or goal.kind != "warp":
        return False
    tgt = getattr(objective, "navigation_target", None) or getattr(objective, "target", None)
    if tgt is None:
        return False
    target_gn = _objective_target_gn(tgt)
    ident = state.identity
    if target_gn is None or target_gn == (ident.group, ident.number):
        return False
    oid = f"warp:{ident.group}:{ident.number}:{goal.key[0]}"
    for o in options:
        t = o.facts.get("target", {})
        if o.id != oid or not isinstance(t, dict) or t.get("kind") != "warp":
            continue
        dest = t.get("dest")
        if dest and isinstance(dest, (list, tuple)) and len(dest) == 2:
            try:
                return (int(dest[0]), int(dest[1])) == target_gn
            except (TypeError, ValueError):
                pass
    return False


def _demote_warp_on_unsolvable_gate(
    goal: Goal,
    options: list[Option],
    state: MapState,
    capability,
    objective: Any,
) -> None:
    """Mirror the ``cut_door`` gate: a goal-serving cross-map step-warp whose boulder gate is
    *proven* unsolvable must not stay a clean LEGAL option, or the child churns on a warp that
    cannot fire (E_POSTCONDITION_NOT_MET / map_unchanged, 2600+ frames).  Demote it out of the
    legal set until the gate clears (once the boulder plan turns solvable the warp is legal again
    and the push-then-enter route is offered).

    ``_exit_gating_boulder`` must already have proven the gate is a boulder puzzle: a ``NoPlan``
    alone does not distinguish a boulder gate from a Cut-only door or an unrelated boulder.
    """
    if not _warp_serves_cross_map_goal(goal, options, state, objective):
        return
    ident = state.identity
    oid = f"warp:{ident.group}:{ident.number}:{goal.key[0]}"
    for i, o in enumerate(options):
        if o.id != oid or not o.chooseable:
            continue
        base = dict(o.facts)
        base["reason"] = "boulder_gate_unsolvable"
        base["goal_blocked"] = "unsolvable_boulder_gate"
        base["gate"] = "proven_boulder"
        base["needs"] = {"move": capability.name, "badge": capability.badge_name}
        label = o.label or o.id
        options[i] = o.model_copy(
            update={
                "legality": Legality.UNAVAILABLE,
                "facts": base,
                "description": (
                    f"{label}. Not possible now: this entrance is behind a Strength-boulder "
                    "puzzle the engine cannot clear from here (the boulder plan has no "
                    "solution). Leave the map through another exit and come back to reset the "
                    f"boulders, or solve the maze from the boulder side (needs {capability.name} "
                    f"and the {capability.badge_name} Badge)."
                )[:600],
            }
        )
        return


def _recovery_option(
    base_id: str, map_name: str, state: MapState, options: list[Option]
) -> Option | None:
    """A typed recovery for an unsolvable plan on a map with displaced boulders.

    Gen 3 resets displaced boulders to their start tiles when the map reloads, so the recovery is
    to leave the map (nearest warp/edge) and return.  ``base_id`` is the unsolvable ``boulder_plan``
    id; the recovery reuses the nearest exit so the decider has exactly one escape hatch instead of
    looping on the unsolvable plan.
    """
    exits = [
        o
        for o in options
        if isinstance(o.facts.get("target"), dict)
        and o.facts["target"].get("kind") in ("warp", "edge")
        and o.executor_ref not in (None, "")
    ]
    if not exits:
        return None
    p = state.player
    px, py = (p.x, p.y) if p is not None else (0, 0)
    exit_ = min(
        exits,
        key=lambda o: abs(o.facts["target"].get("x", px) - px)
        + abs(o.facts["target"].get("y", py) - py),
    )
    kind = exit_.facts["target"]["kind"]
    return Option(
        id=f"{base_id}:reload",
        label="Reset the pushed boulders: leave this map and come back",
        description=(
            "The boulders were pushed out of place and this puzzle cannot be finished from here. "
            "Leave the map through the nearest exit and return: Gen 3 resets displaced boulders to "
            f"their start tiles, so the puzzle becomes solvable again. ({kind})"
        ),
        legality=Legality.LEGAL,
        facts={
            "target": {"kind": "boulder_plan", "map": [state.identity.group, state.identity.number],
                       "goal": ":reload"},
            "recovery": "reload_map",
            "reason": "boulders_displaced_unsolvable",
            "exit": kind,
            "reset_on_reload": True,
        },
        executor_ref=exit_.executor_ref,
        executor_args=dict(exit_.executor_args or {}),
        risk=Risk.NORMAL,
    )


def boulder_options(
    plans: BoulderPlans,
    *,
    snapshot,
    state: MapState,
    options: list[Option],
    objective,
    graph: MapGraph | None,
) -> list[Option]:
    """The ``boulder_plan:*`` options (and diagnostics) of ``state``; ``[]`` on a map without
    boulders."""
    if state.player is None or not any(not b.hidden for b in boulders(state)):
        return []
    if state.player.surfing or state.player.biking or state.player.underwater:
        return []
    world = plans.world(state)
    positions = mask = start = None
    if hasattr(world, "initial"):  # a real BoulderWorld exposes the region; fake worlds may not
        try:
            positions, mask = world.initial()
            start = world.start_node()
        except (AttributeError, TypeError):
            positions = mask = start = None
    exits = _exit_goals(options, state, objective)
    results = plans.plans(state, world, exits)
    capability = field_capability(snapshot, "strength")
    is_armed = armed(state) is True
    ident = state.identity
    here = [ident.group, ident.number]
    by_id = {o.id: o for o in options}
    waiting = depends_on(state)
    out: list[Option] = []
    for goal, result in results.items():
        if isinstance(result, NoPlan) and result.reason == "done":
            continue
        option_id = f"boulder_plan:{ident.name}:{goal.goal_id}"
        facts: dict[str, Any] = {
            "target": {"kind": "boulder_plan", "map": here, "goal": goal.goal_id},
            "needs": {"move": capability.name, "badge": capability.badge_name},
            "carrier": list(capability.carrier_species),
            "armed": is_armed,
        }
        label = _label(goal, by_id, state)
        if isinstance(result, NoPlan):
            reason = {
                "unsolvable": "unsolvable",
                "bound": "search_bound",
                "no_boulder": "no_boulder",
            }.get(result.reason, result.reason)
            facts["reason"] = reason
            if waiting and reason in ("no_boulder", "unsolvable"):
                facts["depends_on"] = waiting
            out.append(_diagnostic(option_id, label, facts, Legality.UNAVAILABLE, reason))
            # Issue #624: an unsolvable plan with displaced boulders is a dead end the player can
            # only escape by reloading the map (Gen 3 resets displaced boulders on map load).
            # Offer ONE typed recovery option: leave via the nearest exit (resets the boulders to
            # their start tiles) then return.  Without this the decider loops on the unsolvable
            # plan forever.
            if reason == "unsolvable" and any(b.displaced for b in boulders(state)):
                recovery = _recovery_option(option_id, ident.name, state, options)
                if recovery is not None:
                    out.append(recovery)
            # Mirror the cut_door gate: a goal-serving cross-map step-warp behind an unsolvable
            # boulder plan must not stay a clean LEGAL warp, or the child churns pressing a door
            # it can never cross (E_POSTCONDITION_NOT_MET / map_unchanged).  Demote it out of the
            # legal set so the decider moves to the Strength interaction instead (Dotted Hole).
            # P1 (#650 review): only demote when the gate is *proven* to be a boulder puzzle.  A
            # bare ``NoPlan(unsolvable)`` for the directly-targeted warp must not override a
            # separately-choosable legal exit (unrelated boulder, Cut-only door, open step-warp);
            # those stay legal.  ``bound`` is unknown evidence and is never demoted.
            if (
                result.reason == "unsolvable"
                and _exit_gating_boulder(goal, state, world, positions, mask, start, options)
            ):
                _demote_warp_on_unsolvable_gate(goal, options, state, capability, objective)
            continue
        facts.update(_plan_facts(result, state, by_id))
        if not capability.available:
            reason = "capability_unknown" if not capability.known else "missing_capability"
            facts["reason"] = reason
            out.append(_diagnostic(option_id, label, facts, Legality.UNAVAILABLE, reason))
            continue
        facts["steps"] = result.cost
        facts["activations"] = 0 if is_armed else 1
        serves = _serves(result, facts, state, by_id, objective, graph, goal)
        if serves is not None:
            facts["serves_goal"] = serves
        out.append(
            Option(
                id=option_id,
                label=label,
                description=_describe(label, facts),
                legality=Legality.LEGAL,
                facts=facts,
                executor_ref=PUSH_BOULDERS,
                executor_args=_args(goal),
                risk=Risk.NORMAL,
                postcondition_ref=PC_BOULDER,
                verb=VERB,
                expected_postcondition=_expected(goal),
            )
        )
    return out


#: goal kinds as integers: a string argument of 6+ characters would be an "internal reference"
# that the
#: payload check refuses to see in the option's text
GOAL_KINDS = ("switch", "hole", "warp", "edge", "reach")


def _args(goal: Goal) -> dict[str, Any]:
    kind = GOAL_KINDS.index(goal.kind)
    if goal.kind == "edge":
        return {"goal_kind": kind, "x": "NSWE".index(goal.key[0]), "y": 0}
    if goal.kind == "warp":
        return {"goal_kind": kind, "x": int(goal.key[0]), "y": 0}
    return {"goal_kind": kind, "x": int(goal.key[0]), "y": int(goal.key[1])}


def goal_from_args(args: Mapping[str, Any]) -> Goal:
    kind = GOAL_KINDS[args["goal_kind"]]
    if kind == "edge":
        return Goal("edge", ("NSWE"[args["x"]],))
    if kind == "warp":
        return Goal("warp", (int(args["x"]),))
    return Goal(kind, (int(args["x"]), int(args["y"])))


def _label(goal: Goal, by_id: Mapping[str, Option], state: MapState) -> str:
    if goal.kind == "switch":
        return "Solve the boulder puzzle: roll a boulder onto the floor switch"
    if goal.kind == "hole":
        return "Roll a boulder into the hole in the floor"
    ident = state.identity
    if goal.kind == "reach":
        return "Move the boulders out of the way to reach the objective"
    if goal.kind == "warp":
        base = by_id.get(f"warp:{ident.group}:{ident.number}:{goal.key[0]}")
    else:
        conn = next((c for c in state.connections if c.direction == goal.key[0]), None)
        base = (
            by_id.get(f"edge:{goal.key[0]}:{conn.dest_group}:{conn.dest_number}") if conn else None
        )
    dest = base.facts.get("destination") if base is not None else None
    return (
        f"Move the boulders out of the way to reach the way to {dest}"
        if dest
        else "Move the boulders out of the way of an exit"
    )


def _plan_facts(plan: Plan, state: MapState, by_id: Mapping[str, Option]) -> dict[str, Any]:
    ident = state.identity
    facts: dict[str, Any] = {"pushes": len(plan.pushes), "walk": plan.walk}
    if plan.opens:
        facts["opens"] = [list(t) for t in plan.opens]
    if plan.drops:
        facts["drops"] = [list(t) for t in plan.drops]
    ids: list[str] = []
    names: list[str] = []
    for exit_id in plan.unlocks:
        kind, _, key = exit_id.partition(":")
        if kind == "warp":
            oid = f"warp:{ident.group}:{ident.number}:{key}"
        else:
            conn = next((c for c in state.connections if c.direction == key), None)
            oid = f"edge:{key}:{conn.dest_group}:{conn.dest_number}" if conn else ""
        ids.append(oid)
        dest = by_id[oid].facts.get("destination") if oid in by_id else None
        names.append(str(dest) if dest else "the boulder-blocked exit")
    if ids:
        facts["unlocks"] = ids
        facts["unlocks_names"] = names
    return facts


def _serves(plan, facts, state, by_id, objective, graph, goal) -> bool | None:
    """The plan serves the objective when it is, or unlocks, an exit that does."""
    if objective is None:
        return None
    if goal.kind == "reach":
        return True  # derived from a target the objective's own route needs
    candidates = list(facts.get("unlocks", ()))
    if goal.kind in ("warp", "edge"):
        ident = state.identity
        if goal.kind == "warp":
            candidates.append(f"warp:{ident.group}:{ident.number}:{goal.key[0]}")
        else:
            conn = next((c for c in state.connections if c.direction == goal.key[0]), None)
            if conn is not None:
                candidates.append(f"edge:{goal.key[0]}:{conn.dest_group}:{conn.dest_number}")
    caps = _plan_caps(state, plan)
    answers = []
    for oid in candidates:
        base = by_id.get(oid)
        if base is None:
            continue
        answers.append(serves_goal(base.facts, objective, state, graph=graph, caps=caps))
    if any(a is True for a in answers):
        return True
    return False if answers else None


def _plan_caps(state: MapState, plan: Plan) -> frozenset[str]:
    """The conditional region edges this exact push plan opens or drops through."""
    data = puzzles(allow_empty=True).get((state.identity.group, state.identity.number))
    if data is None:
        return frozenset()
    caps: set[str] = set()
    opened = set(plan.opens)
    dropped = set(plan.drops)
    for switch in data.switches:
        if opened.intersection((tile.x, tile.y) for tile in switch.opens):
            caps.add(f"boulder_plan:{data.name}:switch:{switch.tile[0]}:{switch.tile[1]}")
    for hole in data.holes:
        if tuple(hole.tile) in dropped:
            caps.add(f"boulder_plan:{data.name}:hole:{hole.tile[0]}:{hole.tile[1]}")
    return frozenset(caps)


def _describe(label: str, facts: Mapping[str, Any]) -> str:
    parts = [label + "."]
    rendered = render_facts(
        {
            k: facts[k]
            for k in ("pushes", "walk", "armed", "opens", "drops", "unlocks_names", "depends_on")
            if k in facts
        }
    )
    if rendered:
        parts.append(rendered.rstrip(".") + ".")
    needs = facts.get("needs")
    if isinstance(needs, Mapping) and needs.get("move"):
        parts.append(
            f"Needs a Pokemon that knows {needs['move']} and the {needs.get('badge')} Badge."
        )
    # No objective sentence here: navigation annotates the route relation afterwards and the
    # criterion renders it from facts; a baked-in sentence would contradict it.
    return " ".join(parts)[:600]


def _expected(goal: Goal) -> str:
    return {
        "switch": "a boulder rests on the floor switch and the barrier opens",
        "hole": "a boulder has fallen through the hole",
    }.get(goal.kind, "the exit is no longer blocked by a boulder")


def _diagnostic(
    option_id: str, label: str, facts: dict[str, Any], legality: Legality, reason: str
) -> Option:
    parts = [f"{label}. Not possible now: {reason.replace('_', ' ')}."]
    rendered = render_facts({k: facts[k] for k in ("pushes", "walk", "depends_on") if k in facts})
    if rendered:
        parts.append(rendered.rstrip(".") + ".")
    needs = facts.get("needs")
    if isinstance(needs, Mapping) and needs.get("move") and reason == "missing_capability":
        parts.append(
            f"Needs a Pokemon that knows {needs['move']} and the {needs.get('badge')} Badge."
        )
    return Option(
        id=option_id,
        label=label,
        description=" ".join(parts)[:600],
        legality=legality,
        facts=facts,
        verb=VERB,
    )
