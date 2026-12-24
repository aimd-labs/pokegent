"""Startup memoisation: results must not differ from the uncached implementations."""

from __future__ import annotations

import os
import random

import pytest

from pokegent.games.gen3.firered.rom import rom_data, script_effects
from pokegent.games.gen3.firered.rom.script_effects import Guard, interpret
from pokegent.navigation.graph import NavigationGraph

DOCUMENT = """\
schema_version: 1
profiles:
  synthetic:
    display_name: {name}
    supported: false
    rom: {{sha1: "{sha1}", game_code: TEST, version: 0}}
"""


def write_profiles(path, name="first"):
    path.write_text(DOCUMENT.format(name=name, sha1="0" * 40), encoding="utf-8")


def test_unchanged_profile_file_is_loaded_once(tmp_path, monkeypatch):
    path = tmp_path / "profiles.yaml"
    write_profiles(path)
    first = rom_data.load_profiles(path)

    def fail(*args, **kwargs):
        raise AssertionError("parsed again")

    monkeypatch.setattr(rom_data, "_read_yaml", fail)
    assert rom_data.load_profiles(str(path)) is first


def test_changed_profile_file_is_read_again(tmp_path):
    path = tmp_path / "profiles.yaml"
    write_profiles(path)
    assert rom_data.load_profiles(path).get("synthetic").display_name == "first"
    before = path.stat()
    write_profiles(path, "later")  # same size
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
    assert rom_data.load_profiles(path).get("synthetic").display_name == "later"


@pytest.mark.parametrize(
    "content", ["a: [", "- not\n- a mapping\n", "schema_version: 2\n"], ids=["yaml", "list", "v2"]
)
def test_profile_errors_are_typed_and_not_cached(tmp_path, content):
    path = tmp_path / "profiles.yaml"
    path.write_text(content, encoding="utf-8")
    for _ in range(2):
        with pytest.raises(rom_data.ProfileError):
            rom_data.load_profiles(path)
    write_profiles(path)
    assert len(rom_data.load_profiles(path)) == 1


def test_removed_profile_file_is_an_error(tmp_path):
    path = tmp_path / "profiles.yaml"
    write_profiles(path)
    rom_data.load_profiles(path)
    path.unlink()
    with pytest.raises(rom_data.ProfileError, match="cannot load ROM profiles"):
        rom_data.load_profiles(path)


def test_decoded_commands_are_not_reused_across_roms():
    base = script_effects.ROM_BASE
    set_flag = bytes((0x29, 0x34, 0x12, 0x02))  # setflag 0x1234; end
    clear_flag = bytes((0x2A, 0x34, 0x12, 0x02))  # clearflag 0x1234; end
    for rom, kind in ((set_flag, "setflag"), (clear_flag, "clearflag"), (set_flag, "setflag")):
        assert [effect.kind for effect in interpret(rom, base).effects] == [kind]
    mutable = bytearray(set_flag)
    assert interpret(mutable, base).effects[0].kind == "setflag"
    mutable[0] = 0x2A
    assert interpret(mutable, base).effects[0].kind == "clearflag"


def reference_minimize(clauses):
    """The pairwise reduction which the bit-mask implementation replaces."""
    terms = {frozenset(clause) for clause in clauses}
    changed = True
    while changed:
        changed = False
        terms = {term for term in terms if not any(other < term for other in terms)}
        additions = set()
        rows = tuple(terms)
        for index, first in enumerate(rows):
            for second in rows[index + 1 :]:
                left, right = first - second, second - first
                if len(left) == len(right) == 1 and NavigationGraph._opposite_guards(
                    next(iter(left)), next(iter(right))
                ):
                    additions.add(first & second)
        if additions - terms:
            terms.update(additions)
            changed = True
    return tuple(sorted(terms, key=lambda term: (len(term), repr(sorted(term, key=repr)))))


def test_guard_minimisation_matches_the_pairwise_reduction():
    literals = [Guard("flag", flag, "eq", value) for flag in range(4) for value in (True, False)]
    literals += [Guard("var", 0x4000, operator, 1) for operator in ("eq", "ne", "lt", "ge")]
    randomly = random.Random(0)
    for _ in range(500):
        clauses = [
            tuple(randomly.sample(literals, randomly.randrange(5)))
            for _ in range(randomly.randrange(9))
        ]
        assert NavigationGraph._minimize_guard_clauses(clauses) == reference_minimize(clauses)
