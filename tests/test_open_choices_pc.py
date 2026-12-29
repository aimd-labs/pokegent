"""Open mode in the PC, the TM CASE and START: every menu of the game is a choice of its own."""

from types import SimpleNamespace as NS

import pytest
from test_field_start_menu_entry import _ui
from test_open_mode import MENU

from pokegent.actions._exec.models import Tap, WaitUntil
from pokegent.actions.menu.amount import _answer_save
from pokegent.actions.menu.dialog.prompts import PromptInfo, prompt_consequences
from pokegent.actions.menu.shop.builder import ShopBuilder
from pokegent.actions.menu.start_party import refs as P
from pokegent.actions.menu.start_party.builder import StartPartyBuilder, _teach_form
from pokegent.actions.menu.system_flow import box, item_pc, tm_case
from pokegent.actions.menu.system_flow import evidence as E
from pokegent.actions.menu.system_flow import symbols as S
from pokegent.actions.menu.system_flow.build_pc import _storage_main, foreign_menu, pc_main
from pokegent.actions.menu.system_flow.facts import render_system_flow
from pokegent.actions.menu.system_flow.macros import _on_the_grid
from pokegent.actions.menu.system_flow.policy import SystemFlowOptions
from pokegent.actions.menu.system_flow.verify import _moved_on_for
from pokegent.games.gen3.firered.reader.ui_schemas import UiEvidence
from pokegent.options.models import Legality, Option, Risk, criterion_text
from pokegent.options.registry import BuildContext

MON_MENU, RELEASE, SHRINKS = int(box.MON_MENU, 16), int(S.PC_STORAGE_RELEASE, 16), 2
TABLES = NS(
    species=lambda s: NS(name=f"S{s}", types=(0,), base_hp=40), species_name=lambda s: f"S{s}",
    type_name=lambda _t: "normal", move_name=lambda m: f"M{m}", tmhm_move=lambda i: i - 200,
    item_name=lambda i: {13: "POTION", 291: "TM03", 341: "HM03"}[i],
    item_text=lambda i: f"Teaches M{i - 200}.", can_learn_tmhm=lambda s, _i: s == 1,
)  # fmt: skip


def _evidence(callback="CB2_PokeStorage", task=None, name=None, rows=None):
    base = _ui(callback=callback).model_dump(mode="json")
    if name or task:
        base["tasks"]["active"] = [{
            "slot": 0, "priority": 0, "prev": 0, "next": 0, "data": [0] * 16,
            "func": {"ptr": (task or 0x08000000) | 1, "name": name, "verified": bool(name),
                     "thumb_rom": True},
        }]  # fmt: skip
    base["menu"]["menu"] = None if rows is None else {**MENU, "max_cursor_pos": rows - 1}
    ui = UiEvidence.model_validate(base)
    return ui.model_copy(update={"confidence": {"main": 1.0, "tasks": 1.0, "menu": 1.0}})


def _mon(pid, slot=0, **more):
    fields = {"species": 1, "nickname": f"N{pid}", "level": 7, "hp": 9, "max_hp": 9, "moves": (),
              "is_egg": False, "held_item": 0}  # fmt: skip
    return NS(personality=pid, slot=slot, **{**fields, **more})


def _storage(mode=2, state=0, holding=None, area=0, at=0):
    boxes = ((_mon(11), None, _mon(12)), (_mon(13), _mon(14), _mon(15)), (None, None, None))
    return NS(boxes=boxes, names=("A", "B", "C"), box_option=mode, ui_state=state, cursor_area=area,
              cursor_position=at, cursor_settled=True, current_box=0, held_mon=holding,
              is_holding_mon=holding is not None, occupied=5,
              pc_items=(NS(item_id=13, quantity=4),),
              get=lambda b, s: boxes[b][s])  # fmt: skip


def _snapshot(ui, party=6, storage=None, bag=()):
    return NS(ui=ui, usable=True, rom_profile="firered-us-rev0", storage=storage or _storage(),
              party=tuple(_mon(100 + i, i) for i in range(party)), bag=bag, map=None, flags=None,
              health=NS(valid=True, confidence={"party": 1.0}))  # fmt: skip


def _pc(snapshot, open_mode=True):
    verdict = E.classify(snapshot)
    ctx = BuildContext(snapshot=snapshot, scene=NS(scene_id=verdict.scene_id), open=open_mode)
    return pc_main(ctx, snapshot, verdict, SystemFlowOptions(tables=TABLES)), verdict


