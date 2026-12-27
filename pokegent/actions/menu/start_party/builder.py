"""MenuModel-backed decider options for START and regular field-party menus."""

from __future__ import annotations

import re
from typing import Any

from pokegent.actions._exec.contracts import (
    ActionContract,
    ExpectedState,
    MenuEntry,
    MenuModel,
)
from pokegent.actions.items import EffectClass, ItemOptionBuilder
from pokegent.actions.menu.start_party import refs as R
from pokegent.actions.menu.start_party.detect import scripted_choose_menu
from pokegent.actions.menu.start_party.facts import _tables_from_env, party_facts
from pokegent.games.gen3.firered.reader.menu_decoders import (
    decode_party_action,
    decode_party_menu,
    decode_party_reorder,
    decode_start_menu,
)
from pokegent.games.gen3.firered.reader.schemas import StateSnapshot
from pokegent.games.gen3.firered.reader.screen_text import (
    MAIL_LOST_TASK,
    MAIL_TO_PC_TASK,
    SWAP_TASKS,
)
from pokegent.goals.names import fold
from pokegent.options.models import Form, Legality, Option, Risk, fingerprint
from pokegent.options.registry import BuildContext, FrameDraft

START_VERBS = {
    "start:pokedex": "POKEDEX",
    "start:pokemon": "POKEMON",
    "start:bag": "BAG",
    "start:player_card": "PLAYER_CARD",
    "start:save": "SAVE",
    "start:options": "OPTIONS",
    "start:exit": "EXIT",
}
SUMMARIES = {
    R.START: "The START menu is open.",
    R.PARTY_LIST: "The party. Choose a Pokemon.",
    R.PARTY_ACTION: "The menu of the chosen Pokemon.",
    R.PARTY_REORDER: "Swap places with which Pokemon?",
    R.PARTY_HELD_ITEM: "Give or take the held item of the chosen Pokemon.",
}
START_EFFECTS = {
    "start:pokedex": "the Pokemon seen and caught",
    "start:pokemon": "the party: its order, items and field moves",
    "start:bag": "items, key items with the TM CASE, balls",
    "start:player_card": "badges, money and time played",
    "start:save": "asks before it saves",
    "start:options": "text speed, battle style, sound",
    "start:exit": "close this menu",
}
ACTION_VERBS = {
    "party_action:summary": "SUMMARY",
    "party_action:switch": "SWITCH",
    "party_action:item": "ITEM",
    "party_action:mail": "MAIL",
    "party_action:cancel": "CANCEL",
    "party_action:give": "GIVE_ITEM",
    "party_action:take": "TAKE_ITEM",
    "party_action:read": "READ_MAIL",
    "party_action:take_mail": "TAKE_MAIL",
}


def decode_owned_menu(snapshot: StateSnapshot) -> MenuModel | None:
    """Decode whichever owned menu is live, without relying on stale persistent structs."""
    start = decode_start_menu(snapshot)
    if start is not None:
        return start
    ui = snapshot.ui
    party = ui.menu.party if ui is not None and ui.valid else None
    if party is None or party.active_hint is not True:
        return None
    task_names = {task.func.name for task in ui.tasks.active if task.func.name is not None}
    if "Task_HandleSelectionMenuInput" in task_names:
        return decode_party_action(snapshot)
    if "Task_HandleChooseMonInput" in task_names:
        return decode_party_menu(snapshot)
    return None


def _model(snapshot: StateSnapshot, scene: str) -> MenuModel | None:
    if scene == R.START:
        return decode_start_menu(snapshot)
    if scene == R.PARTY_LIST:
        return decode_party_menu(snapshot)
    if scene == R.PARTY_REORDER:
        return decode_party_reorder(snapshot)
    if scene in (R.PARTY_ACTION, R.PARTY_HELD_ITEM):
        model = decode_party_action(snapshot)
        return model if isinstance(model, MenuModel) else None
    return None


def _objective(ctx: BuildContext) -> str:
    return " ".join((ctx.objective or "no active objective").split())[:240]


def _species_label(tables: Any, species: int) -> str:
    """Species name only; a RAM nickname never enters the payload (same rule as #407)."""
    try:
        name = tables.species_name(int(species)) if tables is not None else None
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        name = None
    return str(name) if name else f"species {int(species)}"


def _move_label(tables: Any, move_id: int) -> str:
    try:
        return str(tables.move_name(int(move_id))).title()
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return f"move {int(move_id)}"


