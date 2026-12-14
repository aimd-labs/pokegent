"""The sell-confirmation YES press must wait for the dialog to stop printing.

Synthetic documents and a simulated input timeline only: nothing here is native
evidence.

Live evidence (`live-0790` seq 5031/5032, `sell:35:1`): one input went out on the
``yes`` step and then nothing committed for 365 frames; the next action's two
presses closed the still-open dialog and returned to ``dialog.shop_prompt``.  So
the press was swallowed while FireRed was still printing the confirmation text --
A skips a print, it does not accept the trade.  A swallowed press is not a
rejected sale: the macro has to let the dialog settle before it presses, and must
not read silence as "the sale failed".
"""

from types import SimpleNamespace as NS

from pokegent.actions._exec.models import Advance, Tap, WaitUntil
from pokegent.actions.menu.shop import macros as M
from pokegent.actions.menu.shop import refs as R

ITEM = 35  # MAX ETHER, the item in the live timeout
UNIT = 600
QTY = 1
MONEY = 270


class Sim:
    """A confirmation dialog that finishes printing at ``settled_at``."""

    def __init__(self, settled_at: int):
        self.frame = 0
        self.settled_at = settled_at
        self.taps: list[tuple[str, int, bool]] = []
        self.committed = False
        self.money = MONEY
        self.count = QTY

    @property
    def busy(self) -> bool:
        return self.frame < self.settled_at

    def tap(self, button: str) -> None:
        swallowed = self.busy
        self.taps.append((button, self.frame, swallowed))
        self.frame += 1
        if button == "a" and not swallowed and not self.committed:
            self.committed = True
            self.money += QTY * UNIT
            self.count = 0

    def scene(self) -> str:
        return R.SELL_DONE if self.committed else R.SELL_CONFIRM

    def obs(self):
        return NS(
            snapshot=NS(
                player=NS(money=self.money),
                bag=[NS(items=[NS(item_id=ITEM, quantity=self.count)])],
                ui=NS(
                    valid=True,
                    menu=NS(menu=NS(cursor_pos=0)),
                    main=NS(valid=True, held_keys=0),
                ),
                sim=self,
            ),
        )


def _classify(snapshot):
    sim = snapshot.sim
    return NS(scene_id=sim.scene(), busy=sim.busy)


def _drive(gen, sim):
    """Run the macro generator against the simulator until it stops or gates out."""
    step = next(gen)
    for _ in range(2000):
        if isinstance(step, Tap):
            for _button in step.buttons if isinstance(step.buttons, tuple) else (step.buttons,):
                sim.tap(_button)
            out = sim.obs()
        elif isinstance(step, Advance):
            sim.frame += step.frames
            out = sim.obs()
        elif isinstance(step, WaitUntil):
            for _ in range(step.max_frames):
                sim.frame += 1
                out = sim.obs()
                if step.predicate(out):
                    break
            else:
                return "gate_timeout"
        else:  # pragma: no cover - a macro that yields something else is a defect
            raise AssertionError(f"unexpected step {step!r}")
        try:
            step = gen.send(out)
        except StopIteration:
            return "done"
    return "runaway"


def _ctx(sim):
    return NS(
        snapshot=sim.obs().snapshot,
        args={"item_ref": ITEM, "target_quantity": QTY, "unit_price": UNIT},
    )


def test_yes_press_waits_for_the_confirmation_text_to_finish(monkeypatch):
    monkeypatch.setattr(M.E, "classify", _classify)
    sim = Sim(settled_at=40)

    assert _drive(M._sell_confirm(_ctx(sim)), sim) == "done"
    assert sim.committed is True

    presses = [t for t in sim.taps if t[0] == "a"]
    assert presses, "the macro never pressed yes"
    first_a = presses[0]
    assert first_a[2] is False, f"yes pressed while the dialog was printing: {sim.taps}"
    assert first_a[1] >= 40


def test_a_settled_dialog_still_commits_on_the_first_press(monkeypatch):
    monkeypatch.setattr(M.E, "classify", _classify)
    sim = Sim(settled_at=0)

    assert _drive(M._sell_confirm(_ctx(sim)), sim) == "done"
    assert sim.committed is True
    assert len([t for t in sim.taps if t[0] == "a"]) == 1


def test_a_dialog_that_never_settles_fails_instead_of_pressing_blind(monkeypatch):
    monkeypatch.setattr(M.E, "classify", _classify)
    sim = Sim(settled_at=10**9)

    assert _drive(M._sell_confirm(_ctx(sim)), sim) == "gate_timeout"
    assert sim.committed is False
    assert [t for t in sim.taps if t[0] == "a"] == []
