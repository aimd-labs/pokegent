"""The TM replacement-prompt decoder must survive a text-only frame (issue #693).

``_finish_teach_tm`` admits a waiting text box as prompt-ready through the shared
``_teach_prompt_observation`` predicate -- the opening "<MON> wants to learn <MOVE>." box exists
before any menu window is allocated.  The registered replacement decoder
(``decode_replacement_prompt``) originally read ``ui.menu.yes_no`` straight off the snapshot,
raising ``AttributeError: 'NoneType' object has no attribute 'yes_no'`` on exactly that frame
instead of returning None and letting the loop press A.

Companion to tests/test_teach_hm_text_only_prompt.py, which pins the same defect for the
``teach_hm`` path; this one drives the TM path's ``_finish_teach_tm`` replacement-prompt loop.

Nothing here is native evidence: the frames are authored and the surrounding helpers
(``_move_cursor_gated``, ``decode_party_menu``) are stubbed so only the prompt loop under test
runs.
"""

from types import SimpleNamespace as NS

from pokegent.actions.field.macros import FieldMacros
from pokegent.pipeline import Observation

TM_SURF = 341  # TM03, not an HM; is_hm False
MOVE_SURF = 57


def _gen_return(value):
    """A generator that yields nothing and returns ``value``, so ``yield from`` gets it back."""
    return value
    yield value  # pragma: no cover - unreachable, present so this is a generator


class _Stop(Exception):
    """The prompt loop's decisions are recorded; do not drive the macro further."""


def _ui(menu=None, text=None, valid=True, tasks=None):
    return NS(valid=valid, text=text, menu=menu, main=None, tasks=tasks)


def _snapshot(ui, mon=None):
    return NS(ui=ui, bag=None, party=(mon,) if mon is not None else (), map=None,
              party_peek=NS(party=(mon,) if mon is not None else ()))


def _mon():
    return NS(slot=0, personality=0x00000001,
              moves=tuple(NS(move_id=value, pp=20) for value in (1, 2, 3, 4)))


def _ctx():
    mon = _mon()
    snap = NS(
        ui=_ui(),
        party=(mon,),
        map=None,
        bag=(NS(pocket="tms_hms", capacity=58, items=(NS(item_id=TM_SURF, quantity=1),)),),
    )
    return NS(args={"item_id": TM_SURF, "party_slot": 0, "forget_move": 4, "move_id": MOVE_SURF},
              snapshot=snap, option=NS(executor_ref="finish_teach_tm"), scene=None)


def _pump(gen, frame_for):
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


def _finish_teach_tm(ctx, frame_for, monkeypatch):
    """Run only the replacement-prompt loop of ``_finish_teach_tm``; surroundings are stubbed."""

    def move_cursor_gated(self, ctx, obs, slot, row_of, label, limit):  # noqa: ARG001
        return _gen_return(obs)

    def party(self, snapshot):  # noqa: ARG001
        return snapshot.party_peek

    def decode_party_menu(snapshot):
        personality = snapshot.party[0].personality
        return NS(selected_key=f"party:{personality:08x}")

    monkeypatch.setattr(FieldMacros, "_move_cursor_gated", move_cursor_gated)
    monkeypatch.setattr(FieldMacros, "_party", party)
    monkeypatch.setattr(
        "pokegent.games.gen3.firered.reader.menu_decoders.decode_party_menu", decode_party_menu
    )
    macro = FieldMacros.__new__(FieldMacros)
    macro.item_catalog = None
    return _pump(macro._finish_teach_tm(ctx, Observation(_snapshot(_ui(), _mon()), None), _mon(), 1),
                 frame_for)


def test_the_tm_replacement_decoder_survives_a_text_only_frame_then_confirms_yes(monkeypatch):
    """The opening prompt frame has NO menu window; the decoder must yield, then the window
    appears and the loop confirms YES -- all without raising."""
    mon = _mon()
    party_frame = _ui(valid=True, menu=NS(party=NS(active_hint=True), menu=None, yes_no=None),
                      tasks=NS(active=()))
    text_only = _ui(valid=True, menu=None, text=NS(waiting_for_button=True), tasks=NS(active=()))
    window = _ui(
        valid=True,
        menu=NS(
            party=None,
            yes_no=NS(window_in_use=True, task_active=True),
            menu=NS(window_in_use=True, consistent=True, max_cursor_pos=1, cursor_pos=0),
        ),
        tasks=NS(active=()),
    )
    answered = {"waits": 0, "taps": 0, "text_only": 0}

    def frame_for(step, index):
        name = type(step).__name__
        if name == "WaitUntil":
            answered["waits"] += 1
            if answered["waits"] == 1:  # HandChooseMon has let go; the party target is owned
                return Observation(_snapshot(party_frame, mon), None)
            # The prompt observation: FIRST the opening text box (no menu), then the window.
            if answered["text_only"] == 0:
                answered["text_only"] = 1
                return Observation(_snapshot(text_only, mon), None)
            return Observation(_snapshot(window, mon), None)
        if name == "Tap":
            answered["taps"] += 1
            if answered["taps"] == 1:  # the party-target confirm press before the prompt loop
                return Observation(_snapshot(party_frame, mon), None)
            if answered["taps"] == 2:  # the prompt loop's A on the text-only frame
                return Observation(_snapshot(window, mon), None)
            # confirm_learning presses A on the ready window: stop here.
            raise _Stop
        if name == "Advance":
            raise _Stop
        return Observation(_snapshot(party_frame, mon), None)

    steps = _finish_teach_tm(_ctx(), frame_for, monkeypatch)

    names = [type(step).__name__ for step in steps]
    # The text-only frame reached the decoder and was answered with A instead of an AttributeError,
    # and the loop went on to confirm the yes/no window.
    assert answered["text_only"] >= 1, names
    assert answered["taps"] >= 3, names
    assert names[-1] == "Tap", names
