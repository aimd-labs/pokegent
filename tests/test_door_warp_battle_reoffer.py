"""RED-first probe: a step-trigger CAVE DOOR warp (the Dotted Hole approach kind) accepted and
then interrupted by a wild-battle message on the approach must still be re-offered in the
post-battle field.free frame and land once the battle ends -- mirroring issue #611's live
evidence (warp:3:61:0 on SixIsland_RuinValley, interrupted by 'Wild MEOWTH Lv43 appeared').

The existing guarded cases reuse the LADDER step-warp from test_field_warp_trigger_seam.  This
guards the cave-door variant (the actual Dotted Hole warp kind) with the same proven harness and
runner, so the only changed axis is the warp's tile behavior/kind.  A cave door is a read-only,
step-triggered warp reached by walking onto it -- materially the same loop re-arm path as the
ladder.
"""

from test_field_warp_trigger_seam import DEST, _source_state
from test_lorelei_cave_door_walk_reach import _execution_snapshot
from test_warp_battle_interrupt import _runner

from pokegent.actions.field.builder import FieldBuilder
from pokegent.games.gen3.firered.maps.map_behaviors import MB
from pokegent.options.models import ChoiceResult, Legality, Option
from pokegent.options.registry import BuildContext
from pokegent.pipeline import Observation, Perception, PerceptionKind
from pokegent.state.scenes import SceneResult

WARP_ID = "warp:90:1:1"
BATTLE_ID = "battle_continue"


class _DoorApproach:
    """Step-trigger cave door warp at (2,1) in the ladder fixture's exact geometry; player one
    tile south (2,2).  The single approach step onto the door is interrupted by one wild battle
    (land_after=1), then re-attempted and must land."""

    def __init__(self):
        state = _source_state()
        # Convert the single readable ladder row into the Dotted Hole cave-door kind.
        warp = state.warps[0].model_copy(
            update={"tile_behavior": MB["MB_CAVE_DOOR"], "tile_kind": "cave_door",
                    "trigger": "step"})
        self.source = state.model_copy(update={"warps": (warp,)})
        self.state = self.source
        self.frames = 0
        self.battles = 0
        self.in_battle = False
        self.taps = []
        self.builder = FieldBuilder(field_menu=False)

    def bind_settle(self, _settle):
        pass

    def bind_goal(self, _goal):
        pass

    def observe(self):
        snap = _execution_snapshot(self.state, sequence=self.frames + 1, frames=self.frames)
        player = snap.player.model_copy(update={"money": self.battles})
        snap = snap.model_copy(update={
            "player": player,
            "map": None if self.in_battle else self.state,
        })
        scene_id = "battle.message" if self.in_battle else "field.free"
        return Observation(snap, SceneResult(scene_id=scene_id, confidence=1))

    def perceive(self, decision_id, previous=None, recent_failed=(), *, confirm=True):
        obs = self.observe()
        if self.in_battle:
            options = (
                Option(id=BATTLE_ID, label="Continue", legality=Legality.LEGAL,
                       executor_ref="test.finish_battle"),
            )
            fingerprint = "sha256:" + f"{self.frames:064x}"
        else:
            draft = self.builder.build(BuildContext(snapshot=obs.snapshot, scene=obs.scene))
            options = draft.options
            fingerprint = draft.state_fingerprint
        from pokegent.options.models import DecisionFrame
        frame = DecisionFrame.from_options(
            options, decision_id=decision_id, run_id="synthetic",
            snapshot_seq=obs.snapshot.snapshot_seq, goal_id="reach", goal_revision=1,
            scene_id=obs.scene.scene_id, scene_confidence=1, state_fingerprint=fingerprint)
        return Perception(PerceptionKind.READY, obs.snapshot, obs.scene, frame)

    def decide(self, frame):
        if self.in_battle:
            option_id = BATTLE_ID
        else:
            option_id = WARP_ID
        return ChoiceResult(option_id=option_id)

    def tap(self, buttons, hold, wait):
        self.taps.append(buttons)
        self.frames += hold + wait
        if self.in_battle:
            assert buttons == "a"
            self.battles += 1
            self.in_battle = False
            if self.battles == 1:
                self.state = self.source.model_copy(update={"player": _player(2, 1)})
            return
        assert buttons == "up"
        if self.state.player.y == 1:
            self.state = __import__("test_field_warp_trigger_seam", fromlist=["_state"]) \
                ._state((), identity=DEST)
        else:
            self.in_battle = True

    def release_all(self):
        pass


def _player(x, y):
    from test_field_warp_trigger_seam import _player as p
    return p(x, y)


def test_cave_door_warp_battle_interrupted_re_offered_and_lands():
    import pokegent.events as ev
    io = _DoorApproach()
    events = ev.MemoryEventLog("synthetic")
    _runner(io, events).run()
    # ONE mid-approach battle, then the cave-door warp is re-offered and verified (lands).
    assert io.battles == 1, io.taps
    assert list(io.taps) == ["up", "a", "up"], io.taps
    assert any(
        e.details.get("option_id") == WARP_ID and e.details.get("verified") is True
        for e in events.of_type(ev.EventType.ACTION_VERIFIED)
    ), "cave-door warp must be re-offered and land after the mid-approach battle interrupt"
