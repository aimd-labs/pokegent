"""Open mode on the menu screens: every question is asked, and what worked is reported as such."""

from types import SimpleNamespace as NS

import pytest
from test_field_start_menu_entry import _fn, _ui
from test_open_mode import MENU, Console, _parts

from pokegent.actions import Registries
from pokegent.actions._exec.contracts import ActionContract, ExpectedState
from pokegent.actions._exec.models import Advance, ExecutionKind, Tap, WaitUntil
from pokegent.actions._exec.registry import ExecutorSpec, VerifierSpec, VerifyContext, runs_itself
from pokegent.actions._exec.verify import ExpectedStateMismatch
from pokegent.actions.menu.dialog.verify import _box_moved_on
from pokegent.actions.menu.start_party import refs as R
from pokegent.actions.menu.start_party.builder import StartPartyBuilder
from pokegent.actions.menu.start_party.detect import (
    WHICH_MOVE_TASK,
    YES_NO_TASKS,
    StartPartyDetector,
)
from pokegent.actions.menu.start_party.register import register as register_party
from pokegent.actions.menu.system_flow import forget
from pokegent.actions.menu.system_flow.build_pc import _action_option, _mon_facts
from pokegent.actions.menu.system_flow.macros import _foreign_screen_back
from pokegent.actions.special import elevators
from pokegent.games.gen3.firered.reader.screen_text import (
    FORGET_TASK,
    MAIL_LOST_TASK,
    MAIL_TO_PC_TASK,
    SWAP_TASKS,
)
from pokegent.games.gen3.firered.reader.ui_schemas import UiEvidence
from pokegent.games.gen3.firered.rom.rom_tables import GameTables
from pokegent.options.models import Legality, Option
from pokegent.options.registry import BuildContext

PRINTER = {"window_id": 6, "state": 2, "state_name": "wait", "waiting_for_button": True,
           "text_speed": 1, "delay_counter": 0, "font_id": 2, "current_char_ptr": 9}  # fmt: skip
PARTY = {"menu_type": 0, "layout": 0, "slot_id": 0, "slot_id2": 0, "action": 0,
         "action_name": "choose_mon", "bag_item": 0, "active_hint": True, "item_id": 35,
         "exit_callback": _fn("x"), "task": _fn("x"), "action_ids": (), "action_num": None,
         "forced_send_out": None}  # fmt: skip


def _task(ptr=0x08000000, name=None, anim=None):
    return {"slot": 0, "priority": 0, "prev": 0, "next": 0, "data": [0] * 16, "item_use_anim": anim,
            "func": {"ptr": ptr | 1, "name": name, "verified": name is not None,
                     "thumb_rom": True}}  # fmt: skip


def _party(*tasks, last=None, printers=(), **party):
    base = _ui(callback="CB2_UpdatePartyMenu").model_dump(mode="json")
    base["tasks"]["active"] = list(tasks)
    base["text"]["printers"] = list(printers)
    base["menu"] |= {"party": {**PARTY, **party},
                     "menu": None if last is None else {**MENU, "max_cursor_pos": last}}
    mon = NS(slot=0, species=1, personality=7, held_item=0, level=5, hp=9, max_hp=10,
             is_egg=False, nickname="MON", moves=(
        NS(move_id=11, pp=3), NS(move_id=12, pp=9), NS(move_id=0, pp=0)))
    return NS(ui=UiEvidence.model_validate(base), party=(mon,), map=None, usable=True,
              health=NS(valid=True))


def _phase(snapshot, open_mode=True):
    found = StartPartyDetector(open_mode).detect(snapshot)
    return found.evidence["phase"], found.busy


# -- the party screen ----------------------------------------------------------------------------


@pytest.mark.parametrize("snapshot, phase", [
    (_party(_task(WHICH_MOVE_TASK), last=4), "choose_move"),
    (_party(_task(YES_NO_TASKS[0]), last=1), "yes_no"),
    (_party(_task(), printers=(PRINTER,)), "ack_message"),
    (_party(_task(anim={"state": 12, "cancel_disabled": True, "item_id": 35})), "ack_message"),
])  # fmt: skip
def test_every_question_of_the_party_screen_is_put_to_the_agent(snapshot, phase):
    assert _phase(snapshot) == (phase, False)
    assert _phase(snapshot, open_mode=False) != (phase, False)


