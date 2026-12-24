"""Moving in the open field: floors that carry the player, bumps, signs and turning."""

from types import SimpleNamespace

import pytest

from pokegent.actions._exec.models import Advance, Tap, WaitUntil
from pokegent.actions.field import controls, macros
from pokegent.actions.field import nav as N
from pokegent.actions.field import open as open_field
from pokegent.actions.field import targets as T
from pokegent.games.gen3.firered.maps.map_schema import (
    BgEventInfo,
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapState,
    PlayerPlacement,
)

FLOOR, WALL, SIGN, EAST, STOP = 0, 1, 2, 3, 4
BEHAVIORS = ((FLOOR, 0), (WALL, 0), (SIGN, 0x84), (EAST, 0x54), (STOP, 0x58))


def room(*rows, at, facing="N", signs=()):
    """``rows`` of tile kinds; walls and signs cannot be entered."""
    width, height = len(rows[0]), len(rows)
    columns, lines = width + 15, height + 14
    blocks = [0x3FF] * (columns * lines)
    for y, row in enumerate(rows):
        for x, kind in enumerate(row):
            solid = 0x400 if kind in (WALL, SIGN) else 0
            blocks[(y + 7) * columns + x + 7] = kind | solid
    x, y = at
    return MapState(
        identity=MapIdentity(
            group=0, number=0, name="DemoRoom", layout_id=1, region_section_id=0, map_type=0,
            map_type_name="indoor", weather=0, cave=0, floor_num=0, battle_type=0, music=0,
            biking_allowed=False, allow_escaping=False, allow_running=True,
            identity_verified=True),
        layout=MapLayoutInfo(width=width, height=height, border_width=1, border_height=1,
                             border=(WALL | 0x400,), primary_tileset=0, secondary_tileset=0,
                             layout_ptr=0),
        grid=MapGrid(columns=columns, rows=lines, blocks=tuple(blocks), attributes=BEHAVIORS),
        player=PlayerPlacement(
            save_x=x, save_y=y, avatar_x=x, avatar_y=y, prev_x=x, prev_y=y, x=x, y=y,
            position_consistent=True, facing=facing, elevation=0, object_event_id=0,
            avatar_flags=0, surfing=False, underwater=False, biking=False,
            controllable_flag=True, forced=False, moving=False, tile_transition_state=0,
            running_state=0),
        bg_events=tuple(
            BgEventInfo(index=i, x=sx, y=sy, elevation=0, kind_id=0, kind="sign",
                        sign_facing="N", hidden_item=None, script_ptr=0x08000100)
            for i, (sx, sy) in enumerate(signs)),
    )  # fmt: skip


SPINNER = ((FLOOR, FLOOR, FLOOR, FLOOR), (FLOOR, EAST, FLOOR, STOP))


def test_the_map_draws_floors_that_carry_the_player_and_explains_only_those():
    view = open_field.map_view(room(*SPINNER, at=(0, 0)))
    assert view["rows"][1][:4] == ".→.x"
    assert "stop tile" in view["legend"]
    plain = open_field.map_view(room((FLOOR, FLOOR), at=(0, 0)))
    assert plain["legend"] == open_field.LEGEND


def test_a_spinner_can_be_chosen_and_the_plan_knows_where_it_ends():
    nav = N.Navigator(room(*SPINNER, at=(1, 0)), N.Constraints(forced=True))
    plan = T.plan_target(nav, nav.search(), T.ride_target(1, 1))
    assert plan is not None and plan.moves[-1].dst == (3, 1)


def test_a_step_that_would_open_a_sign_is_avoided_when_a_detour_exists():
    rows = ((WALL, SIGN, WALL), (FLOOR, FLOOR, FLOOR), (FLOOR, FLOOR, FLOOR))
    nav = N.Navigator(room(*rows, at=(1, 2), signs=[(1, 0)]))
    search = nav.search()
    last = search.path_to(search.best_at(1, 1))[-1]
    assert last.direction != "N"


def test_a_sign_below_the_way_is_avoided_as_well():
    """The game opens a sign the player walks into going up, and going down just the same."""
    rows = ((FLOOR, FLOOR, FLOOR), (FLOOR, FLOOR, FLOOR), (WALL, SIGN, WALL))
    state = room(*rows, at=(1, 0), signs=[(1, 2)])
    down = state.bg_events[0].model_copy(update={"sign_facing": None})
    nav = N.Navigator(state.model_copy(update={"bg_events": (down,)}))
    search = nav.search()
    assert search.path_to(search.best_at(1, 1))[-1].direction != "S"


@pytest.fixture
def grass(monkeypatch):
    """``walk_in_grass`` with scripted answers for each stretch: (steps walked, how it ended)."""

    def run(*stretches, max_steps=4):
        state = room((FLOOR,) * 9, at=(0, 0))
        noted, planned, left = [], [], iter(stretches)
        ledger = SimpleNamespace(
            key=lambda *_: "key", record_success=lambda _key: noted.append("done"),
            record_failure=lambda _key, reason, **_: noted.append(reason))  # fmt: skip
        target = T.Target("grass:1", "grass", "none", "", (T.Approach((1, 0)), T.Approach((2, 0))))
        path = tuple(N.Move("E", (x, 0), (x + 1, 0), "walk", 1) for x in range(8))
        monkeypatch.setattr(macros, "_find", lambda *_: target)
        monkeypatch.setattr(macros, "capability_signature", lambda _snap: "")
        monkeypatch.setattr(macros.T, "plan_target", lambda _nav, _search, _target: T.Plan(
            target, path, T.Approach((1, 0)), 1, None))  # fmt: skip

        def follow(walk, plan, *_args, **_named):
            planned.append(len(plan.moves))
            steps, outcome = next(left)
            walk.steps += steps
            return outcome
            yield

        field = SimpleNamespace(ledger=ledger, walk_step_limit=None, _follow=follow)
        scene = SimpleNamespace(scene_id="field.free")
        ctx = SimpleNamespace(
            snapshot=SimpleNamespace(map=state), scene=scene, frame=None,
            option=SimpleNamespace(id="grass:1"), args={"max_steps": max_steps})  # fmt: skip
        ends = [*macros.FieldMacros._run_grass(field, ctx)]
        return noted, planned, [end.reason for end in ends]

    return run


