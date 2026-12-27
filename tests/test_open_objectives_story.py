"""What opens a closed way: the scripts read backwards, on made-up maps and scripts."""

from types import SimpleNamespace

import pytest

from pokegent.actions.field import open as open_field
from pokegent.games.gen3.firered.rom.script_effects import Effect, Guard
from pokegent.navigation import story as S
from pokegent.navigation.models import (
    CapabilityState,
    NavigationEdge,
    NavigationNode,
    NavigationPlan,
    NavigationRequirement,
    NavigationTarget,
)

TOWN, HOUSE, FAR = (1, 0), (1, 1), (1, 2)
NAMES = {TOWN: "Demo Town", HOUSE: "Demo House", FAR: "Far Cave"}
GUARD, HERMIT, HIDES = 1, 2, 0x51
VAR, TICKET, CUT = 0x4055, 265, 339


def flag(number, value=True):
    return Guard("flag", number, "eq", value)


def var(value, operator="eq", number=VAR):
    return Guard("var", number, operator, value)


def does(kind, *guards, **values):
    return Effect(kind, 0, tuple(guards), tuple(values.items()))


def person(local_id, x, y, hidden=0, look="a guard", role="npc", moves=False):
    return SimpleNamespace(
        local_id=local_id, x=x, y=y, hidden_flag_id=hidden, graphics_id=look, role=role,
        movement_type_name="wander_around" if moves else "face_down", script_ptr=local_id,
        live=None)


def room(key, *people, tiles=()):
    return SimpleNamespace(
        objects=people, coord_events=tiles, bg_events=(), collision=lambda _x, _y: False,
        identity=SimpleNamespace(group=key[0], number=key[1], name=NAMES[key]),
        layout=SimpleNamespace(width=20, height=20),
        object_by_local_id=lambda who: next((p for p in people if p.local_id == who), None),
    )


class Told(S.Story):
    """A story whose scripts are written down here: what starts them and what they do."""

    def __init__(self, *maps, scripts=(), arrivals=None):
        order = [TOWN, HOUSE, FAR]
        super().__init__(SimpleNamespace(
            maps={(m.identity.group, m.identity.number): m for m in maps},
            rom=b"", _profile=None, _item_names={TICKET: "S.S. TICKET", CUT: "HM01"},
            map_route=lambda a, b: range(abs(order.index(a) - order.index(b)) + 1),
            _moves_player=lambda effect: effect.kind == "moveplayer",
            _script_gate_at=lambda *_: None))  # fmt: skip
        self.scripts, self.arrivals = dict(scripts), arrivals or {}
        index = {}
        for source, effects in self.scripts.items():
            for effect in effects:
                what = {"setvar": "var", "additem": "item"}.get(effect.kind, "flag")
                number = effect.value(what)
                if effect.kind == "trainerbattle":
                    number = S.TRAINER_FLAGS + effect.value("trainer")
                index.setdefault((what, number), []).append(source)
        self.__dict__["_index"] = index

    def arrival(self, key):
        return self.arrivals.get(key, ())

    def _effects(self, source):
        return self.scripts.get(source) or next(
            (e for s, e in self.scripts.items() if s.script == source.script), ())


@pytest.fixture(autouse=True)
def words(monkeypatch):
    monkeypatch.setattr(S, "map_name", lambda *key: NAMES[key])
    monkeypatch.setattr(S, "map_label", lambda name: name)
    monkeypatch.setattr(S.looks, "look", lambda graphics: graphics)


def talk(key, who, *needs):
    return S.Source(key, "person", 100 * key[1] + who, who, needs=tuple(needs))


def facts(flags=(), items=(), **variables):
    return CapabilityState(
        flags=frozenset(flags), items=frozenset(items),
        vars=tuple((VAR, value) for value in variables.values()))  # fmt: skip


def said(story, chain):
    return chain and [story.say(deed) for deed in chain]


# -- who stands there --------------------------------------------------------------------------


def test_only_who_stands_still_closes_a_tile_and_only_until_the_flag_is_set():
    story = Told(room(TOWN, person(GUARD, 3, 3, HIDES), person(HERMIT, 5, 5, moves=True)))
    assert set(story.standing(TOWN, facts())) == {(3, 3)}
    assert not story.standing(TOWN, facts([HIDES]))


def test_a_person_is_where_the_arrival_script_puts_them():
    moved = does("setobjectxyperm", flag(0x60, False), local_id=GUARD, x=9, y=1)
    story = Told(room(TOWN, person(GUARD, 3, 3)), arrivals={TOWN: (moved,)})
    assert set(story.standing(TOWN, facts())) == {(9, 1)}
    assert set(story.standing(TOWN, facts([0x60]))) == {(3, 3)}
    # and it leaves that tile once the condition of the placement no longer holds
    guard = story.standing(TOWN, facts())[9, 1]
    assert (flag(0x60, True),) in [
        tuple(Guard(g.kind, g.subject, "eq", True) for g in goal)
        for goal in story._leaves_when(guard, facts())]