def _ids(draft):
    return [option.id for option in draft.options]


def _boxes(**storage):
    party = storage.pop("party", 6)
    return _pc(_snapshot(_evidence(name=S.PC_STORAGE_TASK), party, _storage(**storage)))[0]


# -- what opens over the boxes -------------------------------------------------------------------


def test_the_menu_of_a_pokemon_stays_open_for_the_agent():
    snapshot = _snapshot(_evidence(task=MON_MENU, rows=6), storage=_storage(state=2))
    draft, verdict = _pc(snapshot)
    assert (verdict.evidence["phase"], verdict.busy) == ("storage_menu", False)
    assert _ids(draft) == ["cancel"] and "N11" in draft.context["summary"]
    assert _ids(_pc(snapshot, open_mode=False)[0]) == ["dismiss_pc_storage_error"]


def test_a_release_is_a_yes_that_cannot_be_undone():
    snapshot = _snapshot(_evidence(task=RELEASE, rows=2), storage=_storage(area=1, at=3))
    draft, _ = _pc(snapshot)
    yes, no = draft.options
    assert yes.irreversible and yes.risk is Risk.HIGH and "N103" in yes.semantic_prompt
    assert (yes.executor_args["entry"], no.executor_args["entry"]) == (0, 1)
    assert not no.irreversible and no.facts["escape"]


def test_a_release_is_paged_message_by_message():
    def seen(state):
        return E.classify(_snapshot(_evidence(task=RELEASE), storage=_storage(state=state)))

    assert seen(SHRINKS).busy and not seen(4).busy
    assert E.phase_key(seen(4)) != E.phase_key(seen(5))
    draft, _ = _pc(_snapshot(_evidence(task=RELEASE), storage=_storage(state=4)))
    assert _ids(draft) == ["cancel"]


# -- the boxes themselves ------------------------------------------------------------------------


def _make(draft, option_id):
    prefix, _, text = option_id.partition(":")
    return next(f for f in draft.forms if f.pattern.startswith(prefix + ":")).make(text)


def test_every_pokemon_and_every_box_can_be_reached_in_one_choice():
    draft = _boxes()
    assert "box_menu" in _ids(draft) and "team_review" not in draft.context
    assert _make(draft, "menu:1:3").executor_args == {"box": 0, "place": 2, "pid": 12}
    assert _make(draft, "menu:0:2").executor_args == {"box": -1, "place": 1, "pid": 101}
    assert _make(draft, "box:3").executor_args == {"box": 2}
    assert _make(draft, "move:12:3").executor_args == {
        "pid": 12, "box": 0, "slot": 2, "target_box": 2, "target_slot": 0}  # fmt: skip


@pytest.mark.parametrize("wrong", [
    "menu:1:2", "menu:9:1", "menu:0:7", "menu:1", "box:4", "box:0", "move:12:2", "move:99:1",
    "move:x:1",
])  # fmt: skip
def test_what_is_not_there_is_refused_with_a_reason(wrong):
    assert isinstance(_make(_boxes(), wrong), str)


def test_a_carried_pokemon_has_one_free_place_and_a_form_for_all_others():
    draft = _boxes(holding=_mon(77))
    assert _ids(draft) == ["move:place:box:0:1", "move:cancel"]
    assert "N77" in draft.context["summary"]
    assert _make(draft, "place:2:1").executor_args["target_box"] == 1
    assert _make(draft, "place:0:6").executor_args["target_kind"] == "party"
    assert isinstance(_make(draft, "place:9:1"), str)
    assert isinstance(_make(_boxes(holding=_mon(77), party=2), "place:0:6"), str)


@pytest.mark.parametrize("area, buttons", [(0, []), (2, ["down"])])
def test_the_cursor_leaves_the_name_of_the_box_before_a_pokemon_is_chosen(area, buttons):
    ui = _evidence(name=S.PC_STORAGE_TASK)

    def seen(area):
        return NS(snapshot=_snapshot(ui, storage=_storage(area=area)))

    pressed, steps, answer = [], _on_the_grid(seen(area)), None
    with pytest.raises(StopIteration) as done:
        while True:
            step = steps.send(answer)
            if isinstance(step, Tap):
                pressed.append(step.buttons)
            answer = seen(0)
    assert [str(b).lower().strip("(),'") for b in pressed] == buttons
    assert done.value.value.snapshot.storage.cursor_area == 0


