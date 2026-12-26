"""RED (closed #945): a bare family name trains on the floor the player stands on.

``train {map: "Victory Road"}`` from Victory Road 2F statically resolved to Victory
Road 1F (the first index hit) no matter the floor, so the route aimed at the
unreachable sibling and the run on the standing floor never "served" the goal.
The wrong rule is the stateless first-match resolution; the fix prefers the
standing floor whenever the bare name's words are a proper prefix of the standing
map's own readable name ("Victory Road" is a prefix of "Victory Road 2F", while
"Route 1" is not a prefix of "Route 10").
"""

from types import SimpleNamespace

from test_open_training_run import runs
from test_wild_match_decision_fallback import _FakeGraph

from pokegent.games.gen3.firered.rom.rom_cache import RomDataError
from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget, prefer_standing_floor
from pokegent.navigation.adapter import NavigationAdapter

VR_1F, VR_2F = (1, 39), (1, 40)


# -- the pure preference rule ----------------------------------------------------------------


def test_bare_name_prefers_the_standing_floor():
    assert prefer_standing_floor("Victory Road", VR_2F, "VictoryRoad_2F") == VR_2F
    assert prefer_standing_floor("Victory Road", VR_1F, "VictoryRoad_1F") == VR_1F


def test_an_explicit_floor_is_not_hijacked():
    # "Victory Road 2F" is not a prefix of "Victory Road 1F" - the player's floor wins
    # only when the bare words match it, never when the objective names a different floor.
    assert prefer_standing_floor("Victory Road 2F", VR_1F, "VictoryRoad_1F") is None
    assert prefer_standing_floor("Victory Road 3F", VR_1F, "VictoryRoad_1F") is None


def test_shared_family_prefixes_stay_apart():
    # Route 1 must not match Route 10.
    assert prefer_standing_floor("Route 1", (1, 58), "Route_10") is None


def test_unrelated_names_do_not_prefer():
    assert prefer_standing_floor("Viridian", VR_2F, "VictoryRoad_2F") is None
    assert prefer_standing_floor("", VR_2F, "VictoryRoad_2F") is None
    assert prefer_standing_floor("Victory Road", None, "VictoryRoad_2F") is None


def test_missing_map_index_fails_open(monkeypatch):
    """Without the local map index the helper must never raise (#950 CI)."""
    from pokegent.games.gen3.firered.maps import map_names

    def boom(*_args, **_kwargs):
        raise RomDataError("no index")

    monkeypatch.setattr(map_names, "map_name", boom)
    assert prefer_standing_floor("Victory Road", VR_2F) is None


# -- the adapter plans to the standing floor ---------------------------------------------------


def test_the_plan_targets_the_standing_floor():
    names = {VR_1F: "VictoryRoad_1F", VR_2F: "VictoryRoad_2F"}
    graph = _FakeGraph((), names=names)
    resolved = ResolvedObjective(
        objective=Objective(
            objective_id="reach_vr",
            revision=1,
            kind="reach",
            target=Target(map="Victory Road"),
        ),
        target=ResolvedTarget(group=1, number=39, map_name="VictoryRoad_1F"),
        probes=(),
    )

    plan = NavigationAdapter(graph).plan(_snapshot_vr_2f(), resolved)

    assert plan is not None
    assert plan.target.map_key == VR_2F
    assert plan.target.x is None and plan.target.y is None


def test_an_explicit_floor_objective_stays_where_it_says():
    names = {VR_1F: "VictoryRoad_1F", VR_2F: "VictoryRoad_2F"}
    graph = _FakeGraph((), names=names)
    resolved = ResolvedObjective(
        objective=Objective(
            objective_id="reach_vr_1f",
            revision=1,
            kind="reach",
            target=Target(map="Victory Road 1F"),
        ),
        target=ResolvedTarget(group=1, number=39, map_name="VictoryRoad_1F"),
        probes=(),
    )

    plan = NavigationAdapter(graph).plan(_snapshot_vr_2f(), resolved)

    assert plan is not None
    assert plan.target.map_key == VR_1F


# -- the open frame offers the run on the standing floor ----------------------------------------


def _frame_on_vr_2f(target: ResolvedTarget, raw_map: str):
    """The open-frame harness standing on Victory Road 2F, with the raw map kept."""
    from test_no_objective_local_movement import _context

    from pokegent.actions.field.builder import FieldBuilder

    state = _room_as_vr_2f()
    goal = ResolvedObjective(
        Objective(
            objective_id="goal", revision=1, kind="train",
            target=Target(map=raw_map, level=60),
        ),
        target,
        (),
    )
    builder = FieldBuilder(
        field_menu=False, open_field=True, objectives=lambda _goal: goal,
        navigation=SimpleNamespace(graph=None, guide=None),
    )
    builder.route.plan = lambda *_args: None
    draft = builder.build(_context(state, goal_id="goal"))
    route = draft.context.get("route") or {}
    options = {option.id: option for option in draft.options}
    return options, route, goal


def _room_as_vr_2f():
    """cave() from test_open_training_run with the identity of Victory Road 2F."""
    from test_open_training_run import cave

    from pokegent.games.gen3.firered.maps.map_schema import MapIdentity

    state = cave()
    identity = MapIdentity(
        group=1, number=40, name="VictoryRoad_2F", layout_id=1, region_section_id=0,
        map_type=0, map_type_name="indoor", weather=0, cave=1, floor_num=2, battle_type=0,
        music=0, biking_allowed=False, allow_escaping=False, allow_running=True,
        identity_verified=True,
    )
    return state.model_copy(update={"identity": identity})


def test_bare_family_name_offers_the_run_on_the_standing_floor():
    options, route, goal = _frame_on_vr_2f(
        ResolvedTarget(group=1, number=39, map_name="VictoryRoad_1F"), "Victory Road",
    )
    [run] = runs(options)
    assert route["option"] == run


def test_explicit_other_floor_gets_no_run_here():
    options, route, _ = _frame_on_vr_2f(
        ResolvedTarget(group=1, number=39, map_name="VictoryRoad_1F"), "Victory Road 1F",
    )
    assert runs(options) == [] and "option" not in route


def _snapshot_vr_2f():
    state = SimpleNamespace(
        identity=SimpleNamespace(group=1, number=40, name="VictoryRoad_2F"),
        player=SimpleNamespace(
            avatar_x=10, avatar_y=10, facing="N", surfing=False, biking=False, badges=()
        ),
        objects=(),
        strength_active=False,
    )
    return SimpleNamespace(
        map=state,
        player=state.player,
        party=(),
        bag=(),
        flags=SimpleNamespace(set_ids=()),
        vars=SimpleNamespace(nonzero=()),
        ui=None,
        dynamic_warp=None,
        usable=True,
    )