def _training_targets(ctx: BuildContext, tables: Any = None) -> tuple[dict[str, Any], ...]:
    """Party members still below a level goal of the active objective, with that goal."""
    found: dict[int, dict[str, Any]] = {}
    for personality, slot, goal in ctx.objective_levels:
        for mon in ctx.snapshot.party:
            named = personality is None and slot is None
            if (named or mon.personality == personality or mon.slot == slot) and mon.level < goal:
                found.setdefault(
                    mon.slot,
                    {
                        "slot": mon.slot,
                        "name": _species_label(tables, mon.species),
                        "level": mon.level,
                        "goal_level": goal,
                    },
                )
    return tuple(found[slot] for slot in sorted(found))


def _teach_form(options: list[Option]) -> tuple[Form, ...]:
    """START's way straight to a TM or HM; the TM CASE in the bag says more about each of them."""
    if not options:
        return ()
    taught = [(str(o.facts["item_name"]), str(o.facts["move_name"]), o) for o in options]
    names = ", ".join(f"{machine} ({move})" for machine, move, _ in taught)

    def teach(text: str) -> Option | str:
        wanted = fold(text.partition("(")[0])
        return next(
            (o for machine, move, o in taught
             if wanted in (fold(machine), fold(move), o.id.partition(":")[2])),
            f"nobody can be taught {text} now",
        )  # fmt: skip

    return (Form(
        "teach:<TM or HM>", f"teach a move from the TM CASE, then choose who learns it: {names}",
        teach,
    ),)  # fmt: skip


def _facts(ctx: BuildContext, entry: MenuEntry, *, novelty: str = "n/a") -> dict[str, Any]:
    return {
        "menu_choice": True,
        "menu_objective": _objective(ctx),
        "menu_cost": "one menu action",
        "menu_prerequisites": "enabled" if entry.enabled else "disabled",
        "menu_novelty": novelty,
        "menu_outcome": entry.effect or f"select {entry.label}",
        "menu_risk": "none",
        "menu_reversible": True,
        **({"target_screen": dict(entry.target_screen)} if entry.target_screen else {}),
    }


def _fingerprint(scene: str, model: MenuModel, snapshot: StateSnapshot) -> str:
    party_menu = snapshot.ui.menu.party if snapshot.ui and snapshot.ui.menu else None
    return fingerprint(
        scene,
        surface=model.surface,
        entries=tuple(
            (entry.stable_key, entry.label, entry.effect, entry.enabled) for entry in model.entries
        ),
        party=tuple(
            (
                mon.personality,
                mon.slot,
                mon.held_item,
                tuple(move.move_id for move in mon.moves),
            )
            for mon in snapshot.party
        ),
        # PR 481 offers START teach options derived from the bag (which TM/HM items are
        # present). Include the decision-relevant bag state so two bag states that yield a
        # different teach surface never collide on one fingerprint (issue 482).
        # getattr: unit-test snapshots (SimpleNamespace) may omit bag entirely.
        bag=tuple(
            (
                pocket.pocket,
                tuple(
                    (item.item_id, item.quantity)
                    for item in pocket.items
                    if item.quantity > 0 and item.item_id > 0
                ),
            )
            for pocket in (getattr(snapshot, "bag", None) or ())
        ),
        party_action=getattr(party_menu, "action_name", None),
        party_item=getattr(party_menu, "item_id", None),
    )


