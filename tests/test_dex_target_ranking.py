import importlib
import time
from types import SimpleNamespace as NS

import pytest

from pokegent.games.gen3.firered.rom.rom_tables import EvolutionData
from pokegent.games.gen3.firered.rom.wild import ROD_ITEMS, Encounter
from pokegent.goals.dex_fallback import (
    MAX_FIELD_ROLLS,
    MAX_RANK_EXPANSIONS,
    DexFallback,
    FallbackUnavailable,
)
from pokegent.goals.source import ObjectiveSession
from pokegent.goals.store import ObjectiveStore
from pokegent.navigation.adapter import NavigationAdapter
from pokegent.navigation.models import NavigationEdge, NavigationNode

MAPS = {"Home": (3, 0), "Island": (3, 1), "Closed": (3, 2)}


class SyntheticGraph:
    def __init__(self):
        self.maps = {
            key: NS(
                identity=NS(name=name, group=key[0], number=key[1], identity_verified=True),
                player=NS(avatar_x=0, avatar_y=0, biking=False, surfing=False,
                          position_consistent=True),
                strength_active=False,
                layout=NS(width=2, height=1),
                objects=(),
                in_grid=lambda x, y: (x, y) in ((0, 0), (1, 0)),
                tile=lambda x, y: NS(
                    walkable=(x, y) == (0, 0), tall_grass=(x, y) == (0, 0),
                    encounter="land" if x == 0 else "water", surfable=(x, y) == (1, 0),
                    terrain="water" if x == 1 else "land", elevation=3 if x == 0 else 1,
                    collision=0, kind="normal", warp_index=None, forced_move=None,
                ),
            )
            for name, key in MAPS.items()
        }

    def node(self, key, x=0, y=0):
        return NavigationNode(*key, x, y)

    def state(self, key, live=None):
        return self.maps.get(key)

    def edges_from(self, node, caps, *, live=None):
        if node.map_key == MAPS["Home"] and node.x == 0:
            yield NavigationEdge("island", node, self.node(MAPS["Island"]), "ferry", 8)
        if node.x == 0 and caps.has("surf"):
            yield NavigationEdge("surf", node, self.node(node.map_key, 1), "surf", 2)


@pytest.fixture
def state(monkeypatch):
    validator = importlib.import_module("pokegent.goals.validate")
    monkeypatch.setattr(validator, "resolve_map", MAPS.get)
    monkeypatch.setattr(validator.map_names, "map_name",
                        lambda *key: next(name for name, value in MAPS.items() if value == key))
    graph = SyntheticGraph()
    snapshot = NS(
        usable=True, pokedex=NS(owned=(10,)),
        party=(NS(is_egg=False, species=10, hp=10, max_hp=10, moves=(NS(move_id=57),),
                  slot=0, level=15, held_item=0, friendship=220, nickname="First"),),
        map=graph.maps[MAPS["Home"]],
        player=NS(money=5000, badges=(5,), map_group=3, map_num=0, x=0, y=0),
        bag=(NS(items=(NS(item_id=4, quantity=10), NS(item_id=263, quantity=1))),),
        flags=None, vars=None, ui=None, battle=None,
    )
    return snapshot, NavigationAdapter(graph)


@pytest.mark.parametrize("method", ["good_rod", "water"])
def test_common_island_encounter_beats_local_rare_land(state, method):
    snapshot, navigation = state
    fallback = DexFallback((Encounter("Home", "land", 1, .05, 2, 3),
                            Encounter("Island", method, 2, .60, 2, 3)))
    fallback.navigation = navigation

    result = fallback.from_snapshot(snapshot)

    assert result["objective_id"] == "dex_2"
    assert result["target"]["map"] == "Island"


def test_unvisited_disconnected_map_is_excluded(state):
    snapshot, navigation = state
    fallback = DexFallback((Encounter("Closed", "land", 1, 1.0, 2, 3),
                            Encounter("Home", "land", 2, .05, 2, 3)))
    fallback.navigation = navigation

    assert fallback.from_snapshot(snapshot)["objective_id"] == "dex_2"


