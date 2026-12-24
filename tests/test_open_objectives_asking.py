"""Asking for an objective: who and what a name means, how many to buy, and what is listed."""

import importlib
from types import SimpleNamespace

import pytest

from pokegent.actions.field import open as open_field
from pokegent.agent.mcp import read_target
from pokegent.goals.directory import Person, RomMapDirectory, nearest
from pokegent.goals.source import ObjectiveSession
from pokegent.goals.store import ObjectiveStore
from pokegent.options.models import Form, Legality, Option, fill_form
from pokegent.state import briefing

#: the package exports a function of this name
V = importlib.import_module("pokegent.goals.validate")

#: town 0 with a gym 2 and an upper floor 3 inside; road 1 leads to town 4 with a gym 5
TOWN, ROAD, GYM, FLOOR, OTHER, OTHER_GYM = ((9, n) for n in range(6))
DOORS = {TOWN: [GYM], GYM: [TOWN, FLOOR], FLOOR: [GYM], OTHER: [OTHER_GYM], OTHER_GYM: [OTHER]}
BORDERS = {TOWN: [ROAD], ROAD: [OTHER, TOWN], OTHER: [ROAD]}
NAMES = {TOWN: "DemoCity", ROAD: "Route99", GYM: "DemoCity_Gym", FLOOR: "DemoCity_Gym_2F",
         OTHER: "FarTown", OTHER_GYM: "FarTown_Gym"}  # fmt: skip
PEOPLE = {
    TOWN: {1: "a lass"}, GYM: {1: "Brock", 2: "a camper"}, FLOOR: {1: "a clerk"},
    OTHER: {3: "a clerk"}, OTHER_GYM: {1: "Misty", 2: "a lass", 3: "a lass"},
}  # fmt: skip


def static(key):
    ways = [[SimpleNamespace(dest_group=to[0], dest_number=to[1], dynamic=False)
             for to in way.get(key, ())] for way in (DOORS, BORDERS)]
    return SimpleNamespace(warps=ways[0], connections=ways[1], object_by_local_id=lambda who:
                           SimpleNamespace(hidden_flag_id=0x60 + who if key == GYM else 0))


class Directory(RomMapDirectory):
    """The real lookups on made-up maps."""

    item_names = {13: "Potion", 94: "Moon Stone"}
    species_names = {25: "Pikachu"}
    machines = {"surf": 341}

    def __init__(self):
        self.live = None

    _static = staticmethod(static)

    def people(self, group, number):
        return {who: Person(look, (look,)) for who, look in PEOPLE.get((group, number), {}).items()}

    def describe(self, group, number):
        return V.MapFacts(20, 20, 1, frozenset(PEOPLE.get((group, number), ())))


@pytest.fixture(autouse=True)
def maps(monkeypatch):
    monkeypatch.setattr(V.map_names, "group_sizes", lambda: [0] * 9 + [6])
    monkeypatch.setattr(V.map_names, "map_name", lambda *key: NAMES.get(key))
    V._name_index.cache_clear()
    V._labels.cache_clear()
    yield
    V._name_index.cache_clear()
    V._labels.cache_clear()


def ask(kind, target, directory=None):
    found = V.validate({"objective_id": "goal", "revision": 1, "kind": kind, "target": target},
                       directory=directory or Directory())  # fmt: skip
    return found.resolved.target if found.ok else " ".join(r.detail for r in found.reasons)


# -- who and what is meant ---------------------------------------------------------------------


@pytest.mark.parametrize("written, target", [
    ("Brock", {"name": "Brock"}), ("Professor Oak", {"name": "Professor Oak"}),
    ("Brock map=Demo City", {"name": "Brock", "map": "Demo City"}),
])
def test_the_shell_takes_a_bare_name(written, target):
    assert read_target(written.split()) == target


def test_a_bare_name_is_what_the_kind_is_about():
    assert ask("fight", "Brock").npc == 1 and ask("talk", {"name": "Brock"}).map_key == GYM
    assert ask("shop", "Potion").item == 13
    assert ask("reach", "Far Town").map_key == OTHER
    assert ask("collect", "Moon Stone").item == 94
    assert ask("collect", "Pikachu").species == 25


def test_a_place_means_everything_behind_its_doors_first():
    found = ask("fight", {"npc": "Brock", "map": "Demo City"})
    assert (found.map_key, found.npc) == (GYM, 1)
    # two doors inside comes before the next town, though both are two steps away
    assert ask("talk", {"npc": "clerk", "map": "Demo City"}).map_key == FLOOR
    # not in that town at all: where the only one of that name is
    assert ask("fight", {"npc": "Misty", "map": "Demo City"}).map_key == OTHER_GYM


