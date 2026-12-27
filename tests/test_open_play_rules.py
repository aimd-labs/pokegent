"""What open play must never lose. One test per promise of docs/working-agreement.md.

If a change turns a test here red, the change is wrong, not the test: it takes something away that
a person with the console in hand can do. Only Falk decides that such a promise no longer holds.
Invented data only.
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest
from test_party_exit_prompt import LEARNING_TASKS, snapshot
from test_realtime_decision_idle import _external_decider, composite, decision, with_battle

from pokegent.actions._exec.models import ActionResult
from pokegent.actions.menu.dialog import evidence as E
from pokegent.actions.menu.dialog.builder import DialogBuilder
from pokegent.games.gen3.firered.reader.decision_idle import changed_facts, decision_facts
from pokegent.options.models import Legality


def answers(snap, *, open_play, builder=None):
    draft = (builder or DialogBuilder()).build(NS(
        open=open_play, snapshot=snap, scene=NS(scene_id=E.YES_NO), goal_id="goal",
        objective_kind=None))
    return {option.id: option for option in draft.options}


@pytest.mark.parametrize("task", [E.PARTY_EXIT_TASK, *(name for name, _safe in LEARNING_TASKS)])
def test_a_yes_no_question_can_be_answered_either_way(task):
    snap = snapshot()
    snap.ui.tasks.active[0].func.name = task
    offered = answers(snap, open_play=True)
    assert set(offered) == {"yes", "no"}
    for option in offered.values():
        assert option.legality.chooseable and option.executor_ref, option
        said = option.effect_description
        assert "not authorized" not in said and "not offered" not in said


def test_the_route_never_takes_the_no_away(monkeypatch):
    """The planner wants the field move here. The agent may still decline it."""
    monkeypatch.setattr(E, "yes_no_open", lambda ui: True)
    snap = snapshot()
    snap.ui.tasks.active = ()
    snap.map = None
    builder = DialogBuilder()
    monkeypatch.setattr(builder, "_yes_no_policy", lambda *args: (
        Legality.LEGAL, Legality.UNAVAILABLE, "Uses CUT here.", "Does not use CUT.",
        {"prompt_kind": "field_move", "next_route_step": True, "serves_goal": True}))
    offered = answers(snap, open_play=True, builder=builder)
    assert offered["yes"].legality.chooseable and offered["no"].legality.chooseable


def noisy(read):
    """The same screen a moment later: everything ticks that no answer depends on."""
    snap = read.snapshot
    ui = snap.ui
    battler = NS(battler=1, present=True, species=1, hp=10, status1=0, status2=0, moves=(),
                 chosen_move=3, chosen_action=1)
    battle = read.battle.model_copy(update={
        "comm": (0, 0, 9, 9, 9, 9, 9, 9), "script_ptr": 0x08000011, "turn_marker": 7,
        "move_targets": (3,), "active_battler": 1, "main_func": 0x08000011,
        "battlers": (battler,)})
    snap = snap.model_copy(update={
        "battle": battle, "storage": NS(ui_state=7, cursor_area=2, cursor_position=9),
        "state_hash": "different", "snapshot_seq": 99,
        "player": snap.player.model_copy(update={"money": 1}),
        "ui": ui.model_copy(update={
            "main": ui.main.model_copy(update={"held_keys": 1, "state": 4}),
            "script": ui.script.model_copy(update={"script_ptr": 0x08000011}),
            "field": ui.field.model_copy(update={
                "running_state": "moving", "fanfare_counter": 3, "fade_y": 5}),
        }),
    })
    return replace(read, battle=battle, snapshot=snap)


def test_an_open_decision_is_not_withdrawn_by_what_no_answer_depends_on():
    """The rule, not the case: only named facts count, so new noise needs no new exception."""
    read = composite(battle=True)
    battler = NS(battler=1, present=True, species=1, hp=10, status1=0, status2=0, moves=())
    read = with_battle(read, battlers=(battler,))
    before, after = decision_facts(read), decision_facts(noisy(read))
    assert changed_facts(before, after) == ()
    assert before == after


def test_a_window_is_decoration_while_the_player_can_walk():
    """The banner with the place name takes the slot an old menu still names (#986)."""
    def facts(*, locked, used, quest_log=0):
        read = composite()
        ui = read.snapshot.ui
        ui = ui.model_copy(update={
            "main": ui.main.model_copy(update={"callback2": NS(name="CB2_Overworld", ptr=8)}),
            "script": ui.script.model_copy(update={"controls_locked": locked}),
            "menu": ui.menu.model_copy(update={
                "menu": NS(window_id=1, window_in_use=used, cursor_pos=0, max_cursor_pos=1),
                "yes_no": NS(window_in_use=used, task_active=False, input_ready=False),
                "quest_log_state": quest_log})})
        return decision_facts(replace(read, snapshot=read.snapshot.model_copy(update={"ui": ui})))

    walking = facts(locked=False, used=False)
    assert changed_facts(walking, facts(locked=False, used=True, quest_log=1)) == ()
    assert changed_facts(walking, facts(locked=False, used=False, quest_log=2))  # it plays back
    assert changed_facts(facts(locked=True, used=False), facts(locked=True, used=True))
    assert changed_facts(walking, facts(locked=True, used=True))  # a menu opens


def test_a_finished_action_is_never_reported_as_stale_afterwards(monkeypatch):
    """The next frame may be withdrawn before it is served. That says nothing about the last one."""
    decider = _external_decider(monkeypatch)
    served = threading.Event()
    decider.bind_agent_request(lambda *args: served.set())
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(decider.decide, decision())
            assert served.wait(5)
            decider.choose({"frame_id": decider._frame["frame_id"], "option_id": "confirm"})
            pending.result(timeout=5)
        decider.record_action_result(decision(), ActionResult(
            status="applied", option_id="confirm", verified_outcome=True))
        decider.discard_stale_decision()  # the settle gate drops the next frame
        assert [row["status"] for row in decider._actions_since_decision] == ["applied"]
        assert decider._outcome["status"] == "applied"
    finally:
        decider.close()
