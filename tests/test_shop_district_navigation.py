"""City-district shop objectives: CeladonCity -> Dept Store floors (#941).

Invented ROM bytes only: a shop target naming the outdoor city must resolve to the
merchant maps of the same city district (the Celadon Dept Store floors), the field
offer check must not claim "not sold" while such a district merchant carries the
item, and the clerk inside the mart must serve the goal.
"""

import json
import struct
from types import SimpleNamespace

import pytest

from pokegent.actions.field.builder import (
    _shop_objective_reason,
    _shop_target_is_local,
    _shop_target_serves_here,
)
from pokegent.games.gen3.firered.maps import map_names
from pokegent.games.gen3.firered.maps.world import WorldAdapter
from pokegent.games.gen3.firered.rom.rom_data import load_profiles
from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.objectives import resolve_shop_navigation

BASE = 0x0800_0000
ROM_SIZE = 0x2000
STD_TABLE = 0x40
FIRST_SCRIPT = 0x100
ITEM_COUNT = 300
WATER_STONE = 45
MART = 0x300

#: city (group 0): CeladonCity outdoor and a Saffron City map; interiors (group 1):
#: the Celadon Dept Store floors and a Saffron interior -- the latter must NOT be a
#: candidate for a CeladonCity shop target.
INDEX = {
    "group_order": ["KANTO", "INTERIORS"],
    "groups": {
        "KANTO": ["CeladonCity", "SaffronCity"],
        "INTERIORS": [
            "CeladonCity_DepartmentStore_1F",
            "CeladonCity_DepartmentStore_2F",
            "CeladonCity_DepartmentStore_3F",
            "CeladonCity_DepartmentStore_4F",
            "CeladonCity_DepartmentStore_5F",
            "CeladonCity_DepartmentStore_Roof",
            "SaffronCity_SilphCo_1F",
        ],
    },
}

CITY = (0, 0)  # CeladonCity
FLOOR_4F = (1, 3)  # CeladonCity_DepartmentStore_4F
FLOOR_1F = (1, 0)  # CeladonCity_DepartmentStore_1F
SILPH = (1, 6)  # SaffronCity_SilphCo_1F: same group, different city district


@pytest.fixture(autouse=True)
def _isolate_map_names():
    map_names._load.cache_clear()
    yield
    map_names._load.cache_clear()


def build(scripts, *, size=ROM_SIZE):
    rom = bytearray(size)
    profile = load_profiles().get("firered-us-rev0")
    profile = profile.model_copy(update={"rom": profile.rom.model_copy(update={"sha1": "0" * 40})})
    for offset, data in scripts.items():
        rom[offset : offset + len(data)] = data
    return bytes(rom), profile


def mars(ptr):
    return struct.pack("<I", BASE + ptr)


def script(*parts):
    return b"".join(parts)


def pokemart(list_offset):
    return b"\x86" + mars(list_offset)


END = b"\x02"


def items(*ids):
    return b"".join(struct.pack("<H", item) for item in ids) + b"\x00"


def tables():
    return SimpleNamespace(
        items=[None] + [f"item{index}" for index in range(1, ITEM_COUNT)],
        item=lambda index: SimpleNamespace(name=f"item{index}"),
    )


def obj(local_id, pointer):
    return SimpleNamespace(local_id=local_id, script_ptr=pointer)


class _Reader:
    def __init__(self, states):
        self._states = states

    def read_static(self, group, number):
        state = self._states.get((group, number))
        if state is None:
            return SimpleNamespace(usable=False, state=None, errors=())
        return SimpleNamespace(usable=True, state=state, errors=())


class _World:
    """The narrow WorldAdapter surface the district resolver decodes stock through."""

    def __init__(self, rom, states):
        self.rom = rom
        self.tables = tables()
        self.map_reader = _Reader(states)
        self._mart_lists = WorldAdapter._mart_lists.__get__(self)


def _rom(*, floor_4f=WATER_STONE, floor_1f=7, silph=WATER_STONE):
    return build(
        {
            0x100: script(pokemart(MART), END),
            0x140: script(pokemart(MART + 0x20), END),
            MART: items(floor_4f),
            MART + 0x20: items(floor_1f),
            MART + 0x40: items(silph),
        }
    )


def _world(*, floor_4f=WATER_STONE, floor_1f=7, silph=WATER_STONE):
    rom, _profile = _rom(floor_4f=floor_4f, floor_1f=floor_1f, silph=silph)
    return _World(
        rom,
        {
            CITY: SimpleNamespace(objects=()),  # the outdoor city has no merchants
            FLOOR_4F: SimpleNamespace(objects=(obj(3, BASE + 0x100),)),
            FLOOR_1F: SimpleNamespace(objects=(obj(1, BASE + 0x140),)),
            SILPH: SimpleNamespace(objects=(obj(9, BASE + 0x100),)),
        },
    )


