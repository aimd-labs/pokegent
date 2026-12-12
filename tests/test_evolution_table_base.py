"""The gEvolutionTable base address must be the real start of the row table.

The table is ``gEvolutionTable[412][5]`` of 8-byte ``struct Evolution`` records, so a base
that is 0x18 too low shifts every species' row by three slots: species 0 decodes garbage,
Eevee loses its Fire Stone record and Vaporeon claims it. The profile address is the single
source of truth, so the first test pins it without a ROM; the second decodes the host ROM
when ``FIRERED_ROM_PATH`` is set and checks that every row is a valid record.
"""

import os
import struct
from pathlib import Path

import pytest

from pokegent.games.gen3.firered.rom.rom_data import load_profiles

PROFILE_ID = "firered-us-rev0"
#: pret/pokefirered ``gEvolutionTable`` for BPRE Rev0: 412 rows x 5 records x 8 bytes.
EXPECTED_BASE = 0x08259754
EXPECTED_SIZE = 16480
SPECIES_COUNT = 412
RECORDS_PER_SPECIES = 5
RECORD_SIZE = 8


def profile():
    return load_profiles().get(PROFILE_ID)


def test_profile_evolution_table_starts_at_the_row_table():
    entry = profile().rom_tables["gEvolutionTable"]

    assert entry.address == EXPECTED_BASE
    assert entry.size == EXPECTED_SIZE


def test_profile_evolution_table_is_rom_reported_and_verified():
    entry = profile().rom_tables["gEvolutionTable"]

    assert entry.address % 4 == 0
    assert "gEvolutionTable" in entry.source
    assert entry.verified_by


def rom_bytes() -> bytes:
    path = os.environ.get("FIRERED_ROM_PATH")
    if not path:
        pytest.skip("FIRERED_ROM_PATH is required for private ROM verification")
    return Path(path).read_bytes()


def row(rom: bytes, base: int, species: int) -> list[tuple[int, int, int]]:
    offset = base - 0x08000000 + RECORD_SIZE * RECORDS_PER_SPECIES * species
    records = (
        struct.unpack_from("<HHH", rom, offset + RECORD_SIZE * index)
        for index in range(RECORDS_PER_SPECIES)
    )
    return [record for record in records if record != (0, 0, 0)]


def test_every_evolution_row_holds_only_valid_records():
    rom = rom_bytes()
    base = profile().rom_tables["gEvolutionTable"].address

    invalid = [
        (species, record)
        for species in range(SPECIES_COUNT)
        for record in row(rom, base, species)
        if not (1 <= record[0] <= 15 and 0 <= record[1] <= 0x1FF and 1 <= record[2] <= 411)
    ]

    assert invalid == []


def test_species_rows_land_on_their_own_evolutions():
    rom = rom_bytes()
    base = profile().rom_tables["gEvolutionTable"].address

    eevee = row(rom, base, 133)
    assert [record[0] for record in eevee] == [7, 7, 7, 2, 3]
    assert [record[2] for record in eevee] == [135, 134, 136, 196, 197]
    assert row(rom, base, 0) == []
    assert row(rom, base, 134) == []
    assert row(rom, base, 237) == []
    assert row(rom, base, 236)[-1] == (9, 20, 237)
