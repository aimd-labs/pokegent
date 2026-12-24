"""Objectives in the open mode: names a person would write, and a route up to the last action."""

import importlib
from types import SimpleNamespace

import pytest
from test_objective_completion_continue import harness as harness

from pokegent.actions.field import direct, words
from pokegent.actions.field import open as open_field
from pokegent.agent.mcp import read_target
from pokegent.games.gen3.firered.maps import map_constants as K
from pokegent.games.gen3.firered.maps.map_names import map_label
from pokegent.goals import names
from pokegent.goals.models import Objective
from pokegent.goals.tracker import ObjectiveTracker, evaluate_probe
from pokegent.goals.validate import ResolvedObjective, ResolvedProbe, ResolvedTarget
from pokegent.navigation.adapter import _plain_need
from pokegent.navigation.errands import Errands, Service
from pokegent.navigation.models import (
    NavigationEdge,
    NavigationNode,
    NavigationPlan,
    NavigationRequirement,
    NavigationTarget,
)
from pokegent.options.models import Legality, Option

HERE, THERE = (1, 0), (1, 7)


def option(key, kind="npc", **facts):
    target = {"kind": kind, **facts.pop("target", {})}
    return Option(id=key, label=facts.pop("label", key), legality=Legality.LEGAL,
                  executor_ref="field.go", facts={"target": target, **facts})  # fmt: skip


def objective(kind, target=ResolvedTarget(), probes=(), **fields):
    """Resolved by hand: the names were looked up already, the target stays as it was written."""
    written = Objective.model_construct(
        objective_id="goal", revision=1, kind=kind, rationale=None,
        target=SimpleNamespace(item="Poké Ball", species=None, map=None))  # fmt: skip
    return ResolvedObjective(objective=written, target=target, probes=tuple(probes), **fields)


def snapshot(key=HERE, name="DemoTown"):
    identity = SimpleNamespace(group=key[0], number=key[1], name=name)
    player = SimpleNamespace(avatar_x=2, avatar_y=2)
    return SimpleNamespace(map=SimpleNamespace(identity=identity, player=player))


# -- names -------------------------------------------------------------------------------------


@pytest.mark.parametrize("written", [
    "Poké Ball", "poke ball", "POKE_BALL", "ITEM_POKE_BALL", "pokeball", "Poke Balls",
])
def test_every_sensible_spelling_finds_the_same_entry(written):
    assert names.lookup(written, {names.fold("Poké Ball"): 4}, "item") == 4


def test_a_refusal_is_one_sentence_with_the_nearest_names():
    known = ["Silph Scope", "Potion", "Super Potion"]
    text = names.no_such("item", "SilfScope", names.closest("SilfScope", known))
    assert text == 'There is no item called "SilfScope". Did you mean "Silph Scope"?'


MAPS = {
    "Cinnabar Island": 1, "Cinnabar Island, Pokémon Center 1F": 2, "Cinnabar Island, Gym": 3,
    "Tower 1F": 4, "Tower 2F": 5, "Viridian City": 6, "Viridian Forest": 7,
    "Safari Zone, Center": 11, "Safari Zone, East": 12, "Fuchsia City, Safari Zone Entrance": 13,
    "SS Anne, Deck": 8, "SS Anne, Exterior": 9, "SS Anne, 1F, Room 1": 10,
}


@pytest.mark.parametrize("written, found", [
    ("Cinnabar", 1), ("cinnabar gym", 3), ("Tower", 4), ("Viridian", None), ("Nowhere", None),
    ("S.S. Anne", 9), ("SS Anne", 9), ("Safari Zone", 11),
])
def test_part_of_a_place_means_the_place_itself(written, found):
    assert names.by_words(written, MAPS) == found


def test_a_map_reads_like_a_place():
    assert map_label("RocketHideout_B2F") == "Rocket Hideout B2F"
    assert "_" not in map_label("ViridianCity_PokemonCenter_1F")


def test_a_target_with_spaces_needs_no_quotes_in_the_shell():
    assert read_target(["map=Route", "24", "npc=3"]) == {"map": "Route 24", "npc": 3}


# -- talk and fight are proven by what happens -------------------------------------------------


