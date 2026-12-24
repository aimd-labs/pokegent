"""Something to read on a tile one could walk on: a door opened with a card key keeps its script."""

from types import SimpleNamespace

import pytest
from test_field_targets_hidden_flags import _state

import pokegent.actions.field.macros as M
from pokegent.actions._exec.models import Tap
from pokegent.actions.field import targets as T


@pytest.mark.parametrize(("kind", "on_foot", "turns"), [
    ("sign", True, True),
    ("sign", False, False),  # a bike rolls off at the first tap
    ("npc", True, False),  # whoever stood there has gone
])  # fmt: skip
def test_the_player_turns_to_it_with_a_short_tap(monkeypatch, kind, on_foot, turns):
    state = _state(())
    player = state.player.model_copy(update={"biking": not on_foot})
    state = state.model_copy(update={"player": player})
    monkeypatch.setattr(M, "predict_step", lambda *_: SimpleNamespace(outcome="move"))
    macros = object.__new__(M.FieldMacros)
    monkeypatch.setattr(macros, "_interaction_still_valid", lambda *_a, **_k: True)
    here = T.Approach((player.avatar_x, player.avatar_y), "E")
    target = T.Target("sign:3", kind, "talk", "Read the sign", (here,), at=(3, 2))
    plan = T.Plan(target, (), here, 0, "E")
    walk = SimpleNamespace(state=state)
    follow = macros._follow(walk, plan, target, (0, 0))
    if not turns:
        with pytest.raises(StopIteration) as ended:
            next(follow)
        assert ended.value.value == "replan"
        return
    step = next(follow)
    assert isinstance(step, Tap) and step.buttons in ("right", ("right",))
    assert step.hold_frames == M.TURN_HOLD < M.STEP_HOLD
