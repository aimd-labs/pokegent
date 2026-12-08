"""Synthetic post-Champion progression facts and League objective admission (FireRed).

The flag/var/item ids are the pret values named in ``rom.constants``; snapshots are invented.
"""

import importlib
import json
from types import SimpleNamespace as N

import pytest
from test_team_review_fact import _tables
from test_team_review_opponent import Trainers

from pokegent.actions import team_review as review_module
from pokegent.games.gen3.firered.reader.schemas import (
    BagItem,
    BagPocket,
    FlagSet,
    Health,
    Player,
    ReadError,
    StateSnapshot,
    VarTable,
)
from pokegent.games.gen3.firered.rom import constants as C
from pokegent.games.gen3.mechanics import postgame
from pokegent.goals.store import ObjectiveStore
from pokegent.goals.validate import MapFacts
from pokegent.state.briefing import build_briefing

CELIO = C.VAR_MAP_SCENE_ONE_ISLAND_POKEMON_CENTER_1F
NATIONAL = ((C.VAR_NATIONAL_DEX, C.NATIONAL_DEX_VAR_VALUE),)
CLEAR = (C.FLAG_SYS_GAME_CLEAR,)
DEX = (C.FLAG_SYS_NATIONAL_DEX,)
MAPS = {(3, 7): "PewterCity", (1, 4): "PokemonLeague_LoreleisRoom",
        (1, 0): "IndigoPlateau_PokemonCenter_1F", (31, 0): "OneIsland_PokemonCenter_1F"}


def snapshot(flags=(), celio=0, national=True, usable=True, items=()):
    if not usable:
        return StateSnapshot.create(
            rom_profile="synthetic", snapshot_seq=1, emulator_frame=0,
            health=Health(valid=False, read_errors=(
                ReadError(subsystem="test", code="invalid", message="synthetic"),)))
    pairs = (NATIONAL if national else ()) + (((CELIO, celio),) if celio else ())
    return StateSnapshot.create(
        rom_profile="synthetic",
        snapshot_seq=1,
        emulator_frame=0,
        health=Health(valid=True, read_errors=()),
        player=Player(name="Test", gender="male", tid=0, sid=0, map_group=3, map_num=7,
                      map_layout_id=0, x=4, y=5, money=0, coins=0, badges=tuple(range(1, 9))),
        bag=(BagPocket(pocket="key_items", capacity=30,
                       items=tuple(BagItem(item_id=i, quantity=1) for i in items)),),
        flags=FlagSet(set_ids=tuple(sorted(set(flags)))),
        vars=VarTable(nonzero=tuple(sorted(pairs))),
    )


# -- facts --------------------------------------------------------------------------------------

def test_nothing_before_the_hall_of_fame():
    assert postgame.postgame_progress(snapshot(flags=(C.FLAG_DEFEATED_LORELEI,))) is None


def test_unreadable_flags_stay_unknown():
    assert postgame.postgame_progress(N(flags=None)) == {"schema": "postgame/1",
                                                         "unknown": "event flags unreadable"}


@pytest.mark.parametrize("flags,celio,national,next_id", [
    (CLEAR, 0, False, "meet_celio"),
    (CLEAR, 3, False, "national_dex"),
    (CLEAR + DEX, 3, True, "ruby_requested"),
    (CLEAR + DEX, 4, True, "ruby"),
    (CLEAR + DEX + (C.FLAG_GOT_RUBY,), 4, True, "ruby_delivered"),
    (CLEAR + DEX + (C.FLAG_GOT_RUBY,), 5, True, "sapphire"),
    (CLEAR + DEX + (C.FLAG_GOT_RUBY, C.FLAG_RECOVERED_SAPPHIRE), 5, True, "network_machine"),
])
def test_next_post_champion_step_follows_game_flags(flags, celio, national, next_id):
    result = postgame.postgame_progress(snapshot(flags=flags, celio=celio, national=national))
    assert result["stage"] == "post_champion"
    assert result["complete"] is False and result["league"] == "quest_pending"
    assert result["next_step"]["id"] == next_id
    assert result["next_step"]["label"] == postgame.STEP_LABELS[next_id]
    assert result["steps"][next_id] == "todo"
    assert len(json.dumps(result)) < 1024


def test_restored_network_machine_completes_the_quest_and_reopens_the_league():
    flags = CLEAR + DEX + (C.FLAG_GOT_RUBY, C.FLAG_RECOVERED_SAPPHIRE, C.FLAG_SYS_CAN_LINK_WITH_RS)
    result = postgame.postgame_progress(snapshot(flags=flags, celio=7))
    assert result["complete"] is True and result["league"] == "rematch"
    assert "next_step" not in result
    assert set(result["steps"].values()) == {"done"}


