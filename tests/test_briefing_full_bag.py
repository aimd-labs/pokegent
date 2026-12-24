"""The briefing is where an agent looks up what it owns: nothing may be left out quietly."""

from types import SimpleNamespace

from pokegent.state.briefing import build_briefing


def test_every_key_item_and_stored_pokemon_is_listed():
    items = [SimpleNamespace(item_id=n, quantity=1) for n in range(1, 25)]
    snapshot = SimpleNamespace(
        bag=(SimpleNamespace(pocket="key_items", items=items),),
        storage=SimpleNamespace(boxes=([SimpleNamespace(species=n) for n in range(1, 61)],)),
    )
    briefing = build_briefing(snapshot, tables=None)
    assert len(briefing["bag"]["key_items"]) == 24
    assert len(briefing["pc"]["stored_mons"]) == 60
    assert not briefing["diagnostics"]["trimmed"]
