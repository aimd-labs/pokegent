"""Regression: a ``reach`` objective onto a step-trigger warp tile must plan a walk onto it.

Live incident (2026-12-07): the Lorelei cave door at IndigoPlateau_PokemonCenter_1F tile
(4,1) is a step-trigger warp to PokemonLeague_LoreleisRoom (the warp itself, warp:13:0:1,
was offered, but as a single-step macro that fails E_POSTCONDITION_NOT_MET unless the
player is already standing on / facing the tile).  The reach objective targeted tile (4,1),
but ``tile_target`` defaulted to final="none" and :func:`plan_target` refuses a "none"
target on any terminal (warp) tile -- so no walk onto (4,1) was ever exposed and the step
trigger never fired.

The fix: ``tile_target`` marks a non-door warp tile as final="step", so plan_target plans
a walk ONTO the tile and the step warp fires on arrival.
"""
from test_field_targets_hidden_flags import _state

from pokegent.actions.field import nav as N
from pokegent.actions.field.targets import plan_target, tile_target
from pokegent.games.gen3.firered.maps.map_schema import WarpInfo

# metabehavior: MB_NORMAL floor (walkable land) vs impassable wall
FLOOR = 0x3000  # normal floor, elev 3 -> walkable
WALL = 0x3400   # collision, elev 3    -> impassable


def _build(*, grid=None, warp_xy=(3, 1), player_xy=(0, 2)):
    """A 5x5 all-floor map with a step warp on ``warp_xy`` and the player at ``player_xy``."""
    grid = grid or [
        ".....", ".....", ".....", ".....", ".....",
    ]
    state = _state(())
    blocks = [WALL] * (19 * 19)
    for y in range(5):
        for x in range(5):
            blocks[(y + 7) * 19 + x + 7] = {".": FLOOR, "#": WALL}[grid[y][x]]
    state = state.model_copy(update={
        "grid": state.grid.model_copy(update={"blocks": tuple(blocks), "attributes": ((0, 0),)}),
        "warps": (WarpInfo(
            index=1, x=warp_xy[0], y=warp_xy[1], elevation=0,
            dest_group=1, dest_number=75, dest_name="PokemonLeague_LoreleisRoom",
            dest_warp_id=0, dynamic=False, tile_behavior=FLOOR,
            tile_kind="cave_door", trigger="step", trigger_direction=None,
        ),),
        "player": state.player.model_copy(update={
            "elevation": 3, "x": player_xy[0], "y": player_xy[1],
            "avatar_x": player_xy[0], "avatar_y": player_xy[1],
            "save_x": player_xy[0], "save_y": player_xy[1],
            "prev_x": player_xy[0], "prev_y": player_xy[1],
            "position_consistent": True,
        }),
    })
    return state


def test_reach_warp_tile_exposes_walk_onto_it():
    """A reach target onto a step-warp tile (3,1) must expose a walk plan onto that tile."""
    state = _build(warp_xy=(3, 1), player_xy=(0, 2))
    nav = N.Navigator(state)
    search = nav.search()

    target = tile_target(state, 3, 1)
    assert target.final == "step", target.final  # the reach target is a walkable step warp
    plan = plan_target(nav, search, target)
    assert plan is not None, "plan_target must expose a walk onto the step-trigger warp tile"
    assert plan.moves and plan.moves[-1].dst == (3, 1), plan.moves


def test_non_warp_tile_stays_plain_walk():
    """A reach onto an ordinary floor tile is still final="none" (no behaviour change)."""
    state = _build(warp_xy=(3, 1), player_xy=(0, 2))
    target = tile_target(state, 0, 2)
    assert target.final == "none", target.final


def test_door_warp_tile_is_not_a_step_walk():
    """A door-trigger warp tile stays a door: never walked onto, so no step plan is forged."""
    state = _build(warp_xy=(3, 1), player_xy=(0, 2))
    state = state.model_copy(update={
        "warps": tuple(
            w.model_copy(update={"trigger": "door"}) for w in state.warps
        ),
    })
    target = tile_target(state, 3, 1)
    assert target.final == "none", target.final
