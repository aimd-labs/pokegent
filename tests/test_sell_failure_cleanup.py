"""The sell-failure cleanup must restore the clerk prompt from any scene.

Synthetic documents and a simulated input timeline only: nothing here is native
evidence.

Live evidence (`live-0790` seq 4910-4912, `sell:96:1`): a single ``left`` press at
``_sell_item`` step 1 flipped the scene to ``menu.open`` (the START menu).  The
cleanup called ``E.classify()`` which returns ``None`` for ``menu.open``, so none of
its button-detection branches matched; ``button`` stayed ``None``, frames advanced
without pressing, and after 600 frames it raised
``RuntimeError: sell failure cleanup did not restore the shop prompt``.  The item was
NOT sold; money stayed 0.

The fix: when the START menu is open, press B to close it, then the shop prompt is
reachable again.
"""

from types import SimpleNamespace as NS

import pytest

from pokegent.actions.menu.shop import macros as M
from pokegent.actions.menu.shop import refs as R


class CleanupSim:
    """A shop whose UI is either at the START menu or back at the clerk prompt.

    Synthetic fixture only: nothing here is native evidence.
    """

    def __init__(self, start_menu_open: bool):
        self.frame = 0
        self.taps: list[str] = []
        self.in_start_menu = start_menu_open

    def tap(self, button: str) -> None:
        self.taps.append(button)
        if button == "b" and self.in_start_menu:
            self.in_start_menu = False
        self.frame += 1

    def advance_frames(self, n: int) -> None:
        self.frame += n

    def obs(self):
        if self.in_start_menu:
            ui = NS(
                valid=True,
                menu=NS(
                    start_menu=NS(task_active=True, cursor_pos=0, num_items=5),
                    bag=None,
                    yes_no=None,
                ),
                main=NS(valid=True, held_keys=0),
                field=NS(fade_active=False),
                text=NS(waiting_for_button=False, printing=False),
                tasks=NS(active=[]),
                menu_type="start_menu",
            )
        else:
            ui = NS(
                valid=True,
                menu=NS(
                    menu=NS(
                        cursor_pos=0,
                        min_cursor_pos=0,
                        max_cursor_pos=2,
                        window_in_use=True,
                        consistent=True,
                    ),
                    start_menu=None,
                    bag=None,
                    yes_no=None,
                ),
                main=NS(valid=True, held_keys=0),
                field=NS(fade_active=False),
                text=NS(waiting_for_button=False, printing=False),
                tasks=NS(active=[]),
            )
        return NS(snapshot=NS(ui=ui))


def _classify_cleanup(snapshot):
    ui = snapshot.ui
    if ui is None or not ui.valid:
        return None
    menu = getattr(ui, "menu", None)
    if menu is None:
        return None
    start = getattr(menu, "start_menu", None)
    if start is not None and start.task_active:
        return None  # menu.open — not a shop scene
    return NS(scene_id=R.SHOP_PROMPT, busy=False)


class SimActor:
    def __init__(self, sim: CleanupSim):
        self.sim = sim
        self.taps: list[tuple[str, int, int]] = []

    def tap(self, button: str, hold_frames: int = M.HOLD, wait_frames: int = M.RELEASE) -> None:
        self.taps.append((button, hold_frames, wait_frames))
        self.sim.tap(button)

    def advance_frames(self, n: int) -> None:
        self.sim.advance_frames(n)


class SimPerceiver:
    def __init__(self, sim: CleanupSim):
        self.sim = sim

    def observe(self):
        return self.sim.obs()


def _ctx(sim):
    return NS(snapshot=sim.obs().snapshot, args={})


def test_cleanup_closes_start_menu_and_returns_to_shop_prompt(monkeypatch):
    """A START menu opened mid-sell must be closed (B) before the clerk prompt is restored.

    Synthetic fixture only: nothing here is native evidence.
    """
    monkeypatch.setattr(M.E, "classify", _classify_cleanup)
    sim = CleanupSim(start_menu_open=True)
    actor = SimActor(sim)
    perceiver = SimPerceiver(sim)

    # Must not raise: B closes the START menu, then SHOP_PROMPT is reached.
    M._sell_failure_cleanup(actor, perceiver, _ctx(sim))

    b_presses = [t for t in actor.taps if t[0] == "b"]
    assert b_presses, "cleanup never pressed B to close the start menu"
    assert sim.in_start_menu is False, "start menu was not closed"


def test_cleanup_times_out_when_start_menu_cannot_be_closed(monkeypatch):
    """If B does not close the START menu, cleanup must raise the input-budget error.

    Synthetic fixture only: nothing here is native evidence.
    """

    class StuckStartMenu(CleanupSim):
        def tap(self, button: str) -> None:
            self.taps.append(button)
            # B never closes the START menu.
            self.frame += 1

    monkeypatch.setattr(M.E, "classify", _classify_cleanup)
    sim = StuckStartMenu(start_menu_open=True)
    actor = SimActor(sim)
    perceiver = SimPerceiver(sim)

    with pytest.raises(RuntimeError, match="exceeded its verified input budget"):
        M._sell_failure_cleanup(actor, perceiver, _ctx(sim))
