"""Synthetic second title admitted by exact digest then run through the generic pipeline (#139).

One invented game title, one synthetic snapshot schema, invented RAM facts. No ROM, no save, no
native runtime, no network is involved. The point of this file is that the shared core perception
path (:class:`pokegent.pipeline.Perceiver`) and the shared versioned SDK facade
(:class:`pokegent.sdk.ChoiceSdk`) route the second title without any title-specific branch: only
plugin-owned objects (snapshot source, detector, builder, projection) differ from the FireRed
path. The FireRed schema type appears only in one deliberately negative control.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

import pokegent.games.gen3.firered.reader.schemas as firered_schemas
from pokegent.games.plugin import (
    GamePluginDescriptor,
    PluginRefusal,
    RefusalCode,
    ReviewedPluginRegistry,
)
from pokegent.options.models import (
    ChoiceResult,
    DecisionFrame,
    Legality,
    Option,
    fingerprint,
)
from pokegent.options.registry import BuildContext, BuilderRegistry, FrameDraft
from pokegent.pipeline import Perceiver, PerceptionKind
from pokegent.sdk import ChoiceSdk, ChoiceSdkRejected
from pokegent.state.scenes import DetectorRegistry, PriorityClass, SceneResult

sys.path.insert(0, str(Path(__file__).resolve().parent))

from second_title_fixture import (  # noqa: E402
    CAPABILITIES,
    GAME,
    PROFILE_ID,
    ROM,
    SecondTitlePlugin,
    make_observation,
)

OTHER = b"synthetic-unrelated-rom" * 8
SCENE_ID = "field.free"


# -- plugin-owned second-title pieces (no FireRed reader type is used for them) -------------------


class SecondTitleSnapshot:
    """A game-owned snapshot type: never a FireRed ``StateSnapshot`` instance.

    It carries exactly the generic attributes the shared pipeline reads (``usable``, ``bag``,
    ``snapshot_seq``). Touching a FireRed-only attribute such as ``health`` is a failure: that
    would mean the core grew a hidden title branch.
    """

    snapshot_seq: int
    restore_epoch: int = 0
    run_id: str = "second-title"
    usable: bool = True
    bag: tuple = ()

    def __init__(self, snapshot_seq: int) -> None:
        object.__setattr__(self, "snapshot_seq", snapshot_seq)

    def __getattr__(self, name):
        raise AssertionError(
            f"the shared core read the FireRed-specific attribute {name!r} of a "
            "second-title snapshot: a title branch leaked into the generic pipeline"
        )


class SecondTitleSource:
    """Yields one pre-authored synthetic snapshot per read; never advances a frame."""

    def __init__(self, *snapshots: SecondTitleSnapshot) -> None:
        self._snapshots = list(snapshots) or [SecondTitleSnapshot(1)]
        self.reads = 0
        self.inputs = 0

    def read_snapshot(self) -> SecondTitleSnapshot:
        self.reads += 1
        return self._snapshots[min(self.reads - 1, len(self._snapshots) - 1)]

    def press(self) -> None:  # pragma: no cover - the pipeline never writes input
        self.inputs += 1


class SecondTitleDetector:
    """Game-owned detector: claims its own scene from its own snapshot type."""

    name = "second_title_field"
    priority = PriorityClass.FIELD
    specificity = 0

    def detect(self, snapshot: SecondTitleSnapshot) -> SceneResult | None:
        if not isinstance(snapshot, SecondTitleSnapshot):
            return None
        return SceneResult(scene_id=SCENE_ID, confidence=1.0, detector=self.name)


class SecondTitleBuilder:
    """Game-owned builder: offers exactly one legal synthetic option."""

    def build(self, ctx: BuildContext) -> FrameDraft:
        return FrameDraft(
            options=(
                Option(
                    id="wait",
                    label="Wait",
                    legality=Legality.LEGAL,
                    executor_ref="second_title.wait",
                ),
            ),
            state_fingerprint=fingerprint(ctx.scene.scene_id),
        )


class SecondTitleProjection:
    """Game-owned observation factory bound to the admitted descriptor identity."""

    def __init__(self, descriptor: GamePluginDescriptor) -> None:
        self._descriptor = descriptor

    def __call__(self, snapshot: SecondTitleSnapshot):
        return make_observation(snapshot.snapshot_seq, SCENE_ID)


# -- helpers ------------------------------------------------------------------------------------


def _firered_snapshot(snapshot_seq: int):
    """A FireRed-typed unusable snapshot: the shared pipeline must pause it as INVALID."""
    return firered_schemas.StateSnapshot.create(
        rom_profile=PROFILE_ID,
        snapshot_seq=snapshot_seq,
        emulator_frame=0,
        health=firered_schemas.Health(
            valid=False,
            read_errors=(
                firered_schemas.ReadError(
                    subsystem="test", code="invalid", message="invented"
                ),
            ),
        ),
    )


def _admit(*, game: str = GAME, profile_id: str = PROFILE_ID, rom: bytes = ROM):
    plugin = SecondTitlePlugin()
    registry = ReviewedPluginRegistry(enabled=True)
    registry.register(plugin)
    selection = registry.select(rom_bytes=rom, game=game, profile_id=profile_id)
    return selection, plugin


def _perceive(snapshot, decision_id: str = "dec-second"):
    source = SecondTitleSource(snapshot)
    detectors = DetectorRegistry([SecondTitleDetector()])
    builders = BuilderRegistry()
    builders.register_scenes((SCENE_ID,), SecondTitleBuilder())
    perceiver = Perceiver(source, detectors, builders, run_id="second-title")
    return perceiver, perceiver.perceive(decision_id)


# -- the acceptance rows -------------------------------------------------------------------------


def test_second_title_admission_refuses_every_foreign_identity_and_never_composes():
    plugin = SecondTitlePlugin()
    registry = ReviewedPluginRegistry(enabled=True)
    registry.register(plugin)

    with pytest.raises(PluginRefusal) as unknown:
        registry.select(rom_bytes=OTHER, game=GAME, profile_id=PROFILE_ID)
    with pytest.raises(PluginRefusal) as mismatched_game:
        registry.select(rom_bytes=ROM, game="emerald-next", profile_id=PROFILE_ID)
    with pytest.raises(PluginRefusal) as mismatched_profile:
        registry.select(rom_bytes=ROM, game=GAME, profile_id="jp-rev1")

    assert unknown.value.code is RefusalCode.UNKNOWN_IDENTITY
    assert mismatched_game.value.code is RefusalCode.PROFILE_MISMATCH
    assert mismatched_profile.value.code is RefusalCode.PROFILE_MISMATCH
    assert plugin.compose_calls == 0


def test_second_title_runs_through_the_shared_pipeline_without_core_branches():
    selection, plugin = _admit()
    assert selection.descriptor.capabilities == CAPABILITIES

    perceiver, perception = _perceive(SecondTitleSnapshot(1))

    assert perception.kind is PerceptionKind.READY
    assert perception.scene.scene_id == SCENE_ID
    assert perception.frame is not None
    assert perception.frame.snapshot_seq == 1
    assert perceiver.source.reads == 1
    assert perceiver.source.inputs == 0
    assert plugin.compose_calls == 1

    # The core pipeline stays title-agnostic: the game-owned snapshot type was never a FireRed
    # ``StateSnapshot``.
    assert not isinstance(perception.snapshot, firered_schemas.StateSnapshot)

    # A FireRed-typed unusable snapshot still pauses INVALID through the same shared path.
    _, refused = _perceive(_firered_snapshot(1), decision_id="dec-foreign")
    assert refused.kind is PerceptionKind.INVALID


def test_shared_pipeline_has_no_second_title_branch():
    """The core pipeline module never references the second title's game or profile identity."""
    import pokegent.pipeline as pipeline_module

    source_text = Path(pipeline_module.__file__).read_text(encoding="utf-8")

    assert GAME not in source_text
    assert PROFILE_ID not in source_text
    assert "SecondTitle" not in source_text


def test_second_title_projection_feeds_the_choice_sdk_without_a_core_branch():
    selection, _ = _admit()
    projection = SecondTitleProjection(selection.descriptor)

    sdk = ChoiceSdk(selection, enabled=True)
    sdk.observe(projection(SecondTitleSnapshot(1)))
    frame = DecisionFrame(
        decision_id="dec-second",
        run_id="second-title",
        snapshot_seq=1,
        scene_id=SCENE_ID,
        scene_confidence=1.0,
        state_fingerprint="sha256:" + "0" * 64,
        options=(
            Option(
                id="wait",
                label="Wait",
                legality=Legality.LEGAL,
                executor_ref="second_title.wait",
            ),
        ),
    )
    offer = sdk.offer(frame)
    assert [choice.option_id for choice in offer.options] == ["wait"]
    accepted = sdk.submit(ChoiceResult(option_id="wait", decision_id="dec-second"))
    assert accepted.option_id == "wait"

    # The facade stays bound to the admitted identity: a non-envelope observation is refused.
    with pytest.raises(ChoiceSdkRejected):
        sdk.observe(object())
    # A second observation for the same title advances normally (no hidden title branch).
    sdk.observe(make_observation(2, SCENE_ID))
