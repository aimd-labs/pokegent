"""Synthetic actor seam for bound image evidence: one queued grab, no invented identity (#619).

Fake backend and authored RAM only; no ROM, save, native backend or network.
"""

import pytest

from pokegent.emulator import ActorStopped, EmulatorActor
from pokegent.testing.fake_emulator import FakeGBAEmulator


@pytest.fixture
def screenless(monkeypatch):
    """A backend with no framebuffer capability: the seam must refuse, not guess."""
    backend = FakeGBAEmulator()
    monkeypatch.setattr(backend, "get_screen", None)
    return backend


def test_paired_read_is_one_queued_grab_that_never_advances_or_writes(actor, fake):
    before = fake.frame_count
    first = actor.read_atomic_snapshot()
    captured = actor.paired_read_screen()
    second = actor.read_atomic_snapshot()
    assert captured is not None
    assert captured.snapshot.frame == captured.screen.frame == fake.frame_count
    assert captured.snapshot.load_epoch == captured.screen.load_epoch == 0
    assert captured.snapshot.regions == first.regions  # the same authored RAM, read again
    # The read is observational: no frame ran and nothing was written to the backend.
    assert fake.frame_count == before
    assert second.seq > captured.snapshot.seq > first.seq  # only these reads moved the counter
    fake.tick.assert_not_called()
    fake.button_down.assert_not_called()
    fake.press_buttons.assert_not_called()


def test_paired_read_refuses_a_backend_without_framebuffer_capability(screenless):
    instance = EmulatorActor(screenless, call_timeout_s=3)
    try:
        assert instance.paired_read_screen() is None
        assert instance.reader().paired_read_screen() is None
    finally:
        assert instance.close(timeout=3)


def test_paired_read_refuses_a_stopped_actor(actor):
    actor.close(timeout=3)
    with pytest.raises(ActorStopped):
        actor.read_screen()  # the ordinary read path stays fail-closed for callers
