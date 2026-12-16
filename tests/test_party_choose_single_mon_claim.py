"""A scripted ``ChoosePartyMon`` list is chooseable even before its cursor task resolves.

The Route 12 Fishing House guru runs ``special ChoosePartyMon`` (``0x009F``), which opens
``PARTY_MENU_TYPE_CHOOSE_SINGLE_MON`` + ``PARTY_ACTION_CHOOSE_AND_CLOSE``. On the live frames
(``live-0757`` ckpt 25 / ``live-0758`` f297) the reader corroborates the menu but the task window
is still empty, so the detector parked the list as a busy ``load_party`` and the only option
anywhere was the ``cancel`` escape. Cancelling aborts the scripted step
(``system_flow.moved_on`` never met), so the next talk re-opened the same menu forever and the
Super Rod path never resumed. These tests pin the claim, the rows served, and the fail-closed
neighbours (contest, move-relearner, item transfer).
"""

from types import SimpleNamespace
from typing import Any

from pokegent.actions.menu.start_party import refs as R
from pokegent.actions.menu.start_party.builder import StartPartyBuilder
from pokegent.actions.menu.start_party.detect import StartPartyDetector
from pokegent.options.registry import BuildContext

_FIELD_MENU_TYPE = 0
_CHOOSE_SINGLE_MON = 3
_CONTEST = 2
_MOVE_RELEARNER = 7


def _mon(slot: int, personality: int, nickname: str, species: int) -> SimpleNamespace:
    return SimpleNamespace(
        personality=personality,
        slot=slot,
        nickname=nickname,
        is_egg=False,
        held_item=0,
        species=species,
        level=9,
        hp=25,
        max_hp=25,
        moves=(SimpleNamespace(move_id=33, pp=35),),
    )


def _party_snapshot(
    *task_names: str,
    menu_type: int = _FIELD_MENU_TYPE,
    action_name: str = "",
    slot_id: int = 0,
    fade: bool = False,
) -> SimpleNamespace:
    tasks = tuple(
        SimpleNamespace(func=SimpleNamespace(name=name, verified=False)) for name in task_names
    )
    party = SimpleNamespace(
        active_hint=True,
        menu_type=menu_type,
        slot_id=slot_id,
        action_name=action_name,
        action_ids=(),
        slot_id2=0,
        item_id=None,
        forced_send_out=None,
    )
    ui = SimpleNamespace(
        valid=True,
        main=SimpleNamespace(valid=True, in_battle=False, callback2=None),
        tasks=SimpleNamespace(valid=True, active=tasks),
        menu_type=None,
        menu=SimpleNamespace(
            valid=True, yes_no=None, menu=None, multichoice=None, party=party, start_menu=None
        ),
        text=SimpleNamespace(valid=True, windows=(), printers=()),
        field=SimpleNamespace(valid=True, fade_active=fade),
        controls_locked=False,
    )
    party_mons = (
        _mon(0, 0x00000001, "PIKACHU", 25),
        _mon(5, 0x00000002, "MAGIKARP", 129),
    )
    return SimpleNamespace(health=SimpleNamespace(valid=True), party=party_mons, ui=ui)


def _scene(snapshot: Any) -> Any:
    return StartPartyDetector().detect(snapshot)


def _frame(snapshot: Any) -> Any:
    return StartPartyBuilder(item_options=None).build(
        BuildContext(snapshot=snapshot, scene=_scene(snapshot), objective="Test")
    )


def _option_ids(snapshot: Any) -> set[str]:
    return {opt.id for opt in _frame(snapshot).options}


def test_scripted_choose_is_claimed_before_the_cursor_task_resolves() -> None:
    # No live cursor task yet: the type can never grow an action menu, so it is still choose_mon.
    scene = _scene(_party_snapshot(menu_type=_CHOOSE_SINGLE_MON, action_name="choose_and_close"))
    assert scene is not None and scene.scene_id == R.PARTY_LIST
    assert scene.busy is False
    assert scene.evidence["phase"] == "choose_mon"


def test_scripted_choose_offers_a_row_per_member() -> None:
    ids = _option_ids(_party_snapshot(menu_type=_CHOOSE_SINGLE_MON, action_name="choose_and_close"))
    assert "party:00000001" in ids
    assert "party:00000002" in ids
    assert "party:cancel" in ids


def test_scripted_choose_with_cursor_task_still_offers_rows() -> None:
    ids = _option_ids(
        _party_snapshot(
            "Task_HandleChooseMonInput",
            menu_type=_CHOOSE_SINGLE_MON,
            action_name="choose_and_close",
        )
    )
    assert ids >= {"party:00000001", "party:00000002"}


def test_field_party_menu_still_offers_rows() -> None:
    ids = _option_ids(_party_snapshot("Task_HandleChooseMonInput"))
    assert ids >= {"party:00000001", "party:00000002"}


def test_fade_keeps_the_scripted_list_busy() -> None:
    scene = _scene(
        _party_snapshot(menu_type=_CHOOSE_SINGLE_MON, action_name="choose_and_close", fade=True)
    )
    assert scene is not None and scene.busy is True


def test_choose_single_mon_without_the_choose_and_close_action_stays_unclaimed() -> None:
    # An item transfer / eReader "choose" screen shares menu type 3; only the scripted pair counts.
    assert _scene(_party_snapshot(menu_type=_CHOOSE_SINGLE_MON, action_name="teach_move")) is None


def test_move_relearner_list_is_not_claimed() -> None:
    # ``PARTY_MENU_TYPE_MOVE_RELEARNER`` (7) is a different input protocol: leave it unclaimed.
    assert _scene(_party_snapshot(menu_type=_MOVE_RELEARNER, action_name="move_learner")) is None


def test_contest_list_is_not_claimed() -> None:
    assert _scene(_party_snapshot(menu_type=_CONTEST, action_name="contest")) is None
