"""Fly exposure from a ready outdoor scene without a planner-selected Fly edge."""

import logging
from types import SimpleNamespace

import pytest
from test_field_targets_hidden_flags import _state
from test_planner_fossil_step import _FakeGraph
from test_probe_primitives import snapshot

from pokegent.actions.field import fly
from pokegent.actions.field.builder import FieldBuilder
from pokegent.games.gen3.firered.reader.schemas import FlagSet
from pokegent.games.gen3.firered.rom.rom_cache import RomDataError
from pokegent.goals.models import Objective
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.adapter import NavigationAdapter, NavigationLookup
from pokegent.navigation.graph import NavigationGraph
from pokegent.navigation.models import (
    CapabilityState,
    NavigationEdge,
    NavigationNode,
    NavigationPlan,
    NavigationTarget,
)
from pokegent.options.models import Legality
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult

CURRENT = fly.FlyDestination(
    mapsec=0,
    name="DemoMap",
    map_key=(0, 0),
    landing=(2, 2),
    visited_flag=19,
    cell=(0, 0),
)
TARGET = fly.FlyDestination(
    mapsec=1,
    name="DemoExit",
    map_key=(0, 1),
    landing=(1, 1),
    visited_flag=20,
    cell=(1, 1),
)
OTHER = fly.FlyDestination(
    mapsec=2,
    name="DemoLake",
    map_key=(0, 2),
    landing=(3, 3),
    visited_flag=21,
    cell=(2, 2),
)


@pytest.fixture
def destinations(monkeypatch):
    rows = (CURRENT, TARGET, OTHER)
    monkeypatch.setattr(fly, "DESTINATIONS", rows)
    monkeypatch.setattr(fly, "DESTINATIONS_BY_NAME", {row.name: row for row in rows})
    monkeypatch.setattr(fly, "DESTINATIONS_BY_KEY", {row.map_key: row for row in rows})
    return rows


def _outdoor_state():
    state = _state(())
    identity = state.identity.model_copy(update={"map_type": 1, "map_type_name": "town"})
    return state.model_copy(update={"identity": identity})


def _snapshot(state, *, badges=(fly.THUNDER_BADGE,), moves=(fly.FLY_MOVE_ID,), flags=(19, 20, 21)):
    base = snapshot()
    player = base.player.model_copy(update={"badges": badges})
    party = tuple(
        SimpleNamespace(
            slot=index,
            species=index + 1,
            moves=tuple(SimpleNamespace(move_id=move) for move in moves),
        )
        for index, _ in enumerate(moves)
    )
    return base.model_copy(
        update={
            "map": state,
            "player": player,
            "party": party,
            "flags": FlagSet(set_ids=tuple(sorted(flags))),
        }
    )


def _draft(snap):
    ctx = BuildContext(
        snapshot=snap,
        scene=SceneResult(scene_id="field.free", confidence=1, detector="invented"),
    )
    return FieldBuilder(field_menu=False).build(ctx)


def _goal_draft(snap, plan, resolved, names):
    adapter = NavigationAdapter(_FakeGraph(names=names))
    adapter.plan_result = lambda *_args, **_kwargs: NavigationLookup(plan)
    builder = FieldBuilder(
        field_menu=False,
        objectives=lambda _goal_id: resolved,
        navigation=adapter,
    )
    ctx = BuildContext(
        snapshot=snap,
        scene=SceneResult(scene_id="field.free", confidence=1, detector="invented"),
        goal_id=resolved.objective.objective_id,
    )
    return builder.build(ctx)


def test_ready_outdoor_scene_offers_visited_fly_destinations_without_goal(destinations):
    draft = _draft(_snapshot(_outdoor_state()))
    flies = [option for option in draft.options if option.id.startswith("fly:")]
    assert [option.id for option in flies] == ["fly:DemoExit", "fly:DemoLake"]
    assert all(option.chooseable for option in flies)
    assert all(option.facts["serves_goal"] is False for option in flies)
    assert all(option.facts["visited"] is True for option in flies)


