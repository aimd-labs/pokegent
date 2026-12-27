"""A party mon's checksum mismatch mid-battle is a transient read, not a stale decision (#992).

live-1117 (main-5a124c4e, 27.12. 06:03-06:10Z, Lorelei fight): every ``decode: invalid core
evidence`` stale reject read ``mon_bad_checksum`` - the game rewrites mon data in place (EXP,
level, HP, PP) and recomputes the checksum in the same update, so an atomic read in between sees
the old checksum with the new fields.  decision_facts then has no facts for that frame; the guard
now keeps waiting for the next valid read instead of withdrawing the decision.
"""

from types import SimpleNamespace

from pokegent.games.gen3.firered.reader.snapshot_sources import _transient_guard


def _read(*codes):
    health = SimpleNamespace(read_errors=tuple(SimpleNamespace(code=code) for code in codes))
    return SimpleNamespace(snapshot=SimpleNamespace(health=health))


def test_mon_bad_checksum_alone_is_transient():
    assert _transient_guard(_read("mon_bad_checksum"), ValueError("invalid core evidence")) is True


def test_any_other_guard_keeps_the_reject():
    mixed = _read("mon_bad_checksum", "party_count")
    assert _transient_guard(mixed, ValueError("invalid core evidence")) is False


def test_other_value_errors_are_not_transient():
    exc = ValueError("incomplete UI/map evidence")
    assert _transient_guard(_read("mon_bad_checksum"), exc) is False


def test_a_read_without_errors_is_not_transient():
    empty = SimpleNamespace(snapshot=None)
    assert _transient_guard(empty, ValueError("invalid core evidence")) is False
