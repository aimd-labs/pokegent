"""Regression: the Repel-family item-use macro must settle the field before returning.

Issue #915: using a consumable field item (Repel) from the START->Bag flow returned
at the bag decrement, leaving the item-use message box AND the START menu layer up.
The engine then served the leftover layers as the generic ``menu.open`` frame with a
confirm/cancel pair whose postconditions can never verify (neither A nor B is the
right input for a message box over an open START menu).  The macro now drives the
layers closed to the free field before returning, mirroring cancel_teach_tm.
"""

from types import SimpleNamespace

import pytest

from pokegent.actions._exec.models import Advance, Tap, WaitUntil
from pokegent.actions.field import macros
from pokegent.actions.items.options import ItemOptionBuilder
from pokegent.games.gen3.firered.reader.schemas import VarTable
from pokegent.games.gen3.firered.rom import constants as C


class _FreeFieldScreen:
    """Synthetic screens; the free field satisfies _free_field_observation."""

    @staticmethod
    def free() -> SimpleNamespace:
        ui = SimpleNamespace(
            valid=True,
            main=SimpleNamespace(callback2=SimpleNamespace(name="CB2_Overworld")),
            script=SimpleNamespace(running=False, controls_locked=False),
            field=SimpleNamespace(
                fade_active=False,
                forced_movement=False,
                prevent_step=False,
                controllable_flag=False,
                valid=True,
                warp_pending=False,
                moving=False,
            ),
            menu=SimpleNamespace(
                start_menu=SimpleNamespace(task_active=False),
                bag=None,
                party=None,
                list_menu=None,
                menu=None,
                yes_no=None,
                summary_screen_open=False,
            ),
            text=SimpleNamespace(waiting_for_button=False),
            tasks=SimpleNamespace(active=()),
        )
        snapshot = SimpleNamespace(ui=ui, map=None)
        scene = SimpleNamespace(scene_id="field.free", busy=False)
        return SimpleNamespace(snapshot=snapshot, scene=scene)

    @staticmethod
    def message_box() -> SimpleNamespace:
        obs = _FreeFieldScreen.free()
        obs.snapshot.ui.script = SimpleNamespace(running=True, controls_locked=True)
        obs.snapshot.ui.text = SimpleNamespace(waiting_for_button=True)
        return obs

    @staticmethod
    def start_menu() -> SimpleNamespace:
        obs = _FreeFieldScreen.free()
        obs.snapshot.ui.menu.start_menu = SimpleNamespace(task_active=True)
        return obs


def _drive(steps, screen_lookup):
    """Run a macro generator against a sequence of screens; returns (pressed, final screen)."""
    pressed = []
    answer = screen_lookup[0]
    try:
        step = next(steps)
        while True:
            if isinstance(step, Tap):
                pressed.append(step.buttons)
                answer = (
                    screen_lookup[len(pressed)]
                    if len(pressed) < len(screen_lookup) - 1
                    else screen_lookup[-1]
                )
            elif isinstance(step, Advance):
                answer = screen_lookup[-1]
            elif isinstance(step, WaitUntil):
                assert step.predicate(answer), "WaitUntil predicate must hold on the driven screen"
            else:
                raise AssertionError(f"unexpected step {step!r}")
            step = steps.send(answer)
    except StopIteration:
        return pressed, answer


def test_repel_use_settles_message_box_then_start_menu_to_free_field():
    # The live #915 flow: a message box (needs A) over the bag layer, then the START
    # menu the macro opened (needs B).  The macro must press A first, then B for each
    # menu layer, and return exactly when a free field is observed.
    screens = [
        _FreeFieldScreen.message_box(),
        _FreeFieldScreen.start_menu(),
        _FreeFieldScreen.start_menu(),
        _FreeFieldScreen.free(),
        _FreeFieldScreen.free(),
    ]
    gen = macros.FieldMacros()._settle_field_item_use(screens[0])
    pressed, final = _drive(gen, screens)
    # A advances the message, then one B per leftover menu layer; after the free-field
    # observation the loop ends without another press.
    assert pressed == ["a", "b", "b"]
    assert macros._free_field_observation(final) is True


def test_repel_use_settle_fails_closed_if_free_field_never_arrives():
    # The game never returns to the overworld: bounded loop must raise, not hand the
    # decider an unverifiable menu.open frame.
    stuck = _FreeFieldScreen.start_menu()

    with pytest.raises(RuntimeError, match="did not return to the free field"):
        gen = macros.FieldMacros()._settle_field_item_use(stuck)
        pressed = 0
        try:
            step = next(gen)
            while True:
                if isinstance(step, (Tap, Advance)):
                    pressed += 1
                elif isinstance(step, WaitUntil):
                    assert step.predicate(stuck)
                step = gen.send(stuck)
        except StopIteration:
            pass
        assert pressed > 0


def test_free_field_is_the_only_exit():
    # Sanity for the anchor predicate: the free-field screen shape used by the tests
    # really satisfies _free_field_observation; the menu/message shapes do not.
    assert macros._free_field_observation(_FreeFieldScreen.free())
    assert not macros._free_field_observation(_FreeFieldScreen.message_box())
    assert not macros._free_field_observation(_FreeFieldScreen.start_menu())


@pytest.mark.parametrize("left", [0, 1, 200])
def test_a_repel_is_of_no_use_while_an_earlier_one_works(left):
    """The game only answers that the effect lingers, and takes nothing from the bag."""
    record = SimpleNamespace(capability=SimpleNamespace(field_action="repel"))
    table = VarTable(nonzero=((C.VAR_REPEL_STEP_COUNT, left),) if left else ())
    verdict = ItemOptionBuilder._without_target(
        None, SimpleNamespace(vars=table), record, "field", None)
    assert verdict.chooseable is (left == 0)
    assert (f"{left} steps" in verdict.reason) is (left > 0)