def test_unvisited_destination_is_not_offered_and_reason_is_typed(destinations):
    draft = _draft(_snapshot(_outdoor_state(), flags=(19, 21)))
    assert [option.id for option in draft.options if option.id.startswith("fly:")] == [
        "fly:DemoLake"
    ]
    diagnostic = next(
        option for option in draft.options if option.id == "diag:fly:DemoExit"
    )
    assert diagnostic.legality is Legality.UNAVAILABLE
    assert diagnostic.facts["reason"] == "not_visited"


def test_goal_active_selected_fly_route_keeps_other_visited_and_unvisited(
    destinations, monkeypatch
):
    hidden = fly.FlyDestination(
        mapsec=3,
        name="DemoHidden",
        map_key=(0, 3),
        landing=(1, 1),
        visited_flag=22,
        cell=(3, 3),
    )
    rows = (CURRENT, TARGET, OTHER, hidden)
    monkeypatch.setattr(fly, "DESTINATIONS", rows)
    monkeypatch.setattr(fly, "DESTINATIONS_BY_NAME", {row.name: row for row in rows})
    monkeypatch.setattr(fly, "DESTINATIONS_BY_KEY", {row.map_key: row for row in rows})
    state = _outdoor_state()
    start = NavigationNode(0, 0, 2, 2)
    plan = NavigationPlan(
        start,
        NavigationTarget(0, 1),
        fly.FLY_OVERHEAD,
        (
            NavigationEdge(
                "fly:DemoExit",
                start,
                NavigationNode(0, 1, 1, 1),
                "fly",
                fly.FLY_OVERHEAD,
                executor_target=(("kind", "fly"), ("dest", TARGET.map_key)),
            ),
        ),
    )
    objective = Objective(
        objective_id="reach_demo_exit",
        revision=1,
        kind="reach",
        target={"map": "DemoExit"},
    )
    resolved = ResolvedObjective(objective, ResolvedTarget(group=0, number=1), ())
    draft = _goal_draft(
        _snapshot(state),
        plan,
        resolved,
        {(0, 0): "DemoMap", (0, 1): "DemoExit", (0, 2): "DemoLake", (0, 3): "DemoHidden"},
    )
    flies = [option for option in draft.options if option.id.startswith("fly:")]
    selected = next(option for option in flies if option.id == "fly:DemoExit")
    general = next(option for option in flies if option.id == "fly:DemoLake")
    assert selected.facts["serves_goal"] is True
    assert selected.facts["next_route_step"] is True
    assert general.facts["serves_goal"] is False
    assert not general.facts.get("next_route_step")
    fly_ids = [option.id for option in flies]
    assert fly_ids.index(selected.id) < fly_ids.index(general.id)
    diagnostic = next(
        option for option in draft.options if option.id == "diag:fly:DemoHidden"
    )
    assert diagnostic.facts["reason"] == "not_visited"
    assert "fly:DemoHidden" not in {option.id for option in draft.options if option.chooseable}


def test_goal_active_walking_route_step_keeps_general_fly_off_route(destinations):
    state = _outdoor_state()
    start = NavigationNode(0, 0, 2, 2)
    plan = NavigationPlan(
        start,
        NavigationTarget(0, 0, x=2, y=3),
        1,
        (
            NavigationEdge(
                "walk:2:3",
                start,
                NavigationNode(0, 0, 2, 3),
                "walk",
                1,
                direction="S",
            ),
        ),
    )
    objective = Objective(
        objective_id="reach_demo_tile",
        revision=1,
        kind="reach",
        target={"map": "DemoMap", "x": 2, "y": 3},
    )
    resolved = ResolvedObjective(
        objective, ResolvedTarget(group=0, number=0, x=2, y=3), ()
    )
    draft = _goal_draft(_snapshot(state), plan, resolved, {(0, 0): "DemoMap"})
    walk = next(option for option in draft.options if option.id == "tile:2:3")
    assert walk.facts["serves_goal"] is True
    assert walk.facts["next_route_step"] is True
    flies = [option for option in draft.options if option.id.startswith("fly:")]
    assert [option.id for option in flies] == ["fly:DemoExit", "fly:DemoLake"]
    assert all(option.facts["serves_goal"] is False for option in flies)
    assert all(not option.facts.get("next_route_step") for option in flies)