@pytest.mark.parametrize("snapshot", [
    _party(_task(), last=1),  # the yes/no window outlives its answer: no task, no question
    _party(_task(YES_NO_TASKS[0]), last=1, printers=({**PRINTER, "waiting_for_button": False},)),
    _party(_task(anim={"state": 3, "cancel_disabled": True, "item_id": 35})),
])
def test_what_is_still_running_is_not_taken_for_a_question(snapshot):
    assert _phase(snapshot) == ("load_party", True)


def _build(snapshot, scene=R.PARTY_LIST):
    seen = StartPartyDetector(True).detect(snapshot)
    return StartPartyBuilder(None).build(
        BuildContext(snapshot=snapshot, scene=seen or NS(scene_id=scene, evidence={}), open=True))


def test_an_ether_lists_the_moves_it_can_restore_and_a_way_back():
    draft = _build(_party(_task(WHICH_MOVE_TASK), last=4))
    assert [option.id for option in draft.options] == ["move:0", "move:1", "cancel"]
    assert "3 PP left" in draft.options[0].description
    assert [option.executor_args["entry"] for option in draft.options] == [0, 1, -1]


def test_a_yes_no_of_the_party_screen_offers_both_answers():
    assert [option.id for option in _build(_party(_task(YES_NO_TASKS[0]), last=1)).options] == [
        "yes", "no"]


def _registered(open_mode=True):
    registries = Registries.new()
    register_party(detectors=registries.detectors, builders=registries.builders,
                   executors=registries.executors, verifiers=registries.verifiers,
                   config={"open": open_mode})
    return registries


def test_a_choice_in_the_party_is_never_made_by_the_runner():
    registries = _registered()
    option = Option(id="swap:1", label="x", legality=Legality.LEGAL, executor_ref=R.REF_SELECT)
    assert not runs_itself(registries.executors, option)


def _verdict(before, after, scene, phase, open_mode=True, from_scene=R.PARTY_LIST):
    option = Option(
        id="party:1", label="x", legality=Legality.LEGAL, executor_ref=R.REF_SELECT,
        action_contract=ActionContract(expected=(
            ExpectedState(kind="menu_closed", surface=from_scene),)),
    )  # fmt: skip
    return _registered(open_mode).verifiers.get(R.POST_EXPECTED).predicate(VerifyContext(
        before=before, after=after, option=option, frame=NS(scene_id=from_scene), args={},
        scene=NS(scene_id=scene, busy=False, evidence={"phase": phase}),
    ))


def test_the_item_asking_on_proves_the_choice_of_the_member():
    before = _party(_task(name="Task_HandleChooseMonInput"), action_name="use_item")
    asks = _party(_task(WHICH_MOVE_TASK), last=4, action_name="use_item")
    assert _verdict(before, asks, R.PARTY_LIST, "choose_move")
    with pytest.raises(ExpectedStateMismatch, match="menu_still_open"):
        _verdict(before, before, R.PARTY_LIST, "choose_mon")


def test_a_start_entry_has_worked_once_its_screen_is_there_not_while_it_is_black():
    ui = _party()
    assert not _verdict(ui, ui, "scene.unknown", None, from_scene=R.START)
    assert _verdict(ui, ui, "pokedex.list", None, from_scene=R.START)
    assert not _verdict(ui, ui, R.START, "choose", from_scene=R.START)


# -- a wrong FAILED makes an agent do it twice ---------------------------------------------------


