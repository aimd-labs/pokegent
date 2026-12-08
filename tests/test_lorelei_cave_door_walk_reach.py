"""Regression (extended): the step-warp reach must COMPLETE, not just surface.

The planner half (PR #572) already surfaces a walk onto the step-warp tile. But the
executor/verifier half is still broken on main-42a9d90: the ``field.walk_to`` macro drops
``warp_step`` at runtime and passes ``at_tile=(x, y)``, and the builder binds the tile
option to ``field.at_tile``. Stepping onto a step-trigger cave door WARPS the player to
PokemonLeague_LoreleisRoom, so the same-map ``field.at_tile`` postcondition can never
pass; the live incident drained 557/595 frames with ``map_unchanged`` and
``field.at_tile not met (frame_limit)``.

This test asserts the field.executor side: the reach onto the objective's step-warp tile
must be realised as a WARP (``field.warp_done`` + warp dest args), and the ``field.walk_to``
executor must reconstruct the target with ``warp_step=True`` so the runtime plan actually
lands ON the door tile (else the step trigger still never fires).
"""
from types import SimpleNamespace

from test_field_targets_hidden_flags import _state
from test_probe_primitives import snapshot

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus, Interrupt
from pokegent.actions._exec.registry import ExecutorRegistry, VerifierRegistry
from pokegent.actions.field import nav as N
from pokegent.actions.field import verify as FV
from pokegent.actions.field.builder import FieldBuilder
from pokegent.actions.field.macros import FieldMacros
from pokegent.actions.field.targets import plan_target, tile_target
from pokegent.errors import ErrorCode
from pokegent.games.gen3.firered.maps.map_schema import WarpInfo
from pokegent.games.gen3.firered.reader.schemas import StateSnapshot
from pokegent.goals.models import Objective
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.options.models import DecisionFrame
from pokegent.options.registry import BuildContext
from pokegent.pipeline import Observation, Perception, PerceptionKind
from pokegent.state.scenes import SceneResult

FLOOR = 0x3000  # normal floor, elev 3 -> walkable
WALL = 0x3400   # collision, elev 3    -> impassable