def test_every_visited_destination_is_offered_and_optional_cap_still_works(
    destinations, monkeypatch
):
    rows = tuple(
        fly.FlyDestination(
            mapsec=index + 1,
            name=f"DemoStop{index}",
            map_key=(0, index + 1),
            landing=(1, 1),
            visited_flag=30 + index,
            cell=(index, index),
        )
        for index in range(5)
    )
    monkeypatch.setattr(fly, "DESTINATIONS", (CURRENT, *rows))
    monkeypatch.setattr(
        fly, "DESTINATIONS_BY_KEY", {CURRENT.map_key: CURRENT, **{row.map_key: row for row in rows}}
    )
    flags = (19, *(30 + index for index in range(len(rows))))
    snaps = [_snapshot(_outdoor_state(), flags=flags) for _ in range(2)]
    for snap in snaps:
        draft = _draft(snap)
        assert [option.id for option in draft.options if option.id.startswith("fly:")] == [
            f"fly:DemoStop{index}" for index in range(len(rows))
        ]
    assert [
        row.name for row in fly.offered_destinations(snaps[0], _outdoor_state(), limit=3)
    ] == [f"DemoStop{index}" for index in range(3)]


def test_missing_badge_or_carrier_never_offers_fly(destinations):
    assert not [
        option.id
        for option in _draft(_snapshot(_outdoor_state(), badges=())).options
        if option.id.startswith("fly:")
    ]
    assert not [
        option.id
        for option in _draft(_snapshot(_outdoor_state(), moves=(1,))).options
        if option.id.startswith("fly:")
    ]


def test_indoor_or_unverified_launch_map_refuses_fly(destinations):
    state = _outdoor_state()
    indoor = state.model_copy(
        update={"identity": state.identity.model_copy(update={"map_type": 0})}
    )
    assert fly.can_launch(indoor) is False
    assert not [
        option.id for option in _draft(_snapshot(indoor)).options if option.id.startswith("fly:")
    ]
    unverified = state.model_copy(
        update={"identity": state.identity.model_copy(update={"identity_verified": False})}
    )
    assert fly.can_launch(unverified) is False
    assert not [
        option.id
        for option in _draft(_snapshot(unverified)).options
        if option.id.startswith("fly:")
    ]


def test_verified_outdoor_route_without_destination_cell_offers_fly(destinations):
    state = _outdoor_state()
    route = state.model_copy(
        update={"identity": state.identity.model_copy(update={"group": 3, "number": 9})}
    )
    assert route.identity.identity_verified and route.identity.map_type in fly.FLY_MAP_TYPES
    assert (3, 9) not in fly.DESTINATIONS_BY_KEY
    assert fly.can_launch(route) is True
    flies = [
        option.id for option in _draft(_snapshot(route)).options if option.id.startswith("fly:")
    ]
    assert flies == ["fly:DemoExit", "fly:DemoLake", "fly:DemoMap"]


def test_resume_fly_map_refuses_unreadable_cursor(destinations):
    from pokegent.actions.field.macros import FieldMacros

    snap = _snapshot(_outdoor_state()).model_copy(
        update={
            "ui": SimpleNamespace(
                valid=True,
                fly_map=SimpleNamespace(input_ready=False, cursor_x=None, cursor_y=None),
            )
        }
    )
    ctx = SimpleNamespace(
        snapshot=snap,
        scene=SceneResult(scene_id="menu.fly_map", confidence=1, detector="invented"),
        args={
            "mapsec": TARGET.mapsec,
            "cell_x": TARGET.cell[0],
            "cell_y": TARGET.cell[1],
            "destination_group": TARGET.map_key[0],
            "destination_number": TARGET.map_key[1],
        },
    )
    with pytest.raises(RuntimeError, match="not RAM-verified"):
        next(FieldMacros().resume_fly_map(ctx))


