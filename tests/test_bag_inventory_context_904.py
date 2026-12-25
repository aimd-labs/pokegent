"""Issue #904: frame context exposes bag/inventory counts for hold-objective checks.

A ``collect``/``hold`` objective with an item gate cannot verify possession when the frame
carries no inventory facts: builders fail closed and the route planner keeps proposing a
legally impossible pick-up. Bag contents ARE readable from RAM (StateSnapshot.bag ->
BagPocket -> BagItem(item_id, quantity)), so the registry now sums them into frame
context as ``inventory`` (item_id -> total count) for every built frame.

Regression: before the fix, ``frame.context`` had no ``inventory`` key (only
``bag_full`` set by one dialog builder); after the fix every frame carries the summed
counts, summed across pockets and duplicated entries.
"""

from types import SimpleNamespace

from pokegent.games.gen3.firered.reader.schemas import BagItem, BagPocket
from pokegent.options.models import fingerprint
from pokegent.options.registry import BuildContext, BuilderRegistry, FrameDraft


class _DraftBuilder:
    def build(self, ctx):  # noqa: D102 - minimal stand-in for any scene builder
        return FrameDraft(
            options=(), state_fingerprint=fingerprint("field.free", test=True)
        )


def _build_frame(*pockets) -> object:
    registry = BuilderRegistry()
    registry.register_scenes(("field.free",), _DraftBuilder())
    frame = registry.build(
        BuildContext(
            snapshot=SimpleNamespace(
                run_id="test", snapshot_seq=1, bag=pockets, restore_epoch=None
            ),
            scene=SimpleNamespace(scene_id="field.free", confidence=1.0),
        ),
        "decision-904",
    )
    assert frame is not None, "field.free must be a registered scene"
    return frame


def test_inventory_exposed_when_bag_has_items() -> None:
    frame = _build_frame(
        BagPocket(
            pocket="items",
            capacity=30,
            items=(
                BagItem(item_id=1, quantity=2),
                BagItem(item_id=2, quantity=1),
            ),
        ),
        BagPocket(
            pocket="key_items",
            capacity=30,
            items=(BagItem(item_id=99, quantity=1),),
        ),
    )
    assert frame.context["inventory"] == {"1": 2, "2": 1, "99": 1}


def test_inventory_sums_duplicate_entries_across_pockets() -> None:
    frame = _build_frame(
        BagPocket(
            pocket="items",
            capacity=30,
            items=(
                BagItem(item_id=5, quantity=1),
                BagItem(item_id=5, quantity=3),
            ),
        ),
        BagPocket(
            pocket="key_items",
            capacity=30,
            items=(BagItem(item_id=5, quantity=2),),
        ),
    )
    assert frame.context["inventory"] == {"5": 6}


def test_no_inventory_key_when_bag_empty() -> None:
    frame = _build_frame()
    assert "inventory" not in frame.context
