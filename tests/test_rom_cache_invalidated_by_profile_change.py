"""An existing ROM cache must be invalidated when the profile document changes.

``references/rom_profiles.yaml`` is decoder *input*: addresses, table sizes and layout metadata.
``_generator_fingerprint`` only hashes the shipped ``*.py`` sources and ``map_index_sha256`` only
covers the map index, so editing the profile left every cache built before the edit looking valid —
the ``gEvolutionTable`` move (#687) could be built, shipped and still never reach a machine that
already had a cache from the previous profile. These tests pin the missing control without a ROM:
the profile digest is part of the manifest, and a cache written with the previous profile is
rejected.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from pokegent.games.gen3.firered.rom import rom_cache as rc
from pokegent.games.gen3.firered.rom.rom_data import PROFILES_PATH_ENV, default_profiles_path

_ROM_SHA1 = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture
def profile_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A private copy of the shipped profile document, selected through the env override."""
    original = default_profiles_path()
    copy = tmp_path / "rom_profiles.yaml"
    shutil.copyfile(original, copy)
    monkeypatch.setenv(PROFILES_PATH_ENV, str(copy))
    return copy


def _write_cache(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name in rc.CACHE_FILES:
        (directory / name).write_text("{}\n" if name.endswith(".json") else "#\n", encoding="utf-8")
    manifest = {
        "format_version": rc.CACHE_FORMAT_VERSION,
        "sha1": _ROM_SHA1,
        "generator_sha256": rc._generator_fingerprint(),
        "map_index_sha256": rc._map_index_digest(),
        "profile_document_sha256": rc._profile_document_sha256(),
        "artifacts": list(rc.CACHE_FILES),
        "sha256": rc._artifact_digests(directory),
    }
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_profile_digest_tracks_the_profile_document(profile_copy: Path) -> None:
    before = rc._profile_document_sha256()
    profile_copy.write_text(
        profile_copy.read_text(encoding="utf-8").replace(
            "address: 0x08259754", "address: 0x0825973C"
        ),
        encoding="utf-8",
    )
    assert rc._profile_document_sha256() != before


def test_a_cache_from_the_previous_profile_is_rejected(profile_copy: Path, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    _write_cache(cache)
    assert rc._valid_cache(cache, _ROM_SHA1) is True

    # The upgrade: same Python sources, same map index, one address in the profile corrected.
    profile_copy.write_text(
        profile_copy.read_text(encoding="utf-8").replace(
            "address: 0x08259754", "address: 0x0825973C"
        ),
        encoding="utf-8",
    )
    assert rc._valid_cache(cache, _ROM_SHA1) is False


def test_a_manifest_without_a_profile_digest_is_rejected(
    profile_copy: Path, tmp_path: Path
) -> None:
    cache = tmp_path / "cache"
    _write_cache(cache)
    manifest_path = cache / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.pop("profile_document_sha256")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert rc._valid_cache(cache, _ROM_SHA1) is False