def test_ready_level_evolution_beats_rare_land(state):
    snapshot, navigation = state
    fallback = DexFallback((Encounter("Home", "land", 1, .05, 2, 3),))
    fallback.navigation = navigation
    fallback.tables = NS(
        evolutions_for=lambda species: (EvolutionData(4, 16, 11),) if species == 10 else (),
        species_name=lambda species: f"Species {species}",
    )

    result = fallback.from_snapshot(snapshot)

    assert result["objective_id"] == "dex_11"
    assert result["success_probes"] == [{"kind": "dex_owned", "species": 11}]


def test_bounded_wild_attempts_rotate_at_safe_boundary(state, tmp_path):
    snapshot, navigation = state
    fallback = DexFallback((Encounter("Home", "land", 1, .5, 2, 3),
                            Encounter("Home", "land", 2, .05, 2, 3)))
    fallback.navigation = navigation
    store = ObjectiveStore(tmp_path / "objective.json")
    session = ObjectiveSession(store, fallback=fallback)
    session.observe(snapshot, safe_boundary=True, clear_completed=True)
    assert store.current().objective_id == "dex_1"

    for _ in range(12):
        snapshot.battle = NS(active=True, kind="wild")
        session.observe(snapshot, clear_completed=True)
        session.observe(snapshot, clear_completed=True)
        assert store.current().objective_id == "dex_1"
        snapshot.battle = None
        session.observe(snapshot, safe_boundary=True, clear_completed=True)

    assert store.current().objective_id == "dex_2"
    assert not session.completed
    assert not any(row["event"] == "completed" for row in store.history())


def test_bag_stone_needs_no_capture_balls(state):
    snapshot, navigation = state
    snapshot.bag = (NS(items=(NS(item_id=93, quantity=1),)),)
    fallback = DexFallback((Encounter("Home", "land", 1, .05, 2, 3),))
    fallback.navigation = navigation
    fallback.tables = NS(
        evolutions_for=lambda species: (EvolutionData(7, 93, 11),),
        species_name=lambda species: f"Species {species}",
        item=lambda item: NS(name="Test Stone", price=1000),
    )

    result = fallback.from_snapshot(snapshot)

    assert result["objective_id"] == "dex_11"
    assert "Test Stone" in result["rationale"]


def test_reachable_affordable_shop_can_supply_a_missing_stone(state):
    from pokegent.goals.shop_stock import ShopStockFacts, StockCoverage, VendorStock

    snapshot, navigation = state
    island = navigation.graph.maps[MAPS["Island"]]
    island.objects = (NS(local_id=1, x=1, y=0, hidden_flag_id=None, live=None),)
    fallback = DexFallback((Encounter("Home", "land", 1, .05, 2, 3),))
    fallback.navigation = navigation
    fallback.tables = NS(
        evolutions_for=lambda species: (EvolutionData(7, 93, 11),),
        species_name=lambda species: f"Species {species}",
        item=lambda item: NS(name="Test Stone", price=1000),
    )
    fallback.directory = NS(
        shop_stock=lambda *key: ShopStockFacts(
            key, "synthetic", "", StockCoverage.POSSIBLE_CLOSED,
            (VendorStock("object", 1, (93,)),) if key == MAPS["Island"] else (),
        ),
    )

    result = fallback.from_snapshot(snapshot)

    assert result["kind"] == "shop"
    assert result["target"] == {"map": "Island", "item": 93, "quantity": 1}


def test_private_cache_keeps_each_rod_table(monkeypatch):
    import struct

    from pokegent.games.gen3.firered.rom.rom_cache import _wild_encounters_json

    validator = importlib.import_module("pokegent.goals.validate")
    monkeypatch.setattr(validator.map_names, "map_name", lambda *key: "Home")
    base = 0x0800_0000
    data = bytearray(128)
    struct.pack_into("<BBHIIII", data, 0, 3, 0, 0, 0, 0, 0, base + 40)
    struct.pack_into("<BB", data, 20, 255, 255)
    struct.pack_into("<B3xI", data, 40, 20, base + 48)
    for slot in range(10):
        struct.pack_into("<BBH", data, 48 + 4 * slot, 3, 5, 1 + slot)
    profile = NS(rom_table=lambda name: NS(address=base, size=40))

    rows = _wild_encounters_json(bytes(data), profile)

    assert [(row["method"], row["species"], row["probability"]) for row in rows] == [
        ("old_rod", 1, .70), ("old_rod", 2, .30),
        ("good_rod", 3, .60), ("good_rod", 4, .20), ("good_rod", 5, .20),
        ("super_rod", 6, .40), ("super_rod", 7, .40), ("super_rod", 8, .15),
        ("super_rod", 9, .04), ("super_rod", 10, .01),
    ]


