"""``ferry:more`` is a page step, not a prompt that closes (live 2026-12-12).

live-0753 seq 5760 and 5858: the "Other destinations" row of the Seagallop menu was selected and
the action was reported ``action.failed`` / ``E_POSTCONDITION_NOT_MET`` with reason
``dialog.prompt_closed not met (frame_limit)``.  The vessel menu stays open and shows its other
page, so ``dialog.prompt_closed`` can never hold for that row: the meanwhile-correct input was
booked as a failure and cost the 150-frame bound each time.

The page step must claim what it can prove (the same menu, a different page) and keep the closing
contract for the rows that really do close the menu.

Only invented map data.
"""

from types import SimpleNamespace as NS

from pokegent.actions.menu.dialog import evidence as E
from pokegent.actions.menu.dialog.builder import DialogBuilder
from pokegent.actions.menu.dialog.prompts import PromptPolicy
from pokegent.actions.menu.dialog.verify import _menu_advanced_for, verifier_specs

PAGE_ONE = (
    ("ferry:0", "Vermilion City"),
    ("ferry:1", "One Island"),
    ("ferry:2", "Two Island"),
    ("ferry:3", "Three Island"),
    ("ferry:more", "Other destinations"),
    ("ferry:exit", "Exit"),
)


def _mc_snapshot(tag: str) -> NS:
    sm = NS(
        window_id=5,
        cursor_pos=0,
        min_cursor_pos=0,
        max_cursor_pos=len(PAGE_ONE) - 1,
        window_in_use=True,
        consistent=True,
        columns=1,
    )
    mc = NS(
        task_slot=0,
        window_id=5,
        multichoice_id=255,
        ignore_b=False,
        wrap_around=False,
        window_in_use=True,
    )
    ui = NS(
        valid=True,
        main=NS(valid=True, in_battle=False, callback2=NS(name="CB2_ReturnToFieldWithOpenMenu")),
        tasks=NS(valid=True, active=()),
        menu=NS(valid=True, menu=sm, yes_no=None, multichoice=mc, list_menu=None, party=None),
        text=NS(valid=True),
        field=NS(valid=True, fade_active=False),
    )
    return NS(ui=ui, rom_profile="firered-us-rev0", tag=tag)


def _options():
    policy = PromptPolicy(menu_entries=lambda _snap, _menu_id, _count: PAGE_ONE)
    builder = DialogBuilder(policy=policy)
    snap = _mc_snapshot("page-one")
    ctx = NS(
        snapshot=snap,
        scene=NS(scene_id=E.MULTICHOICE),
        goal_id=None,
        objective_kind=None,
    )
    draft = builder.build(ctx)
    return {option.id: option for option in draft.options}


def test_other_destinations_claims_a_page_step_not_a_closing_prompt():
    options = _options()

    more = options["ferry:more"]
    assert more.postcondition_ref == "menu.advanced"
    assert more.facts.get("page_step") is True
    assert "page" in more.expected_postcondition.lower()

    # A destination row and the exit row really do close the vessel menu.
    assert options["ferry:1"].postcondition_ref == "dialog.prompt_closed"
    assert options["ferry:exit"].postcondition_ref == "dialog.prompt_closed"
    assert not options["ferry:1"].facts.get("page_step")


def test_page_step_verifier_accepts_an_open_menu_showing_another_page():
    check = _menu_advanced_for(NS(identity=lambda snap: snap.tag))
    open_ui = _mc_snapshot("page-two").ui

    assert check(NS(before=_mc_snapshot("page-one"), after=_mc_snapshot("page-two"))) is True
    assert check(NS(before=_mc_snapshot("page-one"), after=_mc_snapshot("page-one"))) is False

    # The menu closing altogether is also a page step that went through.
    closed = _mc_snapshot("closed")
    closed.ui.menu.multichoice = None
    assert check(NS(before=_mc_snapshot("page-one"), after=closed)) is True

    # Without readable text the page change cannot be proven.
    assert _menu_advanced_for(None)(NS(before=_mc_snapshot("a"), after=_mc_snapshot("b"))) is False
    assert open_ui.valid


def test_page_step_verifier_is_registered_and_bounded():
    specs = {spec.ref: spec for spec in verifier_specs(None)}

    spec = specs["menu.advanced"]
    assert 0 < spec.max_frames <= 150
