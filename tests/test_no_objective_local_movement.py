"""Goal-less exploration stays bounded and proves ordinary land paths."""

import pytest
from test_field_targets_hidden_flags import _object
from test_field_targets_hidden_flags import _state as _base_state
from test_probe_primitives import snapshot

from pokegent.actions._exec.models import Tap, Terminal
from pokegent.actions._exec.registry import StepContext
from pokegent.actions.field import controls
from pokegent.actions.field.builder import FieldBuilder
from pokegent.actions.field.macros import FieldMacros
from pokegent.actions.field.nav import Navigator
from pokegent.games.gen3.firered.maps.map_motion import predict_step
from pokegent.games.gen3.firered.maps.map_schema import (
    ConnectionInfo,
    CoordEventInfo,
    LiveObject,
    MapIdentity,
    MapLayoutInfo,
    WarpInfo,
)
from pokegent.goals.models import Objective
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.options.models import Option
from pokegent.options.registry import BuildContext
from pokegent.pipeline import Observation
from pokegent.state.scenes import SceneResult


def _state(objects):
    state = _base_state(objects)
    # Gen3's east border test reserves one extra grid column.
    blocks = tuple(
        block
        for y in range(state.grid.rows)
        for block in (*state.grid.blocks[y * 19:(y + 1) * 19], 0x3FF)
    )
    return state.model_copy(update={
        "grid": state.grid.model_copy(update={"columns": 20, "blocks": blocks})
    })


def _context(state, *, goal_id=None, busy=False, usable=True):
    return BuildContext(
        snapshot=snapshot(usable=usable).model_copy(update={"map": state}),
        scene=SceneResult(
            scene_id="field.free",
            confidence=1,
            detector="synthetic",
            busy=busy,
        ),
        goal_id=goal_id,
    )


def _frame(state, *, goal_id=None, busy=False, usable=True, **builder_kwargs):
    return FieldBuilder(field_menu=False, **builder_kwargs).build(
        _context(state, goal_id=goal_id, busy=busy, usable=usable)
    )


def _tile_options(draft):
    return [
        option
        for option in draft.options
        if option.chooseable and option.id.startswith("tile:")
    ]


def _with_block(state, x, y, block, *, attributes=((0, 0),)):
    blocks = list(state.grid.blocks)
    blocks[(y + 7) * state.grid.columns + x + 7] = block
    return state.model_copy(
        update={
            "grid": state.grid.model_copy(
                update={"blocks": tuple(blocks), "attributes": attributes}
            )
        }
    )


@pytest.mark.parametrize("behavior", [0x00, 0x08, 0x0B])
def test_goal_less_open_cave_indoor_land_offers_far_ordinary_walks(behavior):
    state = _state(())
    state = state.model_copy(update={
        "grid": state.grid.model_copy(update={"attributes": ((0, behavior),)})
    })
    draft = _frame(state)
    tiles = _tile_options(draft)
    assert {option.id for option in tiles} == {
        "tile:2:0",
        "tile:2:4",
        "tile:0:2",
        "tile:4:2",
    }
    assert all(option.executor_ref == "field.walk_to" for option in tiles)
    assert all(option.postcondition_ref == "field.at_tile" for option in tiles)
    assert all(
        (option.executor_args["x"], option.executor_args["y"])
        == tuple(int(part) for part in option.id.split(":")[1:])
        for option in tiles
    )
    assert all(option.facts["steps"] == 2 for option in tiles)
    assert all(option.facts.get("serves_goal") is False for option in tiles)
    assert all(option.facts.get("route_step") is not True for option in tiles)
    assert all(option.facts.get("on_route") is not True for option in tiles)
    assert draft.context["objective"].startswith("none set")
    assert "pokejev_set_objective" in draft.context["objective"]
    assert "dex_targets" in draft.context["objective"]


def test_goal_less_choices_are_deterministic_and_at_most_six():
    state = _state(())
    first = tuple(option.id for option in _tile_options(_frame(state)))
    for _ in range(3):
        assert tuple(option.id for option in _tile_options(_frame(state))) == first
    assert len(first) == 4