def test_a_tile_that_sends_the_player_back_is_open_from_the_other_side():
    tile = SimpleNamespace(script_ptr=7, var_id=VAR, var_value=0, x=4, y=4, index=0)
    story = Told(room(TOWN, tiles=(tile,)), scripts={
        S.Source(TOWN, "tile", 7): (does("moveplayer", delta=(0, 1)),)})  # fmt: skip
    back = story.closed(TOWN, facts())[4, 4]
    down, up = ((NavigationNode(*TOWN, 4, y), NavigationNode(*TOWN, 4, 4)) for y in (3, 5))
    assert back.stops(NavigationEdge("up", *up, "walk", 1))
    assert not back.stops(NavigationEdge("down", *down, "walk", 1))
    assert not story.closed(TOWN, facts(done=1))


# -- what to do first --------------------------------------------------------------------------


def gate(key="person:1:0:1"):
    need = NavigationRequirement(key, key, False, "state")
    return NavigationEdge("gate", NavigationNode(*TOWN, 3, 2), NavigationNode(*TOWN, 3, 3),
                          "walk", 1, (need,))  # fmt: skip


def test_a_chain_of_deeds_is_told_in_the_order_they_have_to_be_done():
    """The guard goes when the hermit gave the ticket, which he does after the cave was seen."""
    story = Told(
        room(TOWN, person(GUARD, 3, 3, HIDES)), room(HOUSE, person(HERMIT, 1, 1, look="a hermit")),
        room(FAR),
        scripts={
            talk(HOUSE, HERMIT): (does("additem", var(1), item=TICKET),
                                  does("setflag", var(1), flag=HIDES)),
            S.Source(FAR, "arrival", 9): (does("setvar", var=VAR, value=1),),
        })  # fmt: skip
    chain = story.opens(gate(), facts(), TOWN)
    assert said(story, chain) == [
        "go to Far Cave", "talk to a hermit in Demo House (gives S.S. Ticket)"]
    assert said(story, story.opens(gate(), facts(done=1), TOWN)) == [
        "talk to a hermit in Demo House (gives S.S. Ticket)"]


def test_the_nearest_of_several_ways_to_open_it_is_told():
    story = Told(
        room(TOWN, person(GUARD, 3, 3, HIDES)), room(HOUSE, person(HERMIT, 1, 1, look="a hermit")),
        room(FAR, person(HERMIT, 1, 1, look="a miner")),
        scripts={talk(key, HERMIT): (does("setflag", flag=HIDES),) for key in (FAR, HOUSE)})
    assert said(story, story.opens(gate(), facts(), TOWN)) == ["talk to a hermit in Demo House"]
    # That one may stand behind the very gate: then the next one is asked for.
    behind = frozenset({talk(HOUSE, HERMIT)})
    assert said(story, story.opens(gate(), facts(), TOWN, behind)) == [
        "talk to a miner in Far Cave"]


def test_of_things_alike_the_one_not_looked_at_for_longest_comes_next():
    """The bins of a gym: only the game knows which one hides the switch."""
    bins = [S.Source(TOWN, "thing", 20 + x, None, (x, 5)) for x in (1, 2, 3)]
    story = Told(room(TOWN, person(GUARD, 3, 3, HIDES)),
                 scripts={one: (does("setflag", flag=HIDES),) for one in bins})

    def at(tried):
        chain = story.opens(gate(), facts(), TOWN, frozenset(), tried)
        assert "(one of 3 to try)" in story.say(chain[0])
        return chain[0].source.at

    assert at({}) == (1, 5)
    assert at({(TOWN, (1, 5)): 1}) == (2, 5)
    assert at({(TOWN, (1, 5)): 4, (TOWN, (2, 5)): 2, (TOWN, (3, 5)): 3}) == (2, 5)


def test_a_flag_which_is_forgotten_on_leaving_counts_only_on_its_own_map():
    passing = 0x2
    story = Told(
        room(TOWN), room(HOUSE, person(HERMIT, 1, 1, look="a hermit")),
        room(FAR, person(HERMIT, 1, 1, look="a miner")),
        scripts={
            talk(HOUSE, HERMIT): (does("setflag", flag(passing), flag=HIDES),),
            talk(FAR, HERMIT): (does("setflag", flag=passing),),
        })  # fmt: skip
    assert story.opens(gate(f"flag:{HIDES}"), facts(), TOWN) is None


def test_a_field_move_is_traced_to_its_machine_and_its_badge():
    badge = S.FIRST_BADGE + S.FIELD_MOVES["cut"][1] - 1
    story = Told(
        room(TOWN), room(HOUSE, person(HERMIT, 1, 1, look="a captain")),
        room(FAR, person(GUARD, 1, 1, look="a leader")),
        scripts={
            talk(HOUSE, HERMIT): (does("additem", item=CUT),),
            talk(FAR, GUARD): (does("trainerbattle", trainer=9),
                               does("setflag", Guard("trainer", 9, "eq", True), flag=badge)),
        })  # fmt: skip
    assert said(story, story.opens(gate("cut"), facts(), TOWN)) == [
        "talk to a captain in Demo House (gives HM01)", "beat a leader in Far Cave"]