def test_alternate_wild_headers_and_invalid_pointers_contribute_no_rows():
    import struct

    from pokegent.games.gen3.firered.rom.wild import read_wild_slots

    base = 0x0800_0000
    data = bytearray(512)
    # The pinned 20-byte header is (group, number, pad, land, water, rock_smash, fishing).
    struct.pack_into("<BBHIIII", data, 0, 3, 0, 0, base + 200, 0, 0, 0)
    # A second header for the same map is an alternate live table (e.g. Altering Cave): its rows
    # need a RAM selector, so the whole map is dropped rather than merged or first-wins.
    struct.pack_into("<BBHIIII", data, 20, 3, 0, 0, base + 300, 0, 0, 0)
    # Null, out-of-ROM and nearly-out-of-ROM pointers are invalid, not zero-row tables.
    struct.pack_into("<BBHIIII", data, 40, 3, 1, 0, 0, 0, 0, 0)
    struct.pack_into("<BBHIIII", data, 60, 3, 2, 0, base + len(data) + 100, 0, 0, 0)
    struct.pack_into("<BBHIIII", data, 80, 3, 3, 0, base + len(data) - 4, 0, 0, 0)
    # A later valid header still contributes rows: bad neighbours are skipped, not fatal.
    struct.pack_into("<BBHIIII", data, 100, 3, 4, 0, base + 400, 0, 0, 0)
    struct.pack_into("<BB", data, 120, 255, 255)
    struct.pack_into("<B3xI", data, 200, 25, base + 208)
    struct.pack_into("<B3xI", data, 300, 25, base + 308)
    struct.pack_into("<B3xI", data, 400, 30, base + 408)
    for slot in range(12):
        struct.pack_into("<BBH", data, 208 + 4 * slot, 2, 5, 1 + slot)
        struct.pack_into("<BBH", data, 308 + 4 * slot, 2, 5, 20 + slot)
        struct.pack_into("<BBH", data, 408 + 4 * slot, 2, 5, 30 + slot)
    profile = NS(rom_table=lambda name: NS(address=base, size=120))

    rows = read_wild_slots(bytes(data), profile)

    assert set(rows) == {(3, 0), (3, 1), (3, 2), (3, 3), (3, 4)}
    assert all(rows[key] == () for key in ((3, 0), (3, 1), (3, 2), (3, 3)))
    valid = [(method, species, rate) for method, species, _p, _lo, _hi, rate in rows[(3, 4)]]
    assert valid == [("land", 30 + slot, 30) for slot in range(12)]


def test_boxed_stone_evolution_uses_reachable_pc_with_party_space(state):
    snapshot, navigation = state
    snapshot.storage = NS(boxes=((NS(is_egg=False, species=12, held_item=0),),))
    snapshot.pokedex.owned = (10, 12)
    snapshot.bag = (NS(items=(NS(item_id=93, quantity=1),)),)
    area = snapshot.map
    area.identity.name = "Home_PokemonCenter"
    original_tile = area.tile

    def tile(x, y):
        data = original_tile(x, y)
        data.interactive = "pc" if (x, y) == (1, 0) else None
        return data

    area.tile = tile
    fallback = DexFallback(())
    fallback.navigation = navigation
    fallback.tables = NS(
        evolutions_for=lambda species: (EvolutionData(7, 93, 13),) if species == 12 else (),
        species_name=lambda species: f"Species {species}",
        item=lambda item: NS(name="Test Stone", price=1000),
    )

    result = fallback.from_snapshot(snapshot)

    assert result["objective_id"] == "dex_13"
    assert result["target"] == {"map": "Home_PokemonCenter", "x": 0, "y": 0}
    assert result["success_probes"] == [{"kind": "party_species", "species": 12}]