def _slow(scene_changes):
    """A button whose answer the game animates for longer than the executor waits."""
    console = Console()
    option = Option(id="go", label="GO", legality=Legality.LEGAL, executor_ref="test.go",
                    postcondition_ref="test.arrived")
    perceiver, executor = _parts(console, option)

    def go(_ctx):
        console.busy = True
        yield Tap("a")

    executor.executors.register(ExecutorSpec(
        "test.go", ExecutionKind.MACRO, go, settle_frames=30))
    executor.verifiers.register(VerifierSpec(
        "test.arrived", lambda v: scene_changes and v.after.emulator_frame > 60, max_frames=90))
    frame = perceiver.perceive("d-1").frame
    return executor.execute(frame, "go"), console


def test_an_action_whose_result_is_proven_has_not_failed_because_the_screen_still_moves():
    result, console = _slow(True)
    assert result.status.value == "applied" and console.pressed == ["a"]


def test_without_a_result_a_busy_screen_stays_a_failure():
    result, _ = _slow(False)
    assert result.status.value == "timed_out"


def test_a_message_owned_by_its_task_has_moved_on_when_the_task_is_gone():
    waiting, gone = _party(_task(0x08001000)), _party(_task(0x08002000))
    assert _box_moved_on(NS(before=waiting, after=gone))
    assert not _box_moved_on(NS(before=waiting, after=waiting))


def _leave(pages):
    """Drive the way out of a screen that needs ``pages`` B presses; the number pressed."""
    pressed = 0

    def seen():
        name = "CB2_PokedexScreen" if pressed < pages else "CB2_Overworld"
        return NS(snapshot=NS(ui=NS(main=NS(callback2=NS(name=name, label=name)))),
                  scene=NS(scene_id="x", busy=False))

    steps, answer = _foreign_screen_back(NS(snapshot=seen().snapshot)), None
    while True:
        try:
            step = steps.send(answer)
        except StopIteration:
            return pressed
        if isinstance(step, Tap):
            assert step.buttons == "b"
            pressed += 1
        assert isinstance(step, Tap | Advance | WaitUntil)
        answer = seen()


def test_leaving_a_screen_takes_as_many_b_as_it_has_pages_open():
    assert [_leave(1), _leave(2), _leave(3)] == [1, 2, 3]
    with pytest.raises(RuntimeError, match="did not close"):
        _leave(99)


# -- what the options say ------------------------------------------------------------------------


def _tables():
    tables = GameTables.__new__(GameTables)
    tables.tmhm_move = lambda item: 5 if item == 293 else None
    tables.move = lambda _m: NS(name="ROAR", power=0, type=0, accuracy=100, pp=20)
    tables.type_name = lambda _t: "normal"
    tables._item_texts = ("", "Raises ATTACK in battle.")
    return tables


def test_an_item_says_what_it_does_or_nothing():
    tables = _tables()
    assert tables.item_text(293) == (
        "Teaches Roar (normal, no damage, accuracy 100, 20 PP).")
    assert tables.item_text(1) == "Raises ATTACK in battle."
    assert tables.item_text(999) == ""


def test_two_of_a_kind_in_the_pc_can_be_told_apart():
    tables = NS(species=lambda _s: NS(name="CATERPIE", types=(6, 6), base_hp=45),
                type_name=lambda _t: "bug", move_name=lambda m: {1: "TACKLE", 2: "CUT"}[m])

    def option(pid, hp_iv, moves, slot):
        mon = NS(species=10, personality=pid, nickname="", level=7, moves=tuple(
            NS(move_id=m, pp=5) for m in moves), ivs=NS(hp=hp_iv), evs=NS(hp=0))
        facts = _mon_facts(mon, tables) | {"box": 2, "slot": slot}
        return _action_option(operation="withdraw", mon=mon, facts=facts, args={},
                              legal=Legality.LEGAL)

    first, second = option(1, 0, (1,), 0), option(2, 31, (1, 2), 4)
    assert first.label == second.label
    assert first.description == "In box 3, place 1. HP 23. bug. TACKLE."
    assert second.description == "In box 3, place 5. HP 25. bug. TACKLE, CUT."