def _expected(
    scene: str, entry: MenuEntry, snapshot: StateSnapshot, *, item_id: int | None = None
) -> tuple[ExpectedState, ...]:
    key = entry.stable_key
    if scene == R.START and key == "start:pokemon" and snapshot.party:
        return (
            ExpectedState(
                kind="menu_open_cursor",
                surface=R.PARTY_LIST,
                stable_key=f"party:{snapshot.party[0].personality:08x}",
            ),
        )
    if scene == R.PARTY_LIST and key != "party:cancel":
        ui = snapshot.ui
        party_menu = ui.menu.party if ui is not None and ui.valid else None
        if scripted_choose_menu(party_menu, snapshot.party) and key.startswith("party:"):
            # The scripted list closes on selection and never opens a submenu, so the only honest
            # post-state is "this list is gone and this member is still the one it was asked for".
            mon = next(
                (member for member in snapshot.party if f"party:{member.personality:08x}" == key),
                None,
            )
            if mon is not None:
                return (
                    ExpectedState(
                        kind="menu_closed_member",
                        surface=R.PARTY_LIST,
                        personality=mon.personality,
                    ),
                )
        return (
            ExpectedState(
                kind="menu_open_cursor",
                surface=R.PARTY_ACTION,
                stable_key="party_action:summary",
            ),
        )
    if scene == R.PARTY_REORDER:
        return (ExpectedState(kind="party_order_changed"),)
    if scene == R.PARTY_ACTION and key == "party_action:item":
        return (
            ExpectedState(
                kind="menu_open_cursor",
                surface=R.PARTY_HELD_ITEM,
                stable_key="party_action:give",
            ),
        )
    if scene == R.PARTY_HELD_ITEM and key == "party_action:take":
        selected = snapshot.ui.menu.party.slot_id  # type: ignore[union-attr]
        mon = next((member for member in snapshot.party if member.slot == selected), None)
        if mon is not None:
            return (
                ExpectedState(
                    kind="held_item_changed",
                    personality=mon.personality,
                    item_id=mon.held_item or None,
                    bag_item_id=mon.held_item or None,
                    bag_delta=1,
                ),
            )
    if scene == R.PARTY_HELD_ITEM and key == "party_action:give":
        if item_id is not None:
            selected = snapshot.ui.menu.party.slot_id  # type: ignore[union-attr]
            mon = next((member for member in snapshot.party if member.slot == selected), None)
            if mon is not None:
                expected = [
                    ExpectedState(
                        kind="held_item_changed",
                        personality=mon.personality,
                        held_item_id=item_id,
                        bag_item_id=item_id,
                        bag_delta=-1,
                    )
                ]
                if mon.held_item not in (0, item_id):
                    # A swap returns the previously held ordinary item to the bag.
                    expected.append(
                        ExpectedState(
                            kind="item_count_changed",
                            item_id=mon.held_item,
                            delta=1,
                        )
                    )
                return tuple(expected)
    return (ExpectedState(kind="menu_closed", surface=scene),)


def _verb(scene: str, entry: MenuEntry) -> str:
    if scene == R.START:
        return START_VERBS.get(entry.stable_key, entry.label.replace(" ", "_"))
    if scene == R.PARTY_LIST:
        return "CANCEL" if entry.stable_key == "party:cancel" else "SELECT_MON"
    if scene == R.PARTY_REORDER:
        return "SWAP_WITH"
    if entry.stable_key.startswith("party_action:field_move:"):
        return "FIELD_MOVE"
    return ACTION_VERBS.get(entry.stable_key, entry.label.replace(" ", "_"))


def _cant_use_here(snapshot: StateSnapshot, key: str) -> str | None:
    """Reason the party-action entry cannot be executed here, else ``None``.

    Returns a short reason string (rendered to the model, underscores become spaces) or None
    when the option stays executable.  A reason also removes the option's executor reference so
    it can never be chosen into a hang.
    """
    from pokegent.actions.field.fly import FLY_MAP_TYPES  # lazy: field imports this module

    state = getattr(snapshot, "map", None)
    if state is None or state.identity.identity_verified is not True:
        return None  # Unknown map facts do not add a restriction to the ROM's menu.
    identity = state.identity
    # pret src/party_menu.c SetUpFieldMove_Fly and src/fldeff_teleport.c
    # SetUpFieldMove_Teleport call overworld.c Overworld_MapTypeAllowsTeleportAndFly.
    if key in {"party_action:field_move:19", "party_action:field_move:100"}:
        return "cant_use_here" if identity.map_type not in FLY_MAP_TYPES else None
    # pret src/fldeff_dig.c SetUpFieldMove_Dig -> item_use.c CanUseEscapeRopeOnCurrMap:
    # allowEscaping is authoritative, including caves where escaping is disabled.
    if key == "party_action:field_move:91":
        return "cant_use_here" if identity.allow_escaping is False else None
    # pret src/fldeff_flash.c SetUpFieldMove_Flash; include/constants/flags.h:
    # FLAG_SYS_FLASH_ACTIVE = SYS_FLAGS (0x800) + 6. flashLevel is current darkness.
    if key == "party_action:field_move:148":
        flags = getattr(snapshot, "flags", None)
        if (identity.cave != 1 or state.flash_level == 0
                or (flags is not None and flags.is_set(0x806))):
            return "cant_use_here"
        return None
    # issue #491: using Strength from the party-action surface is not executable.  The
    # DETERMINISTIC ``select`` selector can only drive the menu; confirming the entry closes the
    # party and drops into the overworld/boulder interaction (and the first-use "Would you like to
    # use STRENGTH?" prompt) it cannot settle, so its post-step busy-wait times out as
    # E_WAIT_TIMEOUT_FRAMES (live-0433).  Strength boulders are owned by the field family
    # (``strength:<id>`` and ``boulder_plan:<map>:<goal>`` from ``field.free``), so the party-action
    # entry is directed there instead of being a legal action.
    if key == "party_action:field_move:70":
        return "use_strength_beside_the_boulder"
    # Same class: Cut (move 15) is target-dependent too.  Confirm without a cuttable tree in
    # front closes the party and the ROM answers the overworld cut interaction with a scripted
    # message the ``select`` selector cannot dismiss, so the post-step busy-wait runs to
    # E_WAIT_TIMEOUT_FRAMES on every attempt.  Cut targets are owned by the field family
    # (``cut:<id>`` from ``field.free`` is offered only when a cuttable tree is adjacent, so no
    # dialog is ever left dangling), so direct the party-action entry there.
    if key == "party_action:field_move:15":
        return "use_cut_beside_the_tree"
    return None