def test_collision_npc_water_unknown_warp_connection_script_ledge_and_forced_are_excluded():
    base = _state(())

    collision = _with_block(base, 2, 1, 0x3FF)
    assert "tile:2:1" not in {o.id for o in _tile_options(_frame(collision))}

    npc = _state((_object(7, role="npc", x=2, y=1),))
    assert "tile:2:1" not in {o.id for o in _tile_options(_frame(npc))}

    water = _with_block(base, 2, 1, 0x1001, attributes=((0, 0), (1, 0x10)))
    assert "tile:2:1" not in {o.id for o in _tile_options(_frame(water))}

    unknown = _with_block(base, 2, 1, 0x1001, attributes=((0, 0), (1, 0x3F)))
    assert "tile:2:1" not in {o.id for o in _tile_options(_frame(unknown))}
    # A safe bend around the unknown tile still reaches the north destination.
    north = next(o for o in _tile_options(_frame(unknown)) if o.id == "tile:1:0")
    assert north.facts["steps"] == 3
    search = Navigator(unknown).search(ordinary_land=True)
    path = search.path_to(search.best_at(2, 0))
    assert len(path) == 4
    assert (2, 1) not in {move.dst for move in path}

    warp = base.model_copy(
        update={
            "warps": (
                WarpInfo(
                    index=0,
                    x=2,
                    y=1,
                    elevation=0,
                    dest_group=1,
                    dest_number=2,
                    dest_name="DemoDest",
                    dest_warp_id=0,
                    dynamic=False,
                    tile_behavior=0,
                    tile_kind="normal",
                    trigger="step",
                    trigger_direction=None,
                ),
            )
        }
    )
    assert "tile:2:1" not in {o.id for o in _tile_options(_frame(warp))}

    script = base.model_copy(
        update={
            "coord_events": (
                CoordEventInfo(
                    index=0,
                    x=2,
                    y=1,
                    elevation=0,
                    var_id=0x4000,
                    var_value=0,
                    script_ptr=0x100,
                    weather_only=False,
                    active=True,
                ),
            )
        }
    )
    assert "tile:2:1" not in {o.id for o in _tile_options(_frame(script))}

    ledge = _with_block(base, 2, 1, 0x1001, attributes=((0, 0), (1, 0x3A)))
    assert "tile:2:1" not in {o.id for o in _tile_options(_frame(ledge))}

    forced = _with_block(base, 2, 1, 0x1001, attributes=((0, 0), (1, 0x23)))
    assert "tile:2:1" not in {o.id for o in _tile_options(_frame(forced))}


def _corridor(cells, *, objects=()):
    state = _state(objects)
    blocks = [0x3FF] * len(state.grid.blocks)
    for x, y in cells:
        blocks[(y + 7) * state.grid.columns + x + 7] = 0
    return state.model_copy(update={
        "grid": state.grid.model_copy(update={"blocks": tuple(blocks)})
    })


def test_far_walk_bends_through_a_corridor_and_excludes_start():
    state = _corridor(((2, 2), (3, 2), (3, 1), (3, 0), (4, 0)))
    tiles = {o.id: o for o in _tile_options(_frame(state))}
    assert set(tiles) == {"tile:3:0", "tile:4:0"}
    assert tiles["tile:3:0"].facts["steps"] == 3
    assert tiles["tile:4:0"].facts["steps"] == 4


def test_equal_displacement_and_cost_use_coordinate_tie_break():
    state = _with_block(_state(()), 2, 0, 0x3FF)
    tiles = {o.id for o in _tile_options(_frame(state))}
    assert "tile:1:0" in tiles
    assert "tile:3:0" not in tiles


@pytest.mark.parametrize("behavior", [0x3F, 0x10, 0x3A, 0x23, 0x40])
def test_unsafe_intermediate_without_safe_detour_never_offers_far_tile(behavior):
    state = _corridor(((2, 2), (2, 1), (2, 0)))
    state = _with_block(state, 2, 1, 0x1001, attributes=((0, 0), (1, behavior)))
    assert not _tile_options(_frame(state))


def test_adjacent_walks_are_fallback_when_no_far_destination_exists():
    state = _corridor(((2, 2), (2, 1), (2, 3), (1, 2), (3, 2)))
    tiles = _tile_options(_frame(state))
    assert {o.id for o in tiles} == {"tile:2:1", "tile:2:3", "tile:1:2", "tile:3:2"}
    assert all(o.facts["steps"] == 1 for o in tiles)


@pytest.mark.parametrize("gate", ["moving", "forced", "surfing", "underwater", "controllable_flag"])
def test_player_gates_still_suppress_exploration(gate):
    state = _state(())
    state = state.model_copy(update={
        "player": state.player.model_copy(update={gate: gate != "controllable_flag"})
    })
    assert not _tile_options(_frame(state))


