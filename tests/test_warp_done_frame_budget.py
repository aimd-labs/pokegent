"""Issue live-0652 / #576 (EXECUTION half): the E4 Lorelei door warp must SURVIVE the
``field.warp_done`` postcondition frame window.

The step-warp is emitted and selectable (emission fixed by #574/#577/#590/#591/#596), but
choosing it returns ``E_POSTCONDITION_NOT_MET(frame_limit); warp_done not met; map_unchanged``.
The walk completes (the avatar lands on the Lorelei door tile in Indigo Plateau PC 1F), yet the
building door's white-fade + destination-map load takes longer than the ``warp_done`` verifier
window, so the executor gives up while ``after.map == before.map`` (map_unchanged).

RED: a coordinate step-warp whose transition completes just past the registered ``warp_done``
window is reported unsatisfied (frame budget too small), and reaching the destination via the
coordinate path was bled by a missing ``dest_warp`` arg (warp_done could never pass).
GREEN: the window covers the full transition, and the destination-key verification no longer
depends on a ``dest_warp`` that the coordinate step-warp path does not bind.
"""
import types

from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.registry import VerifyContext
from pokegent.actions.field import builder as B
from pokegent.actions.field import verify as FV
from pokegent.games.gen3.firered.maps.map_schema import (
    MapGrid,
    MapIdentity,
    MapLayoutInfo,
    MapState,
    PlayerPlacement,
)
from pokegent.games.gen3.firered.reader.schemas import (
    FlagSet,
    Health,
    Player,
    StateSnapshot,
    VarTable,
)
from pokegent.pipeline import Observation
from pokegent.state.scenes import SceneResult

# A building door (E4/Pokemon Center) warp fades to a fresh map: the destination key is not
# readable until well after the avatar lands on the tile.  This is the transition the
# warp_done verifier must keep polling past.
DOOR_TRANSITION_FRAMES = 180
PC_SOURCE = (13, 0)  # IndigoPlateau_PokemonCenter_1F
LORELEI = (1, 75)  # PokemonLeague_LoreleisRoom


def _map(key: tuple[int, int], name: str) -> MapState:
    w = h = 5
    columns = rows = w + 14
    identity = MapIdentity(
        group=key[0], number=key[1], name=name, layout_id=1, region_section_id=0,
        map_type=0, map_type_name="indoor", weather=0, cave=0, floor_num=0,
        battle_type=0, music=0, biking_allowed=False, allow_escaping=False,
        allow_running=True, identity_verified=True,
    )
    layout = MapLayoutInfo(
        width=w, height=h, border_width=1, border_height=1, border=(0,),
        primary_tileset=0, secondary_tileset=0, layout_ptr=0,
    )
    player = PlayerPlacement(
        save_x=2, save_y=4, avatar_x=2, avatar_y=4, prev_x=2, prev_y=4, x=2, y=4,
        position_consistent=True, facing="N", elevation=0, object_event_id=0,
        avatar_flags=0, surfing=False, underwater=False, biking=False,
        controllable_flag=True, forced=False, moving=False, tile_transition_state=0,
        running_state=0,
    )
    return MapState(
        identity=identity,
        layout=layout,
        grid=MapGrid(
            columns=columns, rows=rows,
            blocks=tuple([0] * (columns * rows)), attributes=((0, 0),),
        ),
        player=player,
        warps=(),
    )


def _snapshot(map_state: MapState) -> StateSnapshot:
    p = Player(name="Hermes", gender="male", tid=0, sid=0,
               map_group=map_state.identity.group, map_num=map_state.identity.number,
               map_layout_id=1, x=2, y=4, money=0, coins=0)
    return StateSnapshot.create(
        rom_profile="synthetic", snapshot_seq=1, emulator_frame=0,
        player=p,
        health=Health(valid=True, read_errors=()),
        flags=FlagSet(set_ids=()),
        vars=VarTable(nonzero=()),
        map=map_state,
    )


def _scene() -> SceneResult:
    return SceneResult(scene_id="field.overworld", confidence=1, detector="synthetic")


class _Clock:
    def __init__(self) -> None:
        self.frame = 0


