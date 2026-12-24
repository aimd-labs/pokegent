"""Supported HM teaching from START, without entering an unowned BAG decision."""

from dataclasses import replace
from importlib import import_module
from types import SimpleNamespace as NS

import pytest
from test_field_bag_detector import _ui as _bag_ui
from test_field_start_menu_entry import START_MENU, _ScriptedActor, _ScriptedPerceiver, _snap, _ui

from pokegent.actions import FamilyConfig, Registries, register_all
from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus
from pokegent.actions._exec.registry import StepContext, VerifyContext
from pokegent.games.gen3.firered.reader.schemas import FlagSet
from pokegent.games.gen3.firered.reader.ui_schemas import FnRef, SMenuInfo, TaskInfo
from pokegent.games.gen3.firered.rom import constants as C
from pokegent.games.gen3.firered.rom.rom_tables import ItemData
from pokegent.options.registry import BuildContext
from pokegent.pipeline import Observation


class Tables:
    """Authored item/learnset facts; no ROM or private inventory."""

    all_species = ()

    def __init__(self, compatible=True):
        self.compatible = compatible
        empty = ItemData(0, "unused", 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, None)
        self.items = tuple(replace(empty, item_id=i) for i in range(375))

    def item(self, item_id):
        return self.items[item_id]

    def tmhm_move(self, item_id):
        return 249 if item_id == 344 else None

    def can_learn_tmhm(self, species, item_id):
        return self.compatible

    def move(self, move_id):
        return NS(name="authored move", power=40, type=1, pp=20)

    def move_text(self, move_id):
        return "Authored Move"

    def species_name(self, species):
        return "Authored species"


def _registries(monkeypatch, compatible=True):
    monkeypatch.delenv("FIRERED_ROM_PATH", raising=False)
    tables = Tables(compatible)
    module = import_module("pokegent.actions.menu.start_party.register")
    monkeypatch.setattr(module, "_tables_from_env", lambda: tables)
    registries = Registries.new()
    register_all(registries, FamilyConfig(options={"field": {"tables": tables}}))
    return registries


def _snapshot(quantity=1):
    snap = _snap(members=1, ui=_ui(
        start={**START_MENU, "num_items": 7}, menu_type="start_menu"))
    snap.party[0].moves = tuple(NS(move_id=value, pp=20) for value in (1, 0, 0, 0))
    return snap.model_copy(update={
        "flags": FlagSet(set_ids=(C.FLAG_SYS_POKEDEX_GET,)),
        "bag": (NS(pocket="key_items", capacity=30,
                   items=(NS(item_id=364, quantity=1),)),
                NS(pocket="tms_hms", capacity=58,
                   items=(NS(item_id=344, quantity=quantity),)),),
    })


def _frame(registries, snapshot, **kwargs):
    scene = registries.detectors.detect(snapshot)
    assert scene.scene_id == "menu.start"
    return registries.builders.build(BuildContext(snapshot=snapshot, scene=scene, **kwargs), "d1")


def test_registered_start_offers_supported_hm_teaching(monkeypatch):
    registries = _registries(monkeypatch)
    frame = _frame(registries, _snapshot())
    offer = next((option for option in frame.options if option.id == "teach:344"), None)
    assert offer is not None, "START must offer the existing supported HM teaching macro"
    assert offer.executor_ref == "field.begin_teach_tm"
    assert offer.executor_args == {"item_id": 344, "move_id": 249}
    assert registries.executors.get(offer.executor_ref) is not None
    assert registries.verifiers.get(offer.postcondition_ref) is not None
    assert "start:bag" not in {option.id for option in frame.options}
    assert {"start:pokemon", "start:exit"} <= {option.id for option in frame.options}


@pytest.mark.parametrize("quantity,compatible", [(0, True), (1, False), (1, None)])
def test_start_never_invents_inventory_or_compatibility(monkeypatch, quantity, compatible):
    frame = _frame(_registries(monkeypatch, compatible), _snapshot(quantity))
    assert not any(option.id.startswith("teach:") for option in frame.options)


def test_objective_teaching_forbid_still_applies(monkeypatch):
    frame = _frame(_registries(monkeypatch), _snapshot(), forbid=("tm",))
    assert "teach:344" not in {option.id for option in frame.options}