def test_interaction_approaches_add_at_most_two_distinct_useful_tiles():
    npc = _object(7, role="npc", x=0, y=0).model_copy(update={
        "live": LiveObject(
            slot=0, local_id=7, x=0, y=0, prev_x=0, prev_y=0, initial_x=0, initial_y=0,
            facing="S", elevation=0, invisible=False, off_screen=False, moving=False,
            range_x=0, range_y=0, map_group=0, map_number=0, graphics_id=1, movement_type=0,
        )
    })
    state = _state((
        npc,
        _object(8, role="item_ball", x=4, y=4),
        _object(9, role="npc", x=0, y=4),
    ))
    draft = _frame(state)
    tiles = _tile_options(draft)
    ids = {o.id for o in tiles}
    assert len(tiles) == len(ids) == 6
    assert {"tile:1:0", "tile:3:4"} <= ids
    assert {"talk:7", "item:8"} <= {
        o.id for o in draft.options if o.chooseable
    }
    assert "talk:9" not in {o.id for o in draft.options}
    assert all(o.facts["steps"] > 1 for o in tiles)


def test_far_option_uses_safe_detour_instead_of_shorter_unknown_path():
    state = _corridor(((2, 2), (3, 2), (4, 2), (4, 1), (4, 0),
                       (2, 3), (3, 3), (4, 3)))
    state = _with_block(state, 3, 2, 0x1001, attributes=((0, 0), (1, 0x3F)))
    north = next(o for o in _tile_options(_frame(state)) if o.id == "tile:4:0")
    assert north.executor_args == {"x": 4, "y": 0, "ordinary_land": True}
    with pytest.raises(TypeError):
        north.executor_args["ordinary_land"] = False
    assert north.facts["steps"] == 6
    assert north.facts["script_tiles"] == 0
    nav = Navigator(state)
    assert len(nav.search().path_to((4, 0, 0))) == 4


def test_existing_free_swim_tiles_keep_their_ordinary_planning_facts():
    from test_field_surf_movement import water_state

    tiles = _tile_options(_frame(water_state()))
    assert tiles
    assert all(not o.facts.get("forced_movement") for o in tiles)


def test_connection_ring_tile_is_not_an_ordinary_walk():
    base = _state(())
    blocks = list(base.grid.blocks)
    blocks[(-1 + 7) * base.grid.columns + 2 + 7] = 0  # the N connection ring tile
    player = base.player.model_copy(
        update={"save_y": 0, "avatar_y": 0, "prev_y": 0, "y": 0}
    )
    state = base.model_copy(
        update={
            "grid": base.grid.model_copy(update={"blocks": tuple(blocks)}),
            "player": player,
            "connections": (
                ConnectionInfo(
                    direction="N", offset=0, dest_group=1, dest_number=2, dest_name="DemoNorth"
                ),
            ),
        }
    )
    assert "tile:2:-1" not in {o.id for o in _tile_options(_frame(state))}


@pytest.mark.parametrize(
    "state",
    [
        _state(()).model_copy(
            update={"identity": _state(()).identity.model_copy(update={"identity_verified": False})}
        ),
        _state(()),
    ],
)
def test_busy_invalid_or_unverified_frames_offer_no_goal_less_walks(state):
    kwargs = {}
    if state.identity.identity_verified:
        kwargs = {"busy": True}
    assert not _tile_options(_frame(state, **kwargs))


def test_invalid_snapshot_offers_no_goal_less_walks():
    draft = FieldBuilder(field_menu=False).build(_context(_state(()), usable=False))
    assert not _tile_options(draft)


def test_withdrawn_or_unresolvable_goal_id_never_becomes_local_movement():
    draft = _frame(_state(()), goal_id="withdrawn")
    assert not _tile_options(draft)


def test_active_objective_keeps_only_its_own_target_tile():
    objective = Objective(
        objective_id="invented_reach",
        revision=1,
        kind="reach",
        target={"map": "DemoMap", "x": 3, "y": 3},
    )
    resolved = ResolvedObjective(
        objective, ResolvedTarget(group=0, number=0, x=3, y=3), ()
    )
    builder = FieldBuilder(
        field_menu=False, objectives=lambda _: resolved
    )
    draft = builder.build(
        _context(_state(()), goal_id=objective.objective_id)
    )
    assert {option.id for option in _tile_options(draft)} == {"tile:3:3"}
    assert "ordinary_land" not in _tile_options(draft)[0].executor_args