def _build(*, grid=None, warp_xy=(3, 1), player_xy=(0, 2)):
    """A 5x5 all-floor map with a step warp on ``warp_xy`` and the player at ``player_xy``."""
    grid = grid or [
        ".....", ".....", ".....",
        ".....",
        ".....",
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
            dest_warp_id=0, dynamic=False, tile_behavior=0x60,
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


def _builder_state(*, warp_xy=(4, 1), player_xy=(4, 4)):
    """Realistic Lorelei-door geometry: the cave door sits at the TOP (4,1) approached from
    the south (player at 4,4) on IndigoPlateau_PokemonCenter_1F (13,0).

    The stock ``_build`` grid (19 columns, offset 7) puts x=4 on the east BORDER ring
    (``border_id``: ``x+7 >= columns-8``), so the door would read unreachable for the wrong
    reason.  Use a wider 31x31 all-floor grid so (4,1) is genuinely interior.
    """
    C = R = 31
    state = _state(())
    blocks = [FLOOR] * (C * R)
    state = state.model_copy(update={
        "identity": state.identity.model_copy(update={
            "group": 13, "number": 0, "name": "IndigoPlateau_PokemonCenter_1F",
        }),
        "grid": state.grid.model_copy(update={
            "columns": C, "rows": R, "blocks": tuple(blocks), "attributes": ((0, 0),),
        }, deep=False),
        "warps": (WarpInfo(
            index=1, x=warp_xy[0], y=warp_xy[1], elevation=0,
            dest_group=1, dest_number=75, dest_name="PokemonLeague_LoreleisRoom",
            dest_warp_id=0, dynamic=False, tile_behavior=0x60,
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


def _obj():
    return ResolvedObjective(
        objective=Objective(objective_id="reach_lorelei", revision=1, kind="reach"),
        target=ResolvedTarget(group=13, number=0, map_name="IndigoPlateau_PokemonCenter_1F",
                              x=4, y=1),
        probes=(),
    )


def _tile_option(state):
    builder = FieldBuilder(field_menu=False, objectives=lambda _g: _obj())
    draft = builder.build(BuildContext(
        snapshot=snapshot().model_copy(update={"map": state}),
        scene=SceneResult(scene_id="field.free", confidence=1, detector="synthetic"),
        goal_id="reach_lorelei",
    ))
    options = [o for o in draft.options
               if o.id.startswith("tile:") and o.facts.get("target", {}).get("x") == 4
               and o.facts.get("target", {}).get("y") == 1]
    assert len(options) == 1, [o.id for o in draft.options]
    return options[0]


def test_reach_step_warp_tile_binds_warp_postcondition():
    """The trait-tile reach option must complete via warp_done (map changes), not at_tile,
    because stepping onto the cave door warps out of this map."""
    state = _builder_state()
    option = _tile_option(state)
    assert option.postcondition_ref == "field.warp_done", option.postcondition_ref
    assert option.executor_args.get("warp_step") is True, option.executor_args
    assert option.executor_args["dest_group"] == 1, option.executor_args
    assert option.executor_args["dest_number"] == 75, option.executor_args


def test_walk_to_reconstructs_step_warp_target():
    """The field.walk_to executor must re-plan with warp_step=True when the destination is
    the objective step-warp tile, so the runtime plan ends ON the door and fires the warp
    (instead of standing adjacent as a pass-through)."""
    state = _builder_state()
    option = _tile_option(state)
    warp_args = {**option.executor_args}
    runtime_target = tile_target(state, warp_args["x"], warp_args["y"],
                                 warp_step=warp_args.get("warp_step") is True)
    assert runtime_target.final == "step", runtime_target.final
    plan = plan_target(N.Navigator(state), N.Navigator(state).search(), runtime_target)
    assert plan is not None, "runtime walk plan must exist onto the step-warp door"
    assert plan.moves and plan.moves[-1].dst == (4, 1), plan.moves


def test_reach_warp_tile_exposes_walk_onto_it():
    """A reach target onto a step-warp tile (3,1) must expose a walk plan onto that tile."""
    state = _build(warp_xy=(3, 1), player_xy=(0, 2))
    nav = N.Navigator(state)
    search = nav.search()

    target = tile_target(state, 3, 1, warp_step=True)
    assert target.final == "step", target.final  # the reach target is a walkable step warp
    plan = plan_target(nav, search, target)
    assert plan is not None, "plan_target must expose a walk onto the step-trigger warp tile"
    assert plan.moves and plan.moves[-1].dst == (3, 1), plan.moves


def test_non_warp_tile_stays_plain_walk():
    """A reach onto an ordinary floor tile is still final=\"none\" (no behaviour change)."""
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
    target = tile_target(state, 3, 1, warp_step=True)
    assert target.final == "none", target.final


def test_pass_through_warp_tile_stays_plain_walk():
    """A warp tile used as a forward-walk pass-through is NEVER a step target.

    Route decider #132 regression guard: b262a67 turned EVERY warp tile into final=\"step\",
    so a pass-through warp tile in a corridor-frontier/forward-walk path only surfacing a
    walk onto the door surfaced as a competing route step (tile:2:1 displaced warp:0:0:0).
    The destination-only scoping must keep a pass-through warp tile at final=\"none\".
    """
    state = _build(warp_xy=(3, 1), player_xy=(0, 2))
    target = tile_target(state, 3, 1)  # no warp_step: this is a pass-through tile
    assert target.final == "none", target.final


def test_step_reach_does_not_promote_other_warp_triggers():
    """Only proven static step warps may use the coordinate-walk transition shortcut."""
    for trigger in ("door", "arrow", "stairs", "none", None):
        state = _build()
        warp = state.warps[0].model_copy(update={"trigger": trigger})
        state = state.model_copy(update={"warps": (warp,)})
        target = tile_target(state, warp.x, warp.y, warp_step=True)
        assert target.final == "none", trigger
        assert "dest" not in target.info, trigger


def test_dynamic_step_warp_does_not_bind_static_destination():
    """MAP_DYNAMIC must remain a typed warp, never a fixed coordinate destination."""
    state = _build()
    warp = state.warps[0].model_copy(update={
        "dynamic": True, "dest_group": 127, "dest_number": 127,
    })
    state = state.model_copy(update={"warps": (warp,)})
    target = tile_target(state, warp.x, warp.y, warp_step=True)
    assert target.final == "none"
    assert "dest" not in target.info


def test_static_step_reach_preserves_destination():
    state = _build()
    warp = state.warps[0]
    target = tile_target(state, warp.x, warp.y, warp_step=True)
    assert target.final == "step"
    assert target.info["dest"] == (warp.dest_group, warp.dest_number)


def test_builder_step_warp_passes_actual_executor_argument_declaration():
    """Before the fix Executor.execute rejected the builder's option before any input."""
    option = _tile_option(_builder_state())
    specs = {spec.ref: spec for spec in FieldMacros().specs()}
    assert option.chooseable
    spec = specs[option.executor_ref]
    args = dict(option.executor_args)
    assert spec.check_args(args) is None
    assert spec.check_args({"x": 1, "y": 2}) is None
    assert spec.check_args({"x": 1, "y": 2, "ordinary_land": True}) is None
    for name, value in (("warp_step", "yes"), ("dest_group", -1), ("dest_number", 256)):
        assert spec.check_args({**args, name: value}) is not None
    assert spec.check_args({**args, "arbitrary": 1}) is not None


def test_step_warp_requires_both_destination_fields():
    macros = FieldMacros()
    for args in (
        {"x": 4, "y": 1, "warp_step": True, "dest_group": 1},
        {"x": 4, "y": 1, "warp_step": True, "dest_number": 75},
        {"x": 4, "y": 1, "dest_group": 1, "dest_number": 75},
    ):
        steps = list(macros.walk_to(SimpleNamespace(args=args)))
        assert len(steps) == 1 and isinstance(steps[0], Interrupt)


def test_step_warp_resolver_rechecks_bound_destination(monkeypatch):
    state = _builder_state()
    option = _tile_option(state)
    macros = FieldMacros()
    observed = []

    def inspect_resolver(ctx, resolve, *, expect_map):
        assert expect_map == (1, 75)
        observed.append(resolve(state, N.Navigator(state)))
        changed = state.model_copy(update={"warps": (state.warps[0].model_copy(
            update={"dest_number": 76}),)})
        observed.append(resolve(changed, N.Navigator(changed)))
        absent = state.model_copy(update={"warps": ()})
        observed.append(resolve(absent, N.Navigator(absent)))
        return ()

    monkeypatch.setattr(macros, "_run", inspect_resolver)
    list(macros.walk_to(SimpleNamespace(args=dict(option.executor_args))))
    assert observed[0].final == "step"
    assert observed[1:] == [None, None]


def test_same_map_step_warp_does_not_use_map_only_coordinate_proof():
    state = _builder_state()
    warp = state.warps[0].model_copy(update={
        "dest_group": state.identity.group, "dest_number": state.identity.number,
    })
    state = state.model_copy(update={"warps": (warp,)})
    target = tile_target(state, warp.x, warp.y, warp_step=True)
    assert target.final == "none"
    assert "dest" not in target.info


def _execution_frame(state, *, sequence=1):
    # The fingerprint is held constant to exercise the separate argument revalidation guard.
    # Both original and fresh options are built by the production FieldBuilder.
    return DecisionFrame(
        decision_id=f"step-warp-{sequence}", run_id="synthetic", snapshot_seq=sequence,
        scene_id="field.free", scene_confidence=1, state_fingerprint="sha256:" + "0" * 64,
        options=(_tile_option(state),),
    )


def _execution_snapshot(state, *, sequence, frames):
    base = snapshot()
    player = base.player.model_copy(update={
        "map_group": state.identity.group, "map_num": state.identity.number,
        "x": state.player.x, "y": state.player.y,
    })
    return StateSnapshot.create(
        rom_profile=base.rom_profile, snapshot_seq=sequence, emulator_frame=frames,
        health=base.health, player=player, flags=base.flags, vars=base.vars, map=state,
    )


class _StepWarpIO:
    """Invented input/observation port: one east step yields a readable destination."""

    def __init__(self, fresh_state, landing):
        self.fresh_state = fresh_state
        self.landing = landing
        self.state = fresh_state
        self.frames = 0
        self.taps = []
        self.revalidations = 0
        self.scene = SceneResult(scene_id="field.free", confidence=1, detector="synthetic")

    def bind_settle(self, settle):
        pass

    def perceive(self, *, decision_id, confirm):
        assert not confirm
        self.revalidations += 1
        obs = self.observe()
        return Perception(
            PerceptionKind.READY, obs.snapshot, obs.scene,
            _execution_frame(self.fresh_state, sequence=2),
        )

    def observe(self):
        return Observation(
            _execution_snapshot(self.state, sequence=2 + self.frames, frames=self.frames),
            self.scene,
        )

    def tap(self, buttons, hold, wait):
        self.taps.append(buttons)
        assert buttons == "right"
        self.frames += hold + wait
        self.state = self.landing

    def advance_frames(self, frames):
        self.frames += frames

    def release_all(self):
        pass


def _execute_step_warp(*, changed=False):
    state = _builder_state(player_xy=(3, 1))
    state = state.model_copy(update={
        "player": state.player.model_copy(update={"facing": "E"}),
    })
    landing = _builder_state(player_xy=(4, 1)).model_copy(update={
        "identity": state.identity.model_copy(update={"group": 1, "number": 75}),
        "warps": (),
    })
    fresh = state
    if changed:
        fresh = state.model_copy(update={
            "warps": (state.warps[0].model_copy(update={"dest_number": 76}),),
        })
    io = _StepWarpIO(fresh, landing)
    executors, verifiers = ExecutorRegistry(), VerifierRegistry()
    for spec in FieldMacros().specs():
        executors.register(spec)
    for spec in FV.verifier_specs():
        verifiers.register(spec)
    executor = Executor(io, executors, verifiers, perceiver=io)
    frame = _execution_frame(state)
    result = executor.execute(frame, frame.options[0].id)
    assert io.revalidations == 1, result
    return result, io


def test_builder_step_warp_executes_and_verifies_arrival():
    result, io = _execute_step_warp()
    assert result.status == ActionStatus.APPLIED, result
    assert result.verified_outcome is True
    assert result.inputs_applied
    assert io.taps == ["right"]
    assert io.frames > 0


def test_builder_step_warp_changed_destination_rejected_without_input():
    result, io = _execute_step_warp(changed=True)
    assert result.status == ActionStatus.REJECTED, result
    assert result.error_code == ErrorCode.E_OPTION_CHANGED
    assert not result.inputs_applied and result.elapsed_frames == 0
    assert io.taps == [] and io.frames == 0
