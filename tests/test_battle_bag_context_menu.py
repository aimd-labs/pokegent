"""A bag frame with the item context menu open must offer USE, not only "Close the bag".

Live trace (runs/live-0778, seq 15586/15608): after a throw the served frame is
``battle.bag`` phase ``context`` (conf 0.94, cursor on USE), and the builder offered exactly one
option, ``back`` ("Close the bag").  The only input the model could take was the one that cancels
the item it had just picked, which cost 18.5 s of wall clock in a live battle.
"""

from types import SimpleNamespace as NS

from pokegent.actions.battle.builder import BattleBuilder


def _view():
    return NS(
        kind="wild",
        is_trainer=False,
        bag={4: 2},
        bag_pocket={4: "poke_balls"},
        opponent=NS(name="Seaking", level=28, hp_percent=100, status=()),
        block=NS(active=True, turn=3, lookups=NS(items={})),
        party=(),
        tables=None,
    )


def _frame(monkeypatch, phase):
    builder = BattleBuilder()
    monkeypatch.setattr(builder, "_context", lambda *a, **kw: {})
    monkeypatch.setattr(builder, "_fp", lambda *a, **kw: "synthetic")
    ctx = NS(snapshot=NS(), scene=NS(scene_id="battle.bag"))
    return builder._bag(ctx, _view(), phase)


def test_the_item_context_menu_offers_use(monkeypatch):
    draft = _frame(monkeypatch, "context")
    ids = [option.id for option in draft.options]
    assert "bag:use" in ids, f"the USE entry is missing from the context menu: {ids}"


def test_the_use_entry_presses_a_and_is_choosable(monkeypatch):
    draft = _frame(monkeypatch, "context")
    use, = [option for option in draft.options if option.id == "bag:use"]
    assert use.chooseable
    assert use.executor_ref == "battle.bag_use"


def test_list_and_settling_frames_still_only_close(monkeypatch):
    for phase in ("list", "settling"):
        ids = [option.id for option in _frame(monkeypatch, phase).options]
        assert ids == ["back"], f"{phase}: {ids}"
