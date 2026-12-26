"""Issue #949: a walk into a warp whose fade reads as ``scene.unknown`` is not a landing.

Live incident (26.12., main 7e5c0276, run live-1073): a plain ``ctl:walk:N:4`` from
Cerulean City into the Cerulean Cave entrance ended with ``action.verified`` on the first
frame no detector matched. ``controls.moved`` accepted ANY non-movement scene with a usable
read, ``scene.unknown`` included, so the mid-fade state (destination populated, SaveBlock
position (33,21) vs object event (1,12)) became a *verified* walk. The run then saved a
checkpoint on that frame; the reader refused it (``StateRefused``), and the supervisor ended
the run.

The rule, mirroring #879 (Dig/Teleport) and #690/#719 (map fades): a load no detector claims
is not an arrival, and a changed map is an arrival only when the reader's placement is
consistent again (``position_consistent``). A bare UNKNOWN keeps the walk unverified through
the bounded verifier window; a populated-but-inconsistent destination keeps waiting; battle
and dialog takeover started by the walk stay verified.
"""

from types import SimpleNamespace

import pytest
from test_core_field_controls import FREE, _start
from test_free_direct_press import (
    _LoadGame,
    _Perceiver,
    _executor,
    _planner_blind,
    _press,
)

from pokegent.actions._exec.models import ActionStatus
from pokegent.actions.field import controls, direct
from pokegent.pipeline import Observation
from pokegent.state.scenes import SceneResult

UNKNOWN = SceneResult(scene_id="scene.unknown", confidence=0.0, detector="synthetic")


def _player(x=5, y=5, *, consistent=False):
    return SimpleNamespace(x=x, y=y, position_consistent=consistent)


def _obs(scene_id, *, group=3, number=64, x=20, y=30, consistent=True):
    identity = SimpleNamespace(group=group, number=number)
    return SimpleNamespace(
        snapshot=SimpleNamespace(
            usable=True,
            map=SimpleNamespace(identity=identity, player=_player(x, y, consistent=consistent)),
        ),
        scene=SimpleNamespace(scene_id=scene_id),
    )


def _ctx(before, after, scene_id):
    return SimpleNamespace(
        before=before.snapshot, after=after.snapshot,
        scene=SimpleNamespace(scene_id=scene_id),
    )


def _outcome(status, *, verified, failure_reason=None):
    return SimpleNamespace(
        status=ActionStatus(status), verified_outcome=verified,
        failure_reason=failure_reason, reason="",
    )


# -- the verifier: an unknown mid-fade is not a landing ----------------------------------------


def test_the_walk_verifier_never_verifies_an_unknown_mid_fade_frame():
    """The live #949 signature: after the walk step the first matched state is scene.unknown,
    RAM usable, destination populated but placement inconsistent. Old code verified it."""
    before = _obs(FREE.scene_id)
    mid_fade = _obs(UNKNOWN.scene_id, group=1, number=72, x=33, y=21, consistent=False)
    assert controls.moved(_ctx(before, mid_fade, UNKNOWN.scene_id)) is False


def test_a_usable_unknown_frame_with_coherent_coords_is_still_not_a_landing():
    """No detector claimed the scene: even with readable integers it is a fade, not arrival."""
    before = _obs(FREE.scene_id)
    unknown = _obs(UNKNOWN.scene_id, group=1, number=72, x=1, y=12, consistent=True)
    assert controls.moved(_ctx(before, unknown, UNKNOWN.scene_id)) is False


def test_a_movement_arrival_waits_for_placement_conformance():
    """A settled movement scene on the new map is only the arrival with the reader's
    checkpoint-conformance placement, exactly as for Dig/Teleport (#879)."""
    before = _obs(FREE.scene_id)
    mid_fade = _obs(FREE.scene_id, group=1, number=72, x=33, y=21, consistent=False)
    assert controls.moved(_ctx(before, mid_fade, FREE.scene_id)) is False
    landed = _obs(FREE.scene_id, group=1, number=72, x=1, y=12, consistent=True)
    assert controls.moved(_ctx(before, landed, FREE.scene_id)) is True


def test_a_same_map_step_is_unaffected_by_the_placement_gate():
    before = _obs(FREE.scene_id, x=10, y=16, consistent=True)
    after = _obs(FREE.scene_id, x=10, y=15, consistent=True)
    assert controls.moved(_ctx(before, after, FREE.scene_id)) is True


