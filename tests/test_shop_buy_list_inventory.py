"""End-to-end wiring: a story-gated clerk's open buy list is the tier the rows show.

The unit tests in ``test_shop_duplicate_buy_ids.py`` stub the world view. This one decodes an
invented ROM through the real ``MapReader`` and ``WorldAdapter.view`` so the ``NpcOpportunity``
wiring (``mart_lists`` per ``pokemart`` command, union kept only for objectives) is covered too.
"""

import json
import struct
from types import SimpleNamespace

from pokegent.games.gen3.firered.maps.map_data import MapReader
from pokegent.games.gen3.firered.maps.world import WorldAdapter
from pokegent.games.gen3.firered.rom.rom_data import load_profiles
from pokegent.games.gen3.firered.rom.rom_tables import RomImagePort

BASE = 0x0800_0000
ROM_SIZE = 0x2000
ITEM_COUNT = 300


def mars(pointer):
    return struct.pack("<I", BASE + pointer)


def items(*ids):
    return b"".join(struct.pack("<H", item) for item in ids) + b"\x00\x00"


def tables():
    rows = [None] + [
        SimpleNamespace(item_id=index, name=f"item{index}", price=300, is_ball=False, effect=None)
        for index in range(1, ITEM_COUNT)
    ]
    return SimpleNamespace(items=rows, item=lambda item_id: rows[item_id])


def map_image(tmp_path, monkeypatch):
    """One invented map: a single clerk whose script holds two badge-tier mart lists."""
    image = bytearray(ROM_SIZE)
    struct.pack_into("<I", image, 0x4C, BASE + 0x40)
    struct.pack_into("<I", image, 0x40, BASE + 0x100)
    struct.pack_into("<IIII", image, 0x100, BASE + 0x200, BASE + 0x400, 0, 0)
    struct.pack_into(
        "<iiIIIIBB",
        image,
        0x200,
        1,
        1,
        BASE + 0x500,
        BASE + 0x502,
        BASE + 0x300,
        BASE + 0x320,
        1,
        1,
    )
    struct.pack_into("<I", image, 0x314, BASE + 0x800)
    struct.pack_into("<I", image, 0x334, BASE + 0x800)
    image[0x400] = 1
    struct.pack_into("<I", image, 0x404, BASE + 0x420)
    struct.pack_into("<I", image, 0x430, BASE + 0x600)
    # A guarded branch keeps both pokemart commands reachable, as the badge tiers are.
    image[0x600:0x60B] = b"\x06\x01" + mars(0x640) + b"\x86" + mars(0x700) + b"\x02"
    image[0x640:0x646] = b"\x86" + mars(0x720) + b"\x02"
    image[0x700:0x708] = items(1, 2)
    image[0x720:0x72A] = items(2, 3, 4)
    profile = load_profiles().get("firered-us-rev0")
    symbols = dict(profile.symbols)
    symbols["gMapGroups"] = symbols["gMapGroups"].model_copy(
        update={"address": BASE + 0x4C, "size": 4}
    )
    index = tmp_path / "invented-map-groups.json"
    index.write_text(
        json.dumps({"group_order": ["Group_000"], "groups": {"Group_000": ["Map_G000_N000"]}})
    )
    monkeypatch.setenv("POKEGENT_MAP_GROUPS", str(index))
    return bytes(image), profile.model_copy(update={"symbols": symbols})


def adapter(tmp_path, monkeypatch):
    rom, profile = map_image(tmp_path, monkeypatch)
    port = RomImagePort(rom)
    state = MapReader(port, profile).read_static(0, 0)
    assert state.usable, state.errors
    world = WorldAdapter.__new__(WorldAdapter)
    world.rom = rom
    world.profile = profile
    world.port = port
    world.tables = tables()
    world.map_reader = MapReader(port, profile)
    world._wild = {}
    world._collect_sources = {}
    world._pokemon_sources = None
    snapshot = SimpleNamespace(
        usable=True,
        map=state.state,
        player=None,
        party=(),
        bag=(),
        flags=SimpleNamespace(is_set=lambda flag: False),
        pokedex=SimpleNamespace(seen=(), owned=()),
        ui=SimpleNamespace(menu=SimpleNamespace(list_menu=None)),
    )
    return world, snapshot


def inventory(world, snapshot, rows):
    snapshot.ui = SimpleNamespace(menu=SimpleNamespace(list_menu=SimpleNamespace(total_items=rows)))
    found = world.shop_inventory(snapshot)
    return None if found is None else tuple(offer.item_id for offer in found)


def test_clerk_carries_one_list_per_pokemart_command(tmp_path, monkeypatch):
    world, snapshot = adapter(tmp_path, monkeypatch)
    npc = next(npc for npc in world.view(snapshot).npcs if npc.role == "clerk")
    assert npc.mart_lists == ((1, 2), (2, 3, 4))
    assert npc.mart == (1, 2, 2, 3, 4)


def test_open_buy_list_is_the_tier_the_rows_show(tmp_path, monkeypatch):
    world, snapshot = adapter(tmp_path, monkeypatch)
    assert inventory(world, snapshot, 4) == (2, 3, 4)
    assert inventory(world, snapshot, 3) == (1, 2)


def test_unmatched_row_count_never_returns_the_merged_stock(tmp_path, monkeypatch):
    world, snapshot = adapter(tmp_path, monkeypatch)
    assert inventory(world, snapshot, 9) is None
