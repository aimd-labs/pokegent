"""Regression: a standing player on an only-partially-readable map must not
stall forever in a busy ``field.free`` (E_BUSY_STUCK / RUN_CHURN).

Symptom (Three Island Dunsparce Tunnel): the composite MapReader deterministically
fails to assemble a full MapState for the cave, so ``snapshot.map`` is None every
frame. ``evidence.classify`` routes that to the ``map_unavailable`` branch (0.8,
busy=True), the runner busy-waits and never settles (busy_stuck_limit=20), no
decision frame is ever emitted, and the supervisor auto-continues -> RUN_CHURN.

The fix contract: when the callback is the controllable overworld (CB2_Overworld),
the field is clean (no fade / no move / no turn / no forced movement) and the
script is shut down with controls free, a missing or partial map must not keep
the scene BUSY. The player is standing and can act; the classifier must return a
non-busy ``field.free`` so the runner emits a decision frame within
``busy_stuck_limit * busy_wait_frames``.

Synthetic, no ROM.
"""

from __future__ import annotations

from pokegent.actions import Registries, register_all
from pokegent.games.gen3.firered.reader.schemas import (
    FlagSet,
    Health,
    Player,
    StateSnapshot,
    VarTable,
)
from pokegent.games.gen3.firered.reader.ui_schemas import (
    FieldEvidence,
    FnRef,
    MainEvidence,
    MenuEvidence,
    ScriptEvidence,
    TaskEvidence,
    TextEvidence,
    UiEvidence,
)


def _tunnel_like_snapshot() -> StateSnapshot:
    """A clean, controllable overworld frame whose map assembly failed (map=None)."""
    cb = FnRef(ptr=0x08100001, name="CB2_Overworld", verified=True, thumb_rom=True)
    ui = UiEvidence(
        valid=True,
        callback_id="CB2_Overworld",
        main=MainEvidence(valid=True, confidence=1.0, callback2=cb, in_battle=False),
        tasks=TaskEvidence(valid=True, confidence=1.0, active=(), signatures=(), count=0),
        text=TextEvidence(valid=True, confidence=1.0),
        script=ScriptEvidence(valid=True, confidence=1.0, running=False),
        menu=MenuEvidence(valid=True, confidence=1.0),
        field=FieldEvidence(
            valid=True,
            confidence=1.0,
            fade_active=False,
            moving=False,
            turning=False,
            forced_movement=False,
            prevent_step=False,
        ),
        confidence={"main": 1.0, "tasks": 1.0, "menu": 1.0, "field": 1.0},
    )
    return StateSnapshot.create(
        rom_profile="firered-us-rev0",
        snapshot_seq=1,
        health=Health(valid=True),
        player=Player(
            name="Test",
            gender="male",
            tid=0,
            sid=0,
            map_group=1,
            map_num=1,
            map_layout_id=0,
            x=3,
            y=4,
            money=0,
            coins=0,
        ),
        flags=FlagSet(),
        vars=VarTable(),
        ui=ui,
        # map is deliberately omitted: the full MapReader rejected the cave map,
        # so snapshot.map stays None (the only-partially-readable partial map).
    )


def test_field_free_map_unavailable_is_not_persistent_busy():
    regs = Registries.new()
    register_all(regs)
    result = regs.detectors.detect(_tunnel_like_snapshot())
    assert result is not None
    assert result.scene_id == "field.free"
    # The runner's busy-wait (busy_stuck_limit=20 * busy_wait_frames=120) must never
    # become an endless busy barrier: a standing player with free controls is
    # decision-ready even when the full map is unavailable.
    assert result.busy is False
    assert result.evidence.get("phase") == "map_unavailable"