def test_of_several_places_the_nearest_to_the_player_is_meant():
    directory = Directory()
    flags = SimpleNamespace(set_ids=frozenset())
    here = SimpleNamespace(usable=True, flags=flags,
                           player=SimpleNamespace(map_group=9, map_num=4))  # fmt: skip
    directory.live = lambda: here
    assert ask("talk", "clerk", directory).map_key == OTHER
    here.player.map_num = 2
    assert ask("talk", "clerk", directory).map_key == FLOOR


def test_somebody_the_story_took_away_is_not_meant(monkeypatch):
    monkeypatch.setitem(PEOPLE, OTHER_GYM, {1: "Brock"})
    directory = Directory()
    directory.live = lambda: SimpleNamespace(
        usable=True, flags=SimpleNamespace(set_ids=frozenset({0x61})),
        player=SimpleNamespace(map_group=9, map_num=0))
    assert ask("talk", "Brock", directory).map_key == OTHER_GYM


def test_a_refusal_names_people_or_keys_and_not_the_nameless():
    assert ask("fight", {"npc": "Brok", "map": "Demo City"}) == (
        'There is no person called "Brok". Did you mean "Brock"?')
    assert "talk takes map=, npc=" in ask("talk", {"nmae": "Brock"})
    several = ask("talk", {"npc": "lass", "map": "FarTown_Gym"})
    assert "npc=2" in several and "npc=3" in several
    assert "map=" in ask("talk", "a lass")


def test_nobody_reachable_leaves_every_candidate():
    assert nearest(static, ROAD, [((7, 7), 1), ((7, 8), 2)]) == [((7, 7), 1), ((7, 8), 2)]


# -- how many to buy ---------------------------------------------------------------------------


def bag(count):
    items = (SimpleNamespace(item_id=13, quantity=count),)
    return SimpleNamespace(usable=True, bag=(SimpleNamespace(items=items),), player=None,
                           flags=None, map=None, battle=None, party=(), vars=None)  # fmt: skip


def shop(revision=1, **target):
    return {"objective_id": f"shop{revision}", "revision": revision, "kind": "shop",
            "target": {"item": "Potion", **target}}


@pytest.fixture
def store(tmp_path):
    held = [2]
    store = ObjectiveStore(tmp_path / "objective.json", directory=Directory())
    store.bind_snapshot(lambda: bag(held[0]))
    store.held = held
    return store


def test_quantity_is_how_many_more_to_buy_and_until_how_many_to_have(store):
    assert store.propose(shop(quantity=3)).accepted
    assert store.current().target.until == 5
    assert store.propose(shop(2, until=4)).accepted
    assert store.current().target.until == 4
    assert store.propose(shop(3)).accepted and store.current().target.until == 3


def test_a_restart_does_not_count_again(store, tmp_path):
    store.propose(shop(quantity=3))
    store.held[0] = 4
    again = ObjectiveStore(tmp_path / "objective.json", directory=Directory())
    again.bind_snapshot(lambda: bag(4))
    again.poll()
    assert again.current().target.until == 5


def test_the_purchase_that_fulfils_it_is_said_in_the_same_frame(store):
    store.propose(shop(quantity=3))
    session = ObjectiveSession(store)
    session.refresh()
    before, after = session.current_for(bag(4)), session.current_for(bag(5))
    assert "achieved" not in before.summary and before.target_quantity == 5
    # without kind and item nothing in the shop can call it unaffordable any more
    assert "achieved" in after.summary and not after.kind and not after.target_item


# -- what is listed ----------------------------------------------------------------------------


def option(key, target=None, chooseable=True, **facts):
    return Option(id=key, label=facts.pop("label", key),
                  legality=Legality.LEGAL if chooseable else Legality.UNAVAILABLE,
                  executor_ref="field.go" if chooseable else None,
                  facts={"target": target or {}, **facts})  # fmt: skip


def item(number, name, who=None, effect="evolve", usable=True, **facts):
    slot = f"party:{who[0]}" if who else "none"
    more = {"target_name": who[1]} if who else {}
    return option(f"item:{number}:{slot}", chooseable=usable, item_name=name,
                  effect_classes=[effect], **more, **facts)  # fmt: skip


BAG = [item(94, "Moon Stone", (4, "CLEFAIRY")), item(94, "Moon Stone", (0, "PIDGEY"), usable=False),
       item(85, "Escape Rope", effect="escape"),
       item(13, "Potion", (0, "PIDGEY"), "heal_hp"), item(13, "Potion", (4, "CLEFAIRY"), "heal_hp"),
       item(68, "Rare Candy", (0, "PIDGEY"), usable=False, reason="already level 100"),
       item(327, "Tm39", (0, "PIDGEY"), "teach_move")]  # fmt: skip


