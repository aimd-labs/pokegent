"""One immutable profile snapshot per build: identification, validation, extractors, manifest.

Synthetic documents only: the yaml here is a copy of the shipped one, edited by the test to stand
in for an operator changing an address mid-build. Nothing here is native evidence.
"""
import hashlib
import json
import shutil

import pytest

from pokegent.games.gen3.firered.rom import rom_cache as rc
from pokegent.games.gen3.firered.rom import rom_data


def _copy_profiles(tmp_path):
    from pokegent.games.gen3.firered.rom.rom_data import default_profiles_path

    target = tmp_path / "rom_profiles.yaml"
    shutil.copyfile(default_profiles_path(), target)
    return target


def _touch(path):
    with path.open("a", encoding="utf-8") as handle:
        handle.write("\n# operator edit: any byte change is a new reading\n")


def _snapshot(tmp_path):
    from pokegent.games.gen3.firered.rom import profile_input as pi

    return pi, pi.load_profile_input(_copy_profiles(tmp_path))


def test_one_snapshot_holds_the_bytes_it_parsed(tmp_path):
    pi, snapshot = _snapshot(tmp_path)
    assert snapshot.sha256 == hashlib.sha256(snapshot.path.read_bytes()).hexdigest()
    assert snapshot.document
    assert snapshot.profiles.get("firered-us-rev0").profile_id == "firered-us-rev0"
    # The mapping is frozen: a consumer cannot edit the reading it was handed.
    with pytest.raises(TypeError):
        snapshot.document["schema_version"] = 99
    snapshot.assert_unchanged()


def test_an_edit_after_the_snapshot_is_refused(tmp_path):
    pi, snapshot = _snapshot(tmp_path)
    _touch(snapshot.path)
    with pytest.raises(pi.ProfileInputChanged):
        snapshot.assert_unchanged()
    assert snapshot.current_sha256() != snapshot.sha256


def test_a_document_edited_while_being_read_is_reread(tmp_path, monkeypatch):
    pi, first = _snapshot(tmp_path)
    document = first.path.read_text(encoding="utf-8")
    edited = document + "\n# second generation\n"
    script = iter([document.encode(), edited.encode(), edited.encode(), edited.encode()])
    reads = []

    def racing(path):
        reads.append(path)
        return next(script)

    monkeypatch.setattr(pi, "read_profile_bytes", racing)
    snapshot = pi.load_profile_input(first.path)
    # The first read parsed generation A but the confirming read saw B, so that attempt is
    # dropped; the second attempt reads B twice. The snapshot is B, and never a mix.
    assert snapshot.sha256 == hashlib.sha256(edited.encode()).hexdigest()
    assert len(reads) == 4


def test_a_document_that_never_settles_is_refused(tmp_path, monkeypatch):
    pi, first = _snapshot(tmp_path)
    document = first.path.read_text(encoding="utf-8")
    other = document + "\n# the other generation\n"
    generations = iter([document.encode(), other.encode()] * 3)

    monkeypatch.setattr(pi, "read_profile_bytes", lambda path: next(generations))
    with pytest.raises(pi.ProfileInputChanged):
        pi.load_profile_input(first.path)
    with pytest.raises(StopIteration):
        next(generations)  # the bound is 3 attempts, two reads each


def test_validation_never_reads_the_document_itself(tmp_path, monkeypatch):
    pi, snapshot = _snapshot(tmp_path)
    sha1 = "0" * 40
    cache = tmp_path / "cache" / sha1
    cache.mkdir(parents=True)
    monkeypatch.setattr(rc, "_generator_fingerprint", lambda: "invented-generator")
    monkeypatch.setattr(rc, "_map_index_digest", lambda: "invented-index")
    for name in rc.CACHE_FILES:
        (cache / name).write_text("invented cache data")
    manifest = dict(sha1=sha1, format_version=rc.CACHE_FORMAT_VERSION,
                    generator_sha256="invented-generator",
                    profile_document_sha256=snapshot.sha256,
                    artifacts=list(rc.CACHE_FILES),
                    sha256=rc._artifact_digests(cache), map_index_sha256="invented-index")
    (cache / "manifest.json").write_text(json.dumps(manifest))

    def forbidden(*args, **kwargs):
        raise AssertionError("validation re-read the profile document instead of the snapshot")

    monkeypatch.setattr(rc, "load_profile_input", forbidden)
    assert rc._valid_cache(cache, sha1, snapshot.sha256) is True
    assert rc._valid_cache(cache, sha1, "f" * 64) is False


def test_a_build_started_on_a_stale_snapshot_is_refused(tmp_path):
    pi, snapshot = _snapshot(tmp_path)
    _touch(snapshot.path)
    target = tmp_path / "built"
    with pytest.raises(pi.ProfileInputChanged):
        rc._build_unlocked(tmp_path / "rom.gba", b"", None, "0" * 40, target, snapshot)
    assert not target.exists()