def test_the_way_to_the_grass_does_not_count_as_steps_in_it(grass):
    noted, planned, _ = grass((8, "arrived"), (3, "arrived"), (1, "arrived"))
    assert noted == ["done"] and planned == [8, 4, 1]


def test_somebody_in_the_way_costs_a_new_plan_and_not_the_walk(grass):
    noted, _, _ = grass((2, "replan"), (6, "arrived"), (4, "arrived"))
    assert noted == ["done"]


def test_a_walk_that_ends_early_says_why(grass):
    noted, _, reasons = grass((2, "failed"))
    assert noted == reasons == ["grass_walk_failed"]


# -- the pad -----------------------------------------------------------------------------------


def seen(at=(5, 5), facing="N", running=0):
    player = SimpleNamespace(x=at[0], y=at[1], avatar_x=at[0], avatar_y=at[1],
                             facing=facing, moving=False, tile_transition_state=0,
                             running_state=running)  # fmt: skip
    identity = SimpleNamespace(group=0, number=0)
    return SimpleNamespace(
        snapshot=SimpleNamespace(map=SimpleNamespace(player=player, identity=identity)),
        scene=SimpleNamespace(scene_id="field.free", busy=False))  # fmt: skip


@pytest.fixture
def walk(monkeypatch):
    """Runs the walk; ``answers`` is what the game shows after each press."""
    monkeypatch.setattr(controls, "_owns_input", lambda _obs: True)

    def run(start, direction, steps, *answers):
        ctx = SimpleNamespace(snapshot=start.snapshot, scene=start.scene,
                              args={"direction": direction, "steps": steps})  # fmt: skip
        game, now, pressed = iter(answers), start, []
        run = controls.walk(ctx)
        step = next(run)
        try:
            while True:
                if isinstance(step, Tap):
                    pressed.append(step.buttons)
                    now = next(game)
                elif isinstance(step, Advance):
                    now = seen(_at(now), now.snapshot.map.player.facing)
                else:
                    assert isinstance(step, WaitUntil)
                step = run.send(now)
        except StopIteration:
            return pressed

    return run


def _at(obs):
    return obs.snapshot.map.player.x, obs.snapshot.map.player.y


def test_a_walk_turns_and_then_steps(walk):
    pressed = walk(seen(), "S", 1, seen(facing="S"), seen((5, 6), "S"))
    assert pressed == ["down", "down"]


def test_a_press_that_stepped_instead_of_turning_is_not_followed_by_another(walk):
    assert walk(seen(), "S", 4, seen((5, 6), "S")) == ["down"]


def test_a_walk_ends_where_the_floor_carried_the_player_on(walk):
    assert walk(seen(facing="E"), "E", 4, seen((9, 5), "E")) == ["right"]


def test_a_turn_waits_until_the_avatar_stands_after_a_bump():
    """Right after a bump the game takes a press in another direction as a step."""
    turning = macros.face_after_rest(seen(running=2), "E")
    assert isinstance(next(turning), Advance)
    press = turning.send(seen(running=0))
    assert isinstance(press, Tap) and press.until_hint == ("player_facing", "E")
    assert not press.until(seen())
    assert press.until(seen(facing="E"))
    assert press.until(seen(at=(6, 5)))  # it stepped after all: do not press on


def test_a_person_who_walks_off_under_the_press_is_followed(monkeypatch):
    """The first press meets an empty tile; the second goes to where the person stands by then."""
    state = room((FLOOR, FLOOR, FLOOR), at=(0, 0))
    empty, talking = (SimpleNamespace(snapshot=SimpleNamespace(map=state)) for _ in range(2))
    monkeypatch.setattr(macros, "took_over", lambda obs: obs is talking)
    monkeypatch.setattr(macros, "capability_signature", lambda _snapshot: "")
    monkeypatch.setattr(T, "plan_target", lambda _nav, _search, target: target)
    stands, went = iter([(1, 0), (2, 0)]), []

    def resolve(_state, _nav):
        return T.Target("talk:1", "npc", "talk", "Talk", (), at=next(stands),
                        info={"mobile": True})  # fmt: skip

    def follow(_walk, plan, *_args, **_kwargs):
        went.append(plan.at)
        return "arrived"
        yield

    ledger = SimpleNamespace(key=lambda *_: "key", record_success=lambda _key: None)
    me = SimpleNamespace(ledger=ledger, _follow=follow, _wait_out_unknown=lambda _walk: iter(()),
                         _bind_planned_approach=lambda _ctx, target: (target, None))  # fmt: skip
    ctx = SimpleNamespace(snapshot=empty.snapshot, scene=None, args={},
                          option=SimpleNamespace(id="talk:1", facts={}))  # fmt: skip
    run = macros.FieldMacros._run(me, ctx, resolve, press_a=True)
    assert next(run).buttons == "a"
    assert run.send(empty).buttons == "a"
    try:
        run.send(talking)
    except Exception:  # what happens inside the dialog is not this test's business
        pass
    assert went == [(1, 0), (2, 0)]
