"""A cache must be published from one immutable profile snapshot (#687, #746 review).

``references/rom_profiles.yaml`` is decoder *input*. The previous slice recorded a profile
digest in the manifest, but the digest and the decoded artifacts were read at different times:
the profile was parsed before the cache lock was taken and the manifest re-hashed the document
at publish time. A replacement in that window stamped artifacts decoded from the old profile
with the digest of the new one, and ``_valid_cache`` then accepted them for as long as the
document stayed put — the exact upgrade the digest exists to force would be the one it missed.

These tests exercise the build/publish path with an invented ROM fixture and stubbed scanners
(no ROM, no table decoding): the artifacts record which profile they were decoded from, so the
published manifest can be compared with the artifacts instead of with itself.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from pokegent.games.gen3.firered.rom import rom_cache as rc
from pokegent.games.gen3.firered.rom import rom_data as rd
from pokegent.games.gen3.firered.rom.rom_data import PROFILES_PATH_ENV, default_profiles_path

_ROM_SHA1 = "41cb23d8dccc0e5d64bd0a5c1f24e0f5d9a3b1c8"
_PROFILE_ID = "firered-us-rev0"
_OLD_ADDRESS = 0x0825973C
_NEW_ADDRESS = 0x08259754


@pytest.fixture
def profile_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A private copy of the shipped profile document, selected through the env override."""
    copy = tmp_path / "rom_profiles.yaml"
    shutil.copyfile(default_profiles_path(), copy)
    monkeypatch.setenv(PROFILES_PATH_ENV, str(copy))
    return copy


def _point_evolution_table_at(document: Path, address: int) -> None:
    """Simulate a deploy that corrects the ``gEvolutionTable`` address in place."""
    wanted = f"0x{address:08X}"
    text = document.read_text(encoding="utf-8")
    if f"address: {wanted}" in text:
        return
    for current in (_OLD_ADDRESS, _NEW_ADDRESS):
        current_text = f"0x{current:08X}"
        if f"address: {current_text}" in text:
            document.write_text(
                text.replace(f"address: {current_text}", f"address: {wanted}", 1), encoding="utf-8"
            )
            return
    raise AssertionError("the profile copy has no gEvolutionTable address to move")


@pytest.fixture
def rom_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An invented ROM file whose identification is stubbed to match the shipped profile."""
    rom = tmp_path / "firered.gba"
    rom.write_bytes(b"\x00" * 0x200)
    identification = rd.RomIdentification(
        status=rd.RomStatus.SUPPORTED,
        profile_id=_PROFILE_ID,
        sha1=_ROM_SHA1,
        sha256="0" * 64,
        game_code="BPRE",
        version=0,
        size=0x200,
    )
    monkeypatch.setattr(rd, "identify_rom_image", lambda data, profiles=None: identification)
    return rom


@pytest.fixture
def cheap_scanners(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand in for the scanners, so a build needs no ROM image and no table decoding."""
    from pokegent.games.gen3.firered.maps import boulder_scan
    from pokegent.games.gen3.firered.rom import regiongen, rom_tables

    class _Tables:
        def runtime_document(self) -> dict:
            return {}

    def tables_json(image: bytes, profile) -> dict:
        # The artifact names the profile it was decoded from, so the published manifest can be
        # compared with the artifacts rather than only with itself.
        return {"gEvolutionTable": profile.rom_table("gEvolutionTable").address}

    monkeypatch.setattr(boulder_scan, "scan", lambda image: {})
    monkeypatch.setattr(boulder_scan, "render", lambda found: "#\n")
    monkeypatch.setattr(regiongen, "generate", lambda image, puzzles_path=None: {"regions": []})
    monkeypatch.setattr(
        rom_tables.GameTables, "from_port", classmethod(lambda cls, port, profile: _Tables())
    )
    monkeypatch.setattr(rc, "_game_tables_json", tables_json)
    monkeypatch.setattr(rc, "_wild_encounters_json", lambda image, profile: [])


def _decoded_address(cache: Path) -> int:
    return json.loads((cache / "gen3_tables.json").read_text(encoding="utf-8"))["gEvolutionTable"]


def _manifest(cache: Path) -> dict:
    return json.loads((cache / "manifest.json").read_text(encoding="utf-8"))


def test_an_unchanged_build_publishes_the_digest_of_the_profile_it_decoded(
    profile_copy: Path, rom_file: Path, cheap_scanners: None, tmp_path: Path
) -> None:
    cache = tmp_path / "cache"

    assert rc.build(rom_file, cache) == cache

    assert _decoded_address(cache) == _NEW_ADDRESS
    assert _manifest(cache)["profile_document_sha256"] == rc._profile_document_sha256()
    assert rc._valid_cache(cache, _ROM_SHA1) is True


def test_a_profile_replaced_mid_build_is_never_stamped_on_older_artifacts(
    profile_copy: Path,
    rom_file: Path,
    cheap_scanners: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cache = tmp_path / "cache"
    decoded: list[str] = []
    tables_json = rc._game_tables_json

    def decode_then_upgrade(image: bytes, profile) -> dict:
        document = tables_json(image, profile)
        if not decoded:
            # The deploy lands while the artifacts are being written, after the profile was read.
            _point_evolution_table_at(profile_copy, _OLD_ADDRESS)
        decoded.append(document["gEvolutionTable"])
        return document

    monkeypatch.setattr(rc, "_game_tables_json", decode_then_upgrade)

    rc.build(rom_file, cache)

    manifest = _manifest(cache)
    assert manifest["profile_document_sha256"] == rc._profile_document_sha256()
    # The published artifacts are the ones the manifest describes: decoded from the document it
    # names (the replacement), not from the document that was in place when the build started.
    assert _decoded_address(cache) == _OLD_ADDRESS
    assert decoded[0] == _NEW_ADDRESS
    assert rc._valid_cache(cache, _ROM_SHA1) is True


def test_a_profile_that_keeps_changing_is_refused_and_the_prior_cache_survives(
    profile_copy: Path,
    rom_file: Path,
    cheap_scanners: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cache = tmp_path / "cache"
    rc.build(rom_file, cache)
    published = (cache / "manifest.json").read_bytes()
    flips: list[str] = []

    def flip(image: bytes, profile) -> dict:
        current = profile.rom_table("gEvolutionTable").address
        moved = _OLD_ADDRESS if current == _NEW_ADDRESS else _NEW_ADDRESS
        _point_evolution_table_at(profile_copy, moved)
        flips.append(moved)
        return {"gEvolutionTable": current}

    monkeypatch.setattr(rc, "_game_tables_json", flip)

    with pytest.raises(rc.RomDataError, match="profile"):
        rc.build(rom_file, cache)

    assert 1 <= len(flips) <= 3  # bounded: never an unbounded retry loop
    assert (cache / "manifest.json").read_bytes() == published
    assert not list(cache.parent.glob(f".{cache.name}.tmp-*"))  # no debris left behind
    _point_evolution_table_at(profile_copy, _NEW_ADDRESS)
    assert rc._valid_cache(cache, _ROM_SHA1) is True