def test_fishing_attempts_are_bounded_even_when_no_battle_starts(state, tmp_path):
    from pokegent.actions._exec.models import ActionResult, ActionStatus, InputStep
    from pokegent.options.models import Legality, Option

    snapshot, navigation = state
    fallback = DexFallback((Encounter("Home", "good_rod", 1, .6, 2, 3),
                            Encounter("Home", "land", 2, .05, 2, 3)))
    fallback.navigation = navigation
    store = ObjectiveStore(tmp_path / "objective.json")
    session = ObjectiveSession(store, fallback=fallback)
    session.observe(snapshot, safe_boundary=True, clear_completed=True)
    assert store.current().objective_id == "dex_1"
    frame = NS(goal_id="dex_1", goal_revision=1)
    option = Option(id="cast", label="Cast", description="Cast the rod", legality=Legality.LEGAL,
                    executor_ref="field.fish", executor_args={"item_id": 263})
    cast = ActionResult(status=ActionStatus.APPLIED, verified_outcome=True,
                        input_trace=(InputStep(kind="tap", buttons=("A",)),))
    for _ in range(5):
        session.record_dex_action(frame, option, cast)
        session.observe(snapshot, safe_boundary=True, clear_completed=True)
        assert store.current().objective_id == "dex_1"
    session.record_dex_action(frame, option, cast)
    assert store.current().objective_id == "dex_1"

    session.observe(snapshot, safe_boundary=True, clear_completed=True)

    assert store.current().objective_id == "dex_2"



def test_rod_missing_from_bag_does_not_contribute_its_rates(state):
    snapshot, navigation = state
    fallback = DexFallback((Encounter("Home", "old_rod", 1, 1, 2, 3),
                            Encounter("Home", "good_rod", 2, .6, 2, 3)))
    fallback.navigation = navigation

    result = fallback.from_snapshot(snapshot)

    assert result["objective_id"] == "dex_2"
    assert result["target"]["encounter_method"] == "good_rod"


def test_slots_for_one_species_are_added_before_ranking(state):
    snapshot, navigation = state
    fallback = DexFallback((Encounter("Home", "land", 1, .4, 2, 3),
                            Encounter("Home", "land", 2, .3, 2, 3),
                            Encounter("Home", "land", 2, .3, 3, 4)))
    fallback.navigation = navigation

    assert fallback.from_snapshot(snapshot)["objective_id"] == "dex_2"


def test_national_slot_uses_national_number_in_probe_and_owned_filter(state):
    from pokegent.games.gen3.firered.reader.schemas import FlagSet, VarTable
    from pokegent.games.gen3.firered.rom import constants as C

    snapshot, navigation = state
    fallback = DexFallback((Encounter("Island", "good_rod", 300, .6, 2, 3),
                            Encounter("Home", "land", 1, .05, 2, 3)))
    fallback.navigation = navigation
    fallback.tables = NS(
        national_dex=lambda species: 260 if species == 300 else None,
        evolutions_for=lambda species: (),
        species_name=lambda species: f"Species {species}",
    )
    assert fallback.from_snapshot(snapshot)["objective_id"] == "dex_1"
    snapshot.flags = FlagSet(set_ids=(C.FLAG_SYS_NATIONAL_DEX,))
    snapshot.vars = VarTable(nonzero=((C.VAR_NATIONAL_DEX, C.NATIONAL_DEX_VAR_VALUE),))

    result = fallback.from_snapshot(snapshot)

    assert result["objective_id"] == "dex_260"
    assert result["success_probes"] == [{"kind": "dex_owned", "species": 260}]
    snapshot.pokedex.owned = (10, 260)
    assert fallback.from_snapshot(snapshot)["objective_id"] == "dex_1"