def _unsafe_shortcut(kind):
    state = _corridor(((2, 2), (3, 2), (4, 2), (4, 1), (4, 0),
                       (2, 3), (3, 3), (4, 3)))
    if kind == "script":
        return state.model_copy(update={"coord_events": (CoordEventInfo(
            index=0, x=3, y=2, elevation=0, var_id=0x4000, var_value=0,
            script_ptr=0x100, weather_only=False, active=True,
        ),)})
    behavior = {"unknown": 0x3F, "ledge": 0x38, "forced": 0x23}[kind]
    return _with_block(state, 3, 2, 0x1001, attributes=((0, 0), (1, behavior)))


def _walk_trace(state, option, *, after_first=None):
    context = _context(state)
    macros = FieldMacros()
    generator = macros.walk_to(StepContext(
        option=option, args=dict(option.executor_args), frame=None,
        snapshot=context.snapshot, scene=context.scene,
    ))
    positions, buttons = [], []
    try:
        step = next(generator)
        for _ in range(80):
            if isinstance(step, Terminal):
                # Drive the generator to its own exit (the finally/ledger row runs, exactly
                # as the executor does), then report what the walk collected.
                try:
                    generator.send(Observation(
                        context.snapshot.model_copy(update={"map": state}), context.scene
                    ))
                except StopIteration:
                    pass
                return positions, buttons, macros.ledger
            assert isinstance(step, Tap)
            buttons.append(step.buttons)
            direction = {"up": "N", "down": "S", "left": "W", "right": "E"}[step.buttons]
            player = state.player
            x, y = player.avatar_x, player.avatar_y
            if player.facing == direction:
                prediction = predict_step(state, direction)
                assert prediction.walks
                x, y = prediction.end_xy
                positions.append((x, y))
            state = state.model_copy(update={"player": player.model_copy(update={
                "x": x, "y": y, "avatar_x": x, "avatar_y": y,
                "save_x": x, "save_y": y, "prev_x": x, "prev_y": y,
                "facing": direction,
            })})
            if len(buttons) == 1 and after_first is not None:
                state = after_first(state)
            step = generator.send(Observation(
                context.snapshot.model_copy(update={"map": state}), context.scene
            ))
        pytest.fail("walk did not terminate")
    except StopIteration:
        return positions, buttons, macros.ledger
    finally:
        generator.close()


@pytest.mark.parametrize("kind", ["unknown", "ledge", "script"])
def test_exploration_executor_follows_safe_detour(kind):
    state = _unsafe_shortcut(kind)
    option = next(o for o in _tile_options(_frame(state)) if o.id == "tile:4:0")
    # Exercise the same serialized arguments accepted by the executor registry.
    option = Option.model_validate_json(option.model_dump_json())
    spec = next(s for s in FieldMacros().specs() if s.ref == "field.walk_to")
    assert spec.check_args(option.executor_args) is None
    positions, _, ledger = _walk_trace(state, option)
    assert positions == [(2, 3), (3, 3), (4, 3), (4, 2), (4, 1), (4, 0)]
    assert not ledger.entries


@pytest.mark.parametrize("kind", ["unknown", "ledge", "script", "forced"])
def test_exploration_executor_stops_when_safe_detour_disappears(kind):
    state = _unsafe_shortcut(kind)
    option = next(o for o in _tile_options(_frame(state)) if o.id == "tile:4:0")
    state = _with_block(state, 2, 3, 0x3FF, attributes=state.grid.attributes)
    positions, buttons, ledger = _walk_trace(state, option)
    assert positions == buttons == []
    assert next(iter(ledger.entries.values())).last_reason.startswith("unreachable:")


def test_exploration_rechecks_restriction_after_turn_and_replans():
    state = _unsafe_shortcut("unknown")
    option = next(o for o in _tile_options(_frame(state)) if o.id == "tile:4:0")
    positions, buttons, ledger = _walk_trace(state, option, after_first=lambda st:
        _with_block(st, 2, 3, 0x1001, attributes=st.grid.attributes))
    assert positions == []
    assert len(buttons) == 1  # facing south only; new unknown tile prevents walking
    assert next(iter(ledger.entries.values())).last_reason.startswith("unreachable:")


def test_objective_walk_keeps_default_shortcut():
    state = _unsafe_shortcut("unknown")
    option = Option(id="tile:4:0", label="Objective tile", legality="LEGAL",
                    executor_ref="field.walk_to", executor_args={"x": 4, "y": 0})
    positions, _, ledger = _walk_trace(state, option)
    assert positions == [(3, 2), (4, 2), (4, 1), (4, 0)]


