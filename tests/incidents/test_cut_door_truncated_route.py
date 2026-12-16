"""Private incident fixture. Edit EXPECTED and the engine fix, keep this loader."""
import json
import os
from pathlib import Path

import pytest

EXPECTED = 'cut_door:walk:24:26'
FIXTURE = Path(__file__).parent / 'cut_door_truncated_route'


def test_expected_legal_option():
    if not os.environ.get("FIRERED_ROM_PATH"):
        pytest.skip("FIRERED_ROM_PATH is unset; offline map options require the owner's ROM")
    if not EXPECTED:
        pytest.fail("Edit EXPECTED to the missing option id or label substring, then record RED")

    from pokegent.actions import FamilyConfig, Registries, register_all
    from pokegent.games.gen3.firered.maps.map_data import MapReader
    from pokegent.games.gen3.firered.maps.world import WorldAdapter
    from pokegent.games.gen3.firered.navigation import make_navigation_services
    from pokegent.games.gen3.firered.reader.memory_port import SnapshotMemoryReader
    from pokegent.games.gen3.firered.reader.reader import FireRedReader
    from pokegent.games.gen3.firered.rom.conformance import load_mgba_state_ram
    from pokegent.games.gen3.firered.rom.rom_data import identify_rom_file, require_supported
    from pokegent.goals.validate import validate
    from pokegent.options.models import Legality
    from pokegent.options.registry import BuildContext
    from pokegent.state.evidence import UiEvidenceReader

    rom_path = Path(os.environ["FIRERED_ROM_PATH"])
    profile = require_supported(identify_rom_file(rom_path))
    rom = rom_path.read_bytes()
    ram = load_mgba_state_ram(FIXTURE / "state.state")
    port = SnapshotMemoryReader({
        0x08000000: rom,
        0x03000000: ram.read_range(0x03000000, 0x8000),
        0x02000000: ram.read_range(0x02000000, 0x40000),
    })
    snapshot = FireRedReader(port, profile).read_snapshot()
    if not snapshot.usable:
        pytest.fail("Saved RAM is unusable: " + str(snapshot.health.read_errors))
    map_result = MapReader(port, profile).read()
    if not map_result.usable:
        pytest.fail("Saved map is unreadable: " + str(map_result.errors))
    snapshot = snapshot.with_ui(UiEvidenceReader(port, profile).read()).with_map(map_result.state)
    objective_data = json.loads((FIXTURE / "objective.json").read_text())
    navigation = make_navigation_services(
        rom, profile, events=None, needs_directory=bool(objective_data)
    )
    resolved = None
    if objective_data:
        verdict = validate(objective_data, directory=navigation.directory)
        if not verdict.ok:
            pytest.fail("Saved objective cannot be resolved: " + str(verdict.as_dicts()))
        resolved = verdict.resolved
    objective = resolved.objective if resolved else None
    event = json.loads((FIXTURE / "options.json").read_text())
    scene_id = event.get("scene_id")
    if scene_id not in ("field.free", "field.darkness", "field.trainer_vision", "menu.fly_map"):
        pytest.fail("This loader covers field options; capture a field options.built event first")
    world = WorldAdapter(rom, profile)
    registries = Registries.new()
    register_all(registries, FamilyConfig(
        objectives=lambda goal_id: resolved,
        graph=navigation.graph,
        navigation=navigation.navigation,
        options={"field": {"world": world, "tables": world.tables}},
    ))
    scene = registries.detectors.detect(snapshot)
    if scene.scene_id != scene_id or scene.busy:
        pytest.fail(
            f"Checkpoint scene {scene.scene_id} differs from event {scene_id}; recapture RAM"
        )
    frame = registries.builders.build(BuildContext(
        snapshot=snapshot, scene=scene,
        goal_id=objective.objective_id if objective else None,
        goal_revision=objective.revision if objective else None,
        objective=objective.rationale if objective else None,
        objective_kind=objective.kind if objective else None,
        forbid=tuple(objective.forbid) if objective else (),
    ), "incident")
    if frame is None:
        pytest.fail("No field builder registered for the saved scene")
    legal = [
        (option.id, option.label) for option in frame.options if option.legality == Legality.LEGAL
    ]
    assert any(EXPECTED == option_id or EXPECTED.casefold() in label.casefold()
               for option_id, label in legal), f"Expected {EXPECTED!r} among LEGAL options: {legal}"