def test_the_list_names_the_bag_once_and_only_medicine_by_itself():
    listed, forms = open_field._bag(BAG)
    assert [o.id for o in listed] == ["item:13:party:0", "item:13:party:4"]
    assert "Moon Stone, Escape Rope, Potion" in forms[0].help
    assert forms[0].help.endswith("Potion, 1 TM")
    assert open_field._bag([BAG[-2]]) == ([], ())


@pytest.mark.parametrize("asked, found", [
    ("Moon Stone", "item:94:party:4"), ("moon stone:clefairy", "item:94:party:4"),
    ("escape rope", "item:85:none"), ("Potion:Pidgey", "item:13:party:0"),
    ("94:party:4", "item:94:party:4"),
])
def test_an_item_is_used_by_its_name(asked, found):
    _, forms = open_field._bag(BAG)
    assert fill_form(forms, f"item:{asked}").id == found


@pytest.mark.parametrize("asked, said", [
    ("Potion", "Which one? item:13:party:0"), ("Rare Candy", "already level 100"),
    ("Moon Stone:Mew", "no Mew in the party"), ("TM39", "nobody in the party can learn it"),
    ("Master Ball", "Usable now: Moon Stone"),
])
def test_an_item_that_cannot_be_used_is_refused_with_the_reason(asked, said):
    _, forms = open_field._bag(BAG)
    assert isinstance(forms[0], Form) and said in fill_form(forms, f"item:{asked}")


def lesson(who, forget=None):
    key = item(327, "Tm39", who, "teach_move", move_name="Rock Tomb", forget_move=int(bool(forget)),
               forget_move_name=forget)  # fmt: skip
    return key.model_copy(update={"id": f"{key.id}:{forget}"})


def test_an_hm_nobody_can_learn_is_in_the_bag_all_the_same():
    idle = {"HM03": ("Surf", "nobody in the party can learn it"),
            "HM01": ("Cut", "PARASECT already knows it")}
    _, forms = open_field._bag(BAG, idle=idle)
    assert forms[0].help.endswith("1 TM; HM03 (Surf): nobody in the party can learn it")
    assert fill_form(forms, "item:HM03:Pidgey") == "HM03 (Surf): nobody in the party can learn it."
    assert "PARASECT already knows it" in fill_form(forms, "item:hm01")


def test_which_machines_are_idle_is_read_from_the_bag():
    def mon(name, species, *moves):
        return SimpleNamespace(nickname=name, species=species,
                               moves=[SimpleNamespace(move_id=move) for move in moves])
    moves = {339: 15, 341: 57, 342: 70, 291: 9}
    catalog = SimpleNamespace(
        tables=SimpleNamespace(tmhm_move=moves.get, move_name=lambda move: f"MOVE {move}"),
        can_learn=lambda item, species: item in {1: (339, 342), 2: (342,)}[species])
    bag = [SimpleNamespace(items=[SimpleNamespace(item_id=n) for n in (13, 339, 341, 342, 291)])]
    party = [mon("PARASECT", 1, 15), mon("MACHOP", 2, 1)]
    assert open_field._idle_machines(catalog, SimpleNamespace(bag=bag, party=party)) == {
        "HM01": ("Move 15", "PARASECT already knows it"),
        "HM03": ("Move 57", "nobody in the party can learn it"),
        "TM03": ("Move 9", "nobody in the party can learn it")}


def test_a_move_names_the_machine_that_teaches_it():
    assert Directory().resolve_item("Surf") == 341
    assert "no item called" not in str(ask("collect", {"item": "Surf"}))


LESSONS = [lesson((0, "PIDGEY")), lesson((4, "CLEFAIRY"), "Pound"), lesson((4, "CLEFAIRY"), "Sing")]


@pytest.mark.parametrize("asked, found", [
    ("tm39:pidgey", "item:327:party:0:None"), ("TM39:Pidgey:Fly", "item:327:party:0:None"),
    ("TM39:Clefairy:Sing", "item:327:party:4:Sing"),
    ("TM39 (Rock Tomb):Clefairy:Sing", "item:327:party:4:Sing"),
])
def test_a_move_is_taught_by_naming_who_learns_it_and_what_goes(asked, found):
    _, forms = open_field._bag(BAG, lambda: LESSONS)
    assert fill_form(forms, f"item:{asked}").id == found


@pytest.mark.parametrize("asked, said", [
    ("TM39", "who learns it? item:TM39:PIDGEY, item:TM39:CLEFAIRY"),
    ("TM39:Clefairy", "which one does it forget? item:TM39:Clefairy:Pound"),
    ("TM39:Clefairy:Fly", "which one does it forget?"),
])
def test_what_is_open_about_a_lesson_is_asked_back(asked, said):
    _, forms = open_field._bag(BAG, lambda: LESSONS)
    assert said in fill_form(forms, f"item:{asked}")


