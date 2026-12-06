"""Shared synthetic second-title fixture for the plugin acceptance rows (#390).

One invented game title, one exact synthetic ROM digest, no ROM file, no real title and no
support claim. The fixture exists so more than one test can exercise the same second title
through the generic registry and observation seams without re-inventing the identity.
"""

from __future__ import annotations

import hashlib

import pokegent.games.observation as observation
import pokegent.games.plugin as plugin

GAME = "crystal-next"
PROFILE_ID = "us-rev0"
CAPABILITIES = frozenset({"snapshot_source", "tournament_tree"})
ROM = b"synthetic-second-title-fixture" * 8


def rom_sha1() -> str:
    return hashlib.sha1(ROM).hexdigest()


class SecondTitlePlugin:
    """A reviewed fake second game; one exact synthetic ROM digest gates admission."""

    def __init__(self) -> None:
        self.compose_calls = 0
        self.descriptor = plugin.GamePluginDescriptor(
            plugin_id=f"{GAME}:{PROFILE_ID}",
            game=GAME,
            profile_id=PROFILE_ID,
            contract_version=1,
            rom_sha1=rom_sha1(),
            capabilities=CAPABILITIES,
        )

    def compose(self):
        self.compose_calls += 1
        return {"scene": "overworld"}


def make_observation(snapshot_seq: int, scene: str):
    """Build a valid generic observation envelope record for the fixture title."""
    return observation.create_observation(
        enabled=True,
        game_id=GAME,
        profile_id=PROFILE_ID,
        snapshot_seq=snapshot_seq,
        restore_epoch=0,
        usable=True,
        payload={"scene": scene},
    )
