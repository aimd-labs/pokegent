"""Regression: a corroborated ``menu.open`` must not be escape-only (Route 12 fishing guru).

Symptom (live-0758, dev-queue item "Route 12 Fishing House guru dialog loop"): after
``talk:1`` the guru prints "Allow me to see it, quick!" and the scene becomes
``system-flow:menu.open`` whose only served option is ``cancel``. Cancel is the *no*/back
branch: it aborts the script step (``system_flow.moved_on``) and the field returns with
``talk:1`` again, so the loop can never complete. The frame is corroborated - confidence
0.85 means ``ui.menu_type`` was a verified ``_GENERIC_MENU_TYPES`` entry - yet
``foreign_menu()`` only exposed ``confirm`` for ``menu_type == "start_menu_subprompt"``.
A scripted handoff (choose-mon / summary screen raised by the NPC's script) therefore has
no advance path.

Contract: the generic fallback keeps the universal B escape AND exposes the affirmative
(A) whenever the screen's menu type is corroborated. An uncorroborated screen
(``ui.menu_type is None``) stays escape-only: fail-closed on unknown input.

Synthetic, no ROM.
"""

from __future__ import annotations

from pokegent.actions import Registries, register_all
from pokegent.actions.menu.system_flow.builder import SystemFlowBuilder
from pokegent.games.gen3.firered.reader.schemas import (
    FlagSet,
    Health,
    Player,
    StateSnapshot,
    VarTable,
)
from pokegent.games.gen3.firered.reader.ui_schemas import (
    FieldEvidence,
    FnRef,
    MainEvidence,
    MenuEvidence,
    ScriptEvidence,
    TaskEvidence,
    TextEvidence,
    UiEvidence,
)
from pokegent.options.registry import BuildContext

#: A scripted party/summary handoff is raised while the party menu callback is installed
#: (pret/pokefirered.sym: CB2_UpdatePartyMenu = 0x0810C0AC).
PARTY_CB = "CB2_UpdatePartyMenu"


def _snapshot(
    menu_type: str | None, cb_name: str = PARTY_CB, cb_ptr: int = 0x0810C0AC
) -> StateSnapshot:
    cb = FnRef(ptr=cb_ptr, name=cb_name, verified=True, thumb_rom=True)
    ui = UiEvidence(
        valid=True,
        callback_id=cb_name,
        menu_type=menu_type,
        main=MainEvidence(valid=True, confidence=1.0, callback2=cb, in_battle=False),
        tasks=TaskEvidence(valid=True, confidence=1.0, active=(), signatures=(), count=0),
        text=TextEvidence(valid=True, confidence=1.0),
        script=ScriptEvidence(valid=True, confidence=1.0, running=False),
        menu=MenuEvidence(valid=True, confidence=1.0),
        field=FieldEvidence(valid=True, confidence=1.0, fade_active=False),
        confidence={"main": 1.0, "tasks": 1.0, "menu": 1.0, "field": 1.0},
    )
    return StateSnapshot.create(
        rom_profile="firered-us-rev0",
        snapshot_seq=1,
        health=Health(valid=True),
        player=Player(
            name="T",
            gender="male",
            tid=0,
            sid=0,
            map_group=23,
            map_num=2,
            map_layout_id=0,
            x=4,
            y=4,
            money=0,
            coins=0,
        ),
        flags=FlagSet(),
        vars=VarTable(),
        ui=ui,
    )


def _frame(menu_type: str | None, cb_name: str = PARTY_CB, cb_ptr: int = 0x0810C0AC):
    regs = Registries.new()
    register_all(regs)
    snapshot = _snapshot(menu_type, cb_name, cb_ptr)
    scene = regs.detectors.detect(snapshot)
    draft = SystemFlowBuilder().build(BuildContext(snapshot=snapshot, scene=scene))
    return scene, draft


def test_scripted_party_handoff_offers_advance_not_only_escape():
    """The guru's choose-mon/summary screen: menu.open must offer A as well as B."""
    scene, draft = _frame("party_menu")
    assert scene.scene_id == "menu.open"
    assert scene.busy is False
    ids = [option.id for option in draft.options]
    assert "cancel" in ids
    assert "confirm" in ids, f"menu.open is escape-only on a corroborated menu ({ids})"
    confirm = next(option for option in draft.options if option.id == "confirm")
    assert confirm.facts["affirmative"] is True
    assert confirm.executor_ref == "system_flow.press_a"


def test_pseudo_menu_stays_escape_only():
    """The town map is a menu.open claim but not a choice: still a single B escape."""
    scene, draft = _frame(None, cb_name="CB2_RegionMap", cb_ptr=0x080C08B4)
    assert scene.scene_id == "menu.open"
    assert scene.evidence["menu"] == "region_map"
    assert [option.id for option in draft.options] == ["cancel"]
