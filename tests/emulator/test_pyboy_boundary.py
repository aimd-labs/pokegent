"""ROM-free controls for the legacy PyBoy wrapper; not native Gen 1 acceptance."""

import os
from unittest.mock import MagicMock, call

import pytest

from pokegent.emulator import (
    EmulatorError,
    InputRejected,
    MemoryAccessError,
    PyBoyEmulator,
    RomWriteForbidden,
)


@pytest.fixture
def backend():
    emu = PyBoyEmulator()
    core = MagicMock()
    emu._pyboy = core
    return emu, core


def test_pyboy_press_holds_requested_frames_and_releases(backend):
    emu, core = backend
    emu.press("A", 3)
    assert core.mock_calls == [
        call.button_press("a"),
        call.tick(),
        call.tick(),
        call.tick(),
        call.button_release("a"),
    ]
    assert emu.frame_count == 3


def test_pyboy_releases_on_tick_error(backend):
    emu, core = backend
    core.tick.side_effect = [None, RuntimeError("synthetic tick failure")]
    with pytest.raises(RuntimeError, match="synthetic tick failure"):
        emu.press("b", 3)
    core.button_release.assert_called_once_with("b")
    assert emu.frame_count == 1


@pytest.mark.parametrize("button", ["l", "a b", "turbo", None, ["a", "b"]])
def test_pyboy_rejects_bad_single_buttons_before_input(backend, button):
    emu, core = backend
    with pytest.raises(InputRejected):
        emu.press(button)
    assert core.mock_calls == []


@pytest.mark.parametrize("frames", [0, -1, True, 1.5, "2", None])
def test_pyboy_rejects_bad_hold_before_input(backend, frames):
    emu, core = backend
    with pytest.raises(ValueError):
        emu.press("a", frames)
    assert core.mock_calls == []


def test_pyboy_reads_exact_little_endian_values_and_last_address(backend):
    emu, core = backend
    memory = bytearray(0x10000)
    memory[0xC100:0xC104] = b"\x01\x23\x45\x67"
    memory[0xFFFF] = 0xAB
    core.memory.__getitem__.side_effect = memory.__getitem__
    assert emu.read_u8(0xC100) == 1
    assert emu.read_u16(0xC100) == 0x2301
    assert emu.read_u32(0xC100) == 0x67452301
    assert emu.read_range(0xC100, 4) == bytes(memory[0xC100:0xC104])
    assert emu.read_u8(0xFFFF) == 0xAB
    assert emu.read_range(0x10000, 0) == b""


@pytest.mark.parametrize(
    "addr,size",
    [(-1, 1), (0, -1), (0xFFFF, 2), (0x10000, 1), (0x10001, 0),
     (True, 1), (0, False), (1.5, 1), (0, "1")],
)
def test_pyboy_rejects_out_of_range_before_memory_access(backend, addr, size):
    emu, core = backend
    with pytest.raises(MemoryAccessError):
        emu.read_range(addr, size)
    core.memory.__getitem__.assert_not_called()


@pytest.mark.parametrize("method,addr", [("read_u16", 0xFFFF), ("read_u32", 0xFFFD)])
def test_pyboy_scalar_read_cannot_cross_address_space(backend, method, addr):
    emu, core = backend
    with pytest.raises(MemoryAccessError):
        getattr(emu, method)(addr)
    core.memory.__getitem__.assert_not_called()


def test_pyboy_rejects_short_read(backend):
    emu, core = backend
    core.memory.__getitem__.return_value = [1]
    with pytest.raises(MemoryAccessError, match="short GB read"):
        emu.read_u16(0xC100)


def test_pyboy_unloaded_backend_refuses_nonempty_operations():
    emu = PyBoyEmulator()
    with pytest.raises(EmulatorError, match="not loaded"):
        emu.read_u8(0)
    with pytest.raises(EmulatorError, match="not loaded"):
        emu.press("a")


def test_pyboy_save_replaces_checkpoint_with_complete_serialization(backend, tmp_path):
    emu, core = backend
    target = tmp_path / "checkpoint.state"
    target.write_bytes(b"old")
    core.save_state.side_effect = lambda handle: handle.write(b"synthetic new state")
    emu.save_state(str(target))
    assert target.read_bytes() == b"synthetic new state"
    core.save_state.assert_called_once()
    assert list(tmp_path.iterdir()) == [target]


