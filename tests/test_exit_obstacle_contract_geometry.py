"""Exit/obstacle contract: the goal-warp demote fires ONLY on a proven relaxed-route boulder cut.

Reviewer (artguerilla/Carlos) P1 on #650/#651: *proximity* to any unreachable door is NOT proof
of a causal boulder gate -- a wall-separated / elevation-separated side-pocket boulder, an open
step-warp, a Cut-only door and an unrelated displaced boulder all satisfy "a visible boulder near
an unreachable door" without the boulder gating that door.  The demote predicate must be a real
solver/geometry proof: re-running the live walkable region with ONE specific boulder taken out of
the way must reconnect the *same typed exit the solver actually tests*.

The solver's own exit predicate (``map_boulders._reach_goal``) is ``goal.key[0] in region.warps``
for a warp and ``goal.key[0] in region.edges`` for an edge -- NOT a counterfactual door pixel in
the walkable ``dist`` set.  A door is entered from the adjacent stand/facing tile and directional
(arrow/stairs) and step triggers have distinct semantics, so the geometry proof must compare the
same typed exit predicate before and after removal, never an invented XY tile.  These tests drive
``boulder_options`` (and its geometry helper) against a real ``BoulderWorld`` built from a real
MapState, so reachability is the actual solver region.

Only invented map data: no ROM layout, save, capture or generated game data is read.
"""

from types import SimpleNamespace

from test_summit_strength_boulder import _armed_snapshot

import pokegent.actions.field.boulder_options as bo
from pokegent.actions.field.boulder_options import BoulderPlans, boulder_options
from pokegent.actions.field.boulders import Goal, NoPlan
from pokegent.games.gen3.firered.maps.map_behaviors import MB
from pokegent.games.gen3.firered.maps.map_schema import (
    LiveObject,
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapObject,
    MapState,
    PlayerPlacement,
    WarpInfo,
)
from pokegent.options.models import Legality, Option

W = H = 16
FLOOR = MB["MB_NORMAL"]
DOOR = (9, 10)  # the door tile on the far side of the wall


def _object(local_id, x, y):
    live = LiveObject(
        slot=local_id, local_id=local_id, x=x, y=y, prev_x=x, prev_y=y, initial_x=x, initial_y=y,
        facing=None, elevation=3, invisible=False, off_screen=False, moving=False, range_x=0,
        range_y=0, map_group=91, map_number=7, graphics_id=97, movement_type=0,
    )  # fmt: skip
    return MapObject(
        local_id=local_id, graphics_id=97, role="boulder", x=x, y=y, elevation=3, movement_type=0,
        movement_type_name="none", range_x=0, range_y=0, trainer_type=0, trainer_range=0,
        script_ptr=None, hidden_flag_id=0, hidden_flag_set=None, source="template+live",
        live=live, blocks_tile=True,
    )  # fmt: skip


def _warp(index=0, x=DOOR[0], y=DOOR[1]):
    return WarpInfo(
        index=index, x=x, y=y, elevation=3, dest_group=91, dest_number=8,
        dest_name="InventedOtherSide", dest_warp_id=0, dynamic=False,
        tile_behavior=MB["MB_NORMAL"], tile_kind="cave_door", trigger="step",
        trigger_direction=None,
    )  # fmt: skip


def _walled_state(
    *, player=(3, 10), boulder=(7, 10), wall_gap=(7, 10), side_pocket=(), no_wall=False
):
    """Two chambers split by a vertical wall whose ONLY gap is ``wall_gap``.

    ``boulder`` occupies that gap (or is elsewhere via ``side_pocket``).  The door tile sits on the
    far side so the only way to reach it is through the gap.  A side-pocket boulder lives in a wall
    pocket on the player side, within view of the door but separated from the approach.  The door is
    a real ``index=0`` step-warp, so the solver's typed exit predicate (``0 in region.warps``) is
    what each geometry check exercises.
    """
    blocks = [0x3FF] * ((W + 14) * (H + 14))

    def put(x, y, metatile, collision=0):
        blocks[(y + 7) * (W + 14) + x + 7] = metatile | (collision << 10) | (3 << 12)

    for y in range(H):
        for x in range(W):
            put(x, y, FLOOR)
    # vertical wall at x=7 spanning the FULL map height, minus the gap row (no way around)
    if not no_wall:
        for y in range(H):
            if (7, y) != tuple(wall_gap):
                put(7, y, FLOOR, collision=1)
    objects = [_object(1, *boulder)]
    if side_pocket:
        objects.append(_object(2, *side_pocket))
    return MapState(
        identity=MapIdentity(
            group=91, number=7, name="InventedWalled2F", layout_id=1, region_section_id=0,
            map_type=0, map_type_name="cave", weather=0, cave=0, floor_num=0, battle_type=0,
            music=0, biking_allowed=False, allow_escaping=False, allow_running=True,
            identity_verified=True,
        ),  # fmt: skip
        layout=MapLayoutInfo(
            width=W, height=H, border_width=1, border_height=1, border=(0,),
            primary_tileset=0, secondary_tileset=0, layout_ptr=0,
        ),  # fmt: skip
        grid=MapGrid(
            columns=W + 14, rows=H + 14, blocks=tuple(blocks), attributes=((FLOOR, 1),)
        ),  # fmt: skip
        player=PlayerPlacement(
            save_x=player[0], save_y=player[1], avatar_x=player[0], avatar_y=player[1],
            prev_x=player[0], prev_y=player[1], x=player[0], y=player[1],
            position_consistent=True, facing="E", elevation=3, object_event_id=0,
            avatar_flags=0, surfing=False, underwater=False, biking=False, controllable_flag=True,
            forced=False, moving=False, tile_transition_state=0, running_state=0,
        ),  # fmt: skip
        objects=tuple(objects),
        warps=(_warp(),),
        strength_active=False,
    )