def test_takeover_scenes_started_by_the_walk_stay_verified():
    before = _obs(FREE.scene_id)
    for scene_id in ("battle.entering", "dialog.advance", "menu.open"):
        took_over = _obs(scene_id)
        assert controls.moved(_ctx(before, took_over, scene_id)) is True


# -- the classifier: an unverified unknown outcome is never an arrival -------------------------


def test_classify_an_unknown_mid_fade_outcome_is_interrupted_never_map_changed():
    before = _obs(FREE.scene_id)
    mid_fade = _obs(UNKNOWN.scene_id, group=1, number=72, x=33, y=21, consistent=False)
    unverified = _outcome("uncertain", verified=False)
    assert direct.classify(before, mid_fade, unverified) == direct.INTERRUPTED
    assert direct.classify(before, mid_fade, unverified) != direct.MAP_CHANGED
    # The coherent settled arrival is the real map change.
    landed = _obs(FREE.scene_id, group=1, number=72, x=1, y=12, consistent=True)
    assert direct.classify(before, landed, _outcome("applied", verified=True)) == (
        direct.MAP_CHANGED
    )


# -- through the real executor: a warp whose fade reads unknown --------------------------------


class _UnknownLoadGame(_LoadGame):
    """A warp whose fade emits ``scene.unknown`` frames (no detector matched the callback),
    optionally followed by readable-but-incoherent frames before the coherent landing."""

    def __init__(self, snap, *, fade=4, incoherent=0, cut=None):
        super().__init__(snap, fade=fade, cut=cut)
        self.incoherent = incoherent
        self.incoherent_seen = 0
        self.unknown_seen = 0

    def _readable(self, consistent):
        player = self.snap.map.player.model_copy(update={"position_consistent": consistent})
        state = self.snap.map.model_copy(update={"player": player})
        snap = self.snap.model_copy(update={"map": state})
        return Observation(snap, FREE)

    def observe(self):
        if not self.loading:
            return Observation(self.snap, self.scene)
        if self.cut is not None:
            self.loading = False
            return Observation(self.snap, self.cut)
        if self.fade is None or self.fade_seen < self.fade:
            self.fade_seen += 1
            self.unknown_seen += 1
            return Observation(self.snap, UNKNOWN)
        if self.incoherent_seen < self.incoherent:
            self.incoherent_seen += 1
            return self._readable(consistent=False)
        self.loading = False
        self.landed = True
        return self._readable(consistent=True)


def _press_into_unknown_fade(**kw):
    game = _UnknownLoadGame(_start(), **kw)
    _frame, _adopted, result = _press(game, "N", 1)
    return game, result


def test_a_warp_whose_fade_reads_unknown_is_verified_only_when_landed(monkeypatch):
    _planner_blind(monkeypatch)
    game, result = _press_into_unknown_fade(fade=6)

    assert result.status is ActionStatus.APPLIED, result.reason
    assert result.verified_outcome is True
    assert result.movement_outcome == direct.MAP_CHANGED
    assert game.unknown_seen >= 2 and game.landed  # polled through the unknown fade
    assert game.taps == ["up", "up"]  # one turn, one step: no input during the transition
    assert [s.kind for s in result.input_trace].count("tap") == 2


def test_a_warp_stuck_in_unknown_never_verifies_and_adds_no_input(monkeypatch):
    _planner_blind(monkeypatch)
    game, result = _press_into_unknown_fade(fade=None)

    assert result.status is not ActionStatus.APPLIED
    assert result.verified_outcome is not True
    assert result.movement_outcome != direct.MAP_CHANGED
    assert game.unknown_seen >= 2 and not game.landed
    assert game.taps == ["up", "up"]  # the unknown fade is waited out with no input


def test_an_incoherent_readable_landing_keeps_waiting_then_verifies(monkeypatch):
    _planner_blind(monkeypatch)
    game, result = _press_into_unknown_fade(fade=2, incoherent=3)

    # The walk stays unverified while the destination is readable but incoherent (the live
    # placement mismatch) and is only verified once the placement is consistent again.
    assert result.status is ActionStatus.APPLIED, result.reason
    assert result.verified_outcome is True
    assert result.movement_outcome == direct.MAP_CHANGED
    assert game.incoherent_seen >= 1
    assert game.taps == ["up", "up"]  # no input while the placement settles