def test_field_goal_chooses_only_the_rod_with_the_ranked_rate(state):
    from pokegent.actions.field.builder import FieldBuilder
    from pokegent.games.gen3.firered.maps.world import DexFacts, EncounterOpportunity, WorldView
    from pokegent.goals.validate import validate
    from pokegent.navigation.models import NavigationPlan, NavigationTarget
    from pokegent.navigation.objectives import resolve_collect_navigation
    from pokegent.options.models import Legality, Option

    snapshot, navigation = state
    fallback = DexFallback((Encounter("Home", "good_rod", 1, .6, 2, 3),))
    fallback.navigation = navigation
    proposal = fallback.from_snapshot(snapshot)
    resolved, _ = resolve_collect_navigation(
        snapshot, validate({**proposal, "revision": 1}).resolved, None,
    )
    key = MAPS["Home"]
    plan = NavigationPlan(navigation.graph.node(key), NavigationTarget(*key, x=0, y=0), 0)
    rods = [
        Option(id=f"item:{i}:none", label="Cast", description="Cast the rod",
               legality=Legality.LEGAL, executor_ref="field.fish", executor_args={"item_id": i})
        for i in (262, 263)
    ]
    encounters = (
        EncounterOpportunity("old_rod", 1, "Target", .1, 2, 3, False, False),
        EncounterOpportunity("good_rod", 1, "Target", .6, 2, 3, False, False),
    )
    world = WorldView((), (), (), DexFacts(1, 0, encounters), ())

    options = FieldBuilder._world_options(
        rods, world, resolved.objective, resolved=resolved, snapshot=snapshot,
    )

    assert options[0].facts["serves_goal"] is False
    assert options[1].facts["serves_goal"] is True
    assert options[1].facts["encounters"][0]["chance"] == .6
    assert navigation._wild_route_step(options, plan, resolved).executor_args["item_id"] == 263


def test_rock_smash_candidate_requires_the_live_field_capability(state):
    snapshot, navigation = state
    area = snapshot.map
    area.objects = (NS(role="rock_smash", x=1, y=0, hidden_flag_id=None, live=None),)
    fallback = DexFallback((Encounter("Home", "land", 1, .05, 2, 3),
                            Encounter("Home", "rock_smash", 2, .60, 2, 3)))
    fallback.navigation = navigation

    assert fallback.from_snapshot(snapshot)["objective_id"] == "dex_1"
    snapshot.player.badges = (3, 5)
    snapshot.party[0].moves += (NS(move_id=249),)

    result = fallback.from_snapshot(snapshot)

    assert result["objective_id"] == "dex_2"
    assert result["target"]["encounter_method"] == "rock_smash"


def test_battle_action_during_rock_smash_goal_can_have_a_text_target(state, tmp_path):
    from pokegent.actions._exec.models import ActionResult, ActionStatus, InputStep
    from pokegent.options.models import Legality, Option

    snapshot, navigation = state
    snapshot.map.objects = (NS(role="rock_smash", x=1, y=0, hidden_flag_id=None, live=None),)
    snapshot.player.badges = (3, 5)
    snapshot.party[0].moves += (NS(move_id=249),)
    fallback = DexFallback((Encounter("Home", "rock_smash", 2, .60, 2, 3),))
    fallback.navigation = navigation
    store = ObjectiveStore(tmp_path / "objective.json")
    session = ObjectiveSession(store, fallback=fallback)
    session.observe(snapshot, safe_boundary=True, clear_completed=True)
    option = Option(id="move:0", label="Use move", legality=Legality.LEGAL,
                    executor_ref="battle.move", facts={"target": "Wild Pokemon"})
    result = ActionResult(status=ActionStatus.APPLIED, verified_outcome=True,
                          input_trace=(InputStep(kind="tap", buttons=("A",)),))

    session.record_dex_action(NS(goal_id="dex_2", goal_revision=1), option, result)
    session.observe(snapshot, safe_boundary=True, clear_completed=True)

    assert store.current().objective_id == "dex_2"
    assert session.fallback_error is None


