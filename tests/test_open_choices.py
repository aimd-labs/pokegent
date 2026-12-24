"""Open mode: a choice with too many values to list is described once and filled in by the agent.

The one mechanism (``Form``) from the frame over HTTP to the model's answer, and its users: the
keyboard, every "how many", and the questions that have two answers. Synthetic data only.
"""

from types import SimpleNamespace as NS

import pytest
from test_choose_first_wins import _choose, _start_offer, no_sockets  # noqa: F401
from test_field_start_menu_entry import _ui
from test_open_mode import MENU
from test_shop_duplicate_buy_ids import _tables

from pokegent.actions._exec.models import Tap, Terminal, WaitUntil
from pokegent.actions.battle.builder import BattleBuilder
from pokegent.actions.menu import amount
from pokegent.actions.menu.shop.builder import ShopBuilder
from pokegent.actions.menu.system_flow import naming
from pokegent.actions.menu.system_flow.build_endgame import naming as naming_frame
from pokegent.agent.player import parse_answer
from pokegent.games.gen3.firered.reader.screen_text import CONFIRM_TASK
from pokegent.games.gen3.firered.reader.ui_schemas import UiEvidence
from pokegent.options.models import DecisionFrame, Legality, Option, fingerprint
from pokegent.server import ExternalDecider


def _option(key, **fields):
    return Option(id=key, label=key, legality=Legality.LEGAL, executor_ref="test.action", **fields)


def _frame(*options, forms=()):
    return DecisionFrame(
        decision_id="decision-1", run_id="run-1", snapshot_seq=1, scene_id="shop.buy_quantity",
        scene_confidence=1, state_fingerprint=fingerprint("s"), options=options, forms=forms,
    )  # fmt: skip


AMOUNT = amount.amount_form(40, lambda n: _option(f"quantity:{n}"))


# -- the mechanism -------------------------------------------------------------------------------


def test_a_form_stands_for_every_id_it_can_make_and_for_no_other():
    frame = _frame(_option("back"), forms=(AMOUNT,))
    assert frame.get("quantity:37").id == "quantity:37" and frame.offers("quantity:37")
    for wrong in ("quantity:0", "quantity:41", "quantity:07", "quantity:x", "quantity:", "name:A"):
        assert not frame.offers(wrong)
    assert "quantity:37" not in [option.id for option in frame.options]


def test_one_listed_option_beside_a_form_is_still_a_decision():
    assert _frame(_option("back")).forced_option().id == "back"
    assert _frame(_option("back"), forms=(AMOUNT,)).forced_option() is None


def test_the_server_takes_a_filled_in_form_and_says_why_it_refuses_one(no_sockets):  # noqa: F811
    decider = ExternalDecider(port=19760, timeout=30.0, frame_wait_timeout=5.0)
    thread, outcome = _start_offer(decider, _frame(_option("back"), forms=(AMOUNT,)))
    assert decider._frame["state"]["also_accepted"] == {"quantity:<n>": "any amount from 1 to 40"}
    with pytest.raises(ValueError, match="a whole number from 1 to 40"):
        _choose(decider, "quantity:41")
    assert _choose(decider, "quantity:37")["accepted"] is True
    thread.join(timeout=3.0)
    assert outcome["result"].option_id == "quantity:37"


def test_a_model_may_answer_with_a_filled_in_form():
    also = ["quantity:<n>", "name:<TEXT>"]
    assert parse_answer('{"option": "quantity:7"}', ["back"], also)["option"] == "quantity:7"
    assert parse_answer('{"option": "name:Mr. X"}', ["back"], also)["option"] == "name:Mr. X"
    assert parse_answer("I take quantity:7 now", ["back"], also)["option"] == "quantity:7"
    assert parse_answer('{"option": "quantity:7"}', ["back"]) is None
    assert parse_answer("maybe name:Mr. X", ["back"], also) is None  # where does it end?


# -- the keyboard --------------------------------------------------------------------------------


