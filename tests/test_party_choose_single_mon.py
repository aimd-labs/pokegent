"""A scripted "show me that Pokémon" party menu must be a choose list, not cancel-only.

Route 12's fishing guru opens the party with ``ChoosePartyMonByMenuType``
(``PARTY_MENU_TYPE_CHOOSE_SINGLE_MON`` = 3, ``PARTY_ACTION_CHOOSE_AND_CLOSE`` = 11) and
then inspects the mon the player hands over. The party family only claimed
``menu_type == 0``, so no detector owned the screen, the generic fallback served
``menu.open`` with its single ``cancel`` option, and B could not satisfy
``system_flow.moved_on`` (live-0757 x6, live-0758 x2: cancel-only frames at
Route 12's Fishing House).
"""

from types import SimpleNamespace

from pokegent.actions.menu.start_party import refs as R
from pokegent.actions.menu.start_party.builder import StartPartyBuilder
from pokegent.actions.menu.start_party.detect import StartPartyDetector
from pokegent.options.registry import BuildContext

PARTY_SIZE = 6


def _party_snapshot(
    *task_names: str,
    menu_type: int = 3,
    action_name: str = "choose_and_close",
    members: int = PARTY_SIZE,
) -> SimpleNamespace:
    tasks = tuple(
        SimpleNamespace(func=SimpleNamespace(name=name, verified=False)) for name in task_names
    )
    party = SimpleNamespace(
        active_hint=True,
        menu_type=menu_type,
        slot_id=0,
        action_name=action_name,
        action_ids=(),
        slot_id2=0,
        item_id=None,
        forced_send_out=None,
    )
    ui = SimpleNamespace(
        valid=True,
        main=SimpleNamespace(
            valid=True,
            in_battle=False,
            callback2=SimpleNamespace(name="CB2_UpdatePartyMenu", verified=True),
        ),
        tasks=SimpleNamespace(valid=True, active=tasks),
        menu_type="party_menu",
        menu=SimpleNamespace(
            valid=True, yes_no=None, menu=None, multichoice=None, party=party, start_menu=None
        ),
        text=SimpleNamespace(valid=True, windows=(), printers=()),
        field=SimpleNamespace(valid=True, fade_active=False),
        controls_locked=False,
    )
    mons = tuple(
        SimpleNamespace(
            personality=0x12345678 + slot,
            slot=slot,
            nickname=f"MON{slot}",
            is_egg=False,
            held_item=0,
            species=129 + slot,
            level=9,
            hp=20,
            max_hp=20,
            moves=(SimpleNamespace(move_id=33, pp=35),),
        )
        for slot in range(members)
    )
    return SimpleNamespace(health=SimpleNamespace(valid=True), party=mons, ui=ui)


def _frame(snapshot) -> object:
    scene = StartPartyDetector().detect(snapshot)
    assert scene is not None
    return StartPartyBuilder(item_options=None).build(
        BuildContext(snapshot=snapshot, scene=scene, objective="Test")
    )


def test_choose_single_mon_menu_is_claimed_as_the_party_list() -> None:
    scene = StartPartyDetector().detect(_party_snapshot("Task_HandleChooseMonInput"))
    assert scene is not None, "the scripted choose-mon menu must not fall through"
    assert scene.scene_id == R.PARTY_LIST
    assert not scene.busy
    assert scene.evidence["phase"] == "choose_mon"


def test_choose_single_mon_menu_offers_every_party_slot() -> None:
    snapshot = _party_snapshot("Task_HandleChooseMonInput")
    frame = _frame(snapshot)
    ids = {opt.id for opt in frame.options}
    assert ids == {
        *(f"party:{mon.personality:08x}" for mon in snapshot.party),
        "party:cancel",
    }
    magikarp = f"party:{snapshot.party[-1].personality:08x}"
    assert magikarp in ids  # the mon the guru is waiting to be shown


def test_other_scripted_party_actions_stay_unclaimed() -> None:
    # Fail closed: the choose-mon menu type alone does not make an item transfer a
    # choose list; only PARTY_ACTION_CHOOSE_AND_CLOSE does (#274 shape).
    assert (
        StartPartyDetector().detect(
            _party_snapshot("Task_HandleChooseMonInput", action_name="give_item")
        )
        is None
    )


def test_choose_multiple_mons_stays_unclaimed() -> None:
    # PARTY_MENU_TYPE_CHOOSE_MULTIPLE_MONS (4) is a battle-facility/eReader flow.
    assert (
        StartPartyDetector().detect(_party_snapshot("Task_HandleChooseMonInput", menu_type=4))
        is None
    )
