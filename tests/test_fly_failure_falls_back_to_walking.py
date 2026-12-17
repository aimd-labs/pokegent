"""A repeatedly failing Fly must not monopolize the route off the current map.

Issue #586: from Cinnabar Island every ``fly:*`` choice failed and the planner kept
selecting Fly because its map-transition shortcut is cheaper than the walk/Surf
corridor.  Once the bounded recent-failure window proves the Fly executor stuck, the
frame must plan *without* Fly (the option builder already suppresses the failed offers),
so the on-foot corridor is searched instead of dead-ending on a broken executor.

Synthetic map/party data only; no ROM and no local game data.
"""

import pytest
from test_field_fly_offering import OTHER, TARGET, _outdoor_state, _snapshot

from pokegent.actions.field import fly
from pokegent.actions.field.builder import FieldBuilder
from pokegent.goals.models import Objective
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.adapter import NavigationLookup
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult


@pytest.fixture
def destinations(monkeypatch):
    from test_field_fly_offering import CURRENT

    rows = (CURRENT, TARGET, OTHER)
    monkeypatch.setattr(fly, "DESTINATIONS", rows)
    monkeypatch.setattr(fly, "DESTINATIONS_BY_NAME", {row.name: row for row in rows})
    monkeypatch.setattr(fly, "DESTINATIONS_BY_KEY", {row.map_key: row for row in rows})
    return rows


def _fly_failures(count, **overrides):
    return tuple(
        {
            "option_id": "fly:DemoExit",
            "scene_id": "field.free",
            "error_code": "E_EXECUTOR_FAILED",
            "failure_reason": "party menu is not active",
            **overrides,
        }
        for _ in range(count)
    )


def _context(snap, *, recent_failed=(), goal_id=None):
    return BuildContext(
        snapshot=snap,
        scene=SceneResult(scene_id="field.free", confidence=1, detector="invented"),
        recent_failed=recent_failed,
        goal_id=goal_id,
    )


class _CaptureNavigation:
    """Record the resolved objective the builder hands to the planner."""

    def __init__(self):
        self.resolved = None

    def plan_result(self, snapshot, resolved, *, objective_budget=None):
        self.resolved = resolved
        return NavigationLookup(None)

    def annotate(self, options, snapshot, resolved, *, plan=None):
        return tuple(options), plan


def test_repeated_fly_failure_plans_the_objective_without_fly(destinations):
    objective = Objective(
        objective_id="leave_cinnabar",
        revision=1,
        kind="reach",
        target={"map": "DemoExit"},
    )
    resolved = ResolvedObjective(
        objective, ResolvedTarget(group=TARGET.map_key[0], number=TARGET.map_key[1]), ()
    )
    navigation = _CaptureNavigation()
    builder = FieldBuilder(
        field_menu=False, objectives=lambda _goal_id: resolved, navigation=navigation
    )

    builder.build(
        _context(
            _snapshot(_outdoor_state()),
            recent_failed=_fly_failures(3),
            goal_id=objective.objective_id,
        )
    )

    assert navigation.resolved is not None
    assert "fly" in navigation.resolved.objective.forbid


def test_repeated_fly_failure_suppresses_general_fly_offers(destinations):
    draft = FieldBuilder(field_menu=False).build(
        _context(_snapshot(_outdoor_state()), recent_failed=_fly_failures(3))
    )

    assert not [option for option in draft.options if option.id.startswith("fly:")]


def test_one_fly_failure_still_offers_fly(destinations):
    draft = FieldBuilder(field_menu=False).build(
        _context(_snapshot(_outdoor_state()), recent_failed=_fly_failures(1))
    )

    assert [option.id for option in draft.options if option.id.startswith("fly:")] == [
        "fly:DemoExit",
        "fly:DemoLake",
    ]


def test_interrupted_fly_handoff_does_not_disable_fly(destinations):
    """A battle/dialog handoff is resumable progress, not evidence Fly is broken."""
    draft = FieldBuilder(field_menu=False).build(
        _context(
            _snapshot(_outdoor_state()),
            recent_failed=_fly_failures(
                3, status="interrupted", error_code="E_INTERRUPTED_SCENE"
            ),
        )
    )

    assert [option.id for option in draft.options if option.id.startswith("fly:")] == [
        "fly:DemoExit",
        "fly:DemoLake",
    ]