def test_a_full_party_is_given_as_the_reason_that_nothing_can_be_withdrawn():
    full, room = _boxes(mode=0), _boxes(mode=0, party=3)
    assert "party is full" in full.context["summary"]
    assert "party is full" not in room.context["summary"]
    assert Legality.LEGAL in {o.legality for o in room.options if o.id.startswith("withdraw:")}
    menus = NS(pokemon_storage=lambda _c: (NS(stable_key="pc_storage:withdraw", label="W"),))
    menu = _storage_main(_snapshot(_evidence(rows=5)), E.Verdict("pc.main", 1.0),
                         SystemFlowOptions(tables=TABLES, menus=menus))
    assert "party is full" in menu.context["summary"]


# -- the player's own PC -------------------------------------------------------------------------

BAG = (NS(pocket="items", items=(NS(item_id=13, quantity=5),)),
       NS(pocket="key_items", items=(NS(item_id=341, quantity=1),)))  # fmt: skip


def _items(phase):
    names = {"13": "POTION"}
    return item_pc.frame(_snapshot(_evidence(), bag=BAG), phase, lambda i: names[str(i)])


def test_the_items_of_the_pc_have_names_and_any_amount():
    draft = _items(item_pc.TOP)
    assert _ids(draft) == ["player_pc:mailbox", "player_pc:cancel"]
    assert (draft.context["items_in_the_pc"], draft.context["items_pocket"]) == (
        "13 POTION x4", "13 POTION x5")
    assert _make(draft, "withdraw_item:13:4").label == "Withdraw 4 POTION"
    assert _make(draft, "deposit_item:13:5").executor_args["amount"] == 5
    assert _make(draft, "withdraw_item:13:5") == "POTION: 4 to take out of the PC"
    assert isinstance(_make(draft, "deposit_item:x:1"), str)


def test_a_submenu_of_the_pc_does_not_repeat_the_menu_above_it():
    assert _ids(_items(item_pc.ITEMS)) == ["player_pc:item_cancel"]
    listed = _items("item_list")
    assert _ids(listed) == ["cancel"] and listed.forms == ()


def test_only_the_exact_amount_counts_as_moved():
    def after(pc, bag):
        return NS(usable=True, storage=NS(pc_items=(NS(item_id=13, quantity=pc),)),
                  bag=(NS(pocket="items", items=(NS(item_id=13, quantity=bag),)),))

    out = {"direction": "withdraw", "item": 13, "amount": 3}
    assert item_pc._moved(after(4, 5), after(1, 8), out)
    assert not item_pc._moved(after(4, 5), after(3, 6), out)
    assert item_pc._moved(after(1, 8), after(4, 5), {**out, "direction": "deposit"})


def test_a_is_not_pressed_on_a_row_the_cursor_never_reached():
    def at(row):
        listing = NS(scroll_offset=0, cursor_row=row, window_in_use=True)
        return NS(snapshot=NS(ui=NS(valid=True, menu=NS(list_menu=listing))))

    steps, buttons = item_pc._choose(at(0), 1), []
    buttons.append(next(steps).buttons)
    buttons.append(steps.send(at(0)).buttons)  # lost: pressed again
    buttons.append(steps.send(at(1)).buttons)
    assert [str(b).lower().strip("(),'") for b in buttons] == ["down", "down", "a"]
    stuck = item_pc._choose(at(0), 1)
    next(stuck)
    with pytest.raises(RuntimeError, match="A not pressed"):
        for _ in range(9):
            stuck.send(at(0))


# -- the TM CASE, START and the save question ----------------------------------------------------


def test_the_tm_case_lists_what_each_one_teaches_and_to_whom():
    pocket = (NS(item_id=341, quantity=1), NS(item_id=291, quantity=2))
    snapshot = _snapshot(_evidence("fn:0x08131864", task=tm_case.LIST), party=1,
                         bag=(NS(pocket="tms_hms", items=pocket),))  # fmt: skip
    verdict = E.classify(snapshot)
    draft = foreign_menu(NS(open=True), snapshot, verdict, SystemFlowOptions(tables=TABLES))
    assert _ids(draft) == ["tm:341", "tm:291", "cancel"]
    assert [o.label for o in draft.options[:2]] == ["No3", "No03"]
    assert draft.options[1].description == "TM03 (x2). Teaches M91. Can learn it now: S1."
    over = _snapshot(_evidence("fn:0x08131864", task=0x08132568, rows=3))
    assert _ids(foreign_menu(NS(open=True), over, E.classify(over),
                             SystemFlowOptions(tables=TABLES))) == ["cancel"]
    assert E.classify(_snapshot(_evidence("fn:0x08131894"))).busy