class _Actor:
    def __init__(self, clock: _Clock) -> None:
        self.clock = clock
        self.min_fps = 60
        self.wall_slack_s = 30.0

    def advance_frames(self, n: int) -> None:
        self.clock.frame += n

    def release_all(self) -> None:
        pass


class _Perceiver:
    """Simulates the door transition: the destination map becomes readable at ``flip_frame``."""

    def __init__(self, clock: _Clock, flip_frame: int,
                 start: StateSnapshot, dest: StateSnapshot) -> None:
        self.clock = clock
        self.flip_frame = flip_frame
        self.start_snapshot = start
        self.dest_snapshot = dest

    def bind_settle(self, settle) -> None:
        pass

    def _obs(self) -> Observation:
        m = (
            self.dest_snapshot.map if self.clock.frame >= self.flip_frame
            else self.start_snapshot.map
        )
        return Observation(self.start_snapshot.model_copy(update={"map": m}), _scene())

    def observe(self, previous=None) -> Observation:
        return self._obs()

    def observe_if_changed(self, previous=None, *, mode="wait") -> Observation:
        return self._obs()

    def probe_hint_matches(self, hint, previous=None) -> bool:
        return None


def _warp_spec():
    by_ref = {spec.ref: spec for spec in FV.verifier_specs()}
    assert B.PC_WARP in by_ref
    return by_ref[B.PC_WARP]


def _holds(spec, before: StateSnapshot):
    def _pred(obs: Observation) -> bool:
        ctx = VerifyContext(
            before=before,
            after=obs.snapshot,
            scene=obs.scene,
            # tile-coordinate step-warp args, exactly as builder binds them (no dest_warp).
            option=types.SimpleNamespace(id="tile", facts={}),
            frame=None,
            args={"dest_group": LORELEI[0], "dest_number": LORELEI[1]},
        )
        try:
            return bool(spec.predicate(ctx))
        except Exception:
            # mirror Executor.holds: a buggy/late predicate is "not verified", never a crash
            return False
    return _pred


def test_e4_door_step_warp_completes_within_warp_done_window():
    """RED (budget): a door step-warp resolving at DOOR_TRANSITION_FRAMES must be verified, not
    dropped as E_POSTCONDITION_NOT_MET(frame_limit)/map_unchanged."""
    spec = _warp_spec()
    before = _snapshot(_map(PC_SOURCE, "IndigoPlateau_PokemonCenter_1F"))
    dest = _snapshot(_map(LORELEI, "PokemonLeague_LoreleisRoom"))
    assert before.map is not None and dest.map is not None

    clock = _Clock()
    actor = _Actor(clock)
    perceiver = _Perceiver(clock, DOOR_TRANSITION_FRAMES, before, dest)
    executor = Executor(actor, executors={}, verifiers=None, perceiver=perceiver)
    outcome = executor.wait_until(
        _holds(spec, before),
        max_frames=spec.max_frames,
        max_wall_s=spec.max_wall_s,
        chunk=spec.check_every,
        initial=perceiver.observe(),
    )
    # A real E4 door warp must verify once the destination map loads.
    assert outcome.satisfied, (
        f"warp_done dropped {spec.ref}: {outcome.reason}; "
        "door white-fade transition outlives the verifier frame window"
    )


def test_coordinate_step_warp_reaching_dest_is_verified_without_dest_warp():
    """A coordinate step-warp reaching the destination map must verify on the destination key
    alone; it must NOT crash on a ``dest_warp`` the builder does not bind (that would keep
    warp_done permanently unverified even after the map flips)."""
    before = _snapshot(_map(PC_SOURCE, "IndigoPlateau_PokemonCenter_1F"))
    dest = _snapshot(_map(LORELEI, "PokemonLeague_LoreleisRoom"))
    ctx = VerifyContext(
        before=before, after=dest, scene=_scene(),
        option=types.SimpleNamespace(id="tile", facts={}), frame=None,
        args={"dest_group": LORELEI[0], "dest_number": LORELEI[1]},  # no dest_warp
    )
    assert FV.warp_done(ctx) is True, FV.warp_failure_reason(ctx)