def test_later_proof_discharges_unreadable_earlier_steps():
    flags = FlagSet(set_ids=tuple(sorted(CLEAR + (C.FLAG_GOT_RUBY,))))
    result = postgame.postgame_progress(N(flags=flags, vars=None, bag=()))
    assert [result["steps"][k] for k in ("meet_celio", "national_dex", "ruby_requested", "ruby")] \
        == ["done"] * 4
    assert result["next_step"] == {"id": "ruby_delivered", "state": "unknown",
                                   "label": postgame.STEP_LABELS["ruby_delivered"]}


def test_key_items_are_read_from_the_bag():
    result = postgame.postgame_progress(snapshot(flags=CLEAR, items=(C.ITEM_TRI_PASS,)))
    assert result["key_items"] == {"tri_pass": True, "rainbow_pass": False,
                                   "ruby": False, "sapphire": False}


# -- next_opponent and briefing -------------------------------------------------------------------

def test_hall_of_fame_cleared_defeat_flags_no_longer_mean_lorelei():
    """Regression: the Hall of Fame clears the E4/Champion flags; the old resolver then named
    Lorelei as the next opponent although the post-Champion quest comes first."""
    result = review_module.next_opponent(snapshot(flags=CLEAR, celio=3, national=False),
                                         Trainers(), _tables())
    assert result == {"none": "no next opponent while the post-Champion quest is pending",
                      "source": "flags", "next_step": postgame.STEP_LABELS["national_dex"]}


def test_restored_network_machine_keeps_rematch_unverified():
    flags = CLEAR + (C.FLAG_SYS_CAN_LINK_WITH_RS,)
    assert review_module.next_opponent(snapshot(flags=flags), Trainers(), _tables()) == {
        "unknown": "League rematch roster unverified"}


def test_briefing_carries_progression_only_after_the_champion():
    assert "progression" not in build_briefing(snapshot(flags=()))
    brief = build_briefing(snapshot(flags=CLEAR + DEX, celio=4))
    assert brief["progression"]["next_step"]["id"] == "ruby"


# -- admission ------------------------------------------------------------------------------------

class Directory:
    def describe(self, group, number):
        return MapFacts(10, 10, 1, frozenset({1}))

    def resolve_item(self, name):
        return None

    def leader_for_badge(self, badge):
        return None


@pytest.fixture(autouse=True)
def map_resolution(monkeypatch):
    module = importlib.import_module("pokegent.goals.validate")
    keys = {name: key for key, name in MAPS.items()}
    monkeypatch.setattr(module, "resolve_map", lambda name: keys.get(name))
    monkeypatch.setattr(module.map_names, "map_name", lambda group, num: MAPS.get((group, num)))


def reach(revision, map_name, **extra):
    return {"objective_id": f"reach{revision}", "revision": revision, "kind": "reach",
            "target": {"map": map_name}, **extra}


def gated_store(tmp_path, snap):
    store = ObjectiveStore(tmp_path / "objective.json", directory=Directory())
    assert store.propose({"objective_id": "hold1", "revision": 1, "kind": "hold"}).accepted
    store.bind_snapshot(lambda: snap)
    return store


POST_CHAMPION = dict(flags=CLEAR + DEX + (C.FLAG_GOT_RUBY,), celio=4)


@pytest.mark.parametrize("objective", [
    reach(2, "PokemonLeague_LoreleisRoom"),
    reach(2, "PewterCity", success_probes=[{"kind": "map_arrival",
                                            "map": "PokemonLeague_LoreleisRoom"}]),
    reach(2, "PewterCity", success_probes=[{"kind": "trainer_defeated", "trainer_id": 410}]),
    reach(2, "PewterCity", success_probes=[{"kind": "flag", "flag": C.FLAG_DEFEATED_CHAMP}]),
])
def test_league_objective_is_admitted_with_quest_pending(tmp_path, objective):
    """mid-quest RAM (Champion + Ruby in hand) is not a physical-closure proof, so a League
    objective is ADMITTED (advisory), never hard-refused."""
    store = gated_store(tmp_path, snapshot(**POST_CHAMPION))
    assert store.propose(objective).accepted
    assert store.current().objective_id == "reach2"


def test_league_lobby_is_admitted_until_the_quest_is_done(tmp_path):
    """The Indigo Plateau PC lobby is not behind the guard door: it stays accessible."""
    store = gated_store(tmp_path, snapshot(**POST_CHAMPION))
    assert store.propose(reach(2, "IndigoPlateau_PokemonCenter_1F")).accepted


def any_of(*children):
    return {"kind": "any_of", "children": list(children)}


def trainer_defeated(probe_id):
    return {"kind": "trainer_defeated", "trainer_id": probe_id}