def _start(monkeypatch, open_mode):
    from pokegent.actions._exec.contracts import MenuEntry, MenuModel
    from pokegent.actions.menu.start_party import builder

    rows = [MenuEntry(stable_key=f"start:{key}", label=key.upper()) for key in ("bag", "save")]
    monkeypatch.setattr(builder, "_model", lambda *_a: MenuModel(
        surface=P.START, entries=tuple(rows), selected_key="start:bag"))
    ctx = NS(open=open_mode, snapshot=_snapshot(_evidence("CB2_Overworld")), objective=None,
             scene=NS(scene_id=P.START, evidence={}), goal_id=None, objective_levels=())
    return StartPartyBuilder(None).build(ctx)


def test_start_lists_its_own_rows_and_nothing_else(monkeypatch):
    draft = _start(monkeypatch, True)
    assert _ids(draft) == ["start:bag", "start:save"]
    assert draft.context["summary"] == "The START menu is open."
    assert not {"team_facts", "team_facts_text"} & set(draft.context)
    closed = _start(monkeypatch, False)
    assert _ids(closed) == ["start:save"] and "team_facts" in closed.context


def test_teaching_from_start_is_one_form():
    option = Option(id="teach:291", label="x", legality=Legality.LEGAL, executor_ref="a.b",
                    facts={"item_name": "TM03", "move_name": "Water Pulse"})  # fmt: skip
    form, = _teach_form([option])
    assert "TM03 (Water Pulse)" in form.help and "291" not in form.help
    for text in ("TM03", "tm03 (Water Pulse)", "Water Pulse", "291"):
        assert form.make(text) is option
    assert isinstance(form.make("292"), str) and _teach_form([]) == ()


def test_no_to_saving_has_worked_when_start_is_back():
    def seen(menu_type):
        ui = _evidence("CB2_Overworld", task=0x0806F1F0, name="Task_StartMenuHandleInput")
        return _snapshot(ui.model_copy(update={"menu_type": menu_type}))

    question, start = seen("start_menu_subprompt"), seen("start_menu")
    moved = _moved_on_for(frozenset())
    assert moved(NS(before=question, after=start))
    assert not moved(NS(before=question, after=question))


# -- texts ---------------------------------------------------------------------------------------


def _asked(question):
    return prompt_consequences(PromptInfo("unknown", "", question=question,
                                          full_text=question, digest="d"))


def test_only_the_question_for_a_nickname_opens_the_keyboard():
    assert _asked("Give a nickname to the captured PIDGEY?") is not None
    assert _asked("Want me to rate the nicknames of your POKEMON?") is None


def test_an_effect_that_repeats_the_option_is_left_out():
    option = Option(id="x", label="POTION", legality=Legality.LEGAL, executor_ref="a.b",
                    effect_description="Selects 'POTION'.")  # fmt: skip
    assert "Effect" not in criterion_text(option)
    told = option.model_copy(update={"effect_description": "Restores 20 HP."})
    assert "Effect: Restores 20 HP" in criterion_text(told)


def test_nothing_is_said_about_what_backing_out_does():
    assert render_system_flow({"owner": "none", "menu": "options"}) == []


def test_after_a_sale_quit_says_where_it_leads():
    snapshot = NS(player=NS(money=1), bag=())
    quit_ = next(o for o in ShopBuilder(None).sell_done(snapshot).options if o.id == "quit")
    assert "BUY, SELL, SEE YA" in quit_.description


def test_yes_to_saving_counts_when_the_next_question_looks_the_same():
    def seen(cursor, printing=False):
        menu = NS(window_in_use=True, consistent=True, cursor_pos=cursor)
        return NS(ui=NS(valid=True, menu=NS(menu=menu), menu_type="start_menu_subprompt",
                        text=NS(printing=printing)))

    ctx = NS(snapshot=seen(1), args={"entry": 0}, option=NS(facts={}), frame=None)
    steps, pressed = _answer_save(ctx), []
    step = next(steps)
    while not isinstance(step, WaitUntil):
        pressed.append(step.buttons)
        step = steps.send(NS(snapshot=seen(0)))
    assert pressed == ["up", "a"]  # the cursor stood on NO
    assert not step.predicate(NS(snapshot=seen(0)))
    assert step.predicate(NS(snapshot=seen(0, printing=True)))
    assert list(steps) == [] and ctx.args["_done"] is True