class Keyboard:
    """The naming screen as RAM shows it: pages, a cursor that wraps, a field of ``limit``."""

    def __init__(self, text="", page=naming.UPPER, limit=7, lose=(), ignores_ok=False):
        self.text, self.page, self.limit = text, page, limit
        self.x = self.y = 0
        self.stored, self.open = None, True
        self.lose, self.presses, self.ignores_ok = set(lose), 0, ignores_ok

    def observe(self):
        return NS(
            scene=NS(scene_id="naming.keyboard" if self.open else "field.free", busy=False),
            snapshot=NS(ui=NS(main=NS(
                naming_text=self.text, naming_screen_page=self.page, naming_cursor_x=self.x,
                naming_cursor_y=self.y, naming_stored=self.stored,
            ))),
        )  # fmt: skip

    def press(self, button):
        self.presses += 1
        if self.presses in self.lose:
            return
        side = naming.BUTTON_COLUMN[self.page]
        if button == "select":
            self.page, self.x, self.y = (self.page + 1) % 3, 0, 0
        elif button == "start":
            self.x, self.y = side, naming.OK_ROW
        elif button in ("left", "right"):
            self.x = (self.x + (1 if button == "right" else -1)) % (side + 1)
        elif button in ("up", "down"):
            self.y = (self.y + (1 if button == "down" else -1)) % 4
        elif button == "b":
            self.text = self.text[:-1]
        elif self.x == side:
            self.stored, self.open = self.text, self.ignores_ok
        elif len(self.text) < self.limit:
            self.text += naming._ROWS[self.page][self.y][self.x]

    def run(self, name):
        steps = naming.type_name(NS(args={"name": name}, snapshot=self.observe().snapshot))
        answer = None
        for _ in range(500):
            try:
                step = steps.send(answer)
            except StopIteration:
                return self.stored
            if isinstance(step, Terminal):
                return step.reason
            if isinstance(step, Tap):
                self.press(step.buttons)
            elif isinstance(step, WaitUntil):
                assert step.predicate(self.observe()), "waits for something that never comes"
            answer = self.observe()
        raise AssertionError("still typing")


@pytest.mark.parametrize("name", ["ASH", "Mr. X-7", "a!?♂♀", "zZ9", "Bad’Guy"])
def test_any_name_the_keyboard_has_is_typed_and_stored(name):
    assert Keyboard().run(name) == name


def test_what_is_in_the_field_is_corrected_not_added_to():
    assert Keyboard(text="REDFISH").run("RED") == "RED"
    assert Keyboard(text="ASX", page=naming.SYMBOLS).run("ASH") == "ASH"


def test_a_lost_press_does_not_spoil_the_name():
    assert Keyboard(lose=(2, 5, 9)).run("Mia") == "Mia"


@pytest.mark.parametrize("text, reason", [
    ("Zoé", "no é"), ("ABCDEFGH", "1 to 7"), ("", "1 to 7"), (" A", "no space at its ends"),
])
def test_a_name_that_cannot_be_typed_is_refused_with_the_reason(text, reason):
    assert reason in naming.form(7).make(text)


def _naming(open_mode):
    main = NS(naming_max_chars=10, naming_text="", naming_kind=2, naming_screen_page=1)
    return naming_frame(
        NS(open=open_mode), NS(ui=NS(main=main)), NS(evidence={"phase": "keyboard"}),
        NS(new_game=NS(enabled=False)),
    )


def test_the_name_form_exists_only_in_open_mode():
    draft = _naming(True)
    assert [form.pattern for form in draft.forms] == ["name:<TEXT>"]
    assert "1 to 10 characters" in draft.forms[0].help
    assert "caught Pokemon" in draft.context["summary"]
    assert _naming(False).forms == ()


@pytest.mark.parametrize("open_mode, ids", [
    (True, ["decline_nickname", "give_nickname"]), (False, ["decline_nickname"]),
])
def test_a_caught_pokemon_may_get_a_nickname(monkeypatch, open_mode, ids):
    builder = BattleBuilder.__new__(BattleBuilder)
    monkeypatch.setattr(builder, "_fp", lambda *a, **k: fingerprint("x"), raising=False)
    monkeypatch.setattr(builder, "_context", lambda *a, **k: {}, raising=False)
    monkeypatch.setattr("pokegent.actions.battle.builder._said", lambda _view: None)
    draft = builder._ended(NS(open=open_mode, scene=NS(scene_id="battle.ended")), NS(), "nickname")
    assert [option.id for option in draft.options] == ids
    assert [option.executor_args["cursor"] for option in draft.options] == [1, 0][: len(ids)]


# -- how many ------------------------------------------------------------------------------------