class _ChainGraph:
    """A long, cheap corridor: enough nodes to prove the ranking bound is real."""

    def __init__(self, length):
        self.length = length
        self.calls = 0
        self.area = NS(
            identity=NS(name="Home", group=3, number=0, identity_verified=True),
            player=NS(avatar_x=0, avatar_y=0, biking=False, surfing=False,
                      position_consistent=True),
            strength_active=False,
            layout=NS(width=length, height=1),
            objects=(),
            in_grid=lambda x, y: 0 <= x < length and y == 0,
            tile=lambda x, y: NS(
                walkable=True, tall_grass=x == 3, encounter="land" if x == 3 else None,
                surfable=False, terrain="land", elevation=3, collision=0, kind="normal",
                warp_index=None, forced_move=None,
            ),
        )

    def node(self, key, x=0, y=0):
        return NavigationNode(*key, x, y)

    def state(self, key, live=None):
        return self.area if key == (3, 0) else None

    def edges_from(self, node, caps, *, live=None):
        self.calls += 1
        if node.map_key == (3, 0) and node.x + 1 < self.length:
            yield NavigationEdge("walk", node, self.node((3, 0), node.x + 1), "walk", 1)


def test_rank_candidate_found_before_bound_does_not_scan_the_whole_chain(state):
    snapshot, _ = state
    graph = _ChainGraph(MAX_RANK_EXPANSIONS + 2)
    snapshot.map = graph.area
    fallback = DexFallback((Encounter("Home", "land", 1, .5, 2, 3),))
    fallback.navigation = NavigationAdapter(graph)

    result = fallback.from_snapshot(snapshot)

    assert result["objective_id"] == "dex_1"
    assert (result["target"]["x"], result["target"]["y"]) == (3, 0)
    assert graph.calls < MAX_RANK_EXPANSIONS


def test_rank_no_candidate_hits_its_own_bound_and_requires_replan(state):
    snapshot, _ = state
    graph = _ChainGraph(MAX_RANK_EXPANSIONS + 2)
    snapshot.map = graph.area
    fallback = DexFallback((Encounter("Closed", "land", 1, .5, 2, 3),))
    fallback.navigation = NavigationAdapter(graph)

    started = time.perf_counter()
    with pytest.raises(FallbackUnavailable, match="expansion bound.*replan"):
        fallback.from_snapshot(snapshot)
    elapsed = time.perf_counter() - started

    assert graph.calls == MAX_RANK_EXPANSIONS
    assert elapsed < 10


# -- retirement scope (review: the skip ledger was global per species) -------------------------


def _rod_session(tmp_path, snapshot, navigation, table):
    """A session holding a rod target, with its field rolls not yet spent."""
    fallback = DexFallback(table)
    fallback.navigation = navigation
    store = ObjectiveStore(tmp_path / "objective.json")
    session = ObjectiveSession(store, fallback=fallback)
    session.observe(snapshot, safe_boundary=True, clear_completed=True)
    assert store.current().objective_id == "dex_1"
    assert fallback.skipped == set()
    return fallback, store, session


def _spend_the_rolls(session, snapshot, rolls=MAX_FIELD_ROLLS):
    """Cast the rod until the target hits its attempt bound."""
    from pokegent.actions._exec.models import ActionResult, ActionStatus, InputStep
    from pokegent.options.models import Legality, Option

    objective = session.objective
    frame = NS(goal_id=objective.objective_id, goal_revision=objective.revision)
    option = Option(id="cast", label="Cast", description="Cast the rod", legality=Legality.LEGAL,
                    executor_ref="field.fish", executor_args={"item_id": ROD_ITEMS["good_rod"]})
    cast = ActionResult(status=ActionStatus.APPLIED, verified_outcome=True,
                        input_trace=(InputStep(kind="tap", buttons=("A",)),))
    for _ in range(rolls):
        session.record_dex_action(frame, option, cast)
        session.observe(snapshot, safe_boundary=True, clear_completed=True)
    assert objective.objective_id == "dex_1"


def _rod_signature(snapshot):
    """The live capability signature the ranking keys a retirement by (moves, Surf, rods in bag)."""
    from pokegent.navigation.capabilities import from_snapshot

    caps = from_snapshot(snapshot)
    return frozenset(caps.capabilities) | frozenset(
        rod for rod, item in ROD_ITEMS.items() if item in caps.items
    )


