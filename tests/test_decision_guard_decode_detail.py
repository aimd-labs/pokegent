"""decision_guard names the read guard that made a snapshot uncomparable (#998).

live-1116 (main-d6fffc7f, 27.12. 05:06-05:42Z): 39 of 41 option.rejected were
``changed: ["decode: invalid core evidence"]``, every one ``battle.action`` in the League
fights, and the detail stopped at the ValueError text, so the guard code was lost.
"""

from types import SimpleNamespace

from pokegent.games.gen3.firered.reader.snapshot_sources import _decode_failure_detail


def _read(*codes):
    health = SimpleNamespace(read_errors=tuple(SimpleNamespace(code=code) for code in codes))
    return SimpleNamespace(snapshot=SimpleNamespace(health=health))


def test_invalid_core_evidence_carries_the_read_error_codes():
    detail = _decode_failure_detail(_read("party_checksum"), ValueError("invalid core evidence"))
    assert detail == "decode: invalid core evidence: party_checksum"


def test_up_to_three_codes_are_named_sorted():
    read = _read("zeta", "alpha", "beta", "gamma")
    detail = _decode_failure_detail(read, ValueError("invalid core evidence"))
    assert detail == "decode: invalid core evidence: alpha, beta, gamma"


def test_a_snapshot_without_errors_keeps_the_plain_text():
    empty = SimpleNamespace(snapshot=None)
    detail = _decode_failure_detail(empty, ValueError("invalid core evidence"))
    assert detail == "decode: invalid core evidence"


def test_other_value_errors_are_unchanged():
    detail = _decode_failure_detail(_read("x"), ValueError("incomplete UI/map evidence"))
    assert detail == "decode: incomplete UI/map evidence"
