"""What an object event looks like on the screen, from its graphics id.

Source: ``OBJ_EVENT_GFX_*`` in include/constants/event_objects.h of the pinned pret commit
(see :mod:`.map_constants`).
"""

from __future__ import annotations

from pokegent.games.gen3.firered.maps.map_behaviors import behavior_info

_FROM_16 = """a little boy|a little girl|a youngster|a boy|a bug catcher|a boy who sits|a lass
a woman|a battle girl|a man|a rocker|a fat man|a woman|a beauty|a balding man|a woman|an old man
an old man|an old man lying on the ground|an old woman|a boy in the water|a girl with a swim ring
a small boy|a camper|a picnicker|a male cooltrainer|a female cooltrainer|a male swimmer
a female swimmer|a male swimmer|a female swimmer|a male worker|a female worker|a Team Rocket grunt
a female Team Rocket grunt|a boy with a handheld game|a super nerd|a biker|a black belt
a scientist|a hiker|a fisherman|a channeler|a chef|a policeman|a gentleman|a sailor
the ship's captain|the nurse|the Cable Club receptionist|the Union Room receptionist
a receptionist|the shop clerk|a delivery man|the Trainer Tower owner|Professor Oak|your rival|Bill
Lance|Agatha|Daisy|Lorelei|Mr. Fuji|Bruno|Brock|Misty|Lt. Surge|Erika|Koga|Sabrina|Blaine|Giovanni
your mother|Celio|the TV host|the gym guide|a Poké Ball|the town map|a Pokédex|a small tree
a cracked rock|a round boulder|a fossil|the Ruby|the Sapphire|the Old Amber|a gym sign|a sign
a sign|a clipboard|the meteorite|the Lapras doll|the Seagallop ferry|a sleeping Snorlax"""
_POKEMON_FROM_110 = """Spearow|Cubone|Poliwrath|Clefairy|Pidgeot|Jigglypuff|Pidgey|Chansey|Omanyte
Kangaskhan|Pikachu|Psyduck|Nidoran♀|Nidoran♂|Nidorino|Meowth|Seel|Voltorb|Slowpoke|Slowbro|Machop
Wigglytuff|Doduo|Fearow|Machoke|Lapras|Zapdos|Moltres|Articuno|Mewtwo|Mew|Entei|Suicune|Raikou
Lugia|Ho-Oh|Celebi|Kabuto|Deoxys|Deoxys|Deoxys"""


def _rows(table: str) -> list[str]:
    return [cell for line in table.splitlines() for cell in line.split("|")]


LOOKS: dict[int, str] = {
    **dict(enumerate(_rows(_FROM_16), 16)),
    **{key: f"the Pokémon {name}" for key, name in enumerate(_rows(_POKEMON_FROM_110), 110)},
    151: "the S.S. Anne",
}
SNORLAX = LOOKS[109]
#: things on a tile, not somebody to talk to
THINGS = frozenset({*range(92, 109), 151})

#: Furniture whose metatile behaviour is not already its everyday name.
_FURNITURE = {
    "pc": "the PC", "television": "the TV", "region_map": "the town map",
    "computer": "the computer",
    "pokemart_shelf": "the shop shelf", "kitchen": "the kitchen sink", "food": "the food",
    "food_smells_tasty": "the food", "snacks": "the snacks", "blinking_lights": "the machine",
    "neatly_lined_up_tools": "the tools", "burglary": "the damaged wall",
    "cable_club_wireless_monitor": "the wireless monitor", "blueprints": "the blueprints",
    "battle_records": "the battle records", "trainer_tower_monitor": "the monitor",
}  # fmt: skip


def look(graphics_id: int) -> str | None:
    """``None`` for a picture this table does not know (the caller says "a person")."""
    return LOOKS.get(graphics_id)


def furniture(behavior: int) -> str | None:
    """The thing a tile shows ("the bookshelf"), or ``None`` when the tile does not tell."""
    info = behavior_info(behavior)
    if info.kind != "furniture" or info.interactive is None:
        return None
    return _FURNITURE.get(info.interactive) or f"the {info.interactive.replace('_', ' ')}"