def test_nothing_is_invented_for_a_gate_no_script_opens():
    story = Told(room(TOWN, person(GUARD, 3, 3)))
    assert story.opens(gate(), facts(), TOWN) is None
    assert story.opens(gate("unknown:var:5"), facts(), TOWN) is None


def test_somebody_who_is_back_at_the_end_of_the_script_did_not_leave():
    """A guide takes the player along, is removed there and stands at his place again."""
    story = Told(
        room(TOWN, person(GUARD, 3, 3, HIDES)), room(FAR, person(HERMIT, 1, 1, look="a leader")),
        scripts={
            talk(TOWN, GUARD): (does("setflag", flag=HIDES), does("clearflag", flag=HIDES)),
            talk(FAR, HERMIT): (does("setflag", flag=HIDES),),
        })  # fmt: skip
    assert said(story, story.opens(gate(), facts(), TOWN)) == ["talk to a leader in Far Cave"]


# -- the graph with people ---------------------------------------------------------------------


def peopled(story, *edges):
    story.graph.search_edges = lambda *_a, **_k: (edges, len(edges), ())
    return S.PeopledGraph(story.graph, story)


def test_somebody_who_never_leaves_is_worth_a_long_way_round():
    """The search counts closed gates, so one without a known end has to weigh more."""
    leaves, stays = person(GUARD, 3, 3, HIDES), person(HERMIT, 3, 4)
    story = Told(room(TOWN, leaves, stays))
    ways = [NavigationEdge(str(y), NavigationNode(*TOWN, 2, y), NavigationNode(*TOWN, 3, y),
                           "walk", 1) for y in (3, 4)]  # fmt: skip
    dark = gate("unknown:var:5")
    graph = peopled(story, *ways, NavigationEdge(
        "ferry", dark.source, NavigationNode(*FAR, 0, 0), "ferry", 1, dark.requirements))
    found, _, _ = graph.search_edges(ways[0].source, facts(), live=None, include_unmet=True)
    weights = [len(edge.unmet) for edge in found]
    assert weights[0] == 1 and weights[1] >= S.HOPELESS and weights[2] >= S.HOPELESS
    now, split, _ = graph.search_edges(ways[0].source, facts(), live=None, include_unmet=False)
    assert [edge.kind for edge in now] == ["ferry"] and split == 1


# -- the route tells it ------------------------------------------------------------------------


def snapshot():
    return SimpleNamespace(map=SimpleNamespace(
        identity=SimpleNamespace(group=1, number=0, name="DemoTown"), bg_events=(),
        player=SimpleNamespace(avatar_x=3, avatar_y=2)))  # fmt: skip


def navigation(story, way):
    return SimpleNamespace(
        graph=SimpleNamespace(story=story, state=lambda _key: None), plan=lambda *_: way,
        obstacle_text=lambda *_a, **_k: "a guard at 3,3 stands in the way",
        _use_live_elevator_exit=lambda _snap, plan, _options: plan,
        _matches=lambda *_a, **_k: False)  # fmt: skip


def plan(*edges):
    unmet = tuple(label for edge in edges for label in edge.unmet)
    return NavigationPlan(edges[0].source, NavigationTarget(*FAR), None if unmet else 1, edges,
                          unmet)  # fmt: skip


def test_the_route_goes_to_what_opens_the_way_and_says_why(monkeypatch):
    monkeypatch.setattr(open_field.T, "pretty_map_name", lambda key: NAMES.get(key, str(key)))
    story = Told(
        room(TOWN, person(GUARD, 3, 3, HIDES)), room(HOUSE, person(HERMIT, 1, 1, look="a hermit")),
        scripts={talk(HOUSE, HERMIT): (does("setflag", flag=HIDES),)})
    door = NavigationEdge("door", NavigationNode(*TOWN, 3, 2), NavigationNode(*HOUSE, 1, 2),
                          "warp", 1)  # fmt: skip
    route = open_field.Route()
    monkeypatch.setattr(story, "errand", lambda deed, _goal: deed)
    stuck, way = route._first_things_first(
        navigation(story, plan(door)), snapshot(), object(), plan(gate()), facts())
    assert not stuck and way.route == (door,)
    assert route.detour.label == "talk to a hermit in Demo House"
    assert route.detour.why == ("Demo Town: a guard at 3,3 stands in the way. "
                                "This ends after: talk to a hermit in Demo House")