def test_a_build_refuses_a_document_that_moved_while_it_ran(tmp_path, monkeypatch):
    from types import SimpleNamespace

    pi, snapshot = _snapshot(tmp_path)
    # The extractors are not what this test is about: stub them so only the guard is exercised.
    from pokegent.games.gen3.firered.maps import boulder_scan
    from pokegent.games.gen3.firered.rom import regiongen, rom_tables

    monkeypatch.setattr(boulder_scan, "scan", lambda image: {})
    monkeypatch.setattr(boulder_scan, "render", lambda scan: "synthetic: true\n")
    monkeypatch.setattr(regiongen, "generate", lambda image, puzzles_path: {})
    monkeypatch.setattr(rc, "_game_tables_json", lambda image, profile: {})
    monkeypatch.setattr(rc, "_wild_encounters_json", lambda image, profile: [])
    monkeypatch.setattr(
        rom_tables.GameTables, "from_port",
        classmethod(lambda cls, port, profile: SimpleNamespace(runtime_document=lambda: {})),
    )

    class MovesDuringTheBuild:
        """Delegates to a real snapshot but goes stale after the build's first confirmation."""

        def __init__(self, inner):
            self.inner = inner
            self.confirmations = 0

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def assert_unchanged(self):
            self.confirmations += 1
            if self.confirmations == 2:
                raise pi.ProfileInputChanged("edited while the artifacts were being built")
            self.inner.assert_unchanged()

    target = tmp_path / "built"
    with pytest.raises(pi.ProfileInputChanged):
        rc._build_unlocked(tmp_path / "rom.gba", b"", SimpleNamespace(profile_id="synthetic"),
                           "0" * 40, target, MovesDuringTheBuild(snapshot))
    assert not (target / "manifest.json").exists()


def test_identification_reads_the_snapshot_not_a_fresh_load(tmp_path, monkeypatch):
    pi, snapshot = _snapshot(tmp_path)
    rom = tmp_path / "rom.gba"
    rom.write_bytes(b"\x00" * 0x200)
    seen = {}

    class Identification:
        sha1 = "0" * 40

    def identify(image, profiles=None):
        seen["profiles"] = profiles
        return Identification()

    def require(identification, profiles=None):
        seen["required"] = profiles
        return "profile"

    monkeypatch.setattr(rom_data, "identify_rom_image", identify)
    monkeypatch.setattr(rc, "require_supported", require)
    assert rc._validated_image(rom, snapshot) == (
        rom.resolve(), rom.read_bytes(), "profile", "0" * 40,
    )
    assert seen["profiles"] is snapshot.profiles
    assert seen["required"] is snapshot.profiles


def test_the_attempt_bound_is_three_and_reported(tmp_path):
    pi, snapshot = _snapshot(tmp_path)
    calls = []

    def body(profile_input):
        calls.append(profile_input)
        raise pi.ProfileInputChanged("moved")

    with pytest.raises(rc.RomDataError, match="3 attempts"):
        rc._bounded_profile_attempt(body)
    assert len(calls) == pi.ATTEMPTS == 3

    def settles(profile_input):
        calls.append(profile_input)
        if len(calls) == 4:
            raise pi.ProfileInputChanged("moved once more")
        return "built"

    assert rc._bounded_profile_attempt(settles) == "built"
    assert len(calls) == 5


def test_unchanged_bytes_are_parsed_once_and_an_edit_is_parsed_again(tmp_path, monkeypatch):
    from pokegent.games.gen3.firered.rom import profile_input as pi

    path = _copy_profiles(tmp_path)
    parses = []
    real = pi.yaml.safe_load
    monkeypatch.setattr(pi.yaml, "safe_load", lambda raw: parses.append(1) or real(raw))
    pi._parse.cache_clear()
    # A field frame asks for the cache path many times; only the first reading pays for YAML.
    digests = {pi.load_profile_input(path).sha256 for _ in range(5)}
    assert len(digests) == 1 and len(parses) == 1
    _touch(path)
    assert pi.load_profile_input(path).sha256 not in digests
    assert len(parses) == 2


def test_a_shared_document_is_read_only_at_every_level(tmp_path):
    _, snapshot = _snapshot(tmp_path)

    def walk(value):
        assert not isinstance(value, (dict, list)), type(value)
        for item in value.values() if hasattr(value, "values") else (
            value if isinstance(value, tuple) else ()
        ):
            walk(item)

    walk(snapshot.document)


def test_an_unreadable_document_is_refused_every_time(tmp_path):
    from pokegent.games.gen3.firered.rom import profile_input as pi

    path = _copy_profiles(tmp_path)
    path.write_text("- not a mapping\n", encoding="utf-8")
    for _ in range(2):
        with pytest.raises(rom_data.ProfileError):
            pi.load_profile_input(path)
