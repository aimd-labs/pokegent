"""The HM teach path reads the yes/no window before it is allocated.

``_teach_prompt_observation`` (issue #693) treats a waiting text box as prompt-ready, and it
explicitly tolerates ``ui.menu is None`` — the opening "<MON> wants to learn <MOVE>." box exists
before any menu window is allocated.  The HM path then read the answer state straight off
``obs.snapshot.ui.menu`` (macros.py ``teach_hm``, the ``sum(1 for move in mon.moves ...) >= 4``
loop), so the very frame the predicate now admits raises
``AttributeError: 'NoneType' object has no attribute 'yes_no'`` instead of pressing A.

Only a full moveset raises the replacement prompt at all, so the branch is real for any HM taught
to a four-move party member.

Nothing here is native evidence: the frames are authored and the macro's own helpers
(``_open_tm_case``, ``_move_cursor``, ``_select_party_slot``) are stubbed so only the prompt
loop under test runs.
"""

from types import SimpleNamespace as NS

from pokegent.actions.field.macros import FieldMacros
from pokegent.pipeline import Observation

HM_FLY = 340
MOVE_FLY = 19


def _gen_return(value):
    """A generator that yields nothing and returns ``value``, so ``yield from`` gets it back."""
    return value
    yield value  # pragma: no cover - unreachable, present so this is a generator


class _Stop(Exception):
    """The prompt loop's decisions are recorded; do not drive the macro further."""


def _ui(menu=None, text=None, valid=True):
    return NS(valid=valid, text=text, menu=menu, main=None)


def _snapshot(ui):
    return NS(ui=ui, bag=None, party=(), map=None)


def _pump(gen, frame_for):
    """Drive a macro generator, answering every yielded step from ``frame_for``."""
    steps = []
    sent = None
    first = True
    while True:
        try:
            step = next(gen) if first else gen.send(sent)
            steps.append(step)
            sent = frame_for(step, len(steps))
        except (StopIteration, _Stop):
            return steps
        first = False


def _teach_hm(ctx, frame_for, monkeypatch, tm_menu):
    """Run only the prompt loop of ``teach_hm``; the surrounding menu work is stubbed."""

    def open_tm_case(self, ctx):  # noqa: ARG001 - the real helper's signature
        return _gen_return(Observation(_snapshot(tm_menu), None))

    def move_cursor(self, ctx, obs, row, row_of, limit):  # noqa: ARG001
        return _gen_return(obs)

    def select_party_slot(self, ctx, obs, slot):  # noqa: ARG001
        return _gen_return(obs)

    monkeypatch.setattr(FieldMacros, "_open_tm_case", open_tm_case)
    monkeypatch.setattr(FieldMacros, "_move_cursor", move_cursor)
    monkeypatch.setattr(FieldMacros, "_select_party_slot", select_party_slot)
    macro = FieldMacros.__new__(FieldMacros)
    macro.item_catalog = None
    return _pump(macro.teach_hm(ctx), frame_for)


def _ctx():
    mon = NS(slot=0, moves=tuple(NS(move_id=value, pp=20) for value in (1, 2, 3, 4)))
    snap = NS(
        ui=_ui(),
        party=(mon,),
        map=None,
        bag=(NS(pocket="tms_hms", capacity=58, items=(NS(item_id=HM_FLY, quantity=1),)),),
    )
    return NS(args={"item_id": HM_FLY, "move_id": MOVE_FLY, "party_slot": 0}, snapshot=snap,
              option=NS(executor_ref="teach_hm"), scene=None)


def test_the_hm_prompt_taps_a_on_a_text_only_frame(monkeypatch):
    party_ui = _ui(menu=NS(party=NS(active_hint=True), menu=None, yes_no=None))
    text_only = _ui(menu=None, text=NS(waiting_for_button=True))
    window = _ui(menu=NS(party=None, yes_no=NS(window_in_use=True, task_active=True), menu=None))
    answered = {"text_only": 0, "taps": 0, "waits": 0}
    tm_menu = _ui(menu=NS(party=None, yes_no=None,
                          menu=NS(window_in_use=True, consistent=True)))

    def frame_for(step, index):
        name = type(step).__name__
        seen = answered["waits"]
        if name == "WaitUntil":
            answered["waits"] += 1
            if seen == 0:  # the party list ("<MON> wants to learn <MOVE>." comes later)
                return Observation(_snapshot(party_ui), None)
            answered["text_only"] += 1
            return Observation(_snapshot(text_only), None)
        if name == "Tap":
            answered["taps"] += 1
            if answered["taps"] <= 2:  # the TM Case's own A presses
                return Observation(_snapshot(tm_menu), None)
            if answered["text_only"]:
                raise _Stop
            return Observation(_snapshot(window), None)
        if name == "Advance":
            raise _Stop
        return Observation(_snapshot(tm_menu), None)

    steps = _teach_hm(_ctx(), frame_for, monkeypatch, tm_menu)

    names = [type(step).__name__ for step in steps]
    # The frame with no menu window at all must be answered with A, not read for a yes/no answer.
    assert answered["text_only"] >= 1, names
    assert answered["taps"] == 3, names  # two TM Case presses, then the prompt's own A
    assert names[-1] == "Tap", names
