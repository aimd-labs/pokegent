"""Static first-run diagnostics. No emulator, provider, or installer execution."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import stat
import sys
from importlib import metadata
from pathlib import Path

from pokegent.games.gen3.firered.rom.rom_data import (
    HEADER_SIZE,
    ProfileError,
    identify_from_facts,
    load_profiles,
)
from pokegent.games.plugin import MAX_ROM_BYTES
from pokegent.resources import reference_path

_SCHEMA = "setup-doctor/1"
_CHUNK = 1 << 20


def _check(status: str, reason: str, **facts: object) -> dict:
    return {"status": status, "reason": reason, **facts}


def _host_check() -> dict:
    system = platform.system()
    machine = platform.machine()
    try:
        release = platform.freedesktop_os_release() if system == "Linux" else {}
    except (OSError, AttributeError):
        release = {}
    distro, version = release.get("ID"), release.get("VERSION_ID")
    supported = (
        system == "Linux"
        and machine in ("x86_64", "amd64")
        and distro == "ubuntu"
        and version == "24.04"
    )
    return _check(
        "pass" if supported else "blocked",
        "documented_host" if supported else "host_not_qualified",
        system=system,
        architecture=machine,
        distro=distro,
        version=version,
    )


def _python_check() -> dict:
    implementation = platform.python_implementation()
    supported = implementation == "CPython" and sys.version_info[:2] == (3, 11)
    return _check(
        "pass" if supported else "blocked",
        "documented_python" if supported else "python_not_qualified",
        implementation=implementation,
        version=".".join(str(part) for part in sys.version_info[:3]),
    )


def _binding_check() -> dict:
    # Distribution metadata alone cannot prove importability or the native ABI.
    try:
        version = metadata.version("mgba")
    except metadata.PackageNotFoundError:
        return _check("blocked", "mgba_metadata_missing")
    except (OSError, ValueError):
        return _check("blocked", "mgba_metadata_unreadable")
    supported = version == "0.10.2"
    return _check(
        "pass" if supported else "blocked",
        "documented_binding_metadata" if supported else "binding_version_not_qualified",
        version=version,
    )


def _file_identity(info: os.stat_result) -> tuple:
    return (
        info.st_dev, info.st_ino, info.st_mode, info.st_size,
        info.st_mtime_ns, info.st_ctime_ns,
    )


def _rom_check(raw_path: str | None) -> dict:
    if not raw_path:
        return _check("blocked", "rom_path_required")
    if os.environ.get("POKEGENT_ROM_PROFILES") or os.environ.get("POKEJEV_ROM_PROFILES"):
        # A custom profile is outside the shipped first-run support evidence.
        return _check("blocked", "custom_profile_not_qualified")
    try:
        path = Path(raw_path).expanduser()
        before = path.stat()
        if not stat.S_ISREG(before.st_mode):
            return _check("blocked", "rom_not_regular_file")
        if not HEADER_SIZE <= before.st_size <= MAX_ROM_BYTES:
            return _check("blocked", "rom_size_out_of_bounds")
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags)
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode) or _file_identity(opened) != _file_identity(
                before
            ):
                return _check("blocked", "rom_changed_during_check")
            sha1, sha256 = hashlib.sha1(), hashlib.sha256()
            header = b""
            size = 0
            while size <= MAX_ROM_BYTES:
                chunk = os.read(fd, min(_CHUNK, MAX_ROM_BYTES + 1 - size))
                if not chunk:
                    break
                size += len(chunk)
                if len(header) < HEADER_SIZE:
                    header += chunk[: HEADER_SIZE - len(header)]
                sha1.update(chunk)
                sha256.update(chunk)
            after = os.fstat(fd)
            if size > MAX_ROM_BYTES:
                return _check("blocked", "rom_size_out_of_bounds")
            if size != opened.st_size or _file_identity(opened) != _file_identity(after):
                return _check("blocked", "rom_changed_during_check")
        finally:
            os.close(fd)
    except FileNotFoundError:
        return _check("blocked", "rom_not_found")
    except (OSError, ValueError, RuntimeError):
        return _check("blocked", "rom_unreadable")

    try:
        profiles = load_profiles(reference_path("rom_profiles.yaml"))
        identified = identify_from_facts(
            sha1=sha1.hexdigest(), sha256=sha256.hexdigest(),
            header=header, size=size, profiles=profiles,
        )
    except (ProfileError, OSError, ValueError):
        return _check("blocked", "profile_validation_unavailable")
    if not identified.supported:
        # Keep paths, measured digests, header text and exception details out of output.
        return _check("blocked", "unsupported_rom")
    return _check("pass", "rom_identity_validated", profile_id=identified.profile_id)


def report(rom: str | None = None) -> dict:
    """Return bounded local prerequisite facts, not authorization to start gameplay."""
    checks = {
        "host": _host_check(),
        "python": _python_check(),
        "mgba_metadata": _binding_check(),
        "rom": _rom_check(rom),
        "native_abi": _check("pending", "native_preflight_required"),
        "local_data": _check("pending", "local_setup_required"),
        "runtime": _check("pending", "runtime_not_started"),
        "gameplay": _check("pending", "gameplay_not_verified"),
    }
    blocked = any(check["status"] == "blocked" for check in checks.values())
    return {
        "schema": _SCHEMA,
        "status": "blocked" if blocked else "static_preflight_passed",
        "checks": checks,
    }


def run(args) -> int:
    result = report(args.rom)
    print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=True))
    return 2 if result["status"] == "blocked" else 0