def test_one_move_gets_its_pp_back():
    ether = [item(34, "Ether", (0, "PIDGEY"), "pp", move_name=name) for name in ("Gust", "Fly")]
    ether = [o.model_copy(update={"id": f"{o.id}:move:{i}"}) for i, o in enumerate(ether)]
    _, forms = open_field._bag(ether)
    assert fill_form(forms, "item:Ether:Pidgey:fly").id == "item:34:party:0:move:1"
    assert "Which one?" in fill_form(forms, "item:Ether:Pidgey")
    assert "no Pidgey with Surf" in fill_form(forms, "item:Ether:Pidgey:Surf")


def test_two_doors_side_by_side_are_one_entrance():
    def door(index, dest=(1, 5), **facts):
        return option(f"warp:{index}", {"kind": "warp", "dest": dest}, **facts)

    doors = [door(0, steps=4), door(1, steps=3), door(2, steps=9), door(3, (1, 6), steps=5)]
    places = {"warp:0": (13, 28), "warp:1": (14, 28), "warp:2": (30, 28), "warp:3": (15, 28)}
    kept = open_field._one_door(doors, places)
    assert {o.id for o in kept} == {"warp:1", "warp:2", "warp:3"}


def test_a_border_is_named_by_the_tile_where_the_way_crosses_it(monkeypatch):
    border = SimpleNamespace(option_id="edge:N:3:43", kind="edge", at=(23, 0))
    way = SimpleNamespace(moves=(SimpleNamespace(src=(18, 1)), SimpleNamespace(src=(19, 0))))
    monkeypatch.setattr(open_field.N, "Navigator", lambda _state: SimpleNamespace(search=dict))
    monkeypatch.setattr(open_field, "surf_capability", lambda _: SimpleNamespace(available=False))
    monkeypatch.setattr(open_field, "capability_signature", lambda _: "")
    monkeypatch.setattr(open_field.T, "enumerate_targets", lambda *_a, **_k: [border])
    monkeypatch.setattr(open_field.T, "plan_target", lambda *_: way)
    monkeypatch.setattr(open_field.words, "label", lambda option, *_: option.label)
    for name in ("surf_options", "boulder_options"):
        monkeypatch.setattr(open_field, name, lambda *_a, **_k: [])
    monkeypatch.setattr(open_field.bike, "options", lambda *_: [])
    builder = SimpleNamespace(
        target_options=lambda *_: [option("edge:N:3:43", {"kind": "edge"}, label="Go north")],
        travel_options=lambda *_: [], world=None, navigation=None, ledger=None, graph=None,
        plans=None)  # fmt: skip
    found = open_field._map_options(builder, SimpleNamespace(snapshot=None), None)
    assert [o.label for o in found] == ["Go north at 19,0"]


def test_a_screen_on_the_way_follows_the_route_of_the_field(monkeypatch):
    """An elevator panel knows neither who heals nor what comes first; the field does."""
    from pokegent.navigation.adapter import NavigationAdapter

    asked = []
    field = SimpleNamespace(navigation="navigation", world="world")
    route = open_field.Route()
    monkeypatch.setattr(route, "errand", lambda world, _snap, goal: (world, goal))
    monkeypatch.setattr(route, "plan", lambda *args: asked.append(args) or "the way")
    adapter = NavigationAdapter(SimpleNamespace(maps={}))
    adapter.guide = lambda snap, goal: route.guide(field, snap, goal)
    snap = SimpleNamespace(map=SimpleNamespace(player=object()))
    assert adapter.plan(snap, "heal") == "the way"
    assert asked == [("navigation", snap, ("world", "heal"))]
    assert adapter.plan(snap, None) is None


def test_a_gift_is_named_once_with_who_gives_it_and_where(monkeypatch):
    monkeypatch.setattr(briefing.looks, "look", lambda graphics: graphics)
    ticket = SimpleNamespace(name="S.S. TICKET", quantity=1)

    def giver(who, received=False):
        return SimpleNamespace(local_id=who, x=who, y=6, gift=ticket, gift_received=received)

    people = {1: SimpleNamespace(graphics_id="a fan", hidden_flag_set=True),
              2: SimpleNamespace(graphics_id="Bill", hidden_flag_set=False),
              3: SimpleNamespace(graphics_id="Bill", hidden_flag_set=None)}  # fmt: skip
    state = SimpleNamespace(object_by_local_id=people.get)
    view = SimpleNamespace(npcs=[giver(1), giver(2), giver(3)])
    assert briefing._gifts(view, state) == [
        {"gift": "S.S. TICKET", "quantity": 1, "from": "Bill", "at": "2,6"}]
    assert briefing._gifts(SimpleNamespace(npcs=[giver(2, received=True)]), state) == []
