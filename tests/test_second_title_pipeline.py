"""Synthetic second title admitted by exact digest then run through the generic pipeline (#139).

One invented game title, one synthetic snapshot schema, invented RAM facts. No ROM, no save, no
native runtime, no network is involved. The point of this file is that the shared core perception
path (:class:`pokegent.pipeline.Perceiver`) and the shared versioned SDK facade
(:class:`pokegent.sdk.ChoiceSdk`) consume the exact plugin-owned services composed after
admission, without any title-specific branch. The FireRed schema type appears only in one
deliberately negative control.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import pytest

import pokegent.games.gen3.firered.reader.schemas as firered_schemas
from pokegent.games.plugin import (
    PluginRefusal,
    RefusalCode,
    ReviewedPluginRegistry,
)
from pokegent.options.models import ChoiceResult
from pokegent.options.registry import BuilderRegistry
from pokegent.pipeline import Perceiver, PerceptionKind
from pokegent.sdk import ChoiceSdk, ChoiceSdkRejected
from pokegent.state.scenes import DetectorRegistry

sys.path.insert(0, str(Path(__file__).resolve().parent))

from second_title_fixture import (  # noqa: E402
    CAPABILITIES,
    GAME,
    PROFILE_ID,
    ROM,
    SCENE_ID,
    SecondTitlePlugin,
    SecondTitleSnapshot,
    SecondTitleSource,
)

OTHER = b"synthetic-unrelated-rom" * 8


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


def _admit(
    *,
    game: str = GAME,
    profile_id: str = PROFILE_ID,
    rom: bytes = ROM,
    snapshots: tuple[SecondTitleSnapshot, ...] | None = None,
):
    plugin = SecondTitlePlugin(snapshots=snapshots)
    registry = ReviewedPluginRegistry(enabled=True)
    registry.register(plugin)
    selection = registry.select(rom_bytes=rom, game=game, profile_id=profile_id)
    return selection, plugin


def _perceive(selection, decision_id: str = "dec-second"):
    """Build the shared Perceiver from the admitted service bundle, not local replacements."""
    services = selection.services
    perceiver = Perceiver(
        services.source, services.detectors, services.builders, run_id="second-title"
    )
    return perceiver, perceiver.perceive(decision_id)


def _combined(selection):
    """Run the admitted services through Perceiver, projection, ChoiceSdk offer and submit."""
    _, perception = _perceive(selection)
    assert perception.kind is PerceptionKind.READY
    assert perception.frame is not None
    assert selection.services.source.reads == 1
    assert selection.services.source.inputs == 0

    sdk = ChoiceSdk(selection, enabled=True)
    sdk.observe(selection.services.projection(perception.snapshot))
    offer = sdk.offer(perception.frame)
    assert [choice.option_id for choice in offer.options] == ["wait"]
    accepted = sdk.submit(
        ChoiceResult(option_id="wait", decision_id=perception.frame.decision_id)
    )
    return sdk, offer, accepted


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
    selection, plugin = _admit(snapshots=(SecondTitleSnapshot(1),))
    assert selection.descriptor.capabilities == CAPABILITIES
    services = selection.services

    perceiver, perception = _perceive(selection)

    assert perception.kind is PerceptionKind.READY
    assert perception.scene.scene_id == SCENE_ID
    assert perception.frame is not None
    assert perception.frame.snapshot_seq == 1
    assert plugin.compose_calls == 1

    # The Perceiver consumed the admitted bundle itself, not an independently rebuilt one.
    assert perceiver.source is services.source
    assert perceiver.detectors is services.detectors
    assert perceiver.builders is services.builders
    assert services.source.reads == 1
    assert services.source.inputs == 0

    # The core pipeline stays title-agnostic: the game-owned snapshot type was never a FireRed
    # ``StateSnapshot``.
    assert not isinstance(perception.snapshot, firered_schemas.StateSnapshot)

    # A FireRed-typed unusable snapshot still pauses INVALID through the same shared path.
    foreign, _ = _admit(snapshots=(_firered_snapshot(1),))
    _, refused = _perceive(foreign, decision_id="dec-foreign")
    assert refused.kind is PerceptionKind.INVALID


def test_shared_pipeline_has_no_second_title_branch():
    """The core pipeline module never references the second title's game or profile identity."""
    import pokegent.pipeline as pipeline_module

    source_text = Path(pipeline_module.__file__).read_text(encoding="utf-8")

    assert GAME not in source_text
    assert PROFILE_ID not in source_text
    assert "SecondTitle" not in source_text


def test_second_title_projection_feeds_the_choice_sdk_without_a_core_branch():
    selection, _ = _admit(snapshots=(SecondTitleSnapshot(1),))

    sdk, offer, accepted = _combined(selection)

    assert [choice.option_id for choice in offer.options] == ["wait"]
    assert accepted.option_id == "wait"

    # The facade stays bound to the admitted identity: a non-envelope observation is refused.
    with pytest.raises(ChoiceSdkRejected):
        sdk.observe(object())
    # A second observation for the same title advances normally (no hidden title branch).
    sdk.observe(selection.services.projection(SecondTitleSnapshot(2)))


def test_combined_flow_fails_when_the_admitted_service_wiring_is_broken():
    """Negative control: the admitted detector/builder wiring makes the combined row pass."""
    selection, _ = _admit(snapshots=(SecondTitleSnapshot(1),))
    disconnected_source = replace(
        selection,
        services=replace(
            selection.services, source=SecondTitleSource(_firered_snapshot(1))
        ),
    )
    missing_detector = replace(
        selection,
        services=replace(selection.services, detectors=DetectorRegistry([])),
    )
    missing_builder = replace(
        selection,
        services=replace(selection.services, builders=BuilderRegistry()),
    )

    for broken in (disconnected_source, missing_detector, missing_builder):
        with pytest.raises(AssertionError):
            _combined(broken)