def test_talk_and_fight_are_done_when_the_person_was_met():
    usable = SimpleNamespace(usable=True)
    for kind in ("talked", "fought"):
        probe = ResolvedProbe(kind, map_key=HERE, npc=4, derived=True)
        assert not evaluate_probe(probe, usable, met={(kind, HERE, 5), (kind, THERE, 4)})
        assert evaluate_probe(probe, usable, met={(kind, HERE, 4)})


def test_a_dialog_from_before_the_objective_does_not_count():
    tracker = ObjectiveTracker()
    tracker.talked_to(HERE, 4)
    tracker.set_objective(objective("talk"))
    assert not tracker._met


def test_the_next_decision_says_once_what_was_achieved(harness):
    game = harness()
    game.runner.run()
    said = [str(frame.context.get("objective", "")) for _, frame in game.seen]
    assert [("achieved" in text) for text in said[:3]] == [False, True, False], said


# -- who gives what the objective wants --------------------------------------------------------


NURSE, CLERK = Service(THERE, 1, True, frozenset()), Service((1, 8), 1, False, frozenset({4}))


def errands(*services, sources=(), wild=()):
    world = SimpleNamespace(
        collect_sources=lambda _snapshot, _item: sources,
        wild_encounter_sources=lambda _species: [(key, None) for key in wild],
        map_reader=SimpleNamespace(read_static=lambda *_: SimpleNamespace(usable=False)),
        tables=SimpleNamespace(species_for_dex=lambda number: number))  # fmt: skip
    found = Errands(world)
    found.__dict__["services"] = services
    return found


def test_heal_without_a_map_leads_to_whoever_heals():
    away = errands(NURSE, CLERK).resolve(snapshot(), objective("heal"))
    assert away.navigation_map_keys == {THERE} and away.navigation_target is None


def test_inside_the_center_heal_means_the_nurse():
    inside = errands(NURSE, CLERK).resolve(snapshot(THERE), objective("heal"))
    assert (inside.navigation_target.map_key, inside.navigation_target.npc) == (THERE, 1)


def test_shop_leads_to_a_clerk_who_sells_it_or_says_nobody_does():
    ball = objective("shop", ResolvedTarget(item=4))
    assert errands(NURSE, CLERK).resolve(snapshot(), ball).navigation_map_keys == {(1, 8)}
    nobody = errands(NURSE, CLERK).resolve(snapshot(), objective("shop", ResolvedTarget(item=5)))
    assert nobody.navigation_reason == "No shop sells Poké Ball."


def test_an_item_on_this_map_is_the_goal_and_not_the_map():
    lying = SimpleNamespace(map_key=HERE, object_id=6, status="available")
    taken = SimpleNamespace(map_key=HERE, object_id=5, status="used")
    goal = objective("collect", ResolvedTarget(item=4), navigation_reason="no map named")
    found = errands(sources=(taken, lying)).resolve(snapshot(), goal)
    assert found.navigation_target.npc == 6 and found.navigation_reason is None


def test_an_item_in_a_house_is_looked_for_on_the_floor_where_it_lies(monkeypatch):
    floors = {HERE: "DemoTown", (1, 59): "Mansion_1F", (1, 62): "Mansion_B1F", (1, 9): "Cave_1F"}
    monkeypatch.setattr("pokegent.navigation.errands.map_names.map_name",
                        lambda *key: floors.get(key))  # fmt: skip

    def goes_to(*lying_on, **named):
        goal = objective("collect", ResolvedTarget(1, 59, "Mansion_1F", item=351, **named))
        lying = [SimpleNamespace(map_key=key, object_id=6, status="available") for key in lying_on]
        found = errands(sources=lying).resolve(snapshot(), goal)
        assert found.navigation_target is None or found.navigation_target.npc == 6
        return found.target.map_key

    unchanged = goes_to()
    assert goes_to((1, 62)) == (1, 62) != unchanged
    assert goes_to((1, 59), (1, 62)) == unchanged  # there is one on the floor that was named
    assert goes_to((1, 9)) == unchanged  # elsewhere: the player may know of a hidden one here
    assert goes_to((1, 62), x=3, y=4) == unchanged  # and an exact spot is meant


