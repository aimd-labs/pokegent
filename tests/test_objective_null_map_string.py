"""RED/GREEN: a caller's stringified JSON null for ``target.map`` is an absent map.

pokejev_set_objective rejected 15 consecutive dex objectives (dex_count_88 rev 3187) with
``unknown_map`` / "no map named 'null'": the caller serializes ``target.map: null`` into the
literal string ``"null"`` before it reaches the validator, so ``Target.map`` is a *string* that
no pret map resolves to. ``"null"`` is not a map name; it means "no map", which is legal for
every kind whose map is optional (dex, heal, collect, shop, train). For the kinds that do need
a map, dropping the token must surface the clear ``missing_target`` reason instead of the
misleading ``unknown_map``.
"""

import importlib

import pytest

from pokegent.goals.models import Target
from pokegent.goals.validate import validate

vmod = importlib.import_module("pokegent.goals.validate")


@pytest.fixture(autouse=True)
def _stub_map_index(monkeypatch):
    # resolve_map raises RomDataError without mounted map data; a fixed index keeps the test
    # on the validator's decision (unknown token vs absent map) instead of the map reader.
    monkeypatch.setattr(vmod, "resolve_map", lambda name: None)


def _dex(map_value):
    target = {"count": 88}
    if map_value is not None:
        target["map"] = map_value
    return {
        "objective_id": "dex_count_88",
        "revision": 3187,
        "kind": "dex",
        "target": target,
        "success_probes": [{"kind": "dex_count", "min": 88}],
        "set_by": "agent",
    }


def _talk(map_value):
    return {
        "objective_id": "talk_null",
        "revision": 1,
        "kind": "talk",
        "target": {"map": map_value, "npc": 4},
        "set_by": "agent",
    }


def test_dex_objective_with_stringified_null_map_is_accepted():
    """RED on the unmodified code: "null" must not be resolved as a map name for dex."""
    result = validate(_dex("null"))
    assert result.ok, result.reasons


def test_dex_objective_without_map_is_valid():
    """GREEN before and after: omitting target.map on a dex objective is valid."""
    result = validate(_dex(None))
    assert result.ok, result.reasons


def test_talk_objective_with_stringified_null_map_says_map_is_missing():
    """A kind that needs a map must say so, not report "no map named 'null'"."""
    result = validate(_talk("null"))
    assert not result.ok
    codes = [(reason.code, reason.field, reason.detail) for reason in result.reasons]
    assert ("missing_target", "target.map", "talk needs a map") in codes, codes
    assert not any(code == "unknown_map" for code, _, _ in codes), codes


def test_stringified_null_map_parses_to_an_absent_map():
    """The token is dropped at the schema boundary, whatever the kind."""
    for token in ("null", "NULL", " null ", "", "null ", "None", "undefined"):
        assert Target.model_validate({"map": token}).map is None
    assert Target.model_validate({"map": "PewterCity"}).map == "PewterCity"
