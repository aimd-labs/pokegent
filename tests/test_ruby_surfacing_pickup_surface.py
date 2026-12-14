"""\"Mt Ember Ruby B5F surfacing\" blocker (2026-12-03, live-confirmed).

A collect objective for a key-item that the build classifies as a floor ``npc``
pickup (not an ``item_ball``) must still surface an interact/approach: the
resolved navigation target has to carry the pickup coordinates so the sealed
floor's ``_objective_tiles`` emits a reachable approach tile.  Before the fix,
``resolve_collect_navigation`` propagated ``x,y`` only for ``item_ball``
sources, so a ``npc``-kind key-item pickup resolved with ``x=None``/``y=None``
and the sealed floor offered no pick-up option at all.
"""

from types import SimpleNamespace

from pokegent.games.gen3.firered.maps.world import CollectSource
from pokegent.goals.models import Objective
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.objectives import resolve_collect_navigation

RUBY = 206  # Celio's Ruby key item


def _source(kind="npc", x=28, y=10) -> CollectSource:
    return CollectSource((1, 137), "Mt Ember Ruby Path B5F", 7, kind, x, y,
                         RUBY, 0x30, "available")


def _resolve(kind, target, **world):
    objective = Objective(objective_id="collect_mtember_rubypath_b5f",
                          revision=1, kind=kind)
    resolved = ResolvedObjective(objective=objective, target=target, probes=())
    out = resolve_collect_navigation(SimpleNamespace(), resolved,
                                     SimpleNamespace(**world))[0]
    return out.navigation_target


def test_npc_kind_key_item_pickup_carries_approach_coordinates() -> None:
    # A floor pick-up the fixture classified as an NPC gift (live B5F Ruby) must
    # still surface an interact tile: the resolved target keeps its x/y so the
    # builder emits a tile/interact option on the sealed floor.
    source = _source()
    target = _resolve("collect", ResolvedTarget(item=RUBY),
                      collect_sources=lambda snapshot, item: (source,))
    assert target is not None
    assert (target.map_key, target.npc, target.item) == (
        (1, 137), 7, RUBY)
    assert (target.x, target.y) == (source.x, source.y)


def test_item_ball_key_item_pickup_resolves_stand_adjacent() -> None:
    # An item_ball's own tile is blocked, so the resolved target keeps the ball's
    # local id as ``npc`` and drops x/y: the adapter then routes to a stand tile via
    # the planner's adjacent-tile matcher instead of treating the ball tile as a wall
    # (see resolve_collect_navigation).
    source = _source(kind="item_ball", x=29, y=11)
    target = _resolve("collect", ResolvedTarget(item=RUBY),
                      collect_sources=lambda snapshot, item: (source,))
    assert target is not None
    assert target.npc == source.object_id
    assert (target.x, target.y) == (None, None)


# Live Ruby is item 373 gifted by NPC local_id=1 at tile (7,7) on map (1,102).
LIVE_ITEM = 373
LIVE_MAP = (1, 102)
LIVE_NPC = 1
LIVE_TILE = (7, 7)


def test_map_scoped_collect_surfaces_npc_gift_on_that_map() -> None:
    """A collect objective whose target names only a map (group/number, no x/y/npc)
    must still resolve the ``npc`` gift source on that map. Prior to the fix the
    ``map_key is None`` gate in ``is_collect_item`` dropped map-scoped collect
    objectives entirely, so the sealed floor offered no walk-to-NPC or talk option
    (the live Ruby B5F blocker). ``map_key`` is a read-only property of group/number,
    so a map-scoped target is expressed via those two fields."""
    sx, sy = LIVE_TILE
    source = CollectSource(LIVE_MAP, "Mt Ember Ruby Path B5F", LIVE_NPC, "npc",
                           sx, sy, LIVE_ITEM, 0x30, "available")
    target = _resolve("collect", ResolvedTarget(group=1, number=102, item=LIVE_ITEM),
                      collect_sources=lambda snapshot, it: (source,))
    assert target is not None
    assert (target.map_key, target.npc, target.item) == (LIVE_MAP, LIVE_NPC, LIVE_ITEM)
    assert (target.x, target.y) == (sx, sy)


def test_map_scoped_collect_with_source_elsewhere_leaves_target_unchanged() -> None:
    # If the target names a map but no source for this item lives on it (source is
    # elsewhere in the ROM), do not emit a misleading "no source" navigation reason.
    source = _source()  # on (1,137), not the named map
    target = _resolve("collect", ResolvedTarget(group=9, number=9, item=RUBY),
                      collect_sources=lambda snapshot, it: (source,))
    assert target is None