def test_somebody_who_is_not_there_yet_is_brought_first(monkeypatch):
    """Professor Oak: he comes to his lab after the player walks to the edge of the town."""
    monkeypatch.setattr("pokegent.navigation.capabilities.from_snapshot",
                        lambda _snap: facts(flags=[HIDES]))
    edge = S.Source(TOWN, "tile", 7, None, (3, 0), (VAR, 0), (var(0),))
    story = Told(room(TOWN), room(HOUSE, person(HERMIT, 1, 1, HIDES, look="the professor")),
                 scripts={edge: (does("clearflag", var(0), flag=HIDES),)})
    monkeypatch.setattr(story, "errand", lambda deed, _goal: deed)
    asked = []
    step = NavigationEdge("step", NavigationNode(*TOWN, 3, 2), NavigationNode(*TOWN, 3, 1),
                          "walk", 1)  # fmt: skip
    people = SimpleNamespace(
        graph=SimpleNamespace(story=story, asked=lambda: frozenset(),
                              hopeless=frozenset()),
        plan=lambda _snap, goal: asked.append(goal) or plan(step), _plan_cache={})
    goal = SimpleNamespace(
        objective=SimpleNamespace(objective_id="goal", revision=1), navigation_target=None,
        navigation_map_keys=frozenset(),
        target=SimpleNamespace(species=None, map_key=HOUSE, npc=HERMIT))  # fmt: skip
    route = open_field.Route()
    route.plan(SimpleNamespace(among_people=people), snapshot(), goal, 0)
    assert asked[0].source is edge  # not the empty spot where he will stand one day
    assert route.detour.label == "walk to 3,0 in Demo Town"
    assert route.detour.why.endswith("comes after: walk to 3,0 in Demo Town")
    assert story.appears(goal.target, facts()) is None  # he is there


def test_a_count_goal_standing_on_its_sealed_target_map_walks_to_grass(monkeypatch):
    """#901: a dex count objective already on the target Safari map must plan to a
    wild tile inside the zone, not serve a cost-0 empty route (which made the
    agent bash the map border and raise NO_PROGRESS_REPEAT)."""
    monkeypatch.setattr("pokegent.navigation.capabilities.from_snapshot",
                        lambda _snap: facts(flags=[HIDES]))
    story = Told(room(TOWN), room(HOUSE))
    monkeypatch.setattr(story, "errand", lambda deed, _goal: deed)
    grass_calls, plain_calls = [], []
    step = NavigationEdge("step", NavigationNode(*TOWN, 3, 2), NavigationNode(*TOWN, 3, 1),
                          "walk", 1)  # fmt: skip
    people = SimpleNamespace(
        graph=SimpleNamespace(story=story, asked=lambda: frozenset(),
                              hopeless=frozenset()),
        plan_to_grass=lambda _snap, goal: grass_calls.append(goal) or plan(step),
        plan=lambda _snap, goal: plain_calls.append(goal) or plan(step),
        _plan_cache={})
    goal = SimpleNamespace(
        objective=SimpleNamespace(objective_id="goal", revision=1, kind="dex"),
        navigation_target=None, navigation_map_keys=frozenset(),
        target=SimpleNamespace(species=None, map_key=TOWN, npc=None))  # fmt: skip
    route = open_field.Route()
    route.plan(SimpleNamespace(among_people=people), snapshot(), goal, 0)
    assert grass_calls and not plain_calls
    assert grass_calls[0] is goal


def test_a_count_goal_on_another_map_still_uses_the_plain_plan(monkeypatch):
    """Standing outside the hunt map, the map-level route is the right next step."""
    monkeypatch.setattr("pokegent.navigation.capabilities.from_snapshot",
                        lambda _snap: facts(flags=[HIDES]))
    story = Told(room(TOWN), room(HOUSE))
    monkeypatch.setattr(story, "errand", lambda deed, _goal: deed)
    grass_calls, plain_calls = [], []
    step = NavigationEdge("step", NavigationNode(*TOWN, 3, 2), NavigationNode(*TOWN, 3, 1),
                          "walk", 1)  # fmt: skip
    people = SimpleNamespace(
        graph=SimpleNamespace(story=story, asked=lambda: frozenset(),
                              hopeless=frozenset()),
        plan_to_grass=lambda _snap, goal: grass_calls.append(goal) or plan(step),
        plan=lambda _snap, goal: plain_calls.append(goal) or plan(step),
        _plan_cache={})
    goal = SimpleNamespace(
        objective=SimpleNamespace(objective_id="goal", revision=1, kind="dex"),
        navigation_target=None, navigation_map_keys=frozenset(),
        target=SimpleNamespace(species=None, map_key=FAR, npc=None))  # fmt: skip
    route = open_field.Route()
    route.plan(SimpleNamespace(among_people=people), snapshot(), goal, 0)
    assert plain_calls and not grass_calls
    assert plain_calls[0] is goal


def test_a_collect_item_goal_on_its_target_map_keeps_the_item_plan(monkeypatch):
    """#917 item 3: a collect-with-item goal standing on its target map must
    NOT be rerouted to grass -- it keeps the item plan; only dex count goals
    on their target map walk to grass."""
    monkeypatch.setattr("pokegent.navigation.capabilities.from_snapshot",
                        lambda _snap: facts(flags=[HIDES]))
    story = Told(room(TOWN), room(HOUSE))
    monkeypatch.setattr(story, "errand", lambda deed, _goal: deed)
    grass_calls, plain_calls = [], []
    step = NavigationEdge("step", NavigationNode(*TOWN, 3, 2), NavigationNode(*TOWN, 3, 1),
                          "walk", 1)  # fmt: skip
    people = SimpleNamespace(
        graph=SimpleNamespace(story=story, asked=lambda: frozenset(),
                              hopeless=frozenset()),
        plan_to_grass=lambda _snap, goal: grass_calls.append(goal) or plan(step),
        plan=lambda _snap, goal: plain_calls.append(goal) or plan(step),
        _plan_cache={})
    target_ns = SimpleNamespace(
        species=None, item=1, quantity=1, map_key=TOWN, npc=None)
    goal = SimpleNamespace(
        objective=SimpleNamespace(objective_id="goal", revision=1, kind="collect"),
        navigation_target=None, navigation_map_keys=frozenset(),
        target=target_ns)
    route = open_field.Route()
    route.plan(SimpleNamespace(among_people=people), snapshot(), goal, 0)
    assert plain_calls and not grass_calls
    assert plain_calls[0] is goal


