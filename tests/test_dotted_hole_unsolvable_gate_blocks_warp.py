"""Regression: a goal-serving cross-map step-warp whose boulder gate the solver calls
``unsolvable`` must not stay a clean LEGAL warp (live-0675/0676, 2026-12-09, Dotted Hole).

Ruin Valley (3,61) -> Dotted Hole 1F (3,67): the Dotted Hole entrance step-warp is offered LEGAL
purely from approach-tile reachability (``_step_warp_approaches``), while the boulder solver
reports ``boulder_plan:...:warp:0`` as ``unsolvable`` on every frame.  The child loops between a
warp that provably cannot fire (E_POSTCONDITION_NOT_MET / map_unchanged, 2600+ frames) and
verifier-rejected Strength pushes.  When the objective is cross-map and the warp serves it, the
warp must be demoted out of the legal set (the same gate the ``cut_door`` blocker applies) so the
decider stops selecting it and moves toward the Strength clearing instead.

The test uses the synthetic map identity (91,7) -> (91,8) baked into ``_armed_snapshot`` (the
Dotted Hole region is modeled as an invented boulder map in that fixture); the objective is a
resolved cross-map ``reach`` exactly as live constructs one.
"""
from types import SimpleNamespace

from test_summit_strength_boulder import _armed_snapshot

import pokegent.actions.field.boulder_options as bo
from pokegent.actions.field.boulder_options import boulder_options
from pokegent.actions.field.boulders import Goal, NoPlan
from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.options.models import Legality, Option

# _armed_snapshot's map identity is InventedBoulder2F (91, 7); the cross-map objective is 91 -> 8.
_HERE = (91, 7)
_DEST = (91, 8)
_WARP_ID = f"warp:{_HERE[0]}:{_HERE[1]}:0"


def _warp_option():
    return Option(
        id=_WARP_ID,
        label="Go through the cave entrance to Dotted Hole 1F",
        description="invented",
        legality=Legality.LEGAL,
        facts={
            "target": {
                "kind": "warp",
                "map": list(_HERE),
                "index": 0,
                "dest": tuple(_DEST),
                "dest_name": "SixIsland_DottedHole_1F",
            },
            "destination": "Dotted Hole 1F",
        },
        executor_ref="field.warp",
        executor_args={"index": 0},
    )


def _objective(to) -> ResolvedObjective:
    """A resolved cross-map ``reach`` objective, the shape live passes to ``boulder_options``.

    Uses the resolved ``(group, number)`` directly (no ROM index lookup), so the synthetic
    invented map keys work and the modern objective plumbing (``serves_goal`` /
    ``_objective_target_gn``) reads the target map the same way live does.
    """
    return ResolvedObjective(
        objective=Objective(
            objective_id="reach_dotted_hole", revision=1, kind="reach",
            target=Target(),
        ),
        target=ResolvedTarget(group=to[0], number=to[1], map_name="invented"),
        probes=(),
    )


def _stationary_boulder():
    class _B:  # a stationary (not displaced) pushable boulder so the plan loop is reached
        local_id = 1
        xy = (4, 10)
        template_xy = (4, 10)
        elevation = 3
        spawned = True
        hidden = False
        hide_flag = None
        reveal_flag = None

        @property
        def displaced(self):
            return self.xy != self.template_xy

    return _B()


def _plans(*, unsolvable=True):
    reason = "unsolvable" if unsolvable else "bound"
    results = {Goal("warp", (0,)): NoPlan(goal=Goal("warp", (0,)), reason=reason)}
    return SimpleNamespace(
        plans=lambda st, w, e: results,
        world=lambda st: object(),
    )


def _build(monkeypatch, *, objective, unsolvable=True):
    monkeypatch.setattr(bo, "boulders", lambda st: (_stationary_boulder(),))
    snap = _armed_snapshot()
    state = snap.map
    warp = _warp_option()
    options = [warp]
    boulder_options(
        _plans(unsolvable=unsolvable), snapshot=snap, state=state, options=options,
        objective=objective, graph=None,
    )
    return options[0]


def test_unsolvable_gated_goal_serving_warp_is_not_legal(monkeypatch):
    """RED before the fix: the goal-serving warp stays LEGAL/chooseable while its boulder gate
    is unsolvable, so the child churns on a warp that provably cannot fire."""
    warp = _build(monkeypatch, objective=_objective(_DEST))

    assert not warp.chooseable, (
        f"a goal-serving warp behind an unsolvable boulder gate must not be chooseable: {warp.id}"
    )
    assert warp.legality in (Legality.UNAVAILABLE, Legality.UNSUPPORTED), warp.legality
    assert warp.facts.get("reason") == "boulder_gate_unsolvable", warp.facts.get("reason")


def test_unrelated_or_same_map_objective_leaves_warp_legal(monkeypatch):
    """Control: no cross-map goal-serving target means no demotion (small blast radius)."""
    warp = _build(monkeypatch, objective=_objective(_HERE))  # same map as the current header
    assert warp.chooseable is True
    assert warp.legality is Legality.LEGAL
    assert warp.facts.get("reason") != "boulder_gate_unsolvable"
