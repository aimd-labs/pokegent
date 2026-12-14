"""RED/GREEN: an unknown map name is rejected *with the real names it is near*.

The first One Island shop objective came back ``unknown_map`` / "no map named 'OneIsland_Mart'"
and nothing else: One Island has no separate mart map (the counter is inside
``OneIsland_PokemonCenter_1F``), but the rejection named no map the player could have used, so the
objective was refiled blind. The pret table the validator already loads has every name; a
rejection can name the nearest few, and its absence is invisible until someone is on a map called
after an island and guesses the suffix wrong.
"""

import importlib

import pytest

from pokegent.goals.validate import validate

vmod = importlib.import_module("pokegent.goals.validate")

MAPS = (
    "OneIsland",
    "OneIsland_Harbor",
    "OneIsland_PokemonCenter_1F",
    "FourIsland_Mart",
    "ThreeIsland_Mart",
    "PewterCity",
)


class _Table:
    """The pret map table, narrowed to the names this test needs."""

    @staticmethod
    def group_sizes():
        return (len(MAPS),)

    @staticmethod
    def group_name(group):
        return "g" if group == 0 else None

    @staticmethod
    def map_name(group, number):
        return MAPS[number] if group == 0 and 0 <= number < len(MAPS) else None


class _Unreadable:
    @staticmethod
    def group_sizes():
        raise RuntimeError("no mounted map data")


@pytest.fixture(autouse=True)
def _stub_map_table(monkeypatch):
    # resolve_map raises without mounted map data; a fixed table keeps the test on the rejection
    # text instead of on the map reader.
    monkeypatch.setattr(vmod, "map_names", _Table)
    vmod._name_index.cache_clear()
    vmod.known_map_names.cache_clear()
    yield
    vmod._name_index.cache_clear()
    vmod.known_map_names.cache_clear()


def _talk(map_value):
    return {
        "objective_id": "talk_on_one_island",
        "revision": 3312,
        "kind": "talk",
        "target": {"map": map_value, "npc": 4},
        "set_by": "agent",
    }


def _unknown_map_details(result):
    return [r.detail for r in result.reasons if r.code == "unknown_map"]


def test_unknown_map_names_the_real_maps_it_is_near():
    """RED on the unmodified code: the rejection named no real map at all."""
    result = validate(_talk("OneIsland_Mart"))
    assert not result.ok
    (detail,) = _unknown_map_details(result)
    assert detail.startswith("no map named 'OneIsland_Mart'")
    assert "nearest real names:" in detail
    listed = [
        part.strip().rstrip("?")
        for part in detail.split("nearest real names:")[1].split(",")
    ]
    assert listed, detail
    assert set(listed) <= set(MAPS), listed  # only names that exist
    # One Island's mart counter is real, so the near miss must show a mart map somewhere.
    assert any("Mart" in name for name in listed), detail


def test_nonsense_map_name_gets_no_invented_suggestion():
    """GREEN before and after: an unrelated token stays a plain rejection."""
    result = validate(_talk("XyzzyPlace"))
    assert _unknown_map_details(result) == ["no map named 'XyzzyPlace'"]


def test_map_arrival_probe_also_names_near_misses():
    """The probe path rejects the same way; a hint there is what unblocks a refile."""
    result = validate({
        "objective_id": "reach_the_mart",
        "revision": 3312,
        "kind": "dex",
        "target": {"count": 12},
        "success_probes": [{"kind": "map_arrival", "map": "OneIsland_Mart"}],
        "set_by": "agent",
    })
    details = _unknown_map_details(result)
    assert details, result.reasons
    assert "nearest real names:" in details[0], details


def test_a_resolvable_map_still_validates():
    """GREEN before and after: the hint path must not touch a name that resolves."""
    result = validate(_talk("OneIsland_PokemonCenter_1F"))
    assert not [r for r in result.reasons if r.code == "unknown_map"], result.reasons


def test_hints_stay_empty_when_the_map_table_is_unreadable(monkeypatch):
    """Fail closed: no table, no suggestion, and no exception out of the validator."""
    monkeypatch.setattr(vmod, "map_names", _Unreadable)
    vmod._name_index.cache_clear()
    vmod.known_map_names.cache_clear()
    assert vmod.map_name_hints("OneIsland_Mart") == ()