def test_a_species_goal_in_its_wild_map_walks_to_grass(monkeypatch):
    """The established path stays: species goals on a wild map already plan to tiles."""
    monkeypatch.setattr("pokegent.navigation.capabilities.from_snapshot",
                        lambda _snap: facts(flags=[HIDES]))
    story = Told(room(TOWN), room(HOUSE))
    monkeypatch.setattr(story, "errand", lambda deed, _goal: deed)
    grass_calls, plain_calls = [], []
    step = NavigationEdge("step", NavigationNode(*TOWN, 3, 2), NavigationNode(*TOWN, 3, 1),
                          "walk", 1)  # fmt: skip
    people = SimpleNamespace(
        graph=SimpleNamespace(story=story, asked=lambda: frozenset(),
                              hopeless=frozenset()),
        plan_to_grass=lambda _snap, goal: grass_calls.append(goal) or plan(step),
        plan=lambda _snap, goal: plain_calls.append(goal) or plan(step),
        _plan_cache={})
    goal = SimpleNamespace(
        objective=SimpleNamespace(objective_id="goal", revision=1, kind="dex"),
        navigation_target=None, navigation_map_keys=frozenset([TOWN]),
        target=SimpleNamespace(species=25, map_key=TOWN, npc=None))  # fmt: skip
    route = open_field.Route()
    route.plan(SimpleNamespace(among_people=people), snapshot(), goal, 0)
    assert grass_calls and not plain_calls
    assert grass_calls[0] is goal


def test_when_what_opens_a_way_lies_behind_it_another_way_is_taken(monkeypatch):
    """The captain with the machine lives beyond the very tree: then not through the tree."""
    monkeypatch.setattr("pokegent.navigation.capabilities.from_snapshot", lambda _snap: facts())
    tree, detour = gate("cut"), NavigationEdge(
        "round", NavigationNode(*TOWN, 3, 2), NavigationNode(*FAR, 3, 3), "walk", 9)
    told = Told(room(TOWN), room(HOUSE, person(HERMIT, 1, 1, look="a captain")), room(FAR))
    monkeypatch.setattr(told, "opens", lambda _gate, _facts, _near, without, _tried: (
        [] if without else [SimpleNamespace(source="the captain")]))  # fmt: skip
    monkeypatch.setattr(told, "errand", lambda deed, _goal: deed)
    monkeypatch.setattr(told, "say", lambda _deed: "talk to a captain")
    monkeypatch.setattr(open_field.T, "pretty_map_name", str)
    graph = SimpleNamespace(story=told, asked=lambda: frozenset(), hopeless=frozenset())
    ways = [plan(tree), plan(detour)]

    def search(_snap, _goal):
        return ways["cut" in graph.hopeless]

    navigation = SimpleNamespace(graph=graph, plan=search, _plan_cache={},
                                 obstacle_text=lambda *_a, **_k: "a tree")  # fmt: skip
    goal = SimpleNamespace(
        objective=SimpleNamespace(objective_id="goal", revision=1), navigation_target=None,
        navigation_map_keys=frozenset(), target=SimpleNamespace(
            species=None, map_key=FAR, npc=None))  # fmt: skip

    def route():
        found = open_field.Route()
        return found, found.plan(SimpleNamespace(among_people=navigation), snapshot(), goal, 0)

    assert route()[1].route == (detour,)
    # no other way either: the first one is shown as closed, with what is known to open it
    ways[1] = ways[0]
    shown, closed = route()
    assert closed.route == (tree,) and shown.detour is None


def test_a_choice_on_the_way_is_made_there_and_closes_nothing():
    fossils = plan(gate("fossil"))
    route = open_field.Route()
    told = navigation(Told(room(TOWN)), None)
    assert route._first_things_first(told, snapshot(), None, fossils, facts()) == (
        frozenset(), fossils)


def test_walking_up_to_somebody_who_will_not_leave_is_no_next_step():
    route = SimpleNamespace(ends=None)
    builder = SimpleNamespace(navigation=navigation(None, None), route=route)
    step = NavigationEdge("walk", NavigationNode(*TOWN, 3, 1), NavigationNode(*TOWN, 3, 2),
                          "walk", 1)  # fmt: skip
    here = snapshot()
    options, told = open_field._mark_route(builder, plan(step, gate()), [], here.map, here)
    assert told == {"blocked": "a guard at 3,3 stands in the way"} and options == []