def _warp_option(std_id="warp:91:7:0"):
    return Option(
        id=std_id,
        label="Go through the cave entrance to the adjacent chamber",
        description="invented",
        legality=Legality.LEGAL,
        facts={
            "target": {
                "kind": "warp", "map": (91, 7), "index": 0,
                "x": DOOR[0], "y": DOOR[1],  # the door tile on the far side of the wall gap
                "dest": (91, 8), "dest_name": "InventedOtherSide",
            },
            "destination": "Other Side",
        },
        executor_ref="field.warp", executor_args={"index": 0},
    )


def _objective(map_key=(91, 8)):
    return SimpleNamespace(target=SimpleNamespace(map_key=map_key))


def _plans(results, world):
    return SimpleNamespace(plans=lambda st, w, e: results, world=lambda st: world)


def _gating(*, world, positions, mask, start):
    return bo._exit_gating_boulder(Goal("warp", (0,)), world, positions, mask, start)


# --- Positive: the boulder in the wall gap IS the only cut to the door ----------------
def test_boulder_occupying_the_only_gap_is_a_proven_gate():
    state = _walled_state()  # boulder at (7,10) fills the only gap to door (9,10)
    world = BoulderPlans().world(state)
    positions, mask = world.initial()
    start = world.start_node()
    # The solver's typed exit predicate is `0 in region.warps`, NOT the door pixel in dist:
    # the door is unreachable live, so warp 0 is not in the live region's warp set.
    assert 0 not in world.region(mask, positions, start).warps


def test_exit_gating_boulder_reports_proven_cut_for_gap_boulder():
    state = _walled_state()
    world = BoulderPlans().world(state)
    positions, mask = world.initial()
    start = world.start_node()
    assert _gating(world=world, positions=positions, mask=mask, start=start)


def test_exit_gating_boulder_false_when_no_geometry():
    # No live region geometry (positions/mask/start unknown): unknown evidence must leave the
    # warp legal.  The predate guard returns before any region solve.
    assert _gating(world=None, positions=None, mask=None, start=None) is False
    assert _gating(world=None, positions=(), mask=0, start=(0, 0, 0)) is False


def test_open_door_is_not_a_boulder_gate():
    # The door is already reachable with the wall absent: warp 0 is in the live region's set.
    state = _walled_state(no_wall=True).model_copy(update={"objects": tuple()})
    world = BoulderPlans().world(state)
    positions, mask = world.initial()
    start = world.start_node()
    assert 0 in world.region(mask, positions, start).warps  # no wall: the warp is reachable
    assert _gating(world=world, positions=positions, mask=mask, start=start) is False


# --- Review's rejected case: a boulder NEAR the door, but NOT on its approach ----------
def test_unrelated_nearby_boulder_does_not_reconnect_door():
    """A boulder within view of the door but not blocking its only approach must not demote.

    The wall (not the boulder) is what keeps the door unreachable, so clearing the boulder never
    brings warp 0 into the relaxed region's warp set.
    """
    # wall fully sealed (no gap); a boulder sits on the player side, right beside the door's row
    state = _walled_state(wall_gap=(), side_pocket=(5, 10))
    world = BoulderPlans().world(state)
    positions, mask = world.initial()
    start = world.start_node()
    # live: warp 0 (the far-side door) is walled off
    assert 0 not in world.region(mask, positions, start).warps
    # the boulder hugs the axis between the player's region and the door but the wall (not the
    # boulder) is what keeps the warp unreachable: clearing it must NOT prove a cut.
    assert _gating(world=world, positions=positions, mask=mask, start=start) is False


# --- Integration: boulder_options demotes the goal-serving warp end-to-end -------------
def test_integration_proven_gate_demotes_goal_warp(monkeypatch):
    state = _walled_state()
    world = BoulderPlans().world(state)
    positions, mask = world.initial()
    start = world.start_node()
    assert _gating(world=world, positions=positions, mask=mask, start=start) is True
    results = {Goal("warp", (0,)): NoPlan(goal=Goal("warp", (0,)), reason="unsolvable")}
    plans = SimpleNamespace(
        # boulder_options recomputes geometry itself through world.initial/start_node
        world=lambda st: world,
        plans=lambda st, w, e: results,
    )
    monkeypatch.setattr(bo, "_serves", lambda *a, **k: True)
    snap = _armed_snapshot()
    options = [_warp_option()]
    boulder_options(
        plans, snapshot=snap, state=state, options=options, objective=_objective(), graph=None
    )
    warp = options[0]
    assert not warp.chooseable
    assert warp.legality in (Legality.UNAVAILABLE, Legality.UNSUPPORTED)
    assert warp.facts.get("reason") == "boulder_gate_unsolvable"
    assert warp.facts.get("gate") == "proven_boulder"
