"""An evolution stone works at the end of a long scene; giving up early is a false FAILED."""

from types import SimpleNamespace as NS

import pytest

from pokegent.actions._exec.models import WaitUntil
from pokegent.actions.field.macros import FieldMacros
from pokegent.games.gen3 import mechanics_ids as ids

EVOLUTION_SCENE_FRAMES = 1500  # what the game needs, roughly, from the stone to the new species


def _until(item_id, monkeypatch):
    """The wait for the item's effect, with every menu step before it already done."""
    macros = object.__new__(FieldMacros)
    snapshot = NS(
        party=(NS(slot=0, species=35, hp=10, status=0),), ui=None,
        bag=(NS(pocket="items", items=(NS(item_id=item_id, quantity=1),)),),
    )
    obs = NS(snapshot=snapshot, scene=NS(scene_id="party.list"))

    def arrived(*_args, **_kwargs):
        return obs
        yield

    for name in ("_select_start", "_select_bag_item", "_select_party_slot"):
        monkeypatch.setattr(FieldMacros, name, arrived)
    monkeypatch.setattr(FieldMacros, "_s_menu", lambda *_: NS(cursor_pos=0, min_cursor_pos=0))
    steps = macros._use_party_item(NS(args={"item_id": item_id, "party_slot": 0},
                                      snapshot=snapshot))
    step = next(steps)
    while not (isinstance(step, WaitUntil) and "did not commit" in step.failure_reason):
        step = steps.send(obs)
    return step


@pytest.mark.parametrize("item_id, covers_scene", [
    (ids.ITEM_MOON_STONE, True), (ids.ITEM_POTION, False),
])
def test_only_an_evolution_waits_for_its_whole_scene(item_id, covers_scene, monkeypatch):
    wait = _until(item_id, monkeypatch)
    assert (wait.max_frames >= EVOLUTION_SCENE_FRAMES) is covers_scene