class Dial:
    """The game's dial: one step up/down with wrap-around, ten right/left up to the ends."""

    def __init__(self, value=1, most=99, lose=()):
        self.value, self.most, self.lose, self.pressed = value, most, set(lose), []

    def press(self, _snapshot, button):
        self.pressed.append(button)
        if len(self.pressed) not in self.lose:
            step = {"up": 1, "down": -1, "right": 10, "left": -10}[button]
            self.value = max(1, min(self.most, self.value + step))
        return NS(snapshot=self)
        yield

    def turn(self, target):
        steps = amount.dial(self, lambda d: d.value, target, self.press)
        with pytest.raises(StopIteration):
            next(steps)
        return self.value


@pytest.mark.parametrize("start, target, presses", [
    (1, 99, 18), (1, 37, 9), (37, 5, 5), (1, 1, 0),
])
def test_the_dial_reaches_any_amount_with_steps_of_ten_and_one(start, target, presses):
    dial = Dial(start)
    assert dial.turn(target) == target and len(dial.pressed) <= presses


def test_a_lost_press_is_repeated_and_a_dead_dial_is_an_error():
    assert Dial(lose=(1, 3)).turn(23) == 23
    dead = Dial(lose=range(1, 100))
    with pytest.raises(RuntimeError, match="wanted 23"):
        next(amount.dial(dead, lambda d: d.value, 23, dead.press))


def _evidence(*tasks, menu=None):
    base = _ui().model_dump(mode="json")
    base["tasks"]["active"] = [
        {"slot": i, "priority": 0, "prev": 0, "next": 0, "data": data,
         "func": {"ptr": ptr | 1, "name": None, "verified": False, "thumb_rom": True}}
        for i, (ptr, data) in enumerate(tasks)
    ]
    base["menu"]["menu"] = menu
    return UiEvidence.model_validate(base)


def test_every_dial_of_the_bag_is_read_from_its_task():
    ui = _evidence((0x08109DEC, [0, 0, 15, 0, 0, 0, 0, 0, 4]))
    verb, now, most = amount.open_dial(ui)
    assert "toss" in verb and (now, most) == (4, 15)
    assert amount.open_dial(_evidence((0x08109DEC, [0] * 9))) is None  # not set up yet
    assert amount.open_dial(_evidence()) is None


def test_a_yes_no_of_the_bag_counts_only_while_its_task_waits():
    menu = {**MENU, "max_cursor_pos": 1}
    assert amount.open_confirm(_evidence((CONFIRM_TASK, [0] * 16), menu=menu))
    assert not amount.open_confirm(_evidence(menu=menu))
    yes, no = amount.confirm_options()
    assert yes.irreversible and not no.irreversible
    assert [yes.executor_args["entry"], no.executor_args["entry"]] == [0, 1]


def _shop(**bag):
    builder = ShopBuilder(None)
    builder.tables = _tables()
    snapshot = NS(
        player=NS(map_group=3, map_num=13, money=4650), party=(), usable=True, map=None, ui=NS(),
        bag=(NS(pocket="items", items=tuple(NS(item_id=int(k[1:]), quantity=v)
                                            for k, v in bag.items())),),
    )
    return builder, snapshot


def test_any_affordable_amount_can_be_bought(monkeypatch):
    from pokegent.actions.menu.shop import builder as shop

    monkeypatch.setattr(shop.E, "selected_item", lambda _s: 2)  # costs 200
    monkeypatch.setattr(shop.E, "quantity", lambda _s: 1)
    builder, snapshot = _shop()
    draft = builder.buy_quantity(snapshot, any_amount=True)
    assert [o.id for o in draft.options] == ["quantity:1", "quantity:23", "back"]
    form, = draft.forms
    assert form.make("17").executor_args["target_quantity"] == 17
    assert form.make("24") == "quantity:<n> takes a whole number from 1 to 23"
    closed = builder.buy_quantity(snapshot)
    assert closed.forms == () and "quantity:5" in [o.id for o in closed.options]


def test_any_owned_amount_can_be_sold(monkeypatch):
    from pokegent.actions.menu.shop import builder as shop

    monkeypatch.setattr(shop.E, "selected_item", lambda _s: 2)
    monkeypatch.setattr(shop.E, "quantity", lambda _s: 1)
    monkeypatch.setattr(shop, "_sell_item_facts", lambda *_a: {})
    builder, snapshot = _shop(i2=12)
    draft = builder.sell_quantity(snapshot, any_amount=True)
    assert [o.id for o in draft.options] == ["quantity:1", "quantity:12", "back"]
    assert draft.forms[0].make("7").executor_args["target_quantity"] == 7
    assert isinstance(draft.forms[0].make("13"), str)
