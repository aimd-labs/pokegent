"""Regression (live-0675/0676, 2026-12-09, Dotted Hole) + PR #650 reviewer P1 integration.

Ruin Valley (3,61) -> Dotted Hole 1F (3,67): ``warp:3:61:0`` is offered LEGAL purely from
approach-tile reachability, while the boulder solver reports ``boulder_plan:...:warp:0`` as
``unsolvable`` on every frame.  The child loops between a warp that cannot fire
(E_POSTCONDITION_NOT_MET / map_unchanged, 2600+ frames) and verifier-rejected Strength pushes.

Root cause: the demote gate (#650) was not firing on the live build, so a *goal-serving cross-map
warp behind a proven-unsolvable boulder gate* stayed LEGAL.  P1 asks that the demote only fire on
a gate that is PROVEN to be a boulder puzzle -- never on a bare ``NoPlan(unsolvable)`` that could
mask an open step-warp, an unrelated boulder, or a Cut-only door, and never on ``bound`` (unknown).
These tests exercise ``boulder_options`` end-to-end through the real ``_exit_goals`` producer with
a controllable solver/world, and assert the final `chooseable` set.
"""
from types import SimpleNamespace

from test_summit_strength_boulder import _armed_snapshot

import pokegent.actions.field.boulder_options as bo
from pokegent.actions.field.boulder_options import boulder_options
from pokegent.actions.field.boulders import Goal, NoPlan
from pokegent.options.models import Legality, Option

_WARP_ID = "warp:91:7:0"
_DEST = [91, 8]


def _warp_option(x=5, y=10):
    return Option(
        id=_WARP_ID,
        label="Go through the cave entrance to Dotted Hole 1F",
        description="invented",
        legality=Legality.LEGAL,
        facts={
            "target": {
                "kind": "warp",
                "map": (91, 7),
                "index": 0,
                "x": x,  # the step-warp door tile, resolved by the navigation graph
                "y": y,
                "dest": tuple(_DEST),
                "dest_name": "SixIsland_DottedHole_1F",
            },
            "destination": "Dotted Hole 1F",
        },
        executor_ref="field.warp",
        executor_args={"index": 0},
    )


def _objective(map_key):
    return SimpleNamespace(target=SimpleNamespace(map_key=map_key))


class _Boulder:
    """A pushable boulder whose tile/approach the test controls."""

    def __init__(self, xy, elevation=3):
        self.local_id = 1
        self.xy = tuple(xy)
        self.template_xy = tuple(xy)
        self.elevation = elevation
        self.spawned = True
        self.hidden = False
        self.hide_flag = None
        self.reveal_flag = None

    @property
    def displaced(self):
        return self.xy != self.template_xy


class _FakeWorld:
    """Minimal BoulderWorld surface: the walkable region the player can reach without pushing.

    ``reached`` is the set of tiles the player may walk to.  A tile outside ``reached`` with a
    boulder immediately beyond the region boundary is the *frontier* the demote relies on to prove
    the gate is a boulder puzzle (vs. a Cut door or an unrelated boulder).
    """

    def __init__(self, reached):
        self._reached = set(reached)

    def initial(self):
        return ((), 0)

    def start_node(self):
        return (0, 0, 0)

    def region(self, mask, positions, start):
        return SimpleNamespace(dist={(x, y, 0): 0 for (x, y) in self._reached})


def _plans(results, world):
    return SimpleNamespace(plans=lambda st, w, e: results, world=lambda st: world)


def _run(monkeypatch, *, boulders, world, results, objective_map_key=(91, 8)):
    monkeypatch.setattr(bo, "boulders", lambda st: boulders)
    # The diagnostic's objective-relation helper needs a real MapGraph; under test the demote uses
    # the graph-independent _warp_serves_cross_map_goal, so stub the route relation to True.
    monkeypatch.setattr(bo, "_serves", lambda *a, **k: True)
    snap = _armed_snapshot()
    state = snap.map
    options = [_warp_option()]
    boulder_options(
        _plans(results, world), snapshot=snap, state=state, options=options,
        objective=_objective(objective_map_key), graph=None,
    )
    return options[0]