def test_a_step_that_failed_here_is_not_the_next_one_again(monkeypatch):
    monkeypatch.setattr(open_field, "relevant_state_signature", lambda _snap: "same")
    from pokegent.options.models import Legality, Option

    marked = Option(id="tile:3:2", label="Walk to 3,2", legality=Legality.LEGAL,
                    executor_ref="field.go", facts={"next_route_step": True})  # fmt: skip
    failed = {"option_id": "tile:3:2", "state_fingerprint": "now", "relevant_state": "same",
              "failure_reason": "blocked"}
    route = {"next": "Walk to 3,2", "option": "tile:3:2", "then": ["Far Cave"]}

    def again(**changed):
        ctx = SimpleNamespace(snapshot=None, recent_failed=({**failed, **changed},))
        return open_field._not_again(ctx, "now", [marked], route)

    options, told = again()
    assert "next" not in told and "just failed here (blocked)" in told["blocked"]
    assert options[0].id == "tile:3:2" and "next_route_step" not in options[0].facts
    # something changed since, or a battle ended the walk: it is worth another try
    for change in ({"relevant_state": "other"}, {"state_fingerprint": "before"},
                   {"interrupted_scene": "battle.action"}):  # fmt: skip
        assert again(**change) == ([marked], route)


def test_a_field_move_that_only_has_to_be_taught_closes_nothing():
    """HM03 in the bag, the badge won, and nobody knows Surf yet: the way over the water is the
    way, and the player is told whom to teach it."""
    machine, badge = S.FIELD_MOVES["surf"]
    won = S.FIRST_BADGE + badge - 1
    assert S.teachable(facts([won], [machine])) == {"surf"}
    assert not S.teachable(facts([], [machine])) and not S.teachable(facts([won]))
    knows = CapabilityState(flags=frozenset([won]), items=frozenset([machine]),
                            capabilities=frozenset(["surf"]))  # fmt: skip
    assert not S.teachable(knows)

    peopled = S.PeopledGraph(None, SimpleNamespace(closed=lambda *_: {}))
    peopled._facts[id(knows)] = knows, {}, {}
    peopled.teachable = frozenset({"surf"})
    (edge,), _ = peopled._gate((gate("surf"),), 1, knows, None, True)
    assert not edge.unmet


def test_the_lesson_comes_with_the_options_that_teach_it():
    def lesson(who, item=341):
        return SimpleNamespace(chooseable=True, facts={
            "item_id": item, "target_name": who, "forget_move": 0})  # fmt: skip

    offered = [lesson("LAPRAS"), lesson("LAPRAS"), lesson("PSYDUCK"), lesson("MEW", 339)]
    builder = SimpleNamespace(
        route=SimpleNamespace(lessons=("surf",)),
        item_options=SimpleNamespace(
            build=lambda *_a, **_k: offered,
            catalog=SimpleNamespace(can_learn=lambda _item, species: species == 131)))
    assert open_field._lessons(builder, None) == (
        "teach Surf (HM03, in your bag): item:HM03:LAPRAS or item:HM03:PSYDUCK")
    offered.clear()
    assert "nobody in the party can learn it, so catch" in open_field._lessons(builder, None)
    boxes = [[None, SimpleNamespace(species=16, nickname="PIDGEY")],
             [SimpleNamespace(species=131, nickname="NESSIE")]]
    told = open_field._lessons(builder, SimpleNamespace(storage=SimpleNamespace(boxes=boxes)))
    assert told.endswith("nobody in the party can learn it; in the PC: NESSIE (box 2)")


def test_what_opens_the_way_is_told_even_when_no_way_there_is_known(monkeypatch):
    monkeypatch.setattr(open_field.T, "pretty_map_name", lambda key: NAMES.get(key, str(key)))
    story = Told(
        room(TOWN, person(GUARD, 3, 3, HIDES)), room(HOUSE, person(HERMIT, 1, 1, look="a hermit")),
        scripts={talk(HOUSE, HERMIT): (does("setflag", flag=HIDES),)})
    monkeypatch.setattr(story, "errand", lambda deed, _goal: deed)
    route = open_field.Route()
    stuck, _ = route._first_things_first(
        navigation(story, None), snapshot(), object(), plan(gate()), facts())
    assert stuck and route.ends == "talk to a hermit in Demo House"


# -- what only the game knows --------------------------------------------------------------------