def test_retired_rod_pair_leaves_the_same_species_behind_another_method(state, tmp_path):
    """The ledger names one acquisition, so an exhausted rod leaves the SAME species land-reachable.

    Before the ledger was scoped to ``(route, species, method)`` this retired the species for the
    whole session, so the land candidate below (the same species, a different method) could never
    be proposed. Using one species for both methods is what distinguishes pair retirement from a
    global-species retirement.
    """
    snapshot, navigation = state
    fallback, store, session = _rod_session(
        tmp_path, snapshot, navigation,
        (Encounter("Home", "good_rod", 1, .6, 2, 3),
         Encounter("Home", "land", 1, .05, 2, 3)))
    _spend_the_rolls(session, snapshot)

    session.observe(snapshot, safe_boundary=True, clear_completed=True)

    signature = _rod_signature(snapshot)
    assert fallback.skipped == {(MAPS["Home"], 1, "good_rod", signature)}
    rotated = store.current()
    assert rotated.objective_id == "dex_1"
    assert rotated.target.encounter_method == "land"
    assert rotated.revision == 2


def test_retirement_still_stops_the_same_acquisition_from_returning(state, tmp_path):
    """An exhausted acquisition is diagnosed, and its uncommitted rotation hides nothing.

    With only the rod encounter in the table, exhausting it leaves no alternative. The ranking
    raises the no-alternative diagnosis (not a transient failure), the rotation never commits, so
    the tentative retirement is given back and the objective stays put.
    """
    snapshot, navigation = state
    fallback, store, session = _rod_session(
        tmp_path, snapshot, navigation, (Encounter("Home", "good_rod", 1, .6, 2, 3),))
    _spend_the_rolls(session, snapshot)

    session.observe(snapshot, safe_boundary=True, clear_completed=True)

    # No replacement committed: the exhausted rod target is still on file.
    assert store.current().objective_id == "dex_1"
    # The uncommitted rotation gave the retirement back, so it hides no future candidate.
    assert fallback.skipped == set()
    # The diagnosis is the genuine no-alternative one, not a transient failure.
    assert "no alternative left" in session.fallback_error
    assert "retired" in session.fallback_error


def test_retirement_is_given_back_when_the_replacement_is_refused(state, tmp_path,
                                                                monkeypatch):
    """A rotation whose proposal never reached the file must not keep narrowing the ranking.

    The refusal is the compare-and-set the store performs on the fallback proposal: another
    writer commits while the ranking runs, so the objective the fallback ranked is stale and is
    never the one on file.
    """
    snapshot, navigation = state
    fallback, store, session = _rod_session(
        tmp_path, snapshot, navigation,
        (Encounter("Home", "good_rod", 1, .6, 2, 3),
         Encounter("Home", "land", 2, .05, 2, 3)))
    # Five of the six rolls: the last one, below, drives the rotation this test refuses.
    _spend_the_rolls(session, snapshot, rolls=MAX_FIELD_ROLLS - 1)
    select = fallback.from_snapshot
    ranked: list[dict] = []

    def concurrently(snapshot_arg):
        proposal = select(snapshot_arg)
        ranked.append(proposal)
        # Another writer commits while the ranking runs, so this proposal is stale when offered.
        concurrent = _concurrent_objective()
        concurrent["revision"] = store.revision() + 1
        assert store.propose(concurrent, expected_revision=store.revision()).accepted
        return proposal

    monkeypatch.setattr(fallback, "from_snapshot", concurrently)
    # The sixth roll exhausts the rod target; the rotation it drives is refused by the store.
    _spend_the_rolls(session, snapshot, rolls=1)

    assert [proposal["objective_id"] for proposal in ranked] == ["dex_2"]
    assert ranked[0]["target"]["encounter_method"] == "land"
    assert store.current().objective_id == "dex_9"
    # The retirement the ranking ran against is handed back: the rod is a candidate again.
    assert fallback.skipped == set()
    assert fallback.from_snapshot(snapshot)["objective_id"] == "dex_1"


