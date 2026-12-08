"""Issue step-warp-trigger-map-unchanged: the final door step of a route must physically
fire the warp (map flips), and the door must stay enterable across an interrupted approach.

Live evidence (next-90c0e8b, run live-0653): the E4 Lorelei door (Indigo Plateau PC 1F ->
PokemonLeague_LoreleisRoom) is a step-trigger cave door whose warp TILE is impassable
(not a standable search node).  warp_target surfaces it as final="step" with a single
"stand ON the door tile" approach, and plan_target needs a node AT that tile to build any
walk.  With an impassable door tile there is no node, so plan_target returns None: the
avatar walks the corridor to the ADJACENT tile ("route walk west ... -> none"), then has
no executable step into the door, so the warp never fires and warp_done reports
E_POSTCONDITION_NOT_MET(frame_limit); map_unchanged.

A step-trigger door in FireRed fires when the avatar steps from an ADJACENT tile ONTO the
warp tile (TryStartWarpEventScript checks the tile under the player after the step).  So
the reach must be planable from an adjacent standable tile and the final move must press
onto the door (the suf-fixed warp-trigger action), not depend on the door tile being a
walkable node.

RED (before fix):
  - the impassable door yields NO plan (plan_target None), and after a re-plan (an
    interrupted approach) it is still None (never re-served).

GREEN (after fix):
  - warp_target offers an ADJACENT stand-facing approach for the impassable door;
  - plan_target yields a plan from the adjacent tile whose approach carries the door
    direction (the warp-trigger suffix the executor presses);
  - an interrupted re-plan still yields that same plan (door not dropped / re-served).
"""

from test_field_warp_trigger_seam import _source_state

from pokegent.actions.field import nav as N
from pokegent.actions.field.targets import plan_target, warp_target


def _impassable_door_state():
    """The cave-door warp at (2,3) with its tile made impassable (no search node there).

    Mirrors the real Lorelei door: the warp tile is not standable, so stepping from an
    adjacent tile ONTO it is the only way through.  The avatar starts at (2,2) directly
    south of the door.
    """
    st = _source_state()
    blocks = list(st.grid.blocks)

    def idx(x, y):
        return (y + 7) * 19 + (x + 7)

    blocks[idx(2, 3)] = 0x3FF  # wall metatile id not present in the attributes map
    return st.model_copy(
        update={"grid": st.grid.model_copy(update={"blocks": tuple(blocks)})}
    )


def _door_target(state):
    cave_door = next(w for w in state.warps if w.tile_kind == "cave_door")
    nav = N.Navigator(state)
    return warp_target(state, nav, cave_door), nav


def test_impassable_door_still_plans_a_warp_trigger_step_from_the_adjacent_tile():
    """The door tile has no node, so the plan must come from the adjacent standable tile
    with the door-facing direction (the warp-trigger suffix the executor presses)."""
    state = _impassable_door_state()
    target, nav = _door_target(state)

    assert not nav.search().nodes_at(2, 3)  # rep: the door tile truly is not standable

    plan = plan_target(nav, nav.search(), target)
    assert plan is not None, "impassable step-warp door must still be enterable"
    # The avatar stands adjacent (north, at (2,2)) and must press S onto the door at (2,3):
    assert (plan.approach.stand, plan.approach.face) == ((2, 2), "S"), \
        (plan.approach.stand, plan.approach.face)


def test_interrupted_approach_reserves_the_door() -> None:
    """After an interrupted approach (a re-plan / re-search) the door is still enterable:
    it is re-served, not dropped from the frontier."""
    state = _impassable_door_state()
    target, nav = _door_target(state)

    first = plan_target(nav, nav.search(), target)
    # a wild battle interrupted mid-approach: the avatar is snapped back and the door is
    # re-planned from the same adjacent stand.
    replan = plan_target(nav, nav.search(), target)

    assert first is not None and replan is not None
    assert replan.approach.stand == first.approach.stand
    assert replan.approach.face == first.approach.face