def test_a_species_that_does_not_live_there_says_where_it_does(monkeypatch):
    monkeypatch.setattr("pokegent.navigation.errands.map_names.map_name", lambda *_: "DemoWood")
    goal = objective("collect", ResolvedTarget(1, 0, "DemoTown", species=16, what="Pidgey"),
                     navigation_reason="not here")  # fmt: skip
    text = errands(wild=()).resolve(snapshot(), goal).navigation_reason
    assert "does not live in the wild" in text
    text = errands(wild=(THERE,)).resolve(snapshot(), goal).navigation_reason
    assert text == "Pidgey does not live in Demo Town. It lives in: Demo Wood."


# -- the marked option is the next real action -------------------------------------------------


def edge(kind, start, end, *unmet):
    needs = tuple(NavigationRequirement("item", need, False, "state") for need in unmet)
    return NavigationEdge(kind, NavigationNode(*start), NavigationNode(*end), kind, 1, needs)


def field(resolved, options, plan=None):
    graph = SimpleNamespace(state=lambda _key: None)
    navigation = SimpleNamespace(
        graph=graph, _use_live_elevator_exit=lambda _snap, plan, _options: plan,
        _matches=lambda option, edge, _plan, gate_index: option.id == edge.stable_key,
        obstacle_text=lambda _plan, _index, snapshot: "a boulder at 3,3")  # fmt: skip
    route = SimpleNamespace(errand=lambda _world, _snap, goal: goal, plan=lambda *_: plan,
                            detour=None, ends=None, lessons=())  # fmt: skip
    builder = SimpleNamespace(navigation=navigation, route=route, world=None,
                              route_step_label=lambda _edge: "door to Demo Cave")  # fmt: skip
    ctx = SimpleNamespace(snapshot=snapshot(), recent_failed=())
    return open_field._route(builder, ctx, resolved, options)


def test_the_last_action_is_marked_and_not_the_map():
    nurse = ResolvedTarget(*HERE, npc=1)
    options, route = field(
        objective("heal", navigation_target=nurse),
        [option("warp:0", "warp"), option("talk:1", target={"local_id": 1}, label="the nurse")])
    assert route == {"next": "the nurse", "option": "talk:1"}
    assert [o.id for o in options if o.facts.get("next_route_step")] == ["talk:1"]


def test_catching_goes_on_in_the_nearest_grass_where_the_species_lives():
    goal = objective("collect", ResolvedTarget(species=16), navigation_map_keys=frozenset({HERE}))
    _, route = field(goal, [
        option("grass:9", "grass", steps=9, encounter_species=(16, 19)),
        option("grass:2", "grass", steps=2, encounter_species=(16,)),
        option("grass:1", "grass", steps=1, encounter_species=(19,))])  # fmt: skip
    assert route["option"] == "grass:2"


def test_a_blocked_way_is_walked_up_to_the_obstacle_and_named():
    steps = (edge("walk", (*HERE, 2, 2), (*HERE, 2, 3)),
             edge("boulder", (*HERE, 2, 3), (*HERE, 2, 4), "strength"))  # fmt: skip
    plan = NavigationPlan(steps[0].source, NavigationTarget(*THERE), None, steps,
                          ("strength",))  # fmt: skip
    _, route = field(objective("reach", ResolvedTarget(*THERE)), [], plan)
    assert route["blocked"] == "a boulder at 3,3" and route["option"] == "tile:2:3"


def test_what_blocks_is_an_action_when_the_player_can_do_it():
    ball = edge("walk", (*HERE, 2, 2), (*HERE, 2, 3), "collect the blocking item")
    plan = NavigationPlan(ball.source, NavigationTarget(*THERE), None, (ball,), ball.unmet)
    _, route = field(objective("reach", ResolvedTarget(*THERE)),
                     [option("walk", "item", label="Pick up Moon Stone")], plan)  # fmt: skip
    assert route == {"next": "Pick up Moon Stone", "option": "walk", "why": "it lies in the way"}


@pytest.mark.parametrize("need, said", [
    ("Lift Key (permission flag 0x2AB)", "Lift Key"),
    ("door needs 2 counted trainers", "a door that opens once 2 of its guards are beaten"),
    ("flag 0x2AB", "something in the story has to happen first"),
    ("story var 0x407E eq 3 (RAM: 0)", "something in the story has to happen first"),
])
def test_a_requirement_has_no_flag_numbers(need, said):
    assert _plain_need(need) == said


