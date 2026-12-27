"""SaveBlock1.lastHealLocation and .escapeWarp: the Teleport and Dig destinations (#864 QA).

``src/party_menu.c`` Task_UseDigOrTeleport sends Teleport to
``gSaveBlock1Ptr->lastHealLocation`` and Dig to ``gSaveBlock1Ptr->escapeWarp``
(``Overworld_GetMapHeaderByGroupAndId`` of the WarpData map pair, include/global.h).
The map reader carries both pairs on ``MapState`` so a Dig/Teleport arrival can be
corroborated against the save block instead of accepting any changed map.
"""

import json

import pytest
from test_map_layout_swap import _port, _profile, _read, _rom_image


@pytest.fixture(autouse=True)
def _map_index(tmp_path, monkeypatch):
    index = tmp_path / "invented-map-groups.json"
    index.write_text(
        json.dumps({"group_order": ["Group_000"], "groups": {"Group_000": ["Map_G000_N000"]}})
    )
    monkeypatch.setenv("POKEGENT_MAP_GROUPS", str(index))
    monkeypatch.delenv("POKEGENT_LOCAL_DATA_DIR", raising=False)


HEAL_OFFSET = 0x1C  # profile SaveBlock1.lastHealLocation
ESCAPE_OFFSET = 0x24  # profile SaveBlock1.escapeWarp


def test_save_block_warp_destinations_are_carried_on_the_map_state():
    rom = _rom_image()
    port = _port(rom, warps={HEAL_OFFSET: (3, 9), ESCAPE_OFFSET: (5, 4)})
    state = _read(port, _profile()).state
    assert state.heal_destination == (3, 9)
    assert state.escape_destination == (5, 4)


def test_an_absent_warp_field_is_none_and_does_not_break_the_read():
    """A profile without the WarpData offsets (older profile) yields None: the Dig/Teleport
    arrival then stays uncorroborated (fail closed) instead of raising."""
    profile = _profile()
    save_block = profile.structs["SaveBlock1"]
    fields = {
        name: entry
        for name, entry in save_block.fields.items()
        if name not in ("lastHealLocation", "escapeWarp")
    }
    trimmed = profile.model_copy(
        update={
            "structs": {
                **profile.structs,
                "SaveBlock1": save_block.model_copy(update={"fields": fields}),
            }
        }
    )
    rom = _rom_image()
    state = _read(_port(rom, warps={HEAL_OFFSET: (3, 9), ESCAPE_OFFSET: (5, 4)}), trimmed).state
    assert state.heal_destination is None
    assert state.escape_destination is None
