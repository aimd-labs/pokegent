"""On the way to Mr. Fuji a grunt spoke to the player, and that counted as the talk with him."""

from types import SimpleNamespace

import pytest

from pokegent.actions.field.verify import interaction_started

FUJI, GRUNT = 1, 2


def _ctx(scene, *, player, facing="N", kind="npc", role="npc"):
    people = {
        FUJI: SimpleNamespace(local_id=FUJI, x=5, y=2, role=role, live=None, hidden_flag_set=False),
        GRUNT: SimpleNamespace(local_id=GRUNT, x=6, y=3, role="trainer", live=None,
                               hidden_flag_set=False),
    }
    state = SimpleNamespace(
        identity=SimpleNamespace(group=0, number=0), objects=tuple(people.values()),
        object_by_local_id=people.get, collision=lambda *_spot: False,
        player=SimpleNamespace(x=player[0], y=player[1], avatar_x=player[0], avatar_y=player[1],
                               facing=facing))
    ui = SimpleNamespace(valid=True, script=SimpleNamespace(running=True, controls_locked=True))
    return SimpleNamespace(
        scene=SimpleNamespace(scene_id=scene), after=SimpleNamespace(map=state, ui=ui),
        option=SimpleNamespace(facts={"target": {"kind": kind, "local_id": FUJI}}))


@pytest.mark.parametrize(("scene", "where", "counts"), [
    ("dialog.printing", {"player": (5, 3)}, True),
    ("dialog.printing", {"player": (5, 4)}, True),  # across a counter
    ("dialog.printing", {"player": (5, 9)}, False),  # stopped on the way
    ("battle.entering", {"player": (5, 9)}, False),  # a wild Pokemon
    ("dialog.printing", {"player": (5, 3), "facing": "E"}, False),  # beside him, to the grunt
    ("field.trainer_vision", {"player": (5, 4)}, False),
    ("field.trainer_vision", {"player": (5, 7), "role": "trainer"}, True),  # he comes over himself
    ("dialog.printing", {"player": (5, 9), "kind": "sign"}, True),
])
def test_only_the_talk_with_that_person_counts(scene, where, counts):
    assert interaction_started(_ctx(scene, **where)) is counts