def _target_snapshot(before):
    ui = _ui(callback="CB2_UpdatePartyMenu", menu_type="party_menu", party={
        "exit_callback": {"ptr": 0x08000101, "name": "CB2_ReturnToField"},
        "task": {"ptr": 0x08000201, "name": "Task_HandleChooseMonInput"},
        "menu_type": 0, "layout": 0, "slot_id": 0, "slot_id2": 0,
        "action": 3, "action_name": "use_item", "bag_item": 0,
        "active_hint": True, "item_id": 344,
    })
    task = TaskInfo(slot=0, func=ui.menu.party.task, priority=0,
                    prev=0xFE, next=0xFF, data=(0,) * 16)
    ui = ui.model_copy(update={"tasks": ui.tasks.model_copy(update={"active": (task,)})})
    return before.model_copy(update={"ui": ui})


def test_teaching_handoff_is_detected_and_offers_registered_finish(monkeypatch):
    registries = _registries(monkeypatch)
    before = _snapshot()
    frame = _frame(registries, before)
    offer = next(option for option in frame.options if option.id == "teach:344")
    after = _target_snapshot(before)
    scene = registries.detectors.detect(after)
    assert scene.scene_id == "party.list"
    spec = registries.executors.get(offer.executor_ref)
    assert scene.scene_id in spec.allowed_scenes
    ctx = StepContext(offer, offer.executor_args, frame, before,
                      registries.detectors.detect(before))
    # The registered macro recognizes this same RAM-owned teaching boundary.
    from pokegent.actions.field.macros import _teach_target_observation

    assert _teach_target_observation(Observation(after, scene), 344)
    verifier = registries.verifiers.get(offer.postcondition_ref)
    assert verifier.predicate(VerifyContext(before, after, scene, offer, frame, ctx.args))
    target_frame = registries.builders.build(BuildContext(snapshot=after, scene=scene), "d2")
    target = next(option for option in target_frame.options if option.id == "teach:344:party:0")
    assert target.executor_ref == "field.finish_teach_tm"
    assert registries.executors.get(target.executor_ref).check_args(target.executor_args) is None
    assert "cancel" in {option.id for option in target_frame.options}
    unknown = after.model_copy(update={"ui": None})
    assert not _teach_target_observation(Observation(unknown, scene), 344)


def test_registered_begin_macro_transfers_start_to_detected_teach_target(monkeypatch):
    registries = _registries(monkeypatch)
    before = _snapshot()
    ui = before.ui
    before = before.model_copy(update={"ui": ui.model_copy(update={
        "menu": ui.menu.model_copy(update={
            "start_menu": ui.menu.start_menu.model_copy(update={"cursor_pos": 2})})})})
    frame = _frame(registries, before)
    offer = next(option for option in frame.options if option.id == "teach:344")
    bag_ui = _bag_ui(pocket=1).model_copy(update={"menu_type": "bag"})
    bag_ui = bag_ui.model_copy(update={"menu": bag_ui.menu.model_copy(update={
        "bag": bag_ui.menu.bag.model_copy(update={"active_hint": True})})})
    context = SMenuInfo(left=0, top=0, cursor_pos=0, min_cursor_pos=0,
                        max_cursor_pos=0, window_id=1, font_id=0, option_width=1,
                        option_height=1, columns=1, rows=1, window_in_use=True, consistent=True)

    def stage(ui, name, *, kind, menu=None):
        task = TaskInfo(slot=0, func=FnRef(ptr=0x08001001 + len(name) * 2,
                                        name=name, verified=True),
                        priority=0, prev=0xFE, next=0xFF, data=(0,) * 16)
        return ui.model_copy(update={"menu_type": kind,
            "menu": ui.menu.model_copy(update={"menu": menu}),
            "tasks": ui.tasks.model_copy(update={"active": (task,)})})

    bag_use = stage(bag_ui, "Task_FieldItemContextMenuHandleInput", kind="bag", menu=context)
    tm_list = stage(bag_ui, "authored_tm_list", kind="list")
    tm_use = stage(bag_ui, "authored_tm_use", kind="list", menu=context)
    target = _target_snapshot(before)
    stages = iter([before.model_copy(update={"ui": value})
                   for value in (bag_ui, bag_use, tm_list, tm_use)] + [target])
    current = [before]
    actor = _ScriptedActor(lambda: current.__setitem__(0, next(stages)))
    perceiver = _ScriptedPerceiver(lambda: Observation(
        current[0], registries.detectors.detect(current[0])))
    executor = Executor(actor, registries.executors, registries.verifiers, perceiver,
                        clock=lambda: 0.0, interrupt_requested=lambda: False)
    spec = registries.executors.get(offer.executor_ref)
    ctx = StepContext(offer, offer.executor_args, frame, before,
                      registries.detectors.detect(before))
    result = executor._run(spec, registries.verifiers.get(offer.postcondition_ref), ctx, {})
    assert result.status is ActionStatus.APPLIED
    assert result.verified_outcome is True
    assert actor.taps == ["a"] * 5
    assert registries.detectors.detect(current[0]).scene_id == "party.list"


