"""Issue #1001: the field frame names the Mart clerk.

Live-1124 ran five Elite Four attempts with an empty healing pocket: after every whiteout
the Player landed on the Indigo Plateau Pokemon Center frame, saw ``talk:2``/``talk:3``/
``talk:5``/``talk:7`` with no role on any of them, and walked straight back into the League.
The mart is already decoded (``WorldView.marts`` = ``((local_id, offers), ...)`` from the
``pokemart`` command) and the same person is the ``talk:<local_id>`` option, so the frame
context now carries the pair as ``shops``.
"""

from types import SimpleNamespace

from test_ruin_valley_cut_door import _at_cut_gate

from pokegent.actions.field.builder import FieldBuilder, _shop_clerk_context
from pokegent.games.gen3 import mechanics_ids as I
from pokegent.games.gen3.firered.maps.world import DexFacts, ShopOffer, WorldView
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult

FREE = SceneResult(scene_id="field.free", confidence=1, detector="synthetic")


def _offer(item_id: int, name: str, price: int = 200) -> ShopOffer:
    return ShopOffer(item_id=item_id, name=name, price=price, owned=0, need=None)


def _view(marts) -> WorldView:
    return WorldView(
        items=(),
        npcs=(),
        marts=marts,
        dex=DexFacts(seen_count=10, caught_count=8, encounters=()),
        party_need=(),
    )


def test_clerk_context_pairs_the_option_with_the_stock():
    view = _view(((3, (_offer(4, "Potion"), _offer(5, "Antidote"), _offer(4, "Potion"))),))
    assert _shop_clerk_context(view) == [
        {"option": "talk:3", "sells": ["Potion", "Antidote"]}
    ]


def test_clerk_without_a_decoded_stock_is_not_announced():
    view = _view(((3, ()), (5, (_offer(18, "Full Restore"),))))
    assert _shop_clerk_context(view) == [{"option": "talk:5", "sells": ["Full Restore"]}]


def _frame_context(view: WorldView) -> dict:
    world = SimpleNamespace(view=lambda _snap: view)
    builder = FieldBuilder(world=world)
    snap = _at_cut_gate((I.MOVE_CUT, 0, 0, 0))
    draft = builder.build(BuildContext(snapshot=snap, scene=FREE))
    return draft.context


def test_field_frame_context_carries_shops_only_when_a_clerk_sells_here():
    assert "shops" not in _frame_context(_view(()))

    context = _frame_context(_view(((3, (_offer(18, "Full Restore", 3000),)),)))
    assert context["shops"] == [{"option": "talk:3", "sells": ["Full Restore"]}]