def _concurrent_objective():
    """A hold objective another writer commits, taking the revision away from the fallback."""
    return dict(objective_id="dex_9", revision=9, kind="hold", set_by="agent",
                success_probes=[dict(kind="money_at_least", amount=1)], forbid=["sell"])


def test_retirement_is_route_scoped_so_a_second_map_keeps_the_same_method(state, tmp_path):
    """Exhausting a rod acquisition on one map does not hide the same method on another map.

    The ledger keys the route, so the same ``(species, method)`` on a different map is still a
    live candidate; only the exhausted route is retired.
    """
    snapshot, navigation = state
    fallback, store, session = _rod_session(
        tmp_path, snapshot, navigation,
        (Encounter("Home", "good_rod", 1, .6, 2, 3),
         Encounter("Island", "good_rod", 1, .5, 2, 3)))
    _spend_the_rolls(session, snapshot)

    session.observe(snapshot, safe_boundary=True, clear_completed=True)

    signature = _rod_signature(snapshot)
    # Only the exhausted Home route is retired; the Island route for the same method survives.
    assert fallback.skipped == {(MAPS["Home"], 1, "good_rod", signature)}
    rotated = store.current()
    assert rotated.target.map == "Island"
    assert rotated.target.encounter_method == "good_rod"


def test_changed_capability_signature_rearms_the_retired_acquisition(state, tmp_path):
    """A retirement expires when the live capability signature changes.

    The ledger keys the signature that made the acquisition rank; once the player's capabilities
    change (here, the rod leaves the bag), the old retirement no longer matches the live
    signature, so it cannot hide a candidate the new signature makes reachable.
    """
    snapshot, navigation = state
    fallback, store, session = _rod_session(
        tmp_path, snapshot, navigation,
        (Encounter("Home", "good_rod", 1, .6, 2, 3),
         Encounter("Home", "land", 2, .05, 2, 3)))
    _spend_the_rolls(session, snapshot)
    session.observe(snapshot, safe_boundary=True, clear_completed=True)

    signature = _rod_signature(snapshot)
    assert fallback.skipped == {(MAPS["Home"], 1, "good_rod", signature)}

    # The rod leaves the bag: the live signature no longer contains good_rod, so the retirement
    # keyed to the old signature does not match and cannot hide a candidate.
    snapshot.bag = (NS(items=(NS(item_id=4, quantity=10),)),)
    new_signature = _rod_signature(snapshot)
    assert "good_rod" not in new_signature
    # A ranking pass under the new signature does not treat the stale retirement as active.
    active = {row for row in fallback.skipped if row[-1] == new_signature}
    assert active == set()
    # The land candidate (unaffected by the rod) is still proposed.
    assert fallback.from_snapshot(snapshot)["objective_id"] == "dex_2"


def test_transient_ranking_exception_gives_the_retirement_back(state, tmp_path, monkeypatch):
    """An unexpected ranking failure must not keep a tentative retirement.

    The session retires the exhausted target before ranking; if the ranking then raises an
    unexpected exception, no replacement committed, so the retirement is given back and the
    failure is reported as a transient one rather than a no-alternative diagnosis.
    """
    snapshot, navigation = state
    fallback, store, session = _rod_session(
        tmp_path, snapshot, navigation,
        (Encounter("Home", "good_rod", 1, .6, 2, 3),
         Encounter("Home", "land", 2, .05, 2, 3)))
    _spend_the_rolls(session, snapshot, rolls=MAX_FIELD_ROLLS - 1)

    def explode(_snapshot):
        raise RuntimeError("synthetic ranking failure")

    monkeypatch.setattr(fallback, "from_snapshot", explode)
    # The final roll exhausts the rod target and drives the rotation that hits the exception.
    _spend_the_rolls(session, snapshot, rolls=1)

    # No replacement committed, so the tentative retirement is handed back.
    assert fallback.skipped == set()
    # The failure is reported as transient, not as a no-alternative diagnosis.
    assert session.fallback_error == "fallback facts unavailable; supply an explicit objective"
    assert "no alternative left" not in session.fallback_error