def test_absent_inventory_and_catalog_keep_start_controls(monkeypatch):
    registries = _registries(monkeypatch)
    snapshot = _snapshot().model_copy(update={"bag": ()})
    assert "teach:344" not in {o.id for o in _frame(registries, snapshot).options}
    from pokegent.actions.menu.start_party.builder import StartPartyBuilder

    registries.builders.for_scene("menu.start").item_options = None
    frame = _frame(registries, _snapshot())
    assert "teach:344" not in {o.id for o in frame.options}
    assert {"start:pokemon", "start:exit"} <= {o.id for o in frame.options}
    draft = StartPartyBuilder().build(BuildContext(
        snapshot=_snapshot().model_copy(update={"ui": None}),
        scene=registries.detectors.detect(_snapshot()),
    ))
    assert not any(o.chooseable for o in draft.options)


# -- issue 482: START teach-option review gaps ------------------------------------------------


def _start_frame(registries, snapshot, **kwargs):
    scene = registries.detectors.detect(snapshot)
    assert scene.scene_id == "menu.start"
    return registries.builders.build(BuildContext(snapshot=snapshot, scene=scene, **kwargs), "d482")


def test_start_fingerprint_depends_on_bag_contents(monkeypatch):
    """Two START frames that differ only in bag contents must not share a fingerprint.

    PR 481 made the START menu offer teach options that are derived from the bag
    (which TM/HM items are present). The START fingerprint must therefore include the
    bag state, or a bag that teaches move X and one that does not collide on one
    fingerprint and the train-of-train loop cannot tell the two states apart.
    """
    registries = _registries(monkeypatch)
    teaches = _start_frame(registries, _snapshot(quantity=1))
    bare = _start_frame(registries, _snapshot(quantity=0))
    assert teaches.state_fingerprint != bare.state_fingerprint


def test_start_teach_option_advancing_objective_is_marked(monkeypatch):
    """A START teach option that advances the active objective carries ``serves_goal``.

    field/builder.py marks teach options that teach an unmet ``party_knows_move`` probe
    with ``serves_goal`` so ranking/hints prefer them. The START teach surface must too.
    """
    from pokegent.goals.models import Objective, PartyKnowsMove

    registries = _registries(monkeypatch)
    objective = Objective(
        objective_id="teach",
        revision=1,
        kind="train",
        success_probes=(PartyKnowsMove(move_id=249),),
    )
    registries.builders.for_scene("menu.start").objectives = lambda _goal: objective
    frame = _start_frame(registries, _snapshot(quantity=1), goal_id="teach",
                         objective="teach 249", objective_kind="train")
    offer = next(option for option in frame.options if option.id == "teach:344")
    assert offer.facts.get("serves_goal") is True


def test_start_filters_non_chooseable_teach_options(monkeypatch):
    """A non-chooseable (illegal) teach option is not offered from START.

    Every other entry in the START frame is filtered on legality so a non-chooseable
    entry is never offered; the teach options must follow the same rule at the builder,
    not leave it to the late DecisionFrame diagnostics split.
    """
    from pokegent.options.models import Legality, Option, Risk

    registries = _registries(monkeypatch)

    class _StickyItemOptions:
        def build(self, snapshot, *, context="field", **kwargs):
            return [
                Option(
                    id="teach:1",
                    label="Teach a move",
                    description="cannot be used here",
                    legality=Legality.UNAVAILABLE,
                    facts={"effect_classes": ["teach_move"], "move_id": 249},
                    risk=Risk.LOW,
                )
            ]

    builder = registries.builders.for_scene("menu.start")
    builder.item_options = _StickyItemOptions()
    snapshot = _snapshot(quantity=1)
    scene = registries.detectors.detect(snapshot)
    draft = builder.build(BuildContext(snapshot=snapshot, scene=scene))
    assert "teach:1" not in {option.id for option in draft.options}