def _named(monkeypatch, name):
    monkeypatch.setattr(fly.map_names, "map_name", lambda group, number: name)


def test_sevii_map_offers_no_kanto_fly_destination(destinations, monkeypatch):
    # The Fly map of a Sevii map only shows the Sevii islands; the destination table is Kanto.
    for name in ("MtEmber_Exterior", "OneIsland_KindleRoad", "ThreeIsland_BondBridge"):
        _named(monkeypatch, name)
        state = _outdoor_state()
        snap = _snapshot(state)
        assert fly.capability(snap, state)["available"] is False
        assert not fly.can_launch(state)
        assert fly.offered_destinations(snap, state) == ()
        assert not [o.id for o in _draft(snap).options if o.id.startswith("fly:")]


def test_kanto_map_still_offers_fly_destinations(destinations, monkeypatch):
    _named(monkeypatch, "ViridianCity")
    draft = _draft(_snapshot(_outdoor_state()))
    flies = [o.id for o in draft.options if o.id.startswith("fly:")]
    assert flies == ["fly:DemoExit", "fly:DemoLake"]


def test_resume_fly_map_on_sevii_map_offers_no_kanto_destination(destinations, monkeypatch):
    # The Fly map opened on a Sevii map lists only Sevii towns, so the Kanto table is unreachable.
    _named(monkeypatch, "MtEmber_Exterior")
    snap = _snapshot(_outdoor_state()).model_copy(
        update={
            "ui": SimpleNamespace(
                valid=True,
                fly_map=SimpleNamespace(
                    input_ready=True, cursor_x=1, cursor_y=1, region=0
                ),
            )
        }
    )
    ctx = BuildContext(
        snapshot=snap,
        scene=SceneResult(scene_id="menu.fly_map", confidence=1, detector="invented"),
    )
    draft = FieldBuilder(field_menu=False).build(ctx)
    assert not [option.id for option in draft.options if option.id.startswith("fly:")]
    assert [option.id for option in draft.options] == ["cancel"]


def test_navigation_fly_edges_on_sevii_map_are_empty(destinations, monkeypatch):
    state = _outdoor_state()
    node = NavigationNode(0, 0, 1, 1)
    caps = CapabilityState(
        capabilities=frozenset({"fly"}),
        visited_maps=frozenset({TARGET.map_key, OTHER.map_key}),
    )
    graph = NavigationGraph.__new__(NavigationGraph)
    graph.maps = {TARGET.map_key: state, OTHER.map_key: state}

    _named(monkeypatch, "ViridianCity")
    assert [edge.stable_key for edge in graph._fly_edges(node, state, caps)] == [
        "fly:DemoExit",
        "fly:DemoLake",
    ]

    _named(monkeypatch, "MtEmber_Exterior")
    assert graph._fly_edges(node, state, caps) == ()


def test_in_sevii_treats_missing_map_data_as_unknown_and_warns_once(monkeypatch, caplog):
    def missing(group, number):
        raise RomDataError("missing pret_map_groups.json")

    monkeypatch.setattr(fly.map_names, "map_name", missing)
    monkeypatch.setattr(fly, "_MISSING_MAP_NAME_WARNED", False)
    with caplog.at_level(logging.WARNING, logger=fly.__name__):
        assert fly.in_sevii(0, 0) is False
        assert fly.in_sevii(0, 0) is False
    warnings = [
        record for record in caplog.records if "map name" in record.getMessage().lower()
    ]
    assert len(warnings) == 1


def test_in_sevii_propagates_unexpected_lookup_errors(monkeypatch):
    def broken(group, number):
        raise ValueError("unexpected lookup bug")

    monkeypatch.setattr(fly.map_names, "map_name", broken)
    with pytest.raises(ValueError):
        fly.in_sevii(0, 0)
