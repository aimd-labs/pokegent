"""A mart clerk whose script carries several stock lists must never emit duplicate buy ids.

Two Island's clerk (map 3/13) keeps one ``pokemart`` command per story stage.  The old
reader concatenated every list of the clerk, so the buy frame offered the same
``buy:<item_id>`` option two to four times and ``DecisionFrame`` rejected the frame
(``option ids must be unique per frame``), which SAFE_PAUSEd every live run at step 1.
"""

import struct
from types import SimpleNamespace

from pokegent.actions.menu.shop import builder as shop_builder
from pokegent.actions.menu.shop.builder import ShopBuilder
from pokegent.games.gen3.firered.maps.world import (
    ROM_BASE,
    DexFacts,
    NpcOpportunity,
    ShopOffer,
    WorldAdapter,
    WorldView,
    _commands,
)


def _tables():
    items = {
        item_id: SimpleNamespace(
            item_id=item_id,
            name=f"Item{item_id}",
            price=100 * item_id,
            pocket="items",
            importance=False,
            is_ball=False,
            effect=None,
        )
        for item_id in range(1, 60)
    }
    return SimpleNamespace(
        items=items,
        item=lambda item_id: items[item_id],
        item_text=lambda item_id: "",
        species_name=lambda species: str(species),
    )


def _world(lists):
    """ROM holding one script with a ``pokemart`` command per stock list."""
    rom = bytearray(b"\x00" * 0x100)
    script = bytearray()
    for item_ids in lists:
        offset = len(rom)
        rom += struct.pack("<" + "H" * len(item_ids), *item_ids) + b"\x00\x00"
        script += b"\x86" + struct.pack("<I", ROM_BASE + offset)
    script += b"\x02"
    script_offset = len(rom)
    rom += script

    class MartWorld(WorldAdapter):
        def __init__(self):
            self.rom = bytes(rom)
            self.tables = _tables()

    return MartWorld(), ROM_BASE + script_offset


def _snapshot(total):
    """Snapshot of the open buy list: ``total`` rows (items plus CANCEL) are on screen."""
    list_menu = SimpleNamespace(total_items=total)
    ui = SimpleNamespace(menu=SimpleNamespace(kind="list", list_menu=list_menu), kind="menu")
    player = SimpleNamespace(map_group=3, map_num=13, money=50000)
    return SimpleNamespace(player=player, bag=(), ui=ui, usable=True, map=None)


class _MultiListWorld(WorldAdapter):
    """World whose single clerk carries two stock lists (as the Two Island clerk does)."""

    class _MapReader:
        def read_static(self, group, number):
            return SimpleNamespace(usable=False)

    def __init__(self, lists):
        self.rom = bytes(0x100)
        self.tables = _tables()
        self.map_reader = self._MapReader()
        self._lists = lists

    def view(self, snapshot):
        npc = NpcOpportunity(
            local_id=1,
            x=4,
            y=2,
            role="clerk",
            mart=tuple(item_id for item_ids in self._lists for item_id in item_ids),
            mart_lists=tuple(self._lists),
        )
        return WorldView((), (npc,), (), DexFacts(0, 0, ()), ())


def test_mart_lists_keeps_each_pokemart_list_separate():
    world, script = _world(([2, 3], [26, 27, 28, 29]))
    assert tuple(world._mart_lists(_commands(world.rom, script))) == ((2, 3), (26, 27, 28, 29))


def test_shop_inventory_resolves_the_stock_list_the_menu_shows():
    world = _MultiListWorld(([2, 3], [26, 27, 28, 29]))
    inventory = world.shop_inventory(_snapshot(total=3))
    assert [offer.item_id for offer in inventory] == [2, 3]


def test_shop_inventory_refuses_an_ambiguous_clerk_without_a_row_count():
    world = _MultiListWorld(([2, 3], [26, 27, 28, 29]))
    assert world.shop_inventory(_snapshot(total=None)) is None


def test_buy_list_option_ids_stay_unique(monkeypatch):
    monkeypatch.setattr(shop_builder.E, "classify", lambda snapshot: None)
    duplicated = tuple(
        ShopOffer(item_id, f"Item{item_id}", 100 * item_id, 0, None)
        for item_id in (2, 3, 26, 2, 27, 3)
    )
    world = _MultiListWorld(([2, 3, 26, 27],))
    monkeypatch.setattr(world, "shop_inventory", lambda snapshot: duplicated)
    draft = ShopBuilder(world).buy_list(_snapshot(total=None))
    ids = [option.id for option in draft.options]
    assert len(ids) == len(set(ids)), ids
    assert "buy:2" in ids and "buy:3" in ids
