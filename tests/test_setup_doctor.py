"""Synthetic static-setup diagnostics; no game data, native backend or provider."""

import hashlib
import json
import subprocess
import sys
from importlib import metadata

import pytest

from pokegent import doctor
from pokegent.cli import main
from pokegent.games.gen3.firered.rom.rom_data import (
    ProfileSet,
    RomIdentity,
    RomProfile,
    StructLayout,
    SymbolEntry,
)


@pytest.fixture(autouse=True)
def no_profile_override(monkeypatch):
    monkeypatch.delenv("POKEGENT_ROM_PROFILES", raising=False)
    monkeypatch.delenv("POKEJEV_ROM_PROFILES", raising=False)


@pytest.fixture
def invented_rom(tmp_path, monkeypatch):
    image = bytearray(0xC0)
    image[0xAC:0xB0] = b"TEST"
    image[0xBC] = 1
    profile = RomProfile(
        profile_id="synthetic",
        display_name="Invented test image",
        supported=True,
        rom=RomIdentity(
            sha1=hashlib.sha1(image).hexdigest(),
            sha256=hashlib.sha256(image).hexdigest(),
            game_code="TEST",
            version=1,
            size=len(image),
        ),
        structs={"fake": StructLayout(size=1, source="invented", fields={})},
        symbols={"fake": SymbolEntry(address=0x02000000, source="invented")},
    )
    monkeypatch.setattr(doctor, "load_profiles", lambda _: ProfileSet([profile]))
    path = tmp_path / "private-rom.bin"
    path.write_bytes(image)
    return path


def test_exact_identity_ignores_extension_and_never_changes_file(invented_rom):
    before = invented_rom.read_bytes(), invented_rom.stat().st_mtime_ns
    result = doctor._rom_check(str(invented_rom))
    assert result == {
        "status": "pass", "reason": "rom_identity_validated", "profile_id": "synthetic",
    }
    assert (invented_rom.read_bytes(), invented_rom.stat().st_mtime_ns) == before


def test_same_header_changed_digest_refuses(invented_rom):
    image = bytearray(invented_rom.read_bytes())
    image[0] = 1
    invented_rom.write_bytes(image)
    assert doctor._rom_check(str(invented_rom))["reason"] == "unsupported_rom"


def test_missing_path_does_not_read_inherited_rom(monkeypatch, invented_rom):
    monkeypatch.setenv("FIRERED_ROM_PATH", str(invented_rom))
    assert doctor._rom_check(None)["reason"] == "rom_path_required"


def test_invalid_paths_and_size(tmp_path, monkeypatch):
    assert doctor._rom_check(str(tmp_path / "absent"))["reason"] == "rom_not_found"
    assert doctor._rom_check(str(tmp_path))["reason"] == "rom_not_regular_file"
    image = tmp_path / "image"
    image.write_bytes(b"x")
    assert doctor._rom_check(str(image))["reason"] == "rom_size_out_of_bounds"
    monkeypatch.setattr(doctor, "MAX_ROM_BYTES", 0xC0)
    image.write_bytes(bytes(0xC1))
    assert doctor._rom_check(str(image))["reason"] == "rom_size_out_of_bounds"


def test_custom_profile_cannot_promote_support(monkeypatch, invented_rom):
    monkeypatch.setenv("POKEGENT_ROM_PROFILES", "private-override")
    assert doctor._rom_check(str(invented_rom))["reason"] == "custom_profile_not_qualified"


def test_read_failure_hides_private_exception(monkeypatch, invented_rom):
    def fail(*args):
        raise OSError("private-host/path")

    monkeypatch.setattr(doctor.os, "read", fail)
    result = doctor._rom_check(str(invented_rom))
    assert result == {"status": "blocked", "reason": "rom_unreadable"}


@pytest.mark.parametrize("version,expected", [("24.04", "pass"), ("26.04", "blocked")])
def test_host_boundary(monkeypatch, version, expected):
    monkeypatch.setattr(doctor.platform, "system", lambda: "Linux")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(
        doctor.platform, "freedesktop_os_release",
        lambda: {"ID": "ubuntu", "VERSION_ID": version},
    )
    assert doctor._host_check()["status"] == expected


def test_binding_metadata_is_not_native_proof(monkeypatch):
    monkeypatch.setattr(doctor.metadata, "version", lambda _: "0.10.2")
    assert doctor._binding_check()["reason"] == "documented_binding_metadata"

    def missing(_):
        raise metadata.PackageNotFoundError("mgba")

    monkeypatch.setattr(doctor.metadata, "version", missing)
    assert doctor._binding_check()["reason"] == "mgba_metadata_missing"


def test_cli_json_pass_only_proves_static_checks(monkeypatch, invented_rom, capsys):
    for name in ("_host_check", "_python_check", "_binding_check"):
        monkeypatch.setattr(doctor, name, lambda: doctor._check("pass", "synthetic"))
    assert main(["doctor", "--rom", str(invented_rom)]) == 0
    output = capsys.readouterr().out
    result = json.loads(output)
    assert result["schema"] == "setup-doctor/1"
    assert result["status"] == "static_preflight_passed"
    for stage in ("native_abi", "local_data", "runtime", "gameplay"):
        assert result["checks"][stage]["status"] == "pending"
    assert str(invented_rom) not in output
    assert hashlib.sha256(invented_rom.read_bytes()).hexdigest() not in output


def test_cli_missing_rom_returns_blocked_json(monkeypatch, capsys):
    for name in ("_host_check", "_python_check", "_binding_check"):
        monkeypatch.setattr(doctor, name, lambda: doctor._check("pass", "synthetic"))
    assert main(["doctor"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "blocked"
    assert result["checks"]["rom"]["reason"] == "rom_path_required"


def test_module_cli_missing_rom_exits_nonzero():
    # Exercise the actual module entry point, not just the callable main().
    result = subprocess.run(
        [sys.executable, "-m", "pokegent.cli", "doctor"],
        capture_output=True, text=True, check=False, timeout=30,
    )
    assert result.returncode == 2, result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "blocked"
    assert report["checks"]["rom"]["reason"] == "rom_path_required"


def test_module_cli_help_exits_successfully():
    result = subprocess.run(
        [sys.executable, "-m", "pokegent.cli", "doctor", "--help"],
        capture_output=True, text=True, check=False, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "--rom" in result.stdout