def test_the_exit_row_of_an_elevator_leads_nowhere(monkeypatch):
    floors = [{"code": code, "label": code.upper(), "map": (10, n), "place": f"Shop {code}"}
              for n, code in enumerate(("2f", "exit"))]
    monkeypatch.setattr(elevators, "_elevator", lambda _s: ("shop", {"floors": floors}))
    monkeypatch.setattr(elevators, "_map_key", lambda _s: (10, 6))
    snapshot = NS(ui=None)
    floor, leave, _ = elevators.ElevatorBuilder({}).build(
        BuildContext(snapshot=snapshot, scene=NS(scene_id="dialog.elevator"))).options
    assert floor.facts["destination"] == "Shop 2f"
    assert not {"destination", "destination_map", "target"} & set(leave.facts)
    assert "stays where it is" in leave.description
    assert [state.kind for state in leave.action_contract.expected] == ["menu_closed"]


def test_only_the_swap_question_speaks_of_a_swap_and_a_lost_message_is_marked():
    def ask(task):
        snapshot = _party(_task(task), last=1, item_id=13)
        snapshot.party[0].held_item = 121
        return _build(snapshot)

    assert "Swap it" in ask(SWAP_TASKS[0]).context["summary"]
    to_pc, lost = ask(MAIL_TO_PC_TASK), ask(MAIL_LOST_TASK)
    assert "to the PC" in to_pc.context["summary"] and not to_pc.options[0].irreversible
    assert "message is lost" in lost.context["summary"]
    assert [option.irreversible for option in lost.options] == [True, False]


class _Picker:
    """The move list of "Which move should be forgotten?"."""

    def __init__(self, moves=(33, 15, 45, 39)):
        self.moves, self.cursor, self.pressed, self.task = list(moves), 0, [], FORGET_TASK

    @property
    def snapshot(self):
        base = _ui(callback="obs_cb2_pokemon_summary_screen").model_dump(mode="json")
        base["tasks"]["active"] = [_task(self.task)]
        base["menu"] |= {"party": dict(PARTY), "summary_cursor": self.cursor}
        mon = NS(slot=0, moves=tuple(NS(move_id=move) for move in self.moves))
        return NS(ui=UiEvidence.model_validate(base), party=(mon,), usable=True)

    def drive(self, option):
        steps = forget.EXECUTOR.fn(NS(args=dict(option.executor_args), option=option))
        action = next(steps)
        while True:
            button = getattr(action, "buttons", None)
            if button is not None:
                button = button if isinstance(button, str) else button[0]
                self.pressed.append(button.lower())
                self.cursor += {"down": 1, "up": -1}.get(button.lower(), 0)
            try:
                action = steps.send(NS(snapshot=self.snapshot))
            except StopIteration:
                return


def _forget_frame(picker):
    cancel = Option(id="cancel", label="Back", legality=Legality.LEGAL,
                    executor_ref="system_flow.press_b")
    return forget.frame(picker.snapshot, cancel, None)


def test_the_move_to_forget_is_a_typed_choice_that_checks_its_row():
    picker = _Picker()
    options = {option.id: option for option in _forget_frame(picker).options}
    assert list(options) == ["forget_move:0", "forget_move:1", "forget_move:2", "forget_move:3",
                             "cancel"]
    assert not options["forget_move:1"].chooseable  # Cut is an HM move
    chosen = options["forget_move:2"]
    assert chosen.irreversible and not options["cancel"].irreversible
    picker.drive(chosen)
    assert picker.pressed == ["down", "down", "a"]

    changed = _Picker(moves=(33, 15, 99, 39))
    with pytest.raises(RuntimeError, match="A not pressed"):
        changed.drive(chosen)
    assert changed.pressed == []


def test_the_forgotten_move_is_verified_after_the_list_closed():
    before, after = _Picker(), _Picker(moves=(33, 15, 70, 39))
    chosen = _forget_frame(before).options[2]

    def done(now):
        return forget.VERIFIER.predicate(NS(option=chosen, before=before.snapshot,
                                             after=now.snapshot))

    assert not done(before) and not done(after)
    after.task = 0x08000000
    assert done(after)
