"""#760: a bag pocket tap must settle before anything is read or pressed again.

The native pocket switch owns the menu while it animates and keeps consuming pocket
inputs, so the RAM pocket keeps reading the old value for a few frames after the tap. A
macro that reads once there reports a pocket mismatch on a perfectly good tap, and the
obvious repair — press again — is worse: the switch still consumes that press, so the
pocket chains past the one that was asked for.

The settle wait is bounded, issues no input at all, and only re-presses once when a
settled, input-ready sell list is still on the old pocket (the game never took the tap).
An unreadable bag, a chained pocket, or a switch that never settles fails closed before any
cursor navigation or A press.
"""

from types import SimpleNamespace as NS

from pokegent.actions import Registries, register_all
from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus
from pokegent.actions.menu.shop import macros as M
from pokegent.actions.menu.shop import refs as R
from pokegent.games.gen3.firered.reader.ui_schemas import (
    BagInfo,
    FieldEvidence,
    FnRef,
    ListMenuInfo,
    MainEvidence,
    MenuEvidence,
    ScriptEvidence,
    TaskEvidence,
    TextEvidence,
    UiEvidence,
)
from pokegent.pipeline import Observation

SCENE = NS(scene_id=R.SELL_LIST, busy=False)
OLD_ROD = 264
TARGET_POCKET = 1
START_POCKET = 0
SELL_CALLBACK = FnRef(ptr=0x0809D5F4, name="CB2_BagMenuRun", verified=True)


def _ui(*, pocket=START_POCKET, settled=True, cursor=0, list_open=True, valid=True):
    return UiEvidence(
        valid=valid,
        callback_id="CB2_BagMenuRun" if valid else None,
        menu_type="bag" if valid else None,
        main=MainEvidence(valid=True, confidence=1.0, callback2=SELL_CALLBACK, in_battle=False),
        tasks=TaskEvidence(valid=True, confidence=1.0, active=(), signatures=(), count=0),
        text=TextEvidence(valid=True, confidence=1.0),
        script=ScriptEvidence(valid=True, confidence=1.0, running=False, controls_locked=False),
        menu=MenuEvidence(
            valid=True,
            confidence=1.0,
            bag=BagInfo(
                callback=SELL_CALLBACK,
                location=2,
                bag_open=True,
                pocket=pocket,
                items_above=(0, 0, 0, 0, 0),
                cursor_pos=(cursor, 0, 0, 0, 0),
                active_hint=False,
            ),
            list_menu=ListMenuInfo(
                task_slot=7,
                total_items=1,
                max_showed=1,
                window_id=5,
                scroll_offset=0,
                cursor_row=cursor,
                window_in_use=list_open,
            ),
        ),
        field=FieldEvidence(valid=True, confidence=1.0, fade_active=False, prevent_step=False),
        confidence={"main": 1.0, "tasks": 1.0, "menu": 1.0, "text": 1.0, "field": 1.0},
    )


def _snap(*, pocket=START_POCKET, settled=True, tag="", valid=True, phase=None):
    ui = _ui(pocket=pocket, settled=settled, valid=valid)
    # the synthetic classifier below reads these markers; real RAM carries the same facts
    ui.menu.__dict__["settled"] = settled
    if phase is not None:
        ui.menu.__dict__["phase"] = phase
    return NS(
        usable=True,
        snapshot_seq=1,
        emulator_frame=100,
        rom_profile="firered-us-rev0",
        state_hash=tag,
        health=NS(valid=True),
        ui=ui,
        party=(),
        bag=tuple(
            NS(pocket=name, items=(NS(item_id=OLD_ROD, quantity=1),))
            for name in ("items", "key_items", "poke_balls")
        ),
        player=NS(map_group=0, map_num=0, money=0),
        map=None,
        flags=None,
        battle=None,
    )


def _classifier():
    """Synthetic shop evidence: the sell list is only input-ready once the switch settled."""

    def classify(snapshot):
        ui = snapshot.ui
        if ui is None or not ui.valid or ui.menu.bag is None:
            return None
        phase = ui.menu.__dict__.get("phase")
        if phase == "quantity":
            return NS(scene_id=R.SELL_QUANTITY, busy=False)
        if phase == "prompt":
            return NS(scene_id=R.SHOP_PROMPT, busy=False)
        return NS(scene_id=R.SELL_LIST, busy=not ui.menu.__dict__.get("settled", True))

    return classify


class _P:
    def __init__(self):
        self.obs = []

    def bind_settle(self, settle):
        return None

    def observe(self):
        return self.obs.pop(0) if self.obs else self._fb


class _A:
    def __init__(self):
        self.buttons = []

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        self.buttons.append(buttons)
        return hold_frames

    def advance_frames(self, frames):
        return frames


def _drive(monkeypatch, staged, fallback):
    monkeypatch.delenv("FIRERED_ROM_PATH", raising=False)
    monkeypatch.setattr(M.E, "classify", _classifier())
    registries = Registries.new()
    register_all(registries)
    perceiver = _P()
    perceiver.obs = [Observation(s, SCENE) for s in staged]
    perceiver._fb = Observation(fallback, SCENE)
    actor = _A()
    exe = Executor(
        actor,
        registries.executors,
        registries.verifiers,
        perceiver,
        clock=lambda: 0.0,
        interrupt_requested=lambda: False,
    )
    args = {"item_ref": OLD_ROD, "pocket_index": TARGET_POCKET, "item_index": 0}
    ctx = NS(
        option=NS(facts={}, action_contract=None, executor_args=args),
        args=args,
        frame=NS(scene_id=R.SELL_LIST),
        snapshot=staged[0],
        scene=SCENE,
    )
    return exe._run(registries.executors.get(R.REF_SELL_ITEM), None, ctx, {}), actor


