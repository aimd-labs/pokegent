"""Synthetic ROM/RAM evidence for the pret ``setmaplayoutindex`` layout swap.

``SetCurrentMapLayout`` (src/overworld.c) rewrites ``SaveBlock1.mapLayoutId`` and
``gMapHeader.mapLayout``, but not ``gMapHeader.mapLayoutId``. The synthetic images below
model exactly that one difference; there is no ROM data in this file.
"""

from __future__ import annotations

import json
import struct

import pytest

from pokegent.games.gen3.firered.maps.map_data import MapReader
from pokegent.games.gen3.firered.reader.memory_port import SnapshotMemoryReader
from pokegent.games.gen3.firered.rom.rom_data import load_profiles

BASE = 0x0800_0000
SB1 = 0x0200_0000
HEADER_ID = 7  # gMapHeader.mapLayoutId and SaveBlock1.mapLayoutId before the swap
DUG_OUT_ID = 8  # SaveBlock1.mapLayoutId after setmaplayoutindex
SHARED_ID = 9  # another id that resolves to the same MapLayout as HEADER_ID
ENTRIES = 16  # gMapLayouts length in the synthetic profile

# Symbol addresses come from the shipped profile; only the ROM-backed tables move.
MAP_GROUPS = 0x4C
MAP_LAYOUTS = 0x2000
LAYOUT_A = 0x200
LAYOUT_B = 0x220
LAYOUT_C = 0x2C0  # a valid layout that is not the saved id's table entry
HEADER = 0x100
EVENTS = 0x300
PRIMARY = 0x280
SECONDARY = 0x2A0
HEADER_RAM = 0x0203_6DFC
OBJECTS_RAM = 0x0203_6E38
AVATAR_RAM = 0x0203_7078
GRID_RAM = 0x0203_1DFC


def _rom_image() -> bytes:
    """Three 2x2 layouts of one map; B is the dug-out layout, C only a wrong pointer."""
    image = bytearray(0x3000)
    struct.pack_into("<I", image, MAP_GROUPS, BASE + 0x40)  # gMapGroups
    struct.pack_into("<I", image, 0x40, BASE + HEADER)  # group 0 -> MapHeader
    struct.pack_into(
        "<IIII", image, HEADER, BASE + LAYOUT_A, BASE + EVENTS, 0, 0
    )
    struct.pack_into("<H", image, 0x110, 0x1234)  # music
    struct.pack_into("<H", image, 0x112, HEADER_ID)  # mapLayoutId
    image[0x114] = 2  # regionMapSectionId
    image[0x115] = 1  # cave
    image[0x116] = 3  # weather
    image[0x117] = 1  # mapType
    image[0x118] = 1  # bikingAllowed
    image[0x119] = 3  # allowEscaping + allowRunning
    image[0x11A] = 0xFE  # floorNum -2
    image[0x11B] = 2  # battleType
    for offset, border, blocks in (
        (LAYOUT_A, BASE + 0x240, BASE + 0x250),
        (LAYOUT_B, BASE + 0x260, BASE + 0x270),
        (LAYOUT_C, BASE + 0x260, BASE + 0x270),
    ):
        struct.pack_into(
            "<iiIIIIBB", image, offset, 2, 2, border, blocks,
            BASE + PRIMARY, BASE + SECONDARY, 2, 2,
        )  # fmt: skip
    struct.pack_into("<I", image, PRIMARY + 0x14, BASE + 0xB00)  # metatileAttributes
    struct.pack_into("<I", image, SECONDARY + 0x14, BASE + 0x1600)
    struct.pack_into("<II", image, MAP_LAYOUTS + 4 * (HEADER_ID - 1),
                     BASE + LAYOUT_A, BASE + LAYOUT_B)  # fmt: skip
    # A second id that resolves to the first layout, as pret's duplicate table entries do.
    struct.pack_into("<I", image, MAP_LAYOUTS + 4 * (SHARED_ID - 1), BASE + LAYOUT_A)
    return bytes(image)


def _profile(*, layouts: bool = True):
    profile = load_profiles().get("firered-us-rev0")
    symbols = dict(profile.symbols)
    symbols["gMapGroups"] = symbols["gMapGroups"].model_copy(
        update={"address": BASE + MAP_GROUPS, "size": 4}
    )
    if layouts:
        symbols["gMapLayouts"] = symbols["gMapLayouts"].model_copy(
            update={"address": BASE + MAP_LAYOUTS, "size": 4 * ENTRIES}
        )
    else:
        symbols.pop("gMapLayouts", None)
    return profile.model_copy(update={"symbols": symbols})


