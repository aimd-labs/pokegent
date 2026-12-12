"""live-0758: the battle bag fades in after the press hand-over, so the boundary is not the gate.

A (BAG) moves the frame to ``battle.animation``/reshow (the executor's busy wait treats the
hand-over to a *different* scene as settled) and the first ``battle.bag`` frame is still
``settling`` -- bag_open is false while CB2_BagMenuRun fades the menu in. ``_open_bag`` asserted
``phase == "list"`` on exactly that frame, aborted with "the bag did not open
(battle.bag/settling)" and the throw never executed (2 of 2 attempts in live-0758).
"""

from types import SimpleNamespace as NS

from pokegent.actions import Registries, register_all
from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus
from pokegent.actions.battle import refs as R
from pokegent.actions.battle import state as S
from pokegent.pipeline import Observation

BALL, ME = 9, 0x1111
#: The battle's own reshow before the bag menu starts fading in, then the fade to ``list``.
HANDOVER_FRAMES, SETTLE_FRAMES = 2, 35


class _Fn:
    """The reader's callback reference: ``label`` is the name, ``name`` the same for debugging."""

    def __init__(self, name):
        self.name = self.label = name
        self.ptr = 0x08100001
        self.verified = True
        self.thumb_rom = True


def _bag(qty):
    return (
        NS(pocket="items", items=()),
        NS(pocket="key_items", items=()),
        NS(pocket="poke_balls", items=(NS(item_id=BALL, quantity=qty),)),
    )


def _obs(scene, *, phase="", busy=False, action=(0,), pocket=0, used=0, cursor=0, qty=3):
    ui_battle = NS(action_cursor=action, input_battlers=(0,), controllers=())
    block = S.BattleBlock(
        valid=True, active=True, input_battlers=(0,), last_used_item=used, script_op=None, comm=()
    )
    menu = NS(
        bag=NS(pocket=pocket, active_hint=False),
        list_menu=NS(scroll_offset=0, cursor_row=cursor, window_in_use=False),
        menu=NS(window_in_use=True, consistent=True, cursor_pos=0, max_cursor_pos=1),
        party=NS(slot_id=None, active_hint=False),
        yes_no=None,
        multichoice=None,
        start_menu=None,
        summary_screen_open=False,
    )
    ui = NS(
        valid=True,
        main=NS(valid=True, held_keys=None, callback2=_Fn("CB2_BattleMain")),
        battle=ui_battle,
        menu=menu,
        text=NS(any_active=False, printing=False, waiting_for_button=False, printers=()),
    )
    snap = NS(
        usable=True,
        emulator_frame=100,
        state_hash="h",
        ui=ui,
        party=(NS(slot=0, personality=ME, species=25, nickname=""),),
        bag=_bag(qty),
        battle=block,
    )
    return Observation(snap, NS(scene_id=scene, busy=busy, evidence={"phase": phase}))


class _Game:
    """A fake battle whose menu reacts to the pressed button, like the ROM does.

    The action menu opens the bag on A (BAG is cursor 1, so the macro presses RIGHT once). The bag
    then spends ``HANDOVER_FRAMES`` on the battle's reshow and ``SETTLE_FRAMES`` frames reading
    ``settling`` -- bag_open stays false until the menu has faded in -- before it lists.
    """

    def __init__(self, settle_frames=SETTLE_FRAMES, handover_frames=HANDOVER_FRAMES):
        self.settle_frames = settle_frames
        self.handover_frames = handover_frames
        self.cursor = 0
        self.bag = False
        self.handover = 0
        self.settling = 0
        self.pocket = 0
        self.context = False
        self.used = False
        self.taps = []

    def observe(self):
        if self.used:
            return _obs("battle.message", used=BALL)
        if not self.bag:
            return _obs("battle.action", action=(self.cursor,))
        if self.handover:
            self.handover -= 1
            return _obs("battle.animation", phase="reshow", busy=True)
        if self.settling:
            self.settling -= 1
            return _obs("battle.bag", phase="settling", busy=True)
        if self.context:
            return _obs("battle.bag", phase="context", pocket=self.pocket)
        return _obs("battle.bag", phase="list", pocket=self.pocket)

    def tap(self, buttons):
        for button in buttons.split("+") if isinstance(buttons, str) else [buttons]:
            self.taps.append(button)
            if button == "right" and not self.bag:
                self.cursor = min(3, self.cursor + 1)
            elif button == "right":
                self.pocket = min(2, self.pocket + 1)
            elif button == "left" and self.bag:
                self.pocket = max(0, self.pocket - 1)
            elif button == "a" and not self.bag:
                if self.cursor == 1:  # BAG
                    self.bag = True
                    self.handover, self.settling = self.handover_frames, self.settle_frames
            elif button == "a" and not self.context:
                self.context = True
            elif button == "a":
                self.used = True
        return 3


class _P:
    def __init__(self, game):
        self.game = game

    def bind_settle(self, settle):
        return None

    def observe(self, previous=None):
        return self.game.observe()

    def perceive(self, decision_id, previous=None, recent_failed=(), *, confirm=True):
        raise AssertionError("the macro must not ask for a fresh decision")

    def observe_if_changed(self, previous=None, *, mode="wait"):
        return self.observe(previous)

    def probe_hint_matches(self, hint):
        return None


class _A:
    def __init__(self, game):
        self.game = game

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        return self.game.tap(buttons)

    def advance_frames(self, frames):
        return frames

    def release_all(self):
        return None


def _drive(monkeypatch, args, game, ref=R.THROW_BALL, post=R.PC_BALL):
    monkeypatch.delenv("FIRED_ROM_PATH", raising=False)
    registries = Registries.new()
    register_all(registries)
    exe = Executor(
        _A(game),
        registries.executors,
        registries.verifiers,
        _P(game),
        clock=lambda: 0.0,
        interrupt_requested=lambda: False,
    )
    before = game.observe()
    ctx = NS(
        option=NS(facts={}, action_contract=None, executor_args=args),
        args=args,
        frame=NS(scene_id="battle.action"),
        snapshot=before.snapshot,
        scene=before.scene,
    )
    return exe._run(registries.executors.get(ref), registries.verifiers.get(post), ctx, {})


def test_throw_waits_out_the_bag_fade_in(monkeypatch):
    result = _drive(monkeypatch, {"item_id": BALL}, _Game())
    assert result.status is ActionStatus.APPLIED, (
        f"{result.status} {result.error_code} {result.reason}"
    )


def test_throw_still_fails_closed_when_the_bag_never_lists(monkeypatch):
    game = _Game(settle_frames=10_000)
    result = _drive(monkeypatch, {"item_id": BALL}, game)
    assert result.status is not ActionStatus.APPLIED
    assert not game.used
