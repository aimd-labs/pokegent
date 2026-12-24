"""Choosing to surf is the answer to "Would you like to SURF?": nobody is asked twice."""

from types import SimpleNamespace

import pytest

from pokegent.actions._exec.models import Tap
from pokegent.actions.field.surf import macros
from pokegent.actions.field.targets import Target

LAKE = Target("surf:1:1", "surf", "talk", "Surf across the water", (), info={"x": 1, "y": 1})


def seen(scene, cursor=0, surfing=False):
    menu = SimpleNamespace(consistent=True, cursor_pos=cursor, min_cursor_pos=0)
    ui = SimpleNamespace(valid=True, menu=SimpleNamespace(menu=menu))
    return SimpleNamespace(scene=SimpleNamespace(scene_id=scene),
                           snapshot=SimpleNamespace(ui=ui, map=surfing))


@pytest.fixture(autouse=True)
def water(monkeypatch):
    monkeypatch.setattr(macros, "surfing_on_water", lambda on_water: on_water)


def test_the_question_is_answered_and_the_ride_awaited():
    walk = SimpleNamespace(obs=seen("dialog.yes_no", cursor=1), phase="interact")
    steps = macros.SurfMacros()._complete_obstacle(walk, LAKE)
    pressed, step = [], next(steps)
    for after in ("dialog.yes_no", "dialog.printing", "dialog.end", "field.scripted_movement"):
        pressed += [step.buttons] if isinstance(step, Tap) else []
        step = steps.send(seen(after))
    with pytest.raises(StopIteration) as done:
        steps.send(seen("field.free", surfing=True))
    assert done.value.value is True
    assert [str(b).lower().strip("(',)") for b in pressed] == ["up", "a", "a"]


def test_standing_at_the_shore_is_not_surfing():
    assert not macros.SurfMacros._obstacle_complete(seen("field.free"), LAKE)
    assert not macros.SurfMacros._obstacle_complete(seen("dialog.end", surfing=True), LAKE)
