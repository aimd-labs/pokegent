"""Per-ROM cache for data decoded from a user's FireRed image.

The cache is keyed by the complete ROM SHA-1.  It is intentionally outside the
checkout so no ROM dump (or a derivative of one) is part of a release.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from pokegent.games.gen3.firered.rom.rom_data import (
    ROM_PATH_ENV,
    ProfileSet,
    default_profiles_path,
    require_supported,
)

CACHE_ENV = "POKEGENT_ROM_DATA_CACHE"
# A replacement of the profile document while a build runs is retried from a fresh snapshot;
# a document that keeps moving is refused rather than published under a digest it cannot honour.
_PROFILE_INPUT_ATTEMPTS = 3
# 6: the manifest digest is the profile snapshot the artifacts were decoded from, and a build
#    that outlived its input is refused. Caches published by 5 can carry a digest from a different
#    document than their artifacts, so they are rebuilt once rather than trusted.
CACHE_FORMAT_VERSION = 6
CACHE_FILES = (
    "regions.json",
    "regions.PROVENANCE.txt",
    "boulders.yaml",
    "gen3_tables.json",
    "runtime_tables.json",
    "wild_encounters.json",
)

_FIXTURE_CONSTANTS = {
    "FLAG_KINGS_ROCK_AFFECTED": 32,
    "FLAG_MAGIC_COAT_AFFECTED": 4,
    "FLAG_MAKES_CONTACT": 1,
    "FLAG_MIRROR_MOVE_AFFECTED": 16,
    "FLAG_PROTECT_AFFECTED": 2,
    "FLAG_SNATCH_AFFECTED": 8,
    "MOVE_TARGET_BOTH": 8,
    "MOVE_TARGET_DEPENDS": 1,
    "MOVE_TARGET_FOES_AND_ALLY": 32,
    "MOVE_TARGET_OPPONENTS_FIELD": 64,
    "MOVE_TARGET_RANDOM": 4,
    "MOVE_TARGET_SELECTED": 0,
    "MOVE_TARGET_USER": 16,
    "MOVE_TARGET_USER_OR_SELECTED": 2,
    "STATUS1_ANY": 255,
    "STATUS1_BURN": 16,
    "STATUS1_FREEZE": 32,
    "STATUS1_NONE": 0,
    "STATUS1_PARALYSIS": 64,
    "STATUS1_POISON": 8,
    "STATUS1_PSN_ANY": 136,
    "STATUS1_SLEEP": 7,
    "STATUS1_TOXIC_COUNTER": 3840,
    "STATUS1_TOXIC_POISON": 128,
    "TYPE_BUG": 6,
    "TYPE_DARK": 17,
    "TYPE_DRAGON": 16,
    "TYPE_ELECTRIC": 13,
    "TYPE_FIGHTING": 1,
    "TYPE_FIRE": 10,
    "TYPE_FLYING": 2,
    "TYPE_GHOST": 7,
    "TYPE_GRASS": 12,
    "TYPE_GROUND": 4,
    "TYPE_ICE": 15,
    "TYPE_MYSTERY": 9,
    "TYPE_NONE": 255,
    "TYPE_NORMAL": 0,
    "TYPE_POISON": 3,
    "TYPE_PSYCHIC": 14,
    "TYPE_ROCK": 5,
    "TYPE_STEEL": 8,
    "TYPE_WATER": 11,
}


class RomDataError(RuntimeError):
    """The requested ROM-derived cache cannot be loaded or built."""


def _progress(message: str) -> None:
    """Report cold-cache progress without contaminating a path written to stdout."""
    print(message, file=sys.stderr, flush=True)


def cache_root() -> Path:
    configured = os.environ.get(CACHE_ENV)
    if configured:
        return Path(configured).expanduser()
    return Path(os.environ.get("XDG_CACHE_HOME", "~/.cache")).expanduser() / "pokegent"


_ROM_SHA1_CACHE: dict[tuple[str, int, int, int], str] = {}
_MapIndexIdentity = tuple[str, int, int, int, int, int]
_CACHE_PATH_VALIDATION: dict[
    tuple[str, str, int, int, str | None, _MapIndexIdentity | None, str], bool
] = {}


def _map_index_identity() -> _MapIndexIdentity | None:
    from pokegent.local_data import local_path

    path = local_path('pret_map_groups.json')
    if path is None:
        return None
    stat = path.stat()
    return (str(path), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


@lru_cache(maxsize=8)
def _map_index_digest_for(identity: _MapIndexIdentity) -> str:
    return hashlib.sha256(Path(identity[0]).read_bytes()).hexdigest()


def _map_index_digest() -> str | None:
    identity = _map_index_identity()
    return _map_index_digest_for(identity) if identity is not None else None


def _rom_sha1(path: str) -> str:
    digest = hashlib.sha1(Path(path).read_bytes()).hexdigest()
    return digest


def rom_cache_dir(rom: str | os.PathLike[str]) -> Path:
    path = Path(rom).expanduser().resolve()
    stat = path.stat()
    key = (str(path), stat.st_ino, stat.st_size, stat.st_mtime_ns)
    digest = _ROM_SHA1_CACHE.get(key)
    if digest is None:
        digest = _rom_sha1(str(path))
        _ROM_SHA1_CACHE[key] = digest
    return cache_root() / digest


def existing_cache_path(rom: str | os.PathLike[str] | None = None) -> Path | None:
    selected = rom or os.environ.get(ROM_PATH_ENV)
    if not selected:
        return None
    try:
        target = rom_cache_dir(selected)
    except OSError:
        return None
    sha1 = target.name
    if not target.is_dir():
        return None
    try:
        manifest = target / "manifest.json"
        stat = manifest.stat()
    except OSError:
        return None
    try:
        index_identity = _map_index_identity()
        index_digest = (
            _map_index_digest_for(index_identity) if index_identity is not None else None
        )
        profile_digest = _profile_document_sha256()
    except OSError:
        return None
    key = (
        str(target),
        sha1,
        stat.st_mtime_ns,
        stat.st_size,
        index_digest,
        index_identity,
        profile_digest,
    )
    valid = _CACHE_PATH_VALIDATION.get(key)
    if valid is None:
        valid = _valid_cache(target, sha1)
        _CACHE_PATH_VALIDATION[key] = valid
    return target if valid else None


def _artifact_digests(directory: Path) -> dict[str, str]:
    return {
        name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in CACHE_FILES
    }


@lru_cache(maxsize=1)
def _generator_fingerprint() -> str:
    """Hash shipped Python sources so decoder changes cannot reuse an old cache."""
    # Preserve the pre-move fingerprint scope: every shipped pokegent source file,
    # including non-Gen-3 modules, invalidates ROM-derived data.
    package_root = Path(__file__).resolve().parents[4]
    digest = hashlib.sha256()
    for source in sorted(package_root.rglob("*.py")):
        relative = source.relative_to(package_root).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        content = source.read_bytes()
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    return digest.hexdigest()


def _profile_document_sha256() -> str:
    """Hash the profile document the decoder reads its addresses from (#687).

    ``references/rom_profiles.yaml`` is decoder input, not shipped code: a corrected address (the
    ``gEvolutionTable`` move is the worked example) changes what every table means without touching
    a single ``.py`` file, so a cache built before the edit must not survive the upgrade. Read on
    every call — the document is small, and any cache here would hide exactly the change it exists
    to detect; ``POKEGENT_ROM_PROFILES`` is honoured through ``default_profiles_path``. This is the
    *validation* read (is the cache built from the input in place now); a build records the digest
    of the snapshot its artifacts were decoded from, see ``_profile_input_snapshot``.

    The document bytes, not a parsed model: this marker only has to answer "is this the same input
    the cache was built from", and a comment or a re-indent costs a rebuild but never a wrong table.
    Deliberately not the name ``static_graph_identity`` uses (``profile_sha256``, the canonical
    digest of the parsed profile object) — same idea, different object, so a shared name would
    invite a shared value.
    """
    return hashlib.sha256(default_profiles_path().read_bytes()).hexdigest()


class ProfileInputChanged(RomDataError):
    """The profile document changed while artifacts were being decoded from it (#687)."""


@dataclass(frozen=True)
class _ProfileInput:
    """One read of the profile document: the digest and the parse of the *same* bytes."""

    digest: str
    profiles: ProfileSet


def _profile_input_snapshot() -> _ProfileInput:
    """Read the profile document once and parse the bytes that were hashed (#687, #746 review).

    The decoder's addresses and the manifest's digest must come from one document. Reading them at
    different times let a replacement in between stamp artifacts decoded from the old profile with
    the digest of the new one — and ``_valid_cache`` then accepted them, so the upgrade the digest
    exists to force was the one it missed. Everything downstream (identification, validation, every
    extractor, the recorded digest) is bound to this one snapshot.
    """
    import yaml

    from pokegent.games.gen3.firered.rom.rom_data import ProfileError, parse_profiles

    path = default_profiles_path()
    try:
        document = path.read_bytes()
        parsed = yaml.safe_load(document.decode("utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ProfileError(f"cannot load ROM profiles from {path}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ProfileError(f"{path}: expected a mapping at the top level")
    return _ProfileInput(hashlib.sha256(document).hexdigest(), parse_profiles(parsed))


def _input_still_current(digest: str) -> bool:
    """True when the document on disk is still the one a build snapshotted."""
    try:
        return _profile_document_sha256() == digest
    except OSError:
        return False


def _valid_cache(directory: Path, sha1: str) -> bool:
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("sha1") != sha1:
            return False
        if manifest.get("format_version") != CACHE_FORMAT_VERSION:
            return False
        if manifest.get("generator_sha256") != _generator_fingerprint():
            return False
        if manifest.get("profile_document_sha256") != _profile_document_sha256():
            return False
        if ('map_index_sha256' not in manifest
                or manifest['map_index_sha256'] != _map_index_digest()):
            return False
        if manifest.get("artifacts") != list(CACHE_FILES):
            return False
        recorded = manifest.get("sha256")
        if not isinstance(recorded, dict) or set(recorded) != set(CACHE_FILES):
            return False
        return recorded == _artifact_digests(directory)
    except (OSError, ValueError, TypeError):
        return False


def _validated_image(rom: str | os.PathLike[str]) -> tuple[Path, bytes, object, str, _ProfileInput]:
    rom_path = Path(rom).expanduser().resolve()
    if not rom_path.is_file():
        raise RomDataError(f"ROM file is missing: {rom_path}")
    image = rom_path.read_bytes()
    from pokegent.games.gen3.firered.rom.rom_data import UnsupportedRomError, identify_rom_image

    snapshot = _profile_input_snapshot()
    identification = identify_rom_image(image, snapshot.profiles)
    try:
        profile = require_supported(identification, snapshot.profiles)
    except UnsupportedRomError as exc:
        raise RomDataError(
            "unsupported FireRed ROM: checksum and header must match a known supported revision; "
            f"{exc}"
        ) from exc
    sha1 = identification.sha1
    if sha1 is None:  # a supported identification always carries the digest
        raise RomDataError("supported ROM identification is missing its SHA-1")
    return rom_path, image, profile, sha1, snapshot


@contextmanager
def _cache_lock(root: Path, sha1: str):
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / f"{sha1}.lock"
    with lock_path.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _recover_stale(target: Path, sha1: str) -> bool:
    """Remove stale build debris and restore a valid backup when publication was interrupted."""
    parent = target.parent
    temporary = sorted(parent.glob(f".{sha1}.tmp-*"))
    for path in temporary:
        shutil.rmtree(path, ignore_errors=True)
    backups = sorted(parent.glob(f".{sha1}.old-*"))
    if not target.exists():
        for backup in reversed(backups):
            if _valid_cache(backup, sha1):
                os.replace(backup, target)
                backups.remove(backup)
                break
    for backup in backups:
        shutil.rmtree(backup, ignore_errors=True)
    return _valid_cache(target, sha1)


def _game_tables_json(image: bytes, profile) -> dict:
    from pokegent.games.gen3.firered.rom.rom_tables import GameTables, RomImagePort

    tables = GameTables.from_port(RomImagePort(image), profile)

    def clean_name(name: str) -> str:
        return name.replace("’", "'")

    moves = {
        str(m.move_id): {
            "accuracy": m.accuracy,
            "effect": m.effect,
            "flags": m.flags,
            "name": "-$$$$$$" if m.move_id == 0 else clean_name(m.name),
            "power": m.power,
            "pp": m.pp,
            "priority": m.priority,
            "secondary": m.secondary_chance,
            "target": m.target,
            "type": m.type,
        }
        for m in tables.moves
    }
    species = {
        str(s.species_id): {
            "abilities": list(s.abilities),
            "atk": s.base_atk,
            "catch": s.catch_rate,
            "def": s.base_def,
            "hp": s.base_hp,
            "item_common": s.item_common,
            "item_rare": s.item_rare,
            "name": clean_name(s.name),
            "spa": s.base_spa,
            "spd": s.base_spd,
            "spe": s.base_spe,
            "types": list(s.types),
        }
        for s in tables.all_species
        if s.species_id not in {0, *range(252, 277)}
    }
    addresses = profile.rom_table("gItemEffectTable").address
    pointers = [
        int.from_bytes(
            image[addresses - 0x08000000 + i * 4 : addresses - 0x08000000 + i * 4 + 4],
            "little",
        )
        for i in range(163)
    ]
    next_pointer = {
        ptr: min((other for other in pointers if other > ptr), default=ptr + 10)
        for ptr in pointers
        if ptr
    }
    items = {}
    for item in tables.items:
        effect = list(item.effect.raw) if item.effect is not None else None
        if effect is not None:
            ptr = pointers[item.item_id - 13]
            start = ptr - 0x08000000
            effect = list(image[start : start + min(next_pointer[ptr] - ptr, 10)])
            if item.item_id == 142:
                effect = effect[:7]
            elif 63 <= item.item_id <= 71:
                if item.item_id in (69, 71):
                    effect = effect[:7] + [0, 0]
                    effect[6] = 0
                else:
                    effect = effect[:7] + [0, 0, 0]
            elif 73 <= item.item_id <= 79:
                effect = effect[:6] + [0, 0]
        items[str(item.item_id)] = {
            "battle_usage": item.battle_usage,
            "effect": effect,
            "hold_effect": item.hold_effect,
            "hold_param": item.hold_effect_param,
            "name": ("{POKEBLOCK} CASE" if item.item_id == 273 else clean_name(item.name)),
            "pocket": item.pocket,
            "price": item.price,
        }
    return {
        "ability_names": {str(i): n for i, n in enumerate(tables._ability_names)},
        "constants": _FIXTURE_CONSTANTS,
        "items": items,
        "moves": moves,
        "source": (
            "User-supplied ROM, decoded by pokegent.games.gen3.firered.rom.rom_cache"
        ),
        "species": species,
        "type_chart": list(tables.type_chart.raw),
    }


def _pret_macro_name(name: str) -> str:
    """Convert an allow-listed pret map label to its historic ``MAP_*`` spelling."""
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)
    words = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", words)
    words = re.sub(r"_(B?\d+)_F(?=_|$)", r"_\1F", words)
    return "MAP_" + words.upper()


def _wild_encounters_json(image: bytes, profile) -> list[dict]:
    """Decode the private wild encounter table for the dex fallback."""
    from pokegent.games.gen3.firered.maps.map_names import map_name
    from pokegent.games.gen3.firered.rom.species_dex import COUNT
    from pokegent.games.gen3.firered.rom.wild import read_wild_slots

    encounters = []
    for key, slots in read_wild_slots(image, profile).items():
        label = map_name(*key)
        if label is None:
            continue
        name = _pret_macro_name(label).removeprefix("MAP_")
        encounters.extend(
            {
                "map": name, "method": method, "species": species, "probability": probability,
                "min_level": low, "max_level": high, "encounter_rate": rate,
            }
            for method, species, probability, low, high, rate in slots
            if 1 <= species <= COUNT
        )
    return sorted(encounters, key=lambda row: row["map"])


def _build_unlocked(
    rom_path: Path,
    image: bytes,
    profile,
    sha1: str,
    target: Path,
    profile_digest: str,
) -> Path:
    """Build into a sibling temporary directory and publish it atomically."""
    total_started = time.perf_counter()
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    was_missing = not target.exists()
    if _recover_stale(target, sha1) and was_missing:
        return target
    temporary = Path(tempfile.mkdtemp(prefix=f".{sha1}.tmp-", dir=parent))

    try:
        # These scanners consume the verified profile and the user's bytes.
        from pokegent.games.gen3.firered.maps.boulder_scan import render, scan
        from pokegent.games.gen3.firered.rom.regiongen import generate

        started = time.perf_counter()
        (temporary / "boulders.yaml").write_text(render(scan(image)), encoding="utf-8")
        _progress(f"ROM data: boulders.yaml {time.perf_counter() - started:.2f}s")
        started = time.perf_counter()
        regions = generate(image, puzzles_path=temporary / "boulders.yaml")
        (temporary / "regions.json").write_text(
            json.dumps(regions, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        (temporary / "regions.PROVENANCE.txt").write_text(
            f"generated_at_source: {profile.profile_id}\n"
            f"rom_sha256: {hashlib.sha256(image).hexdigest()}\n"
            "producer: pokegent.games.gen3.firered.rom.rom_cache\n",
            encoding="utf-8",
        )
        _progress(f"ROM data: regions.json + provenance {time.perf_counter() - started:.2f}s")

        started = time.perf_counter()
        (temporary / "gen3_tables.json").write_text(
            json.dumps(_game_tables_json(image, profile), separators=(",", ":"), sort_keys=True),
            encoding="utf-8",
        )
        from pokegent.games.gen3.firered.rom.rom_tables import GameTables, RomImagePort

        runtime_tables = GameTables.from_port(RomImagePort(image), profile)
        (temporary / "runtime_tables.json").write_text(
            json.dumps(runtime_tables.runtime_document(), separators=(",", ":"), sort_keys=True),
            encoding="utf-8",
        )
        (temporary / "wild_encounters.json").write_text(
            json.dumps(
                _wild_encounters_json(image, profile), separators=(",", ":"), sort_keys=True
            ),
            encoding="utf-8",
        )
        _progress(f"ROM data: tables + wild encounters {time.perf_counter() - started:.2f}s")

        started = time.perf_counter()
        for name in CACHE_FILES:
            with (temporary / name).open("rb") as handle:
                os.fsync(handle.fileno())
        manifest = {
            "format_version": CACHE_FORMAT_VERSION,
            "generator_sha256": _generator_fingerprint(),
            # The digest of the document these artifacts were decoded from, not of whatever is
            # on disk now: a build that started before a replacement must never inherit its name.
            "profile_document_sha256": profile_digest,
            "map_index_sha256": _map_index_digest(),
            "sha1": sha1,
            "profile": profile.profile_id,
            "artifacts": list(CACHE_FILES),
            "sha256": _artifact_digests(temporary),
        }
        (temporary / "manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
        with (temporary / "manifest.json").open("rb") as handle:
            os.fsync(handle.fileno())
        _progress(f"ROM data: bootstrap + manifest {time.perf_counter() - started:.2f}s")
        directory_fd = os.open(temporary, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        if not _input_still_current(profile_digest):
            raise ProfileInputChanged(
                "the ROM profile document changed while this cache was decoded; refusing to "
                "publish artifacts that were read from the previous document"
            )
        backup = None
        if target.exists():
            backup = parent / f".{target.name}.old-{os.getpid()}"
            os.replace(target, backup)
        os.replace(temporary, target)
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)
        _progress(f"ROM data: total {time.perf_counter() - total_started:.2f}s")
        return target
    except BaseException:
        if temporary.exists():
            shutil.rmtree(temporary)
        raise


def build(
    rom: str | os.PathLike[str] | None,
    destination: str | os.PathLike[str] | None = None,
) -> Path:
    """Build all runtime ROM data for *rom* and return its cache directory."""
    return _build_and_publish(
        rom,
        lambda sha1: Path(destination).expanduser() if destination else cache_root() / sha1,
        reuse_existing=False,
    )


def ensure(rom: str | os.PathLike[str] | None = None) -> Path:
    """Return an existing cache or build it, with an actionable failure."""
    return _build_and_publish(rom, lambda sha1: cache_root() / sha1, reuse_existing=True)


def _build_and_publish(
    rom: str | os.PathLike[str] | None,
    target_of: Callable[[str], Path],
    *,
    reuse_existing: bool,
) -> Path:
    """Decode from one profile snapshot, and publish only while it is still the input."""
    selected = rom or os.environ.get(ROM_PATH_ENV)
    if not selected:
        raise RomDataError(f"ROM data cache is missing and {ROM_PATH_ENV} is not set")
    for _attempt in range(_PROFILE_INPUT_ATTEMPTS):
        rom_path, image, profile, sha1, snapshot = _validated_image(selected)
        target = target_of(sha1)
        with _cache_lock(target.parent, sha1):
            if reuse_existing:
                _recover_stale(target, sha1)
                if _valid_cache(target, sha1):
                    return target
            if not _input_still_current(snapshot.digest):
                continue  # replaced while waiting for the lock: re-read it, never decode stale
            try:
                return _build_unlocked(rom_path, image, profile, sha1, target, snapshot.digest)
            except ProfileInputChanged:
                continue
    raise RomDataError(
        "the ROM profile document kept changing while the cache was decoded, so no cache was "
        f"published after {_PROFILE_INPUT_ATTEMPTS} attempts; retry when the profile is settled"
    )
