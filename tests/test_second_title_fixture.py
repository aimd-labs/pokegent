"""Exercise the shared synthetic second-title fixture through the plugin seams (#390).

The fixture is the single source of the second title's identity; these tests prove it composes
once, drives a valid observation sequence, and fails closed on an unknown digest. No ROM, no
real title, no support claim.
"""

from __future__ import annotations

import pytest
from second_title_fixture import (
    CAPABILITIES,
    GAME,
    PROFILE_ID,
    ROM,
    SCENE_ID,
    SecondTitlePlugin,
    SecondTitleServices,
    SecondTitleSnapshot,
)

import pokegent.games.observation as observation
import pokegent.games.plugin as plugin

OTHER = b"synthetic-unrelated-rom" * 8


def _admit(plugin_obj, rom=ROM):
    registry = plugin.ReviewedPluginRegistry(enabled=True)
    registry.register(plugin_obj)
    return registry.select(rom_bytes=rom, game=GAME, profile_id=PROFILE_ID)


def test_fixture_identity_is_bounded_and_exact():
    plugin_obj = SecondTitlePlugin()
    descriptor = plugin_obj.descriptor

    assert descriptor.game == GAME
    assert descriptor.profile_id == PROFILE_ID
    assert descriptor.plugin_id == f"{GAME}:{PROFILE_ID}"
    assert descriptor.capabilities == CAPABILITIES
    assert descriptor.rom_sha1 == plugin_obj.descriptor.rom_sha1


def test_fixture_admission_composes_once_and_observes():
    plugin_obj = SecondTitlePlugin()
    selection = _admit(plugin_obj)
    services = selection.services

    assert isinstance(services, SecondTitleServices)
    assert selection.descriptor.capabilities == CAPABILITIES
    assert services.descriptor == selection.descriptor
    assert services.scene_id == SCENE_ID
    assert services.source.read_snapshot().snapshot_seq == 1
    assert [detector.name for detector in services.detectors.detectors] == [
        "second_title_field"
    ]
    assert services.builders.for_scene(SCENE_ID) is not None
    assert plugin_obj.compose_calls == 1

    assert observation.validate_transition(
        services.projection(SecondTitleSnapshot(1)),
        services.projection(SecondTitleSnapshot(2)),
    ) == "sequence_advanced"


def test_fixture_unknown_digest_is_refused_and_never_composes():
    plugin_obj = SecondTitlePlugin()
    with pytest.raises(plugin.PluginRefusal) as caught:
        _admit(plugin_obj, OTHER)

    assert caught.value.code is plugin.RefusalCode.UNKNOWN_IDENTITY
    assert plugin_obj.compose_calls == 0