# -- what things are called --------------------------------------------------------------------


def place(behavior=0, name="DemoTown", kind="town", person=None):
    return SimpleNamespace(
        identity=SimpleNamespace(name=name, map_type_name=kind),
        bg_events=(SimpleNamespace(index=0, x=1, y=1),), behavior=lambda _x, _y: behavior,
        object_by_local_id=lambda _who: person)  # fmt: skip


SIGN = option("sign:0", "sign", target={"bg": 0}, label="Examine/use: scripted interaction")


@pytest.mark.parametrize("state, said", [
    (place(0x81), "Look at the bookshelf"), (place(0x83), "Look at the PC"),
    (place(0x84), "Read the sign"), (place(0), "Examine this spot"),
    (place(0, "DemoTower_Elevator"), "Use the elevator panel"),
])
def test_a_sign_event_is_called_what_it_is(state, said):
    assert words.label(SIGN, state, None) == said


def test_people_are_described_and_things_are_not_talked_to():
    def said(graphics, **facts):
        who = option("talk:1", target={"local_id": 1}, **facts)
        return words.label(who, place(person=SimpleNamespace(graphics_id=graphics)), None)

    assert said(K.OBJ_EVENT_GFX_NURSE) == "Talk to the nurse"
    assert said(94) == "Look at a Pokédex"
    assert said(22, trainer_defeated=False).endswith("(a trainer you have not beaten yet)")
    assert said(22, trainer_defeated=True).endswith("(already beaten)")


def test_only_the_way_into_the_ground_is_a_cave_entrance():
    way = option("warp:0", "warp", target={"dest": THERE}, label="Go through the cave entrance")

    def said(here, there):
        graph = SimpleNamespace(state=lambda _key: place(kind=there))
        return words.label(way, place(kind=here), None, graph)

    assert said("route", "indoor") == "Go through the door"
    assert said("underground", "route") == "Go through the cave exit"
    assert said("route", "underground") == "Go through the cave entrance"


def test_an_elevator_exit_names_the_floor_it_was_sent_to(monkeypatch):
    monkeypatch.setattr(words, "pretty_map_name", lambda key: f"floor {key[1]}")
    door = option("warp:0", "warp", target={"dynamic": True}, label="Exit to an unknown place")
    snap = SimpleNamespace(dynamic_warp=SimpleNamespace(map_group=1, map_number=45))
    assert words.label(door, place(), snap) == "Exit to floor 45"
    assert words.label(door, place(), SimpleNamespace(dynamic_warp=None)) == door.label


def test_a_walk_option_is_the_tile_a_player_may_name():
    assert direct.tile_option(4, 5).id == "tile:4:5"


def test_training_needs_only_a_level_of_the_first_pokemon():
    from pokegent.goals.validate import validate

    asked = Objective(objective_id="t", revision=1, kind="train", target={"level": 14},
                      rationale="r")
    found = validate(asked)
    assert found.reasons == () or found.reasons == []
    probe, = found.resolved.probes
    assert (probe.kind, probe.slot, probe.min_level) == ("mon_level", 0, 14)
    without = validate(asked.model_copy(update={"target": type(asked.target)()}))
    assert "train needs a level" in str(without.reasons)


def test_the_rival_is_met_and_not_looked_for():
    from pokegent.goals.validate import validate

    directory = SimpleNamespace(
        people=lambda *_key: {}, find_person=lambda *_a, **_k: [((4, 3), 8)],
        called=lambda name: "your rival" if name == "GREEN" else name)  # fmt: skip
    asked = {"objective_id": "f", "revision": 1, "kind": "fight", "rationale": "r",
             "target": {"npc": "GREEN"}}
    assert "you meet on the way" in validate(asked, directory=directory).reasons[0].detail