def _icefall_1f_interior(player=(3, 17)):
    """An Icefall Cave 1F-shaped open cave floor around the (3,17) interior tile.

    The named ice-suppression class: a controllable ground NPC on ordinary walkable floor
    (neighbours N/W/E are ordinary '.', no ice/ledge/forced), while an OFF-MAP reach objective
    is active.  Before the fix the frame offered zero walk tiles there.
    """
    width, height = 8, 22
    columns, rows = width + 14, height + 14
    identity = MapIdentity(
        group=1, number=111, name="FourIsland_IcefallCave_1F", layout_id=1,
        region_section_id=0, map_type=0, map_type_name="underground", weather=0,
        cave=1, floor_num=0, battle_type=0, music=0, biking_allowed=False,
        allow_escaping=True, allow_running=True, identity_verified=True,
    )
    layout = MapLayoutInfo(
        width=width, height=height, border_width=1, border_height=1, border=(0,),
        primary_tileset=0, secondary_tileset=0, layout_ptr=0,
    )
    blocks = [0x3FF] * (columns * rows)
    for y in range(height):
        for x in range(width):
            blocks[(y + 7) * columns + x + 7] = 0  # ordinary walkable floor
    state = _state(())
    px, py = player
    mover = state.player.model_copy(update={
        "x": px, "y": py, "avatar_x": px, "avatar_y": py, "save_x": px, "save_y": py,
        "prev_x": px, "prev_y": py, "facing": "N", "controllable_flag": True,
        "forced": False, "moving": False,
    })
    return state.model_copy(update={
        "identity": identity,
        "layout": layout,
        "grid": state.grid.model_copy(update={
            "columns": columns, "rows": rows, "blocks": tuple(blocks),
        }),
        "player": mover,
    })


def _off_map_objective():
    objective = Objective(
        objective_id="reach_icefall_cave_back",
        revision=1,
        kind="reach",
        target={"map": "FourIsland_IcefallCave_Back"},
    )
    resolved = ResolvedObjective(
        objective, ResolvedTarget(group=1, number=113), ()
    )
    return objective, resolved


def test_icefall_interior_with_off_map_objective_recovers_ordinary_walk():
    # Reproduces the (3,17) suppression: walkable '.' on N/W/E, controllable, not moving/forced,
    # yet the frame offered ZERO walk tiles until local exploration was recovered.
    state = _icefall_1f_interior()
    draft = _frame(state, goal_id="reach_icefall_cave_back")
    assert not _tile_options(draft)  # pre-requisite: goal gating alone suppresses it
    # The 3 (x',y) neighbours that are ordinary floor stay walkable in the local model.
    nav = Navigator(state)
    for fx, fy in ((4, 17), (3, 16), (2, 17)):
        stepped = nav.step(nav.start_node(), {
            (4, 17): "E", (3, 16): "N", (2, 17): "W"}[fx, fy])
        assert stepped is not None
        assert stepped[1].kind == "walk"
        assert not stepped[1].script and stepped[1].warp_index is None

    objective, resolved = _off_map_objective()
    draft = _frame(state, goal_id=objective.objective_id,
                   objectives=lambda _g: resolved)
    tiles = _tile_options(draft)
    assert tiles, "off-map objective must not dead a controllable walkable interior"
    assert all(option.executor_ref == "field.walk_to" for option in tiles)
    assert all(option.facts.get("steps", 0) >= 1 for option in tiles)


def test_off_map_objective_frame_offers_walk_but_still_no_far_tile_through_forced():
    # The recovered fallback is the same ordinary-land search, so a forced intermediate still
    # blocks every far tile (the test_unsafe_intermediate guarantee holds under a goal too).
    state = _icefall_1f_interior()
    state = _with_block(state, 3, 18, 0x1001, attributes=((0, 0), (1, 0x23)))
    objective, resolved = _off_map_objective()
    draft = _frame(state, goal_id=objective.objective_id,
                   objectives=lambda _g: resolved)
    tiles = _tile_options(draft)
    assert tiles  # local walking on this open tile is still recovered
    assert "tile:3:20" not in {o.id for o in tiles}  # no far tile through the forced block



def test_free_walk_offers_a_twelve_step_stride():
    """Free movement needs strides, not 4-step nudges: one walk action covers 12 steps."""
    assert (1, 4, 12) == controls.WALK_STEPS