# --- Physically blocked gate: P1's "proven-unavailable" case -----------------
# Door (5,10) is NOT walkable; a boulder sits at (4,10), adjacent to the reachable region and
# toward the door from the player.  Real solver verdict: NoPlan("unsolvable").  The goal-serving
# warp must be demoted out of the legal set (typed, non-contradictory diagnosis).
def test_physically_blocked_boulder_gate_demotes_goal_warp(monkeypatch):
    warp = _run(
        monkeypatch,
        boulders=[_Boulder((4, 10))],
        world=_FakeWorld(reached={(1, 10), (2, 10), (3, 10)}),
        results={Goal("warp", (0,)): NoPlan(goal=Goal("warp", (0,)), reason="unsolvable")},
    )

    assert warp.legality in (Legality.UNAVAILABLE, Legality.UNSUPPORTED), warp.legality
    assert not warp.chooseable
    assert warp.facts.get("reason") == "boulder_gate_unsolvable", warp.facts
    assert warp.facts.get("gate") == "proven_boulder", warp.facts


# --- Open step-warp with an unrelated boulder --------------------------------
# The door (5,10) is already walkable (open); the boulder at (4,10) is unrelated to it.  A bare
# NoPlan from the solver must NOT override this independently-verified legal exit: the warp stays
# legal even though the solver reports "unsolvable" for its goal (this is the exact P1 override
# the demote must not perform).
def test_open_step_warp_with_unrelated_boulder_stays_legal(monkeypatch):
    warp = _run(
        monkeypatch,
        boulders=[_Boulder((4, 10))],
        world=_FakeWorld(reached={(4, 10), (5, 10), (6, 10)}),  # door is reachable
        results={Goal("warp", (0,)): NoPlan(goal=Goal("warp", (0,)), reason="unsolvable")},
    )

    assert warp.chooseable is True
    assert warp.legality is Legality.LEGAL
    assert warp.facts.get("reason") != "boulder_gate_unsolvable"


# --- Cut-only gate (blocker, no boulder on the door frontier) ----------------
# The door (5,10) is blocked but no movable boulder hugs its approach; the gate is a Cut door or
# similar, not a boulder puzzle.  The warp must stay legal (the Cut handler owns that gate).
def test_cut_only_gate_without_boulder_frontier_stays_legal(monkeypatch):
    warp = _run(
        monkeypatch,
        boulders=[_Boulder((10, 10))],  # far from the door: disambiguator says NOT a boulder gate
        world=_FakeWorld(reached={(1, 10), (2, 10), (3, 10)}),  # door (5,10) blocked
        results={Goal("warp", (0,)): NoPlan(goal=Goal("warp", (0,)), reason="unsolvable")},
    )

    assert warp.chooseable is True
    assert warp.legality is Legality.LEGAL
    assert warp.facts.get("reason") != "boulder_gate_unsolvable"


# --- Bound / unknown ----------------------------------------------------------
# NoPlan("bound") is *unknown* (the search was bounded), not a proven-unavailable gate.  It must
# never demote the warp; the plan is surfaced only as a typed diagnostic why a boulder_plan option
# is unavailable.
def test_bound_is_unknown_and_never_demotes_warp(monkeypatch):
    warp = _run(
        monkeypatch,
        boulders=[_Boulder((4, 10))],
        world=_FakeWorld(reached={(1, 10), (2, 10), (3, 10)}),
        results={Goal("warp", (0,)): NoPlan(goal=Goal("warp", (0,)), reason="bound")},
    )

    assert warp.chooseable is True
    assert warp.legality is Legality.LEGAL
    assert warp.facts.get("reason") != "boulder_gate_unsolvable"


# --- Rearm after a verified state change --------------------------------------
# The demote is frame-local: once the solver can produce a Plan for the same goal (boulders moved /
# gate cleared), the warp is legal again.  Driving a second frame with a solvable result must not
# leave a stale demote.
def test_rearms_after_state_change_makes_gate_solvable(monkeypatch):
    away = _WARP_ID
    blocked = {Goal("warp", (0,)): NoPlan(goal=Goal("warp", (0,)), reason="unsolvable")}
    cleared = {}  # solver now sees every exit done/reachable: the gate is no longer blocked

    # frame 1: proven-unsolvable gate -> demoted
    warp1 = _run(
        monkeypatch, boulders=[_Boulder((4, 10))],
        world=_FakeWorld(reached={(1, 10), (2, 10), (3, 10)}), results=blocked,
    )
    assert not warp1.chooseable and warp1.id == away
    assert warp1.facts.get("reason") == "boulder_gate_unsolvable"

    # frame 2: same goal now has a Plan (state changed) -> no stale demotion, warp legal again
    warp2 = _run(
        monkeypatch, boulders=[_Boulder((4, 10))],
        world=_FakeWorld(reached={(1, 10), (2, 10), (3, 10)}), results=cleared,
    )
    assert warp2.chooseable is True
    assert warp2.legality is Legality.LEGAL
    assert warp2.facts.get("reason") != "boulder_gate_unsolvable"
    assert warp2.id == away