def _pocket_taps(actor):
    return [buttons for buttons in actor.buttons if buttons in ("left", "right")]


def test_a_tap_that_has_not_settled_yet_is_waited_for_without_another_press(monkeypatch):
    before = _snap(tag="before")
    # Tap landed, the switch is animating: the pocket still reads the old value, then it
    # settles on the requested pocket with its own list back under input control.
    animating = _snap(pocket=START_POCKET, settled=False, tag="animating")
    landed = _snap(pocket=TARGET_POCKET, settled=False, tag="landed")
    settled = _snap(pocket=TARGET_POCKET, settled=True, tag="settled")
    quantity = _snap(pocket=TARGET_POCKET, settled=True, tag="quantity", phase="quantity")

    result, actor = _drive(
        monkeypatch,
        [before] + [animating] * 12 + [landed] * 6 + [settled] * 30,
        quantity,
    )

    assert result.status is ActionStatus.APPLIED, result.reason
    assert len(_pocket_taps(actor)) == 1


def test_a_chained_switch_never_receives_another_pocket_press(monkeypatch):
    before = _snap(tag="before")
    # The switch consumed the tap and ran on to the next pocket: the macro must not add
    # another press, and must not act on a pocket it never asked for.
    chained = _snap(pocket=2, settled=True, tag="chained")
    prompt = _snap(pocket=2, settled=True, tag="prompt", phase="prompt")

    result, actor = _drive(monkeypatch, [before, chained, chained], prompt)

    assert result.status is ActionStatus.UNCERTAIN, result.status
    assert "chained" in result.reason
    assert len(_pocket_taps(actor)) == 1
    assert "a" not in actor.buttons


def test_a_tap_the_game_never_saw_is_re_pressed_once_on_a_settled_list(monkeypatch):
    before = _snap(tag="before")
    # Nothing happened: the list stays settled on the old pocket, so the tap was dropped and
    # exactly one re-press is warranted — after which the switch finally takes it.
    dropped = _snap(pocket=START_POCKET, settled=True, tag="dropped")
    landed = _snap(pocket=TARGET_POCKET, settled=True, tag="landed")
    quantity = _snap(pocket=TARGET_POCKET, settled=True, tag="quantity", phase="quantity")

    result, actor = _drive(
        monkeypatch,
        [before] + [dropped] * 30 + [landed] * 30,
        quantity,
    )

    assert result.status is ActionStatus.APPLIED, result.reason
    assert len(_pocket_taps(actor)) == 2


def test_a_switch_that_never_settles_fails_closed(monkeypatch):
    before = _snap(tag="before")
    animating = _snap(pocket=START_POCKET, settled=False, tag="animating")
    prompt = _snap(pocket=START_POCKET, settled=False, tag="prompt", phase="prompt")

    result, actor = _drive(monkeypatch, [before] + [animating] * 8, prompt)

    assert result.status is ActionStatus.UNCERTAIN, result.status
    assert "settle" in result.reason
    assert len(_pocket_taps(actor)) <= 2
    assert "a" not in actor.buttons


def test_a_pocket_reached_from_the_left_settles_the_same_way(monkeypatch):
    before = _snap(pocket=2, tag="before")
    animating = _snap(pocket=2, settled=False, tag="animating")
    landed = _snap(pocket=TARGET_POCKET, settled=False, tag="landed")
    settled = _snap(pocket=TARGET_POCKET, settled=True, tag="settled")
    quantity = _snap(pocket=TARGET_POCKET, settled=True, tag="quantity", phase="quantity")

    result, actor = _drive(
        monkeypatch, [before] + [animating] * 12 + [landed] * 6 + [settled] * 30, quantity
    )

    assert result.status is ActionStatus.APPLIED, result.reason
    assert _pocket_taps(actor) == ["left"]


def test_a_pocket_that_never_returns_input_ownership_fails_closed(monkeypatch):
    before = _snap(tag="before")
    # The pocket already reads the requested value, but the switch still owns the menu: the
    # macro must not read the cursor or press A on that.
    owned = _snap(pocket=TARGET_POCKET, settled=False, tag="owned")
    prompt = _snap(pocket=TARGET_POCKET, settled=False, tag="prompt", phase="prompt")

    result, actor = _drive(monkeypatch, [before] + [owned] * 40, prompt)

    assert result.status is ActionStatus.UNCERTAIN, result.status
    assert "settle" in result.reason
    assert len(_pocket_taps(actor)) <= 2
    assert "a" not in actor.buttons


def test_an_unreadable_bag_during_the_switch_fails_closed(monkeypatch):
    before = _snap(tag="before")
    broken = _snap(tag="broken", valid=False)
    prompt = _snap(tag="prompt", phase="prompt")

    result, actor = _drive(monkeypatch, [before, broken], prompt)

    assert result.status is ActionStatus.UNCERTAIN, result.status
    assert "unreadable" in result.reason
    assert "a" not in actor.buttons
