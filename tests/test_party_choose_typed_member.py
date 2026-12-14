"""A scripted ``ChoosePartyMon`` row is proved by the member it closed on, not by rows leaving.

The list served for ``PARTY_MENU_TYPE_CHOOSE_SINGLE_MON`` + ``PARTY_ACTION_CHOOSE_AND_CLOSE``
corroborates ``menu_type``/``action`` but the reader has no post-state field for "which mon the
script took": once the list closes, ``slot_id`` is stale and ``decode_owned_menu`` returns nothing.
The generic ``menu_closed``-style contract is therefore satisfied by the *absence* of a menu, which
is the same observation as a press that never reached the list. This pins the typed contract: the
row is proved only when the named member is still the one the party holds and the list was really
open before the press. Synthetic snapshots only: nothing here is native evidence.
"""

from types import SimpleNamespace
from typing import Any

from pokegent.actions._exec.contracts import ExpectedState, MenuEntry, MenuModel
from pokegent.actions._exec.verify import evaluate_predicate
from pokegent.actions.menu.start_party import refs as R
from pokegent.actions.menu.start_party.builder import StartPartyBuilder
from pokegent.actions.menu.start_party.detect import StartPartyDetector, scripted_choose_menu
from pokegent.options.registry import BuildContext

_CHOOSE_SINGLE_MON = 3
_PIKACHU = 0x00000001
_MAGIKARP = 0x00000002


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


def _snapshot(
    *task_names: str,
    menu_type: int = 0,
    action_name: str = "",
    slot_id: int = 0,
    members: tuple[SimpleNamespace, ...] | None = None,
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
        field=SimpleNamespace(valid=True, fade_active=False),
        controls_locked=False,
    )
    party_mons = (
        members
        if members is not None
        else (_mon(0, _PIKACHU, "PIKACHU", 25), _mon(1, _MAGIKARP, "MAGIKARP", 129))
    )
    return SimpleNamespace(health=SimpleNamespace(valid=True), party=party_mons, ui=ui)


def _scripted(members: tuple[SimpleNamespace, ...] | None = None, *, slot_id: int = 0) -> Any:
    return _snapshot(menu_type=_CHOOSE_SINGLE_MON, action_name="choose_and_close", slot_id=slot_id,
                     members=members)


def _list_model() -> MenuModel:
    return MenuModel(
        surface=R.PARTY_LIST,
        entries=(
            MenuEntry(stable_key=f"party:{_PIKACHU:08x}", label="PIKACHU"),
            MenuEntry(stable_key=f"party:{_MAGIKARP:08x}", label="MAGIKARP"),
        ),
        selected_key=f"party:{_PIKACHU:08x}",
    )


def _member_row(personality: int = _PIKACHU) -> ExpectedState:
    return ExpectedState(kind="menu_closed_member", surface=R.PARTY_LIST, personality=personality)


def test_the_row_is_proved_when_the_named_member_is_what_the_party_still_holds() -> None:
    result = evaluate_predicate(
        _member_row(),
        _scripted(),
        _scripted(members=(_mon(0, _PIKACHU, "PIKACHU", 25),)),
        before_menu=_list_model(),
        after_menu=None,
    )
    assert result.matched, result.reason


def test_the_row_is_not_proved_while_the_list_is_still_open() -> None:
    result = evaluate_predicate(
        _member_row(),
        _scripted(),
        _scripted(),
        before_menu=_list_model(),
        after_menu=_list_model(),
    )
    assert not result.matched and result.reason == "menu_still_open"


def test_the_row_is_not_proved_when_the_named_member_left_the_party() -> None:
    # The list closed, but not on the row the option named: the mon is gone, so nothing identifies
    # which member the script took.
    result = evaluate_predicate(
        _member_row(),
        _scripted(),
        _scripted(members=(_mon(0, _MAGIKARP, "MAGIKARP", 129),)),
        before_menu=_list_model(),
        after_menu=None,
    )
    assert not result.matched and result.reason == "party_member_missing"


def test_the_row_is_not_proved_when_the_list_was_never_open() -> None:
    # The same after-state as a dropped press: no menu before, no menu after. Not a proof.
    result = evaluate_predicate(
        _member_row(),
        _scripted(),
        _scripted(),
        before_menu=None,
        after_menu=None,
    )
    assert not result.matched and result.reason == "menu_not_open"


def test_a_stale_party_struct_does_not_own_the_input() -> None:
    # ``menu_type``/``action`` survive in the persistent struct after the list is torn down. A
    # cursor index outside the party the reader can see means those two bytes describe a list that
    # is not on screen, so the rows are not served on that evidence alone.
    members = (_mon(0, _PIKACHU, "PIKACHU", 25),)
    assert scripted_choose_menu(_snapshot(menu_type=_CHOOSE_SINGLE_MON,
                                          action_name="choose_and_close", slot_id=0,
                                          members=members).ui.menu.party, members)
    assert not scripted_choose_menu(
        _snapshot(menu_type=_CHOOSE_SINGLE_MON, action_name="choose_and_close", slot_id=4,
                  members=members).ui.menu.party,
        members,
    )


def test_each_scripted_row_is_bound_to_the_member_it_names() -> None:
    snapshot = _scripted()
    scene = StartPartyDetector().detect(snapshot)
    frame = StartPartyBuilder(item_options=None).build(
        BuildContext(snapshot=snapshot, scene=scene, objective="Test")
    )
    rows = {opt.id: opt for opt in frame.options if opt.id.startswith("party:")}
    assert set(rows) >= {f"party:{_PIKACHU:08x}", f"party:{_MAGIKARP:08x}"}
    pika = rows[f"party:{_PIKACHU:08x}"].action_contract
    karp = rows[f"party:{_MAGIKARP:08x}"].action_contract
    assert pika is not None and karp is not None
    assert [(e.kind, e.surface, e.personality) for e in pika.expected] == [
        ("menu_closed_member", R.PARTY_LIST, _PIKACHU)
    ]
    assert [(e.kind, e.surface, e.personality) for e in karp.expected] == [
        ("menu_closed_member", R.PARTY_LIST, _MAGIKARP)
    ]


def test_the_field_party_list_still_expects_the_action_submenu() -> None:
    # Only the scripted choose list closes on selection; the START -> POKEMON list opens a submenu.
    snapshot = _snapshot("Task_HandleChooseMonInput")
    scene = StartPartyDetector().detect(snapshot)
    frame = StartPartyBuilder(item_options=None).build(
        BuildContext(snapshot=snapshot, scene=scene, objective="Test")
    )
    row = next(opt for opt in frame.options if opt.id == f"party:{_PIKACHU:08x}")
    assert [(e.kind, e.surface, e.stable_key) for e in row.action_contract.expected] == [
        ("menu_open_cursor", R.PARTY_ACTION, "party_action:summary")
    ]