def test_a_pokemon_on_the_map_is_beaten_once_it_is_gone():
    from pokegent.goals.directory import Person
    from pokegent.goals.validate import _met

    sleeping = Person("a sleeping Snorlax", gone_flag=0x54)
    directory = SimpleNamespace(people=lambda *_key: {5: sleeping})
    probe = _met("fight", ResolvedTarget(group=3, number=30, npc=5), directory)
    for flags, met, fighting, done in (
            ((), (), False, False), ((0x54,), (), False, True), ((0x54,), (), True, False),
            ((), {("fought", (3, 30), 5)}, False, True)):  # fmt: skip
        battle = SimpleNamespace(active=fighting)
        now = SimpleNamespace(usable=True, battle=battle, flags=SimpleNamespace(
            is_set=lambda flag, flags=flags: flag in flags))
        assert evaluate_probe(probe, now, met=met) is done


def _commands_of(*rows):
    from pokegent.games.gen3.firered.rom.script_scan import Cmd

    def words(*values):
        return b"".join(value.to_bytes(2, "little") for value in values)

    battle = {"trainerbattle": lambda kind, who: bytes([kind]) + words(who, 0)}
    return tuple(Cmd(at, 0, name, battle.get(name, words)(*values))
                 for at, (name, *values) in enumerate(rows))  # fmt: skip


def test_whoever_fights_again_after_a_defeat_is_beaten_by_the_flag_of_their_own_script():
    from pokegent.games.gen3.firered.maps.world import own_battle_flag
    from pokegent.goals.directory import Person
    from pokegent.goals.validate import _met

    asked, kept = ("checkflag", 0x4B8), ("setflag", 0x4B8)
    again = _commands_of(asked, ("checkflag", 0x844), ("trainerbattle", 3, 410),
                         ("trainerbattle", 3, 735), kept)  # fmt: skip
    assert own_battle_flag(again) == 0x4B8
    # an ordinary trainer, a gym leader who hands something over, and a fight that keeps no flag
    assert own_battle_flag(_commands_of(("trainerbattle", 0, 5))) is None
    assert own_battle_flag(_commands_of(("trainerbattle", 1, 414), asked, kept)) is None
    assert own_battle_flag(_commands_of(("trainerbattle", 3, 348), kept)) is None

    lorelei = Person("Lorelei", trainer_ids=(410, 735), beaten_flag=0x4B8)
    directory = SimpleNamespace(people=lambda *_key: {1: lorelei})
    probe = _met("fight", ResolvedTarget(group=1, number=75, npc=1), directory)
    for flags, done in (((0x500 + 410,), False), ((0x500 + 410, 0x4B8), True)):
        now = SimpleNamespace(usable=True, battle=SimpleNamespace(active=False), flags=(
            SimpleNamespace(is_set=lambda flag, flags=flags: flag in flags)))  # fmt: skip
        assert evaluate_probe(probe, now, met=set()) is done


def test_everyday_words_and_a_person_in_the_place_of_the_map_are_understood(monkeypatch):
    V = importlib.import_module("pokegent.goals.validate")  # the package exports a function

    monkeypatch.setattr(V, "resolve_map", lambda name: HERE if name == "DemoTown" else None)
    monkeypatch.setattr(V.map_names, "map_name", lambda *_key: "DemoTown")
    oak = SimpleNamespace(names=("professor oak",), look="Professor Oak", trainer_ids=(),
                          gone_flag=None)  # fmt: skip
    directory = SimpleNamespace(people=lambda *_key: {4: oak},
                                find_person=lambda *_a, **_k: [(HERE, 4)])  # fmt: skip
    asked = {"objective_id": "t", "revision": 1, "kind": "speak", "rationale": "r",
             "target": {"map": "Professor Oak"}}  # fmt: skip
    found = V.validate(asked).reasons, V._spelled(
        V._named("talk", asked["target"], directory), directory, [], "target")
    assert found[1] == {"npc": 4, "map": "DemoTown"}
    assert "kind" not in str(found[0]).lower()


def test_the_rival_is_known_by_the_name_the_player_gave():
    from pokegent.goals.directory import RomMapDirectory

    directory = RomMapDirectory.__new__(RomMapDirectory)
    directory.live = lambda: SimpleNamespace(player=SimpleNamespace(rival="GREEN"))
    assert directory.called("Green") == directory.called("RIVAL GREEN") == "your rival"
    assert directory.called("Greg") == "Greg"
    directory.live = None  # in a battle nobody reads the name
    assert directory.called("RIVAL GREEN") == "your rival"