def _resolved(*, item=WATER_STONE, map_key=CITY, kind="shop"):
    objective = Objective(
        objective_id="buy_water_stone", revision=1, kind=kind,
        target=Target(item=item, map="CeladonCity", quantity=1),
    )  # fmt: skip
    return ResolvedObjective(
        objective=objective,
        target=ResolvedTarget(group=map_key[0], number=map_key[1], item=item),
        probes=(),
    )


def _snapshot(group=0, number=0):
    identity = SimpleNamespace(group=group, number=number)
    return SimpleNamespace(map=SimpleNamespace(identity=identity))


def _map_index(tmp_path, monkeypatch):
    index = tmp_path / "invented-map-groups.json"
    index.write_text(json.dumps(INDEX))
    monkeypatch.setenv("POKEGENT_MAP_GROUPS", str(index))


def test_shop_navigation_candidates_include_district_mart_map(tmp_path, monkeypatch):
    _map_index(tmp_path, monkeypatch)
    resolved = resolve_shop_navigation(_snapshot(*CITY), _resolved(), _world())
    # CeladonCity outdoor sells nothing; the Dept Store 4F clerk carries the stone.
    assert resolved.navigation_map_keys == frozenset({FLOOR_4F})
    # Same city other floors (different stock) and other-city interiors are not candidates.
    assert FLOOR_1F not in resolved.navigation_map_keys
    assert SILPH not in resolved.navigation_map_keys
    assert resolved.navigation_reason is None


def test_shop_offer_claims_nothing_when_district_merchant_carries_item(tmp_path, monkeypatch):
    _map_index(tmp_path, monkeypatch)
    world = _world()
    resolved = resolve_shop_navigation(_snapshot(*CITY), _resolved(), world)
    assert resolved.navigation_map_keys == frozenset({FLOOR_4F})
    view = SimpleNamespace(marts=())  # the outdoor city map has no mart NPCs
    reason = _shop_objective_reason(view, resolved, SimpleNamespace(name="CeladonCity"), world)
    assert reason is None  # no false "WATER STONE is not sold on CeladonCity (stock: none)"


def test_shop_absent_item_still_claims_unmet_when_no_district_merchant(tmp_path, monkeypatch):
    _map_index(tmp_path, monkeypatch)
    world = _world(floor_4f=7)  # the Dept Store floor carries something else
    resolved = resolve_shop_navigation(_snapshot(*CITY), _resolved(item=WATER_STONE), world)
    assert resolved.navigation_map_keys == frozenset()
    view = SimpleNamespace(marts=())
    reason = _shop_objective_reason(view, resolved, SimpleNamespace(name="CeladonCity"), world)
    assert reason is not None
    assert "not sold on CeladonCity (stock: none)" in reason


def test_shop_district_resolution_targets_the_clerk_inside_the_mart(tmp_path, monkeypatch):
    _map_index(tmp_path, monkeypatch)
    resolved = resolve_shop_navigation(_snapshot(*FLOOR_4F), _resolved(), _world())
    assert resolved.navigation_map_keys == frozenset({FLOOR_4F})
    assert resolved.navigation_target is not None
    assert resolved.navigation_target.map_key == FLOOR_4F
    assert resolved.navigation_target.npc == 3


def test_shop_district_resolution_leaves_non_shop_objectives_untouched(tmp_path, monkeypatch):
    _map_index(tmp_path, monkeypatch)
    resolved = _resolved(kind="dex", item=None)
    assert resolve_shop_navigation(_snapshot(*CITY), resolved, _world()) is resolved


def test_shop_target_serves_here_accepts_district_mart_map() -> None:
    objective = Objective(
        objective_id="buy_water_stone", revision=1, kind="shop",
        target=Target(item=WATER_STONE, map="CeladonCity", quantity=1),
    )  # fmt: skip
    resolved = ResolvedObjective(
        objective=objective,
        target=ResolvedTarget(group=0, number=0, item=WATER_STONE),
        probes=(),
        navigation_map_keys=frozenset({FLOOR_4F}),
    )
    # The clerk on the named target map still serves; so does the district clerk.
    assert _shop_target_serves_here(resolved, CITY) is True
    assert _shop_target_serves_here(resolved, FLOOR_4F) is True
    # A clerk anywhere else keeps serving nothing.
    assert _shop_target_serves_here(resolved, SILPH) is False
    assert _shop_target_is_local(resolved, CITY) is True
    assert _shop_target_is_local(resolved, FLOOR_4F) is False
