"""Invented RAM bytes through the actual profile and reader."""

import struct

import pytest

from pokegent.games.gen3.firered.reader import ui_symbols as U
from pokegent.games.gen3.firered.reader.memory_port import SnapshotMemoryReader
from pokegent.games.gen3.firered.reader.reader import FireRedReader
from pokegent.games.gen3.firered.rom import constants as C
from pokegent.games.gen3.firered.rom.rom_data import load_profiles
from pokegent.journal import observation_block


@pytest.fixture
def ram():
    profile = load_profiles().get("firered-us-rev0")
    port = SnapshotMemoryReader({0x02000000: bytes(0x40000), 0x03000000: bytes(0x8000)})
    # Deliberately relocated: never read a fixed save-block address.
    sb1, sb2 = 0x0201007C, 0x0201803C
    port.poke_u32(profile.symbol("gSaveBlock1Ptr").address, sb1)
    port.poke_u32(profile.symbol("gSaveBlock2Ptr").address, sb2)
    callback = profile.symbol(U.PRE_FIELD_AVATAR_CALLBACKS[0]).address | 1
    port.poke_u32(profile.symbol("gMain").address + U.MAIN_CALLBACK2, callback)

    def write(block, field, raw):
        address = sb1 if block == "SaveBlock1" else sb2
        port.poke(address + profile.field(block, field).offset, raw)

    # Gen-3 charset: invented name AéZ, followed by EOS and ignored bytes.
    write("SaveBlock2", "playerName", bytes([0xBB, 0x1B, 0xD4, 0xFF, 0, 0, 0, 0]))
    write("SaveBlock2", "playerTrainerId", struct.pack("<HH", 12345, 54321))
    write("SaveBlock2", "playTimeHours", struct.pack("<H", 321))
    write("SaveBlock2", "playTimeMinutes", b"\x2d")
    write("SaveBlock2", "playTimeSeconds", b"\x38")
    key = 0xA1B2C3D4
    write("SaveBlock2", "encryptionKey", struct.pack("<I", key))
    write("SaveBlock1", "money", struct.pack("<I", 765432 ^ key))
    write("SaveBlock1", "coins", struct.pack("<H", key & 0xFFFF))
    for _, field, capacity in C.BAG_POCKETS:
        write("SaveBlock1", field, struct.pack("<HH", 0, key & 0xFFFF) * capacity)
    owned, seen = bytearray(52), bytearray(52)
    for raw, numbers in ((owned, (1, 9, 387, 416)), (seen, (1, 8, 9, 386, 411, 416))):
        for number in numbers:
            raw[(number - 1) // 8] |= 1 << ((number - 1) % 8)
    write("SaveBlock2", "pokedexOwned", owned)
    write("SaveBlock2", "pokedexSeen", seen)
    return profile, port, write


def read(ram):
    profile, port, _ = ram
    return FireRedReader(port, profile).read_snapshot()


def test_ram_trainer_card(ram):
    snapshot = read(ram)
    assert snapshot.usable, snapshot.health.read_errors
    player = snapshot.player
    assert (player.name, player.tid, player.money) == ("AéZ", 12345, 765432)
    assert player.play_time.model_dump() == {"hours": 321, "minutes": 45, "seconds": 56}
    assert (snapshot.pokedex.seen_count, snapshot.pokedex.owned_count) == (4, 2)
    assert snapshot.party == () and player.badges == ()


@pytest.mark.parametrize("pointer", [0, 0x02000001, 0x03000000, 0x0203FFFC])
def test_invalid_save_blocks_are_unknown(ram, pointer):
    profile, port, _ = ram
    port.poke_u32(profile.symbol("gSaveBlock2Ptr").address, pointer)
    snapshot = read(ram)
    assert not snapshot.usable
    assert snapshot.player is None and snapshot.pokedex is None


def test_unreadable_save_block_is_unknown(ram):
    profile, port, _ = ram
    pointers = port.read_range(0x03000000, 0x8000)
    snapshot = FireRedReader(SnapshotMemoryReader({0x03000000: pointers}), profile).read_snapshot()
    assert not snapshot.usable
    assert snapshot.player is None


@pytest.mark.parametrize("name", [bytes(8), b"\xff" * 8])
def test_intro_without_name_has_no_facts_for_the_journal(ram, name):
    ram[2]("SaveBlock2", "playerName", name)
    snapshot = read(ram)
    assert snapshot.usable, snapshot.health.read_errors
    block = observation_block(snapshot)
    assert all(value is None for key, value in block.items()
               if key not in ("snapshot_seq", "rom_profile"))


@pytest.mark.parametrize("field,raw", [
    ("playTimeHours", struct.pack("<H", 1000)),
    ("playTimeMinutes", b"\x3c"), ("playTimeSeconds", b"\xff"),
])
def test_invalid_clock_only_hides_clock(ram, field, raw):
    ram[2]("SaveBlock2", field, raw)
    snapshot = read(ram)
    assert snapshot.usable, snapshot.health.read_errors
    assert snapshot.player.play_time is None
    assert snapshot.player.money == 765432


def test_zero_is_readable_and_clock_refreshes(ram):
    profile, port, write = ram
    reader = FireRedReader(port, profile)
    assert reader.read_snapshot().player.play_time.seconds == 56
    write("SaveBlock2", "playTimeSeconds", b"\x00")
    write("SaveBlock2", "playerTrainerId", bytes(4))
    write("SaveBlock1", "money", struct.pack("<I", 0xA1B2C3D4))
    player = reader.read_snapshot().player
    assert (player.play_time.seconds, player.tid, player.money) == (0, 0, 0)


def test_absent_optional_clock_profile_is_unknown(ram):
    profile, port, _ = ram
    block = profile.structs["SaveBlock2"]
    fields = {name: value for name, value in block.fields.items() if name != "playTimeSeconds"}
    block = block.model_copy(update={"fields": fields})
    profile = profile.model_copy(update={"structs": {**profile.structs, "SaveBlock2": block}})
    snapshot = FireRedReader(port, profile).read_snapshot()
    assert snapshot.usable, snapshot.health.read_errors
    assert snapshot.player.play_time is None