def _port(
    rom: bytes,
    *,
    sb1_layout_id: int = DUG_OUT_ID,
    layout_ptr: int = BASE + LAYOUT_B,
    extra_header_byte: tuple[int, int] | None = None,
    warps: dict[int, tuple[int, int]] | None = None,
) -> SnapshotMemoryReader:
    iwram, ewram = bytearray(0x8000), bytearray(0x4_0000)
    struct.pack_into("<I", iwram, 0x5008, SB1)  # gSaveBlock1Ptr
    struct.pack_into("<iiI", iwram, 0x5040, 17, 16, GRID_RAM)  # VMap
    struct.pack_into("<hh", ewram, 0x0000, 0, 0)  # SaveBlock1.pos
    ewram[0x0004:0x0006] = bytes((0, 0))  # SaveBlock1.location (group, number)
    ewram[0x0030] = 0  # flashLevel
    struct.pack_into("<H", ewram, 0x0032, sb1_layout_id)  # SaveBlock1.mapLayoutId
    for offset, (warp_group, warp_number) in (warps or {}).items():
        struct.pack_into("<bb", ewram, offset, warp_group, warp_number)  # WarpData map pair
    header = bytearray(rom[HEADER : HEADER + 0x1C])
    struct.pack_into("<I", header, 0, layout_ptr)
    if extra_header_byte is not None:
        header[extra_header_byte[0]] = extra_header_byte[1]
    ewram[HEADER_RAM - 0x0200_0000 : HEADER_RAM - 0x0200_0000 + 0x1C] = header
    base = OBJECTS_RAM - 0x0200_0000
    ewram[base] = 1  # flags0: active
    ewram[base + 2] = 1  # flags2: isPlayer
    struct.pack_into("<hh", ewram, base + 0x10, 7, 7)  # currentCoords
    struct.pack_into("<hh", ewram, base + 0x14, 7, 7)  # previousCoords
    ewram[base + 0x18] = 1  # facing direction
    ewram[AVATAR_RAM - 0x0200_0000 + 5] = 0  # gPlayerAvatar: object event index
    return SnapshotMemoryReader(
        {BASE: rom, 0x0300_0000: bytes(iwram), 0x0200_0000: bytes(ewram)}
    )


@pytest.fixture(autouse=True)
def _map_index(tmp_path, monkeypatch):
    index = tmp_path / "invented-map-groups.json"
    index.write_text(
        json.dumps({"group_order": ["Group_000"], "groups": {"Group_000": ["Map_G000_N000"]}})
    )
    monkeypatch.setenv("POKEGENT_MAP_GROUPS", str(index))
    monkeypatch.delenv("POKEGENT_LOCAL_DATA_DIR", raising=False)


def _read(port, profile):
    return MapReader(port, profile).read()


def test_swapped_layout_is_accepted_with_the_saved_layout_id():
    rom = _rom_image()
    result = _read(_port(rom), _profile())
    assert result.errors == ()
    state = result.state
    assert state.identity.layout_id == DUG_OUT_ID
    assert state.identity.identity_verified is True
    assert state.layout.layout_ptr == BASE + LAYOUT_B
    assert (state.layout.width, state.layout.height) == (2, 2)


def test_matching_header_and_id_still_reads_normally():
    rom = _rom_image()
    result = _read(
        _port(rom, sb1_layout_id=HEADER_ID, layout_ptr=BASE + LAYOUT_A), _profile()
    )
    assert result.state is not None
    assert result.state.identity.layout_id == HEADER_ID
    assert result.state.layout.layout_ptr == BASE + LAYOUT_A


def test_saved_id_for_a_shared_layout_is_accepted():
    rom = _rom_image()
    # The header copy is unchanged; only the saved id moved to the duplicate entry.
    result = _read(
        _port(rom, sb1_layout_id=SHARED_ID, layout_ptr=BASE + LAYOUT_A), _profile()
    )
    assert result.errors == ()
    assert result.state.identity.layout_id == SHARED_ID
    assert result.state.layout.layout_ptr == BASE + LAYOUT_A


def test_unchanged_header_with_a_differently_resolved_id_is_rejected():
    rom = _rom_image()
    # The duplicate check must not trust the id alone: its table entry is a different layout.
    result = _read(
        _port(rom, sb1_layout_id=DUG_OUT_ID, layout_ptr=BASE + LAYOUT_A), _profile()
    )
    assert result.state is None
    assert [error.code for error in result.errors] == ["layout_id_mismatch"]


def test_ram_pointer_that_is_not_the_saved_layouts_pointer_is_rejected():
    rom = _rom_image()
    # SaveBlock1 says the dug-out layout, but the RAM header points at another valid layout.
    result = _read(_port(rom, layout_ptr=BASE + LAYOUT_C), _profile())
    assert result.state is None
    assert [error.code for error in result.errors] == ["header_identity_mismatch"]


@pytest.mark.parametrize("byte,value", [(0x16, 4), (0x1B, 3)])
def test_any_other_header_byte_differing_is_rejected(byte, value):
    rom = _rom_image()
    result = _read(_port(rom, extra_header_byte=(byte, value)), _profile())
    assert result.state is None
    assert [error.code for error in result.errors] == ["header_identity_mismatch"]


@pytest.mark.parametrize("layout_id", [0, ENTRIES + 1])
def test_out_of_range_saved_layout_id_is_rejected(layout_id):
    rom = _rom_image()
    result = _read(_port(rom, sb1_layout_id=layout_id), _profile())
    assert result.state is None
    assert [error.code for error in result.errors] == ["header_identity_mismatch"]


def test_same_id_with_changed_pointer_is_not_a_swap():
    rom = _rom_image()
    result = _read(_port(rom, sb1_layout_id=HEADER_ID), _profile())
    assert result.state is None
    assert [error.code for error in result.errors] == ["header_identity_mismatch"]


def test_profile_without_the_layout_table_keeps_the_strict_rejection():
    rom = _rom_image()
    result = _read(_port(rom), _profile(layouts=False))
    assert result.state is None
    assert [error.code for error in result.errors] == ["header_identity_mismatch"]


def test_shipped_profile_declares_the_layout_table():
    entry = load_profiles().get("firered-us-rev0").symbol("gMapLayouts")
    assert entry.address == 0x0834_EB8C
    assert entry.size == 4 * 384
