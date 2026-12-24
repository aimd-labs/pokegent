"""Warp pads which lead to another corner of the same map (Saffron's gym)."""

from types import SimpleNamespace

import pytest

from pokegent.actions._exec.models import Terminal
from pokegent.actions.field import macros as M
from pokegent.actions.field.attempts import AttemptLedger

HERE = (14, 3)


def _at(x, y):
    return SimpleNamespace(
        identity=SimpleNamespace(group=HERE[0], number=HERE[1]),
        warps=(SimpleNamespace(x=2, y=2), SimpleNamespace(x=20, y=9)),
        player=SimpleNamespace(avatar_x=x, avatar_y=y))  # fmt: skip


def _walked(monkeypatch, *, ends_at, dest=HERE):
    """Step on pad 0, which leads to pad 1, and come out at ``ends_at``: how the walk ends."""
    target = SimpleNamespace(kind="warp", final="step", at=(2, 2),
                             info={"warp": 0, "dest": dest, "dest_warp": 1})  # fmt: skip
    plans = iter([object()])  # there is no way back from where the pad leads
    monkeypatch.setattr(M.T, "plan_target", lambda *_a, **_k: next(plans, None))
    monkeypatch.setattr(M.T, "unreachable_reason", lambda *_a: "no_path")
    monkeypatch.setattr(M.N, "Navigator", lambda *_a: SimpleNamespace(search=lambda **_k: None))
    monkeypatch.setattr(M, "capability_signature", lambda _snap: "can")
    macros = M.FieldMacros(AttemptLedger())
    monkeypatch.setattr(macros, "_bind_planned_approach", lambda _ctx, found: (found, None))

    def follow(walk, *_a, **_k):
        walk.state, walk.steps = _at(*ends_at), 1
        return "replan"
        yield

    monkeypatch.setattr(macros, "_follow", follow)
    ctx = SimpleNamespace(
        snapshot=SimpleNamespace(map=_at(2, 3)), scene=None, args={}, frame=None,
        option=SimpleNamespace(id="warp:14:3:0", facts={}))  # fmt: skip
    return [step.reason for step in macros._run(ctx, lambda *_: target, expect_map=dest)
            if isinstance(step, Terminal)]  # fmt: skip


def test_coming_out_of_the_other_pad_is_the_end_of_the_walk(monkeypatch):
    assert _walked(monkeypatch, ends_at=(20, 9)) == []


@pytest.mark.parametrize(("ends_at", "dest"), [((5, 5), HERE), ((20, 9), (14, 4))])
def test_being_somewhere_else_is_not(monkeypatch, ends_at, dest):
    assert _walked(monkeypatch, ends_at=ends_at, dest=dest) == ["unreachable:no_path"]