def test_mixed_any_of_with_non_league_alternative_is_admitted(tmp_path):
    """a mixed-OR target: the reachable non-League branch alone satisfies it, so the
    League branch is not mandatory."""
    store = gated_store(tmp_path, snapshot(**POST_CHAMPION))
    objective = reach(2, "PewterCity", success_probes=[any_of(
        {"kind": "map_arrival", "map": "OneIsland_PokemonCenter_1F"},
        trainer_defeated(410),  # League, but not mandatory alongside the One Island branch
    )])
    assert store.propose(objective).accepted


def test_all_gated_any_of_is_admitted_without_positive_closure(tmp_path):
    """an any_of with every branch a League target is still admitted: mid-quest RAM is not
    positive evidence that the guard physically blocks the League door."""
    store = gated_store(tmp_path, snapshot(**POST_CHAMPION))
    objective = reach(2, "PewterCity", success_probes=[any_of(
        trainer_defeated(410),
        trainer_defeated(440),
    )])
    assert store.propose(objective).accepted


def test_external_mixed_any_of_is_admitted(tmp_path):
    store = gated_store(tmp_path, snapshot(**POST_CHAMPION))
    writer = ObjectiveStore(tmp_path / "objective.json", directory=Directory())
    objective = reach(2, "PewterCity", success_probes=[any_of(
        {"kind": "map_arrival", "map": "OneIsland_PokemonCenter_1F"},
        trainer_defeated(410),
    )])
    assert writer.propose(objective).accepted  # writer has no snapshot bound
    assert store.current().objective_id == "reach2"


def test_external_all_gated_any_of_is_admitted(tmp_path):
    store = gated_store(tmp_path, snapshot(**POST_CHAMPION))
    writer = ObjectiveStore(tmp_path / "objective.json", directory=Directory())
    objective = reach(2, "PewterCity", success_probes=[any_of(
        trainer_defeated(410),
        trainer_defeated(440),
    )])
    assert writer.propose(objective).accepted
    assert store.current().objective_id == "reach2"


def test_quest_objective_is_admitted_after_the_champion(tmp_path):
    store = gated_store(tmp_path, snapshot(**POST_CHAMPION))
    assert store.propose(reach(2, "OneIsland_PokemonCenter_1F")).accepted


def test_league_admitted_when_no_national_dex_and_no_link(tmp_path):
    """RED control: post-Champion with the National Dex NOT yet enabled and CAN_LINK unset
    (the real map script does not move the guard here). The League objective is ADMITTED,
    not refused - the old gate over-rejected this exact case."""
    store = gated_store(tmp_path, snapshot(flags=CLEAR, celio=0, national=False))
    assert store.propose(reach(2, "PokemonLeague_LoreleisRoom")).accepted


def test_external_league_file_admitted_when_no_national_dex_and_no_link(tmp_path):
    """RED control, file-ingest path: post-Champion, no National Dex, no link - the external
    write is ADMITTED (previously the bound store refused and restored the hold)."""
    store = gated_store(tmp_path, snapshot(flags=CLEAR, celio=0, national=False))
    writer = ObjectiveStore(tmp_path / "objective.json", directory=Directory())
    assert writer.propose(reach(2, "PokemonLeague_LoreleisRoom")).accepted  # no snapshot bound
    assert store.current().objective_id == "reach2"


def test_unknown_evidence_league_objective_is_admitted(tmp_path):
    """RED control: unreadable/ambiguous RAM is never positive closure evidence, so a League
    objective is ADMITTED with no hard rejection."""
    store = gated_store(tmp_path, snapshot(usable=False))
    assert store.propose(reach(2, "PokemonLeague_LoreleisRoom")).accepted


@pytest.mark.parametrize("snap", [
    snapshot(flags=()),  # pre-Champion: unchanged
    snapshot(flags=CLEAR + (C.FLAG_SYS_CAN_LINK_WITH_RS,), celio=7),  # quest done
    snapshot(usable=False),  # unreadable RAM never blocks
])
def test_league_objective_is_admitted_in_other_states(tmp_path, snap):
    store = gated_store(tmp_path, snap)
    assert store.propose(reach(2, "PokemonLeague_LoreleisRoom")).accepted


def test_no_bound_snapshot_admits_as_before(tmp_path):
    store = ObjectiveStore(tmp_path / "objective.json", directory=Directory())
    assert store.propose(reach(1, "PokemonLeague_LoreleisRoom")).accepted


def test_external_league_file_is_admitted(tmp_path):
    store = gated_store(tmp_path, snapshot(**POST_CHAMPION))
    writer = ObjectiveStore(tmp_path / "objective.json", directory=Directory())
    assert writer.propose(reach(2, "PokemonLeague_LoreleisRoom")).accepted  # no snapshot bound
    assert store.current().objective_id == "reach2"
