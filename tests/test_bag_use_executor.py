"""Executor-level tests for the bag item context menu USE macro.

The builder only *offers* the option; the press has to be justified by RAM evidence at execution
time.  ``A`` on the item context menu means USE only when the menu cursor actually sits on USE
(``cursor_pos 0`` of ``max_cursor_pos 1``).  A cursor on CANCEL, missing or inconsistent menu
evidence, or a frame that is no longer the context menu must all end without a single A tap, and a
press that falls back to the bag list is a cancelled selection, not a use.
"""

from types import SimpleNamespace as NS

from pokegent.actions import Registries, register_all
from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus
from pokegent.actions.battle import refs as R
from pokegent.actions.battle import state as S
from pokegent.pipeline import Observation

BALL, ME = 4, 0x1111


def _mon(pid, slot=0):
    return NS(slot=slot, personality=pid, species=25, nickname="")


def _bag(qty):
    return (NS(pocket="items", items=()), NS(pocket="key_items", items=()),
            NS(pocket="poke_balls", items=(NS(item_id=BALL, quantity=qty),)))


def _obs(party, qty, scene, *, phase="", cursor=(0, 1), menu_open=True, consistent=True,
         pocket=2):
    ui_battle = NS(action_cursor=(0,), input_battlers=(0,), controllers=())
    block = S.BattleBlock(valid=True, active=True, input_battlers=(0,), last_used_item=0,
                          script_op=None, comm=())
    menu = NS(bag=NS(pocket=pocket, active_hint=False),
              list_menu=NS(scroll_offset=0, cursor_row=0, window_in_use=False),
              menu=NS(window_in_use=menu_open, consistent=consistent, cursor_pos=cursor[0],
                      max_cursor_pos=cursor[1]),
              party=NS(slot_id=None, active_hint=False), yes_no=None, multichoice=None,
              start_menu=None, summary_screen_open=False)
    ui = NS(valid=True, main=NS(valid=True, held_keys=None,
                                callback2=NS(name="CB2_OverworldBasic",
                                             label="CB2_OverworldBasic")),
            battle=ui_battle, menu=menu,
            text=NS(any_active=False, printing=False, waiting_for_button=False, printers=()))
    snap = NS(usable=True, emulator_frame=100, state_hash="h", ui=ui, party=party,
              bag=_bag(qty), battle=block)
    return Observation(snap, NS(scene_id=scene, busy=False, evidence={"phase": phase}))


class _P:
    def bind_settle(self, settle):
        return None

    def observe(self):
        return self.obs.pop(0) if self.obs else self._fb


class _A:
    """Input port that records every press instead of driving an emulator."""

    def __init__(self):
        self.presses = []

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        names = (buttons,) if isinstance(buttons, str) else tuple(buttons)
        self.presses.append(names)
        return hold_frames

    def advance_frames(self, frames):
        return frames

    def release_all(self):
        return None


def _drive(monkeypatch, before, args, staged, fallback, ref=R.BAG_USE, post=R.PC_BAG_USE):
    monkeypatch.delenv("FIRED_ROM_PATH", raising=False)
    registries = Registries.new()
    register_all(registries)
    perceiver = _P()
    perceiver.obs, perceiver._fb = list(staged), fallback
    actor = _A()
    exe = Executor(actor, registries.executors, registries.verifiers, perceiver,
                   clock=lambda: 0.0, interrupt_requested=lambda: False)
    ctx = NS(option=NS(facts={}, action_contract=None, executor_args=args), args=dict(args),
             frame=NS(scene_id=before.scene.scene_id), snapshot=before.snapshot,
             scene=before.scene)
    return exe._run(registries.executors.get(ref), registries.verifiers.get(post), ctx, {}), actor


def _context(cursor=(0, 1), **kw):
    return _obs([_mon(ME)], 2, "battle.bag", phase="context", cursor=cursor, **kw)


def test_use_selected_confirms_the_item_with_one_a(monkeypatch):
    before = _context()
    committed = _obs([_mon(ME)], 1, "battle.animation")
    result, actor = _drive(monkeypatch, before, {}, [committed], committed)
    assert result.status is ActionStatus.APPLIED, result.reason
    assert result.verified_outcome is True
    assert actor.presses == [("a",)], actor.presses


def test_cancel_selected_presses_nothing(monkeypatch):
    """The cursor on CANCEL makes A a cancellation: the macro must not press it."""
    before = _context((1, 1))
    after = _obs([_mon(ME)], 2, "battle.bag", phase="list")
    result, actor = _drive(monkeypatch, before, {}, [after], after)
    assert actor.presses == [], f"pressed {actor.presses} with CANCEL selected"
    assert result.status is not ActionStatus.APPLIED
    assert "USE" in result.reason


def test_unreadable_menu_evidence_presses_nothing(monkeypatch):
    for kw in ({"menu_open": False}, {"consistent": False}):
        before = _context(**kw)
        after = _obs([_mon(ME)], 2, "battle.bag", phase="list")
        result, actor = _drive(monkeypatch, before, {}, [after], after)
        assert actor.presses == [], f"pressed {actor.presses} with {kw}"
        assert result.status is not ActionStatus.APPLIED


def test_a_frame_that_is_no_longer_the_context_menu_presses_nothing(monkeypatch):
    before = _obs([_mon(ME)], 2, "battle.bag", phase="list")
    result, actor = _drive(monkeypatch, before, {}, [before], before)
    assert actor.presses == [], f"pressed {actor.presses} outside the context menu"
    assert result.status is not ActionStatus.APPLIED


def test_falling_back_to_the_list_is_a_cancelled_selection_not_a_use(monkeypatch):
    before = _context()
    fell_back = _obs([_mon(ME)], 2, "battle.bag", phase="list")
    result, actor = _drive(monkeypatch, before, {}, [fell_back], fell_back)
    assert actor.presses == [("a",)], actor.presses
    assert result.status is not ActionStatus.APPLIED
    assert "cancel" in result.reason.lower(), result.reason