def test_the_bins_of_a_gym_are_tried_in_turn_and_afresh_after_the_first_switch(monkeypatch):
    from pokegent.actions.field.attempts import AttemptLedger
    from pokegent.options.models import Legality, Option

    drawn = Guard("var", 0x8004, "eq", 1)
    spots = [(1, 5), (2, 5), (3, 5)]
    bins = [S.Source(TOWN, "thing", 20 + x, None, (x, y)) for x, y in spots]
    lever = S.Source(TOWN, "thing", 40, None, (9, 9))  # certain: nothing to search for
    town = room(TOWN)
    town.bg_events = [SimpleNamespace(index=i, x=x, y=y) for i, (x, y) in enumerate(spots)]
    story = Told(town, scripts={**{one: (does("setflag", drawn, flag=HIDES),) for one in bins},
                                lever: (does("setflag", flag=HIDES + 1),)})  # fmt: skip
    assert story.hiding_places(TOWN, HIDES) == spots
    assert story.hiding_places(TOWN, HIDES + 1) == []

    ledger, told = AttemptLedger(), navigation(story, None)
    told.graph.maps = {TOWN: town}
    told.among_people = told
    route = open_field.Route()
    route.looked_at = ledger.looked_at
    builder = SimpleNamespace(navigation=told, route=route)
    options = [Option(id=f"sign:{i}", label="Examine", legality=Legality.LEGAL,
                      executor_ref="field.go", facts={"steps": steps})
               for i, steps in enumerate((4, 1, 2))]  # fmt: skip
    at = NavigationNode(*TOWN, 3, 1)
    step = NavigationEdge("toggle", at, at, "toggle", 6, executor_target=(("flag", HIDES),))

    def following(*flags):
        here = snapshot()
        here.flags, here.map.bg_events = SimpleNamespace(set_ids=flags), town.bg_events
        way = plan(step)
        _, told = open_field._mark_route(builder, way, options, here.map, here)
        assert told["why"].startswith("one of 3 to try")
        ledger.record_sign_read(told["option"], TOWN, "goal", here.flags)
        return told["option"]

    assert [following() for _ in range(4)] == ["sign:1", "sign:2", "sign:0", "sign:1"]
    certain = NavigationEdge("lever", at, at, "toggle", 6, executor_target=(("flag", HIDES + 1),))
    monkeypatch.setattr(open_field, "_performing", lambda *_: options[2])
    here = snapshot()
    _, sure = open_field._mark_route(builder, plan(certain), options, here.map, here)
    assert sure["next"] == "Examine: a switch, answer YES to press it"
    assert following(1) == "sign:1"  # the first switch was found: the second may be anywhere


def test_the_route_enters_the_water_at_its_own_shore():
    """The nearest shore may belong to a pond which leads straight back out."""
    from pokegent.options.models import Legality, Option

    shore, water = NavigationNode(*TOWN, 3, 1), NavigationNode(*TOWN, 4, 1)
    into = NavigationEdge("surf:1:0:3:1:E", shore, water, "surf", 1, direction="E")
    out = NavigationEdge("dismount:1:0:4:1:W", water, shore, "dismount", 1, direction="W")
    border = NavigationEdge("edge:E:3:2", shore, water, "surf", 1, direction="E")
    assert open_field._shore(into) == {"planned_approach": {"stand": [3, 1], "face": "E"}}
    assert open_field._shore(out) == {"planned_approach": {"stand": [3, 1], "face": None}}
    assert open_field._shore(border) == {} == open_field._shore(None)

    surf = Option(id="surf", label="Surf", legality=Legality.LEGAL, executor_ref="field.surf",
                  facts={"steps": 2})  # fmt: skip
    other = surf.model_copy(update={"id": "tile:3:1"})
    marked, untouched = open_field._marked([surf, other], surf, open_field._shore(into))
    assert marked.facts["planned_approach"]["stand"] == [3, 1] and marked.facts["next_route_step"]
    assert untouched is other and "planned_approach" not in surf.facts


def test_the_way_is_searched_again_after_a_new_failure_and_not_at_every_look(monkeypatch):
    monkeypatch.setattr("pokegent.navigation.capabilities.from_snapshot", lambda _snap: facts())
    searched = []
    step = NavigationEdge("step", NavigationNode(*TOWN, 3, 2), NavigationNode(*TOWN, 3, 3),
                          "walk", 1)  # fmt: skip
    story = Told(room(TOWN))
    monkeypatch.setattr(story, "appears", lambda *_: None)
    graph = SimpleNamespace(story=story, asked=lambda: frozenset(), hopeless=frozenset())
    way = SimpleNamespace(graph=graph, _plan_cache={},
                          plan=lambda *_: searched.append(1) or plan(step))  # fmt: skip
    goal = SimpleNamespace(
        objective=SimpleNamespace(objective_id="goal", revision=1), navigation_target=None,
        navigation_map_keys=frozenset(), target=SimpleNamespace(
            species=None, map_key=FAR, npc=None))  # fmt: skip
    route = open_field.Route()

    def look(*failed):
        route.plan(SimpleNamespace(among_people=way), snapshot(), goal, open_field._newest(failed))
        return len(searched)

    first = {"option_id": "tile:3:3", "state_fingerprint": "a"}
    assert look() == 1
    assert [look(first) for _ in range(2)] == [2, 2]
    assert [look(), look(first), look()] == [2, 2, 2]  # one screen is read with and without it
    assert look(first, {**first, "state_fingerprint": "b"}) == 3