class StartPartyBuilder:
    def __init__(
        self,
        item_options: ItemOptionBuilder | None = None,
        *,
        objectives: Any = None,
    ) -> None:
        self.item_options = item_options
        self.objectives = objectives

    def _objective(self, ctx: BuildContext) -> Any | None:
        """The active objective (or resolved) the field family would teach toward, if reachable."""
        if self.objectives is None or ctx.goal_id is None:
            return None
        return self.objectives(ctx.goal_id)

    def build(self, ctx: BuildContext) -> FrameDraft:
        scene = ctx.scene.scene_id
        if scene == R.PARTY_LIST:
            phase = ctx.scene.evidence.get("phase")
            if phase == "ack_message":
                return self._ack_message_frame(ctx)
            if phase in R.QUESTIONS:
                return self._question_frame(ctx, phase)
        model = _model(ctx.snapshot, scene)
        if model is None or model.surface != scene.replace("party.reorder", "party.list"):
            return FrameDraft(
                options=(
                    Option(
                        id="pause_and_escalate",
                        label="Pause and escalate",
                        description="The current menu labels or cursor are not reliably decoded.",
                        legality=Legality.UNKNOWN,
                    ),
                ),
                state_fingerprint=fingerprint(scene, model="unreadable"),
                context={"summary": "The menu model is unreadable; no input is safe."},
            )
        party_menu = ctx.snapshot.ui.menu.party if ctx.snapshot.ui else None
        if (
            scene == R.PARTY_LIST
            and party_menu is not None
            and getattr(party_menu, "action_name", None) == "use_item"
            and getattr(party_menu, "item_id", None) is not None
        ):
            item_id = int(party_menu.item_id)
            if self.item_options is None:
                if 289 <= item_id <= 346:
                    return self._teach_catalog_unavailable_frame(ctx, model, item_id)
            else:
                try:
                    record = self.item_options.catalog.item(item_id)
                except (KeyError, TypeError, ValueError):
                    record = None
                if record is not None and EffectClass.TEACH_MOVE in record.capability.effects:
                    return self._teach_target_frame(ctx, model, item_id)
        selected = None
        if scene == R.PARTY_REORDER:
            ui = ctx.snapshot.ui
            selected = ui.menu.party.slot_id if ui and ui.menu.party else None
        choose_task = any(t.func.name == "Task_HandleChooseMonInput"
                          for t in (ctx.snapshot.ui.tasks.active if ctx.snapshot.ui else ()))
        if not choose_task and scene == R.PARTY_LIST:
            # The scripted ``ChoosePartyMon`` list (``PARTY_MENU_TYPE_CHOOSE_SINGLE_MON`` with
            # ``PARTY_ACTION_CHOOSE_AND_CLOSE``) closes on selection and never grows an action
            # menu, so its rows stay chooseable on the frames where the reader has not resolved
            # the cursor task yet (live-0757/0758: the list was served as a bare ``cancel``).
            ui = ctx.snapshot.ui
            party_menu = ui.menu.party if ui is not None and ui.valid else None
            choose_task = scripted_choose_menu(party_menu, ctx.snapshot.party)
        options: list[Option] = []
        forms: tuple[Form, ...] = ()
        give_items: tuple[tuple[int, int], ...] = ()
        if scene == R.PARTY_HELD_ITEM:
            give_items = tuple(
                (item.item_id, item.quantity)
                for pocket in ctx.snapshot.bag
                for item in pocket.items
                if pocket.pocket in {"items", "berries"} and item.quantity > 0 and item.item_id > 0
            )
        for entry in model.entries:
            if scene == R.START and entry.stable_key == "start:bag" and not ctx.open:
                # No supported field-bag decision builder/detector exists yet; keep the
                # decoded BAG row and its cursor index, but do not offer the choice.
                continue
            if ctx.open and entry.stable_key in START_EFFECTS:
                entry = entry.model_copy(update={"effect": START_EFFECTS[entry.stable_key]})
            mon = next(
                (
                    member
                    for member in ctx.snapshot.party
                    if entry.stable_key == f"party:{member.personality:08x}"
                ),
                None,
            )
            if scene == R.PARTY_REORDER and (mon is None or mon.slot == selected):
                continue
            # rendered list without its choose task may only be closed (B); SELECT_MON stays gated
            if scene == R.PARTY_LIST and not choose_task and entry.stable_key != "party:cancel":
                continue
            item_entries: tuple[tuple[int | None, MenuEntry], ...] = ((None, entry),)
            if scene == R.PARTY_HELD_ITEM and entry.stable_key == "party_action:give":
                tables = _tables_from_env()
                slot = ctx.snapshot.ui.menu.party.slot_id
                old = next((m.held_item for m in ctx.snapshot.party if m.slot == slot), 0)
                swap = f"; {self._item_name(tables, old)} goes back to the bag" if old else ""
                item_entries = tuple(
                    (
                        item_id,
                        entry.model_copy(
                            update={
                                "effect": f"give {self._item_name(tables, item_id)} (x{quantity})"
                                + swap,
                                "label": f"Give {self._item_name(tables, item_id)} (x{quantity})",
                            }
                        ),
                    )
                    for item_id, quantity in give_items
                )
            for item_id, entry in item_entries:
                options.append(
                    self._option(
                        ctx,
                        scene,
                        entry,
                        mon,
                        selected,
                        item_id=item_id,
                    )
                )
        if scene == R.PARTY_REORDER and ctx.open:
            back = MenuEntry(stable_key="party:cancel", label="CANCEL",
                             effect="keep the order and go back to the party list")  # fmt: skip
            options.append(self._option(ctx, scene, back, None, None).model_copy(
                update={"id": "cancel", "verb": "CANCEL", "postcondition_ref": R.POST_MOVED_ON}
            ))  # fmt: skip
        if scene == R.START and self.item_options is not None:
            teach_options = [
                option
                for option in self.item_options.build(ctx.snapshot, context="field")
                if "teach_move" in option.facts.get("effect_classes", ())
            ]
            # Filter on legality like every other entry (issue 482): a teach option that the
            # item catalog cannot execute here is a diagnostic, never an offered choice.
            teach_options = [option for option in teach_options if option.chooseable]
            objective = self._objective(ctx)
            if objective is not None:
                # Mark START teach options that advance the active objective exactly like
                # field/builder.py, so ranking and hints prefer teaching move X to member Y.
                # Import lazily: field.builder imports _training_targets from this module.
                from pokegent.actions.field.builder import _mark_teach_options_serving_objective

                teach_options = _mark_teach_options_serving_objective(
                    teach_options, objective, ctx.snapshot
                )
            if ctx.open:
                forms = _teach_form(teach_options)
            else:
                options.extend(teach_options)
        facts = () if ctx.open else party_facts(ctx.snapshot)
        targets = _training_targets(ctx, _tables_from_env())
        return FrameDraft(
            options=tuple(options),
            forms=forms,
            state_fingerprint=_fingerprint(scene, model, ctx.snapshot),
            context={
                "summary": SUMMARIES[scene] if ctx.open
                else f"Choose one of {len(options)} decoded {scene} entries.",
                "party": tuple(
                    f"{mon.nickname or mon.species} L{mon.level} HP {mon.hp}/{mon.max_hp}"
                    for mon in ctx.snapshot.party
                ),
                **({} if ctx.open else {
                    "team_facts": facts, "team_facts_text": "\n".join(facts)
                }),
                **({"training_targets": targets} if targets else {}),
            },
        )

    def _question_frame(self, ctx: BuildContext, phase: str) -> FrameDraft:
        """"Restore which move?" with the moves the game lists, or a yes/no of the party screen."""
        party_menu = ctx.snapshot.ui.menu.party
        mon = next((m for m in ctx.snapshot.party if m.slot == party_menu.slot_id), None)
        tables = self.item_options.catalog.tables if self.item_options is not None else None
        item = self._item_name(tables, party_menu.item_id)
        name = _species_label(tables, mon.species) if mon is not None else "the Pokemon"
        lost = False
        if phase == "choose_move":
            question = f"Use {item} on which move of {name}?"
            rows = [
                (f"move:{slot}", _move_label(tables, move.move_id),
                 f"{move.pp} PP left" + (f"; {tables.move_text(move.move_id)}" if tables else ""))
                for slot, move in enumerate(mon.moves if mon is not None else ())
                if move.move_id
            ]  # fmt: skip
            back = Option(
                id="cancel", label="CANCEL", description=f"Do not use {item}.",
                legality=Legality.LEGAL, executor_ref=R.REF_ANSWER, executor_args={"entry": -1},
                postcondition_ref=R.POST_MOVED_ON, risk=Risk.LOW, verb="CANCEL",
                facts={"escape": True},
            )  # fmt: skip
        else:
            question = "The party screen asks a yes/no question."
            asking = {task.func.ptr & ~1 for task in ctx.snapshot.ui.tasks.active}
            # The item of an earlier question stays in RAM: only its own task speaks of it.
            swap = (mon is not None and mon.held_item and party_menu.item_id
                    and not asking.isdisjoint(SWAP_TASKS))  # fmt: skip
            held = self._item_name(tables, mon.held_item) if swap else ""
            if swap:
                question = f"{name} already holds {held}. Swap it for {item}?"
            rows = [
                ("yes", "YES", f"{name} gets {item}; {held} goes to the bag." if swap
                 else "Answers YES to the question on the screen."),
                ("no", "NO", "Nothing changes." if swap
                 else "Answers NO to the question on the screen."),
            ]  # fmt: skip
            if MAIL_TO_PC_TASK in asking:
                question = f"Send the mail of {name} to the PC?"
                rows = [("yes", "YES", "The mail goes to the PC with its message."),
                        ("no", "NO", "The game asks next if its message may be lost.")]
            elif lost := MAIL_LOST_TASK in asking:
                question = f"Take the mail of {name} although its message is lost?"
                rows = [("yes", "YES", "The mail goes to the bag; its message is gone for good."),
                        ("no", "NO", f"{name} keeps the mail.")]
        options = [
            Option(
                id=option_id, label=label, description=effect, legality=Legality.LEGAL,
                executor_ref=R.REF_ANSWER, executor_args={"entry": entry},
                postcondition_ref=R.POST_MOVED_ON,
                semantic_prompt=question, effect_description=effect,
                irreversible=lost and not entry, risk=Risk.HIGH if lost and not entry
                else Risk.NORMAL,
            )
            for entry, (option_id, label, effect) in enumerate(rows)
        ]  # fmt: skip
        return FrameDraft(
            options=(*options, back) if phase == "choose_move" else tuple(options),
            state_fingerprint=fingerprint(
                R.PARTY_LIST, phase=phase, slot=party_menu.slot_id, item=party_menu.item_id,
                rows=tuple(rows),
            ),
            context={"summary": question},
        )  # fmt: skip

    @staticmethod
    def _ack_message_frame(ctx: BuildContext) -> FrameDraft:
        """A message of the party screen: A is the only input (never YES/NO, never B-cancel)."""
        from pokegent.actions.menu.dialog import builder as dialog

        option = Option(
            id="acknowledge_party_message",
            label="Acknowledge the message",
            description="The message is finished; press A once.",
            legality=Legality.LEGAL,
            executor_ref=dialog.REF_ADVANCE,
            postcondition_ref=R.POST_MOVED_ON if ctx.open else dialog.POST_BOX_MOVED_ON,
            risk=Risk.LOW,
            verb="ADVANCE_TEXT",
            facts={"blocked_on": "printer", "inputs": 1},
        )
        return FrameDraft(
            options=(option,),
            state_fingerprint=fingerprint(ctx.scene.scene_id, phase="ack_message"),
            context={"summary": "A party message waits for A."},
        )

    def _teach_target_frame(self, ctx: BuildContext, model: MenuModel, item_id: int) -> FrameDraft:
        assert self.item_options is not None
        details = self.item_options.teach_target_options(ctx.snapshot, item_id)
        options = []
        for detail in details:
            slot = int(detail.executor_args["party_slot"])
            forget = int(detail.executor_args["forget_move"])
            suffix = f":forget:{forget}" if forget else ""
            options.append(
                detail.model_copy(
                    update={
                        "id": f"teach:{item_id}:party:{slot}{suffix}",
                        "executor_ref": "field.finish_teach_tm",
                    }
                )
            )
        item_name = (
            str(details[0].facts.get("item_name", f"item {item_id}"))
            if details
            else f"item {item_id}"
        )
        options.append(
            Option(
                id="cancel",
                label=f"Cancel teaching {item_name}",
                description="Return to the overworld without teaching the move.",
                legality=Legality.LEGAL,
                facts={
                    "menu": "tm_teach_target",
                    "escape": True,
                    "item_id": item_id,
                    "outcome": "returns to the overworld without changing moves",
                },
                executor_ref="field.cancel_teach_tm",
                executor_args={"item_id": item_id},
                postcondition_ref="field.teach_cancelled",
                verb="CANCEL",
                risk=Risk.LOW,
            )
        )
        return FrameDraft(
            options=tuple(options),
            state_fingerprint=_fingerprint(R.PARTY_LIST, model, ctx.snapshot),
            context={
                "summary": f"Choose a legal target/replacement for {item_name}, or cancel.",
                **({} if ctx.open else {"team_facts": party_facts(ctx.snapshot)}),
            },
        )

    def _teach_catalog_unavailable_frame(
        self, ctx: BuildContext, model: MenuModel, item_id: int
    ) -> FrameDraft:
        cancel = next(entry for entry in model.entries if entry.stable_key == "party:cancel")
        cancel_option = self._option(ctx, R.PARTY_LIST, cancel, None, None)
        cancel_option = cancel_option.model_copy(
            update={
                "facts": {
                    **cancel_option.facts,
                    "teach_options_unavailable": True,
                    "teach_item_id": item_id,
                    "reason": "ROM item catalog unavailable",
                }
            }
        )
        return FrameDraft(
            options=(cancel_option,),
            state_fingerprint=_fingerprint(R.PARTY_LIST, model, ctx.snapshot),
            context={
                "summary": "TM/HM target choices cannot be decoded without ROM item tables.",
                "teach_options_unavailable": True,
                "teach_item_id": item_id,
                "reason": "ROM item catalog unavailable",
            },
        )

    @staticmethod
    def _item_name(tables: Any, item_id: int) -> str:
        try:
            return str(tables.item_name(item_id)).title()
        except (AttributeError, KeyError, TypeError, ValueError):
            return f"Item {item_id}"

    def _option(self, ctx, scene, entry, mon, selected, *, item_id=None):
        legality = Legality.LEGAL if entry.enabled else Legality.UNAVAILABLE
        cant_use_here = _cant_use_here(ctx.snapshot, entry.stable_key)
        if cant_use_here:
            legality = Legality.UNAVAILABLE
        option_id = (
            f"swap:{mon.personality:08x}"
            if scene == R.PARTY_REORDER and mon is not None
            else f"give:{re.sub(r'[^a-z0-9]+', '-', entry.label.lower()).strip('-')}"
            if item_id is not None
            else entry.stable_key
        )
        novelty = "opens Pokemon information" if entry.stable_key.endswith("summary") else "n/a"
        return Option(
            id=option_id,
            label=entry.label,
            description=entry.effect or f"Select {entry.label}.",
            legality=legality,
            facts={
                **_facts(ctx, entry, novelty=novelty),
                **( {"reason": cant_use_here} if cant_use_here else {}),
            },
            executor_ref=(
                (R.REF_GIVE if item_id is not None else R.REF_SELECT)
                if legality.chooseable
                else None
            ),
            # A give option names the verified bag item so the registered macro can drive the
            # bag after confirming the cursor entry; other selections carry no arguments.
            executor_args={"item_id": item_id} if item_id is not None else {},
            postcondition_ref=R.POST_EXPECTED if legality.chooseable else None,
            verb=_verb(scene, entry),
            risk=Risk.LOW,
            action_contract=ActionContract(
                cursor_key=entry.stable_key,
                expected=_expected(scene, entry, ctx.snapshot, item_id=item_id),
            )
            if legality.chooseable
            else None,
        )