def test_pyboy_partial_serialization_failure_preserves_checkpoint(backend, tmp_path):
    emu, core = backend
    target = tmp_path / "checkpoint.state"
    target.write_bytes(b"previous complete state")

    def fail(handle):
        handle.write(b"partial")
        raise RuntimeError("synthetic serialization failure")

    core.save_state.side_effect = fail
    with pytest.raises(RuntimeError, match="synthetic serialization failure"):
        emu.save_state(str(target))
    assert target.read_bytes() == b"previous complete state"
    assert list(tmp_path.iterdir()) == [target]


def test_pyboy_empty_serialization_preserves_checkpoint(backend, tmp_path):
    emu, core = backend
    target = tmp_path / "checkpoint.state"
    target.write_bytes(b"old")
    with pytest.raises(EmulatorError, match="empty savestate"):
        emu.save_state(str(target))
    core.save_state.assert_called_once()
    assert target.read_bytes() == b"old"


@pytest.mark.parametrize("suffix", [".gb", ".gbc", ".GBA"])
def test_pyboy_save_refuses_rom_looking_paths(backend, tmp_path, suffix):
    emu, core = backend
    target = tmp_path / ("game" + suffix)
    target.write_bytes(b"invented ROM")
    with pytest.raises(RomWriteForbidden):
        emu.save_state(str(target))
    core.save_state.assert_not_called()
    assert target.read_bytes() == b"invented ROM"


def test_pyboy_save_refuses_actual_rom_and_aliases(backend, tmp_path):
    emu, core = backend
    rom = tmp_path / "game.bin"
    rom.write_bytes(b"invented ROM")
    emu.rom_path = str(rom)
    symlink = tmp_path / "linked.state"
    symlink.symlink_to(rom)
    hardlink = tmp_path / "hardlink.state"
    os.link(rom, hardlink)
    for target in (rom, symlink, hardlink):
        with pytest.raises(RomWriteForbidden):
            emu.save_state(str(target))
    core.save_state.assert_not_called()
    assert rom.read_bytes() == b"invented ROM"


def test_pyboy_unloaded_save_preserves_checkpoint(tmp_path):
    target = tmp_path / "checkpoint.state"
    target.write_bytes(b"old")
    with pytest.raises(EmulatorError, match="not loaded"):
        PyBoyEmulator().save_state(str(target))
    assert target.read_bytes() == b"old"


@pytest.mark.parametrize("release_frames", [0, 1, 3])
def test_pyboy_single_button_tap_accounts_for_release_frames(backend, release_frames):
    emu, core = backend
    emu.press_buttons(("A",), frames=2, release_frames=release_frames)
    assert core.mock_calls == [
        call.button_press("a"),
        call.tick(),
        call.tick(),
        call.button_release("a"),
        *[call.tick() for _ in range(release_frames)],
    ]
    assert emu.frame_count == 2 + release_frames


@pytest.mark.parametrize("buttons", [("b", "right"), ("a", "a"), (), "l"])
def test_pyboy_tap_rejects_chords_and_invalid_buttons(backend, buttons):
    emu, core = backend
    with pytest.raises(InputRejected):
        emu.press_buttons(buttons)
    assert core.mock_calls == []


@pytest.mark.parametrize(
    "frames,release_frames",
    [(0, 1), (True, 1), (2, -1), (2, True), (2, 1.5), (2, None)],
)
def test_pyboy_tap_validates_both_durations_before_input(backend, frames, release_frames):
    emu, core = backend
    with pytest.raises(ValueError):
        emu.press_buttons("a", frames, release_frames)
    assert core.mock_calls == []


def test_pyboy_tap_releases_on_hold_failure_without_advancing_release_frames(backend):
    emu, core = backend
    core.tick.side_effect = [None, RuntimeError("synthetic tick failure")]
    with pytest.raises(RuntimeError, match="synthetic tick failure"):
        emu.press_buttons("a", frames=3, release_frames=2)
    assert core.mock_calls == [
        call.button_press("a"),
        call.tick(),
        call.tick(),
        call.button_release("a"),
    ]
    assert emu.frame_count == 1


def test_pyboy_tap_propagates_release_frame_failure(backend):
    emu, core = backend
    core.tick.side_effect = [None, RuntimeError("release tick failed")]
    with pytest.raises(RuntimeError, match="release tick failed"):
        emu.press_buttons("a", frames=1, release_frames=1)
    assert core.mock_calls == [
        call.button_press("a"),
        call.tick(),
        call.button_release("a"),
        call.tick(),
    ]
    assert emu.frame_count == 1
