"""What stood between Route 22 and the Hall of Fame: guards, counters, boulders, conditions."""

from types import SimpleNamespace

import pytest
from test_boulder_exit_push_depth import FLOORS, Y, _state

from pokegent.actions.battle import state as battle
from pokegent.actions.field import open as open_field
from pokegent.actions.field import verify
from pokegent.games.gen3.firered.maps import boulders as B
from pokegent.navigation.models import NavigationEdge, NavigationNode, NavigationTarget
from pokegent.navigation.planner import NavigationPlanner

TOWN = (3, 0)


def _line(triggerable=True, map_key=TOWN):
    """A guard who asks for a badge as soon as somebody steps on 3,3."""
    return NavigationEdge(
        "line", NavigationNode(*map_key, 3, 4), NavigationNode(*map_key, 3, 2), "gate", 2,
        executor_target=(("at", (3, 3)), ("triggerable", triggerable)))  # fmt: skip


def test_whoever_stands_before_a_guards_line_is_told_to_step_on_it():
    assert open_field._stepped_on(_line(), TOWN) == (3, 3)
    assert open_field._stepped_on(_line(triggerable=False), TOWN) is None  # a door, not a line
    assert open_field._stepped_on(_line(map_key=(9, 9)), TOWN) is None  # on another map
    assert open_field._stepped_on(None, TOWN) is None


def test_a_clerk_is_talked_to_across_the_counter():
    counter = {(1, 7)}
    clerk = SimpleNamespace(x=0, y=7)
    shop = SimpleNamespace(object_by_local_id=lambda _who: clerk, warps=(),
                           behavior=lambda x, y: "counter" if (x, y) in counter else "floor")
    graph = SimpleNamespace(maps={TOWN: shop}, provider=SimpleNamespace(
        behavior_info=lambda behavior: SimpleNamespace(kind=behavior)))  # fmt: skip
    planner = NavigationPlanner.__new__(NavigationPlanner)
    planner.graph = graph
    there = planner._matcher(NavigationTarget(*TOWN, local_id=1))
    assert there(NavigationNode(*TOWN, 2, 7)) and there(NavigationNode(*TOWN, 0, 8))
    assert not there(NavigationNode(*TOWN, 1, 7))  # nobody stands on the counter
    assert not there(NavigationNode(*TOWN, 3, 7))


def _hole_world(boulder_x):
    state = _state()
    boulder = state.objects[0]
    live = boulder.live.model_copy(update={"x": boulder_x, "prev_x": boulder_x})
    state = state.model_copy(update={"objects": (
        boulder.model_copy(update={"x": boulder_x, "live": live}),)})  # fmt: skip
    world = B.BoulderWorld.from_state(state)
    world.buttons = frozenset({(2, Y)})
    world.switches = (B.SwitchData((2, Y), 0, (), ()),)
    return world


def test_a_boulder_no_push_can_bring_to_the_switch_is_known_without_a_search():
    assert (2, Y) in FLOORS
    way = _hole_world(9).solve(B.Goal("switch", (2, Y)))
    assert isinstance(way, B.Plan) and len(way.pushes) == 7
    # against the west wall nobody gets behind it any more
    stuck = _hole_world(1).solve(B.Goal("switch", (2, Y)))
    assert isinstance(stuck, B.NoPlan) and (stuck.reason, stuck.states) == ("unsolvable", 0)


def test_two_worlds_of_one_layout_share_what_was_worked_out():
    worlds, goal = B.Worlds(), B.Goal("warp", (0,))
    first = worlds.of(_state()).solve(goal)
    again = worlds.of(_state())
    assert goal in {question[0] for question in again._memo} and again.solve(goal) is first


@pytest.mark.parametrize(("scene", "reason"), [
    ("field.free", "arrival_tile_mismatch"), ("battle.message", None),
    ("dialog.message.waiting_advance", None)])  # fmt: skip
def test_a_script_that_waits_behind_the_door_is_an_arrival(scene, reason):
    """The champion's room walks the player on and starts to talk at once."""
    def at(number, x, y):
        return SimpleNamespace(map=SimpleNamespace(
            identity=SimpleNamespace(group=1, number=number),
            player=SimpleNamespace(avatar_x=x, avatar_y=y),
            warps=(SimpleNamespace(x=6, y=20),)))  # fmt: skip

    ctx = SimpleNamespace(
        before=at(78, 6, 2), after=at(79, 6, 12), scene=SimpleNamespace(scene_id=scene),
        option=SimpleNamespace(facts={}),
        args={"dest_group": 1, "dest_number": 79, "dest_warp": 0})  # fmt: skip
    assert verify.warp_failure_reason(ctx) == reason


def test_what_a_player_sees_on_the_screen_is_said():
    seen = battle.volatile_names(0x2, battle.STATUS3_YAWN & 1 << 11 | battle.STATUS3_LEECHSEED)
    assert seen == ("confusion", "drowsy", "leech_seeded")
    said = battle.said(seen)
    assert "confused" in said and "falls asleep" in said and "Leech Seed" in said
    assert battle.said(("substitute",)) == "substitute"