def test_what_the_search_learns_does_not_outdate_the_way_it_just_found(monkeypatch):
    """Live on Route 22: every step searched the whole world again, for seconds."""
    now, known, searched = {"door": 1}, set(), []
    step = NavigationEdge("step", NavigationNode(*TOWN, 3, 2), NavigationNode(*TOWN, 3, 3),
                          "walk", 1)  # fmt: skip

    def search(*_):
        known.add(VAR)
        searched.append(1)
        return plan(step)

    story = Told(room(TOWN))
    monkeypatch.setattr(story, "appears", lambda *_: None)
    graph = SimpleNamespace(story=story, asked=lambda: frozenset(known),
                            hopeless=frozenset())  # fmt: skip
    way = SimpleNamespace(graph=graph, _plan_cache={}, plan=search)
    goal = SimpleNamespace(
        objective=SimpleNamespace(objective_id="goal", revision=1), navigation_target=None,
        navigation_map_keys=frozenset(), target=SimpleNamespace(
            species=None, map_key=FAR, npc=None))  # fmt: skip
    route = open_field.Route()
    monkeypatch.setattr("pokegent.navigation.capabilities.from_snapshot",
                        lambda _snap: facts(flags, **now))  # fmt: skip
    known.add(HIDES)
    unrelated = 0x808  # the game sets it at every border
    for value, flags, searches in ((1, (), 1), (1, (unrelated,), 1), (2, (), 2), (2, (), 2),
                                   (2, (HIDES,), 3)):  # fmt: skip
        now["door"] = value
        route.plan(SimpleNamespace(among_people=way), snapshot(), goal, 0)
        assert len(searched) == searches


@pytest.mark.parametrize(("x", "y", "back"), [(6, 2, 1), (4, 5, 3), (3, 20, None)])
def test_a_few_steps_beside_the_way_it_is_walked_back_to_and_not_searched_again(
        monkeypatch, x, y, back):  # fmt: skip
    monkeypatch.setattr("pokegent.navigation.capabilities.from_snapshot", lambda _snap: facts())

    def walk(a, b):
        return NavigationEdge(f"{a}{b}", NavigationNode(*TOWN, *a), NavigationNode(*TOWN, *b),
                              "walk", 1)  # fmt: skip

    def around(node, _facts, *, live):
        spots = ((node.x + dx, node.y + dy) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)))
        return [walk((node.x, node.y), spot) for spot in spots if min(spot) >= 0]

    searched, way = [], [walk((at, 2), (at + 1, 2)) for at in range(3, 6)]
    story = Told(room(TOWN))
    monkeypatch.setattr(story, "appears", lambda *_: None)
    graph = SimpleNamespace(
        story=story, asked=lambda: frozenset(), hopeless=frozenset(), edges_from=around,
        node=lambda key, *at: NavigationNode(*key, *at))  # fmt: skip
    people = SimpleNamespace(graph=graph, _plan_cache={},
                             plan=lambda *_: searched.append(1) or plan(*way))  # fmt: skip
    goal = SimpleNamespace(
        objective=SimpleNamespace(objective_id="goal", revision=1), navigation_target=None,
        navigation_map_keys=frozenset(), target=SimpleNamespace(
            species=None, map_key=FAR, npc=None))  # fmt: skip
    route = open_field.Route()

    def from_here(at_x, at_y):
        here = snapshot()
        here.map.player = SimpleNamespace(avatar_x=at_x, avatar_y=at_y)
        return route.plan(SimpleNamespace(among_people=people), here, goal)

    from_here(3, 2)
    found = from_here(x, y)
    assert len(searched) == (2 if back is None else 1)
    if back is not None:
        aside = [edge for edge in found.route if edge not in way]
        assert len(aside) == back and found.route[-1] == way[-1]
        assert (found.start.x, found.start.y) == (x, y)


def test_a_reach_tile_with_somebody_standing_on_it_is_aimed_next_to_them():
    """Pokemon Mansion B1F: a reach target on the trainer's own tile never matches.

    The tile a standing person holds is a gate the available search never crosses, so
    the old matcher could not be satisfied and the search ran the whole budget out.
    """
    story = Told(room(TOWN, person(GUARD, 3, 3, HIDES)))
    state = SimpleNamespace(behavior=lambda _x, _y: 0)
    planner = S.PeopledPlanner(SimpleNamespace(story=story, maps={TOWN: state}))
    planner._now = (facts(), None)
    matches = planner._matcher(NavigationTarget(*TOWN, x=3, y=3))
    assert matches(NavigationNode(*TOWN, 3, 2))
    assert matches(NavigationNode(*TOWN, 2, 3))
    assert not matches(NavigationNode(*TOWN, 3, 3))
    assert not matches(NavigationNode(*TOWN, 9, 9))


def test_a_reach_tile_with_nobody_on_it_keeps_the_tile_matcher():
    story = Told(room(TOWN, person(GUARD, 3, 3, HIDES)))
    state = SimpleNamespace(behavior=lambda _x, _y: 0)
    planner = S.PeopledPlanner(SimpleNamespace(story=story, maps={TOWN: state}))
    planner._now = (facts([HIDES]), None)
    matches = planner._matcher(NavigationTarget(*TOWN, x=3, y=3))
    assert matches(NavigationNode(*TOWN, 3, 3))
    assert not matches(NavigationNode(*TOWN, 3, 2))
