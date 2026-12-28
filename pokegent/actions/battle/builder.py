"""Option builder of the battle family (spec 5.1, 5.2, 6.D): every option, every legality, English
facts.

One :class:`BattleBuilder` serves all ``battle.*`` scene ids (``register_family("battle", ...)``).
It
is a pure function of the snapshot: names and ROM rows come from ``BattleBlock.lookups`` (captured
with
the snapshot), never from the ROM, so a frame replays from state alone.

Semantic options (spec 6.D, "semantic macros instead of separate FIGHT/BAG/POKEMON/RUN decisions")
exist in ``battle.action``:

=========================  =====================================================================
``move:<slot>``            USE_MOVE; also ``move:struggle`` when every move is unusable
``switch:<slot>``          SWITCH_TO (fainted, egg, active, trapped: UNAVAILABLE with a reason)
``item:<id>:<slot>``       USE_BATTLE_ITEM (``slot`` -1 = no target); strategically bad stays LEGAL
``ball:<id>``              THROW_BALL (wild only; CONDITIONAL: a catch can fail)
``escape``                 ATTEMPT_ESCAPE (wild only; a trainer battle does not even list it)
=========================  =====================================================================

Facts come from a :class:`MoveFactsProvider`; any failure degrades to :class:`BasicFacts` (facts are
advice, legality never depends on them). UNKNOWN inputs give UNKNOWN options (diagnostics), never
LEGAL.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from pokegent.actions.battle import legality as L
from pokegent.actions.battle import lines
from pokegent.actions.battle import refs as R
from pokegent.actions.battle import state as S
from pokegent.actions.battle.catch_facts import foe_facts
from pokegent.actions.battle.item_domain import BattleItemDomain, RomBattleItemDomain
from pokegent.actions.battle.reader import battle_of
from pokegent.actions.battle.romtables import TYPE_NAMES
from pokegent.actions.battle.view import (
    BasicFacts,
    BattleView,
    MoveFactsProvider,
    make_view,
)
from pokegent.actions.field.exp_share import exp_share_context
from pokegent.actions.menu.start_party.builder import _training_targets
from pokegent.actions.menu.system_flow.moves import HM_MOVE_IDS
from pokegent.games.gen3.firered.rom.constants import PARTY_SIZE
from pokegent.games.gen3.mechanics.duel import crit_would_ko, matchup
from pokegent.games.gen3.mechanics_constants import is_physical_type
from pokegent.options.models import Form, FrozenDict, Legality, Option, Risk, fingerprint
from pokegent.options.registry import BuildContext, FrameDraft


def jsonify(value: Any) -> Any:
    """Make a provider's facts JSON-like (str keys; no tuples/sets/NaN)."""
    if isinstance(value, dict):
        return {str(k): jsonify(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [jsonify(v) for v in value]
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return str(value)


def _said(view: BattleView) -> str:
    """The battle message on one line: whoever cuts it at a line break loses the question."""
    return " ".join((view.block.message or "").split())


def _move_cards(member: Any, new: dict[str, Any], known: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "learner": f"{member.nickname} Lv{member.level}" if member is not None else None,
        "move_to_learn": lines.move_card(new),
        "known_moves": [lines.move_card(move) for move in known],
    }


def _pp_form(options: dict[str, Option]) -> Form:
    items = dict.fromkeys((o.executor_args["item_id"], o.facts.get("name")) for o in
                          options.values())
    named = ", ".join(f"{name} = {item_id}" for item_id, name in items)
    return Form(
        "item:<item>:<member>:<move>",
        f"restore PP of a move that is not low yet ({named}; member and move count from 0)",
        lambda text: options.get(f"item:{text}", "that move has full PP or there is no such item"),
    )


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


NATURE_NAMES = (
    "Hardy",
    "Lonely",
    "Brave",
    "Adamant",
    "Naughty",
    "Bold",
    "Docile",
    "Relaxed",
    "Impish",
    "Lax",
    "Timid",
    "Hasty",
    "Serious",
    "Jolly",
    "Naive",
    "Modest",
    "Mild",
    "Quiet",
    "Bashful",
    "Rash",
    "Calm",
    "Gentle",
    "Sassy",
    "Careful",
    "Quirky",
)


def nature_from_personality(personality: int) -> str:
    """Gen-3 nature is the personality value modulo 25."""
    return NATURE_NAMES[personality % 25]


def gender_from_personality(personality: int, gender_ratio: int | None) -> str:
    """Gen-3 gender uses the low PID byte against the species' ROM ratio."""
    if gender_ratio == 0:
        return "male"
    if gender_ratio == 254:
        return "female"
    if gender_ratio == 255:
        return "genderless"
    if isinstance(gender_ratio, int):
        return "female" if (personality & 0xFF) < gender_ratio else "male"
    return "unknown gender"


class BattleBuilder:
    def __init__(
        self,
        facts: MoveFactsProvider | None = None,
        items: BattleItemDomain | None = None,
    ) -> None:
        self._facts: MoveFactsProvider = facts or BasicFacts()
        self._basic = BasicFacts()
        self._items = items or RomBattleItemDomain()

    # -- entry -------------------------------------------------------------------------------------

    def build(self, ctx: BuildContext) -> FrameDraft:
        scene = ctx.scene.scene_id
        block = battle_of(ctx.snapshot)
        if block is None or not block.valid or not block.active:
            return self._diag(
                scene,
                "unknown:battle_state",
                Legality.UNKNOWN,
                "Battle state unreadable",
                "The battle RAM block is missing or invalid; no battle option can be proven legal.",
                {"reason": "battle block missing or invalid"},
            )
        evidence = ctx.scene.evidence
        phase = str(evidence.get("phase", ""))
        if not block.supported or scene in _UNSUPPORTED_SCENES:
            return self._unsupported(scene, block)
        try:
            view = make_view(ctx.snapshot, block)
        except ValueError as exc:
            return self._diag(
                scene,
                "unknown:battle_state",
                Legality.UNKNOWN,
                "Battle state unreadable",
                str(exc),
                {"reason": str(exc)},
            )
        handler = _HANDLERS.get(scene)
        if handler is None:
            return self._diag(
                scene,
                "unknown:scene",
                Legality.UNKNOWN,
                "No options for this battle phase",
                f"The battle family has no option set for {scene}.",
                {"scene": scene},
            )
        return self._add_trainer_facts(view, handler(self, ctx, view, phase))

    @staticmethod
    def _add_trainer_facts(view: BattleView, draft: FrameDraft) -> FrameDraft:
        if view.kind == "trainer":
            trainer = view.block.opponent_trainer
            trainer_facts = {
                "trainer_id": trainer.trainer_id if trainer is not None else None,
                "class_name": trainer.class_name if trainer is not None else "unknown",
                "name": trainer.name if trainer is not None else "unknown",
            }
            draft = replace(
                draft,
                context={**draft.context, "opponent_trainer": trainer_facts},
                options=tuple(
                    option.model_copy(
                        update={"facts": {**option.facts, "opponent_trainer": trainer_facts}}
                    )
                    for option in draft.options
                ),
                all_options=tuple(
                    option.model_copy(
                        update={"facts": {**option.facts, "opponent_trainer": trainer_facts}}
                    )
                    for option in draft.all_options
                ),
            )
        return draft

    # -- helpers -----------------------------------------------------------------------------------

    def _provider(self, name: str, view: BattleView, *args: Any) -> dict:
        for provider in (self._facts, self._basic):
            try:
                out = getattr(provider, name)(view, *args)
            except Exception:  # facts are advice; a broken provider must not take the frame down
                continue
            if isinstance(out, dict):
                return jsonify(out)
        return {}

    def _ask(self, name: str, *args: Any) -> Any:
        """An optional answer of the facts provider; None when it has none."""
        try:
            return jsonify(getattr(self._facts, name)(*args))
        except Exception:  # facts are advice; a broken provider must not take the frame down
            return None

    def _next_foe(self, view: BattleView) -> Any:
        """The trainer's next Pokemon while the last one lies fainted, as the policy shows it."""
        if view.block.next_opponent is None:
            return None
        try:
            return self._facts.opponent_battler(view)
        except Exception:
            return None

    def _foe_name(self, view: BattleView) -> str:
        coming = self._next_foe(view)
        return (coming.name if coming is not None else None) or view.opponent.name

    def _context(self, view: BattleView, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        me, foe = view.player, view.opponent

        def state(mon: Any, hp: str) -> str:
            types = "/".join(str(name).lower() for name in mon.types)
            return " ".join(filter(None, (f"{mon.name} Lv{mon.level}", types, f"HP {hp}"))) + (
                f" ({', '.join(mon.status)})" if mon.status else "")

        def stages(mon: Any) -> str:
            return ", ".join(f"{k} {v:+d}" for k, v in mon.stat_stages.items())

        out: dict[str, Any] = {
            "battle": view.kind,
            "opposing_pokemon": state(foe, f"{foe.hp_percent}%"),
        }
        coming = self._next_foe(view)
        if coming is not None:
            types = "/".join(TYPE_NAMES[t].lower() for t in dict.fromkeys(coming.types or ()))
            out["next_opposing_pokemon"] = f"{coming.name} Lv{coming.level} {types}".strip()
        if foe.stat_stages:
            out["opposing_stat_changes"] = stages(foe)
        if foe.volatile:
            out["opposing_conditions"] = S.said(foe.volatile)
        if view.kind != "safari":
            out["your_pokemon"] = state(me, f"{me.hp}/{me.max_hp}")
            if me.stat_stages:
                out["your_stat_changes"] = stages(me)
            if me.volatile:
                out["your_conditions"] = S.said(me.volatile)
        if view.weather:
            out["weather"] = ", ".join(view.weather)
        for name, side in zip(
            ("your_side", "opposing_side"), view.block.sides or (), strict=False
        ):
            up = [k for k in ("reflect", "light_screen", "mist", "safeguard", "spikes")
                  if getattr(side, k)]
            if up:
                out[name] = ", ".join(up).replace("_", " ")
        if view.is_trainer and view.enemy_party_alive is not None:
            out["opposing_pokemon_remaining"] = view.enemy_party_alive
        out["your_party_able_to_battle"] = sum(
            not mon.fainted and not mon.is_egg for mon in view.party
        )
        out.update(extra or {})
        return out

    def _fight_context(self, view: BattleView, options: list[Option]) -> dict[str, Any]:
        """What is true for every option of a turn, so that no option has to repeat it."""
        out: dict[str, Any] = dict(self._ask("battle_conditions", view) or {})
        moves = self._ask("foe_strikes", view)
        if moves is not None:
            out["foe_moves_on_you"] = lines.foe_move_texts(moves) or "none known yet"
        out["unusable_moves"] = [
            option.description for option in options
            if option.id.startswith("move:") and not option.legality.chooseable
        ]
        notes = [
            note for facts in (*(option.facts for option in options), *(moves or ()))
            for note in facts.get("ability_effects") or ()
        ]
        out["ability_notes"] = list(dict.fromkeys(notes))
        if any(0 < (option.facts.get("ko_chance_pct") or 0) < 100 for option in options):
            out["hidden"] = "the foe's exact HP and stats; KO chances average over what is possible"
        return out

    def _fp(self, scene: str, view: BattleView, **extra: Any):
        me = view.block.battler_at(view.player.battler)
        foe = view.block.battler_at(view.opponent.battler)
        assert me is not None and foe is not None
        return fingerprint(
            scene,
            kind=view.kind,
            turn=[view.block.turn, view.block.turn_marker],
            me=[
                me.species,
                me.personality,
                me.hp,
                me.max_hp,
                me.status1,
                me.status2,
                [[m.move_id, m.pp] for m in me.moves],
                me.disable.disabled_move,
                me.disable.taunt_timer,
                me.disable.encore_timer,
                me.choiced_move,
                me.item,
            ],
            foe=[foe.species, foe.level, foe.hp_percent, foe.status1],
            party=[[m.slot, m.personality, m.hp, list(m.status), m.is_egg] for m in view.party],
            bag=[[k, v] for k, v in sorted(view.bag.items())],
            **extra,
        )

    @staticmethod
    def _diag(
        scene: str, option_id: str, legality: Legality, label: str, description: str, facts: dict
    ) -> FrameDraft:
        option = Option(
            id=option_id,
            label=label,
            description=description,
            legality=legality,
            facts=facts,
        )
        return FrameDraft(
            options=(option,),
            state_fingerprint=fingerprint(scene, diag=option_id, why=str(facts.get("reason", ""))),
            context={"battle": "unreadable"},
        )

    def _unsupported(self, scene: str, block: S.BattleBlock) -> FrameDraft:
        kind = block.kind if not block.supported else "scene"
        what = {
            "double": "double or multi battle",
            "safari": "Safari Zone battle",
            "ghost": "Pokemon Tower ghost battle",
            "tutorial": "scripted tutorial battle",
            "link": "link battle",
            "other_unsupported": "battle tower or special-rule battle",
        }.get(kind, "this battle phase")
        option = Option(
            id=f"unsupported:{kind}",
            label=f"Unsupported: {what}",
            description=f"The agent does not play a {what}; the run must pause and escalate.",
            legality=Legality.UNSUPPORTED,
            facts={"battle_kind": kind, "reason": block.kind_reason},
        )
        return FrameDraft(
            options=(option,),
            state_fingerprint=fingerprint(scene, unsupported=kind, flags=block.type_flags),
            context={"battle": kind},
        )

    # -- battle.action -----------------------------------------------------------------------------

    @staticmethod
    def _heading_to_heal(ctx: BuildContext) -> bool:
        """Whether this battle interrupts a live route to a Pokemon Center."""
        return ctx.objective_kind == "heal"

    def _action(self, ctx: BuildContext, view: BattleView, phase: str) -> FrameDraft:
        items, elsewhere = [], {}
        for option in self._item_options(view):
            # An Ether offers one choice per move: those with plenty of PP left stay unlisted.
            left, most = option.facts.get("move_pp") or (0, 1)
            if 4 * left > most:
                elsewhere[option.id] = option
            else:
                items.append(option)
        options = [
            *self._move_options(view, verb="USE_MOVE", prefix="Use"),
            *self._switch_options(view, forced=False, ctx=ctx),
            *items,
            *self._ball_options(view),
        ]
        extra = self._fight_context(view, options)
        options = self._with_crit_risk(view, options)
        escape = self._escape_option(view)
        if escape is not None:
            # A battle on the way to a Pokemon Center: leaving is listed first.
            first = view.kind == "wild" and self._heading_to_heal(ctx)
            options = [escape, *options] if first else [*options, escape]
        if view.kind == "wild":
            wild = foe_facts(view, ctx.snapshot, ctx.objective)
            for key in ("wild_target", "wanted_text"):
                extra[key] = wild.get(key)
            if len(view.party) >= PARTY_SIZE:
                extra["if_caught"] = "it goes to the PC box: your party is full"
            wild["foe_seen_in_pokedex"] = self._seen(ctx.snapshot, view)
            options = [
                option.model_copy(update={"facts": {**option.facts, **wild}})
                if option.id.startswith("ball:")
                else option
                for option in options
            ]
            if ctx.objective_kind == "train":
                extra["training_goal"] = [
                    f"{target['name']} Lv{target['level']} to Lv{target['goal_level']}"
                    for target in _training_targets(ctx, self._facts_tables())
                ]
                share = exp_share_context(ctx.snapshot, self._facts_tables())
                if share:
                    extra["exp_share"] = share
        return FrameDraft(
            options=tuple(options),
            state_fingerprint=self._fp(ctx.scene.scene_id, view),
            context=self._context(view, extra),
            forms=(_pp_form(elsewhere),) if elsewhere else (),
        )

    def _with_crit_risk(self, view: BattleView, options: list[Option]) -> list[Option]:
        """Says on every choice that leaves you in when only a critical hit could KO you now."""
        moves = self._ask("foe_strikes", view) or ()

        def risky(option: Option) -> bool:
            facts, hp = option.facts, view.player.hp or 0
            if option.id.startswith("move:"):
                return not (facts.get("ko_chance_pct") == 100 and facts.get("order") == "first")
            mon = view.mon(facts.get("target_slot", -1))
            if mon is not None and mon.active:
                hp = facts.get("hp_after") or hp
            return option.id.startswith(("item:", "ball:")) and crit_would_ko(moves, hp)

        if not moves or not view.player.hp or not crit_would_ko(moves, view.player.hp):
            return options
        return [
            option.model_copy(update={
                "description": f"{option.description.rstrip('. ')}; a critical hit would KO you"})
            if option.chooseable and risky(option) else option
            for option in options
        ]

    def _facts_tables(self) -> Any:
        return getattr(self._facts, "tables", None)

    @staticmethod
    def _seen(snapshot: Any, view: BattleView) -> bool | None:
        seen = getattr(getattr(snapshot, "pokedex", None), "seen", None)
        dex = view.tables.national_dex(view.opponent.species) if view.tables is not None else None
        return None if dex is None or seen is None else dex in seen

    def _move_options(self, view: BattleView, *, verb: str, prefix: str) -> list[Option]:
        out: list[Option] = []
        verdicts, struggle = L.move_verdicts(view)
        me = view.block.battler_at(view.player.battler)
        assert me is not None
        for slot, verdict in enumerate(verdicts):
            if verdict is None:
                continue
            slot_move = me.moves[slot]
            facts = self._provider("move_facts", view, slot)
            facts.setdefault("slot", slot)
            facts.setdefault("move_id", slot_move.move_id)
            facts.setdefault("pp", slot_move.pp)
            facts.pop("uses_turn", None)  # true of every option that is not a free switch
            facts.update(verdict.facts)
            name = str(facts.get("name") or f"move {slot_move.move_id}")
            legality = verdict.legality
            accuracy = facts.get("accuracy_now", facts.get("accuracy"))
            certain = accuracy in (None, 0, 100, [100, 100])
            if legality is Legality.LEGAL and not certain:
                legality = Legality.CONDITIONAL  # it can miss: legal input, uncertain outcome
            if verdict.reason:
                facts["unavailable_reason"] = verdict.reason
                facts["reason"] = verdict.reason  # options.built diagnostics read this key
                text = f"{name}: PP {facts['pp']}/{facts.get('max_pp', '?')}, not selectable: "
                text += verdict.reason.replace("_", " ")
            else:
                info = view.block.lookups.moves.get(slot_move.move_id)
                text = lines.move_line(facts, info.description if info else "")
            out.append(
                Option(
                    id=f"move:{slot}",
                    label=f"{prefix} {name}",
                    description=_clip(text or name, 580),
                    legality=legality,
                    facts=facts,
                    executor_ref=R.USE_MOVE if legality.chooseable else None,
                    executor_args={
                        "slot": slot,
                        "move_id": slot_move.move_id,
                        **({"battler": me.battler} if me.battler else {}),
                    },
                    postcondition_ref=R.PC_MOVE if legality.chooseable else None,
                    verb=verb,
                )
            )
        if struggle:
            out.append(
                Option(
                    id="move:struggle",
                    label=f"{prefix} Struggle",
                    description=(
                        "Every move is unusable, so the game forces Struggle: it hurts the user "
                        "by recoil."
                    ),
                    legality=Legality.LEGAL,
                    facts={"struggle": True},
                    executor_ref=R.USE_STRUGGLE,
                    postcondition_ref=R.PC_MOVE,
                    verb=verb,
                )
            )
        return out

    def _switch_options(
        self,
        view: BattleView,
        *,
        forced: bool,
        ctx: BuildContext | None = None,
    ) -> list[Option]:
        # ``None`` means this frame has no level goals; a mapping means it has goals, so every
        # candidate can carry an explicit training-target fact.
        targets = (
            {target["slot"]: target for target in _training_targets(ctx)}
            if ctx is not None and ctx.objective_levels
            else None
        )
        out: list[Option] = []
        verb = "SEND_OUT" if forced else "SWITCH_TO"
        word = "Send out" if forced else "Switch to"
        foe = self._foe_name(view)
        for mon in view.party:
            verdict = L.switch_verdict(view, mon.slot, forced=forced)
            facts = self._provider("switch_facts", view, mon.slot)
            facts.setdefault("slot", mon.slot)
            facts.setdefault("level", mon.level)
            facts.setdefault("hp", mon.hp)
            facts.setdefault("max_hp", mon.max_hp)
            facts.setdefault("hp_percent", mon.hp_percent)
            facts.setdefault("foe_level", view.opponent.level)
            facts["exp_share_held"] = getattr(mon, "held_item", None) == 182
            facts.update(self._training_switch_facts(mon, targets))
            if facts.get("is_training_target") and facts.get("foe_level") is not None:
                facts["training_level_gap_vs_foe"] = mon.level - facts["foe_level"]
            facts.update(verdict.facts)
            if verdict.reason:
                facts["unavailable_reason"] = verdict.reason
            desc = lines.switch_line(facts, foe)
            if verdict.reason:
                desc += f"; not selectable: {verdict.reason.replace('_', ' ')}"
            out.append(
                Option(
                    id=("send_out" if forced else "switch") + f":{mon.slot}",
                    label=f"{word} {mon.name}",
                    description=_clip(desc, 580),
                    legality=verdict.legality,
                    facts=facts,
                    executor_ref=(R.SEND_OUT if forced else R.SWITCH_TO)
                    if verdict.chooseable
                    else None,
                    executor_args={"slot": mon.slot, "personality": mon.personality},
                    postcondition_ref=(R.PC_SENDOUT if forced else R.PC_SWITCH)
                    if verdict.chooseable
                    else None,
                    verb=verb,
                )
            )
        return out

    @staticmethod
    def _training_switch_facts(
        mon: Any, targets: Mapping[int, Mapping[str, Any]] | None
    ) -> dict[str, Any]:
        if targets is None:
            return {}
        target = targets.get(mon.slot)
        if target is None:
            return {"is_training_target": False}
        return {"is_training_target": True, "training_target_goal_level": target["goal_level"]}

    def _item_options(self, view: BattleView) -> list[Option]:
        out: list[Option] = []
        for item_id in sorted(view.bag):
            for target, verdict in self._items.targets(view, item_id):
                facts = self._provider("item_facts", view, item_id, target)
                facts.setdefault("item_id", item_id)
                facts.setdefault("target_slot", target)
                facts.pop("uses_turn", None)
                facts.update(verdict.facts)
                if verdict.reason:
                    facts["unavailable_reason"] = verdict.reason
                name = str(
                    facts.get("name")
                    or (view.tables.item_name(item_id) if view.tables else None)
                    or f"item {item_id}"
                )
                mon = view.mon(target) if target >= 0 else None
                label = f"Use {name}" + (f" on {mon.name}" if mon else "")
                desc = label
                if verdict.reason:
                    desc += f"; not selectable: {verdict.reason.replace('_', ' ')}"
                chooseable = verdict.chooseable
                info = view.block.lookups.items.get(item_id)
                if chooseable and mon and info and info.effect and info.effect.heal_pp \
                        and not info.effect.heal_pp_all_moves:
                    out += self._pp_options(view, item_id, name, mon, facts)
                    continue
                out.append(
                    Option(
                        id=f"item:{item_id}:{target}",
                        label=_clip(label, 110),
                        description=_clip(desc, 580),
                        legality=verdict.legality,
                        facts=facts,
                        executor_ref=R.USE_ITEM if chooseable else None,
                        executor_args={
                            "item_id": item_id, "target_slot": target, **self._where(view, item_id),
                        },
                        postcondition_ref=R.PC_ITEM if chooseable else None,
                        verb="USE_BATTLE_ITEM",
                    )
                )
        return out

    @staticmethod
    def _where(view: BattleView, item_id: int) -> dict[str, int]:
        pocket = view.bag_pocket.get(item_id, "")
        if pocket == "berries" and (pouch := L.berry_pouch(view)):
            return {"pocket": L.MENU_POCKET["key_items"], "pouch": pouch}
        return {"pocket": L.MENU_POCKET.get(pocket, 0)}

    @staticmethod
    def _pp_options(
        view: BattleView, item_id: int, name: str, mon: Any, facts: dict[str, Any]
    ) -> list[Option]:
        """One option per move that lacks PP: the game asks which move after the Pokemon."""
        amount = facts.pop("restores_pp", None)
        out = []
        for slot, move_id, pp, most in mon.pp_missing:
            info = view.block.lookups.moves.get(move_id)
            move = (info.name if info else None) or f"move {slot + 1}"
            after = most if not isinstance(amount, int) else min(most, pp + amount)
            out.append(Option(
                id=f"item:{item_id}:{mon.slot}:{slot}",
                label=_clip(f"Use {name} on {mon.name}'s {move}", 110),
                description=f"PP {pp} -> {after}/{most}",
                legality=Legality.LEGAL,
                facts={**facts, "move_pp": [pp, most]},
                executor_ref=R.USE_ITEM,
                executor_args={
                    "item_id": item_id, "target_slot": mon.slot, "move_slot": slot,
                    **BattleBuilder._where(view, item_id),
                },
                postcondition_ref=R.PC_ITEM,
                verb="USE_BATTLE_ITEM",
            ))
        return out

    def _ball_options(self, view: BattleView) -> list[Option]:
        out: list[Option] = []
        for item_id in sorted(view.bag):
            info = view.block.lookups.items.get(item_id)
            if view.bag_pocket.get(item_id) != "poke_balls" and not (info and info.role == "ball"):
                continue
            verdict = L.ball_verdict(view, item_id)
            if verdict.reason == "trainer_battle":
                continue  # a trainer battle never offers a capture
            facts = self._provider("ball_facts", view, item_id)
            facts.setdefault("item_id", item_id)
            for said in ("uses_turn", "quantity"):  # the description carries the number left
                facts.pop(said, None)
            facts.update(verdict.facts)
            if verdict.reason:
                facts["unavailable_reason"] = verdict.reason
            name = str(facts.get("name") or f"item {item_id}")
            chance = facts.get("catch_chance_pct")
            option = Option(
                id=f"ball:{item_id}",
                label=f"Throw {name}",
                description="; ".join(filter(None, (
                    f"catch chance {lines.span(chance, '%')}" if chance else "",
                    f"{view.bag.get(item_id, 0)} left",
                    f"not selectable: {verdict.reason.replace('_', ' ')}" if verdict.reason else "",
                ))),
                legality=verdict.legality,
                facts=facts,
                executor_ref=R.THROW_BALL if verdict.chooseable else None,
                executor_args={"item_id": item_id},
                postcondition_ref=R.PC_BALL if verdict.chooseable else None,
                verb="THROW_BALL",
            )
            out.append(option)
        return out

    def _escape_option(self, view: BattleView) -> Option | None:
        if view.is_trainer:
            return None  # never offered in a trainer battle
        verdict = L.escape_verdict(view)
        facts = self._provider("escape_facts", view)
        facts.update(verdict.facts)
        chance = facts.get("escape_chance_pct")
        if verdict.reason:
            facts["unavailable_reason"] = verdict.reason
        return Option(
            id="escape",
            label="Run away",
            description=f"chance {lines.span(chance, '%')}" if chance
            else "it always works" if facts.get("guaranteed") else "it can fail",
            legality=verdict.legality,
            facts=facts,
            executor_ref=R.ESCAPE if verdict.chooseable else None,
            postcondition_ref=R.PC_ESCAPE if verdict.chooseable else None,
            verb="ATTEMPT_ESCAPE",
        )

    # -- battle.moves_ui ---------------------------------------------------------------------------

    def _moves_ui(self, ctx: BuildContext, view: BattleView, phase: str) -> FrameDraft:
        options = self._move_options(view, verb="SELECT_MOVE", prefix="Select")
        options.append(self._back_option("Back to the action menu"))
        return FrameDraft(
            options=tuple(options),
            state_fingerprint=self._fp(ctx.scene.scene_id, view),
            context=self._context(
                view, {"menu": "move list", **self._fight_context(view, options)}
            ),
        )

    @staticmethod
    def _back_option(text: str, verb: str | None = "BACK") -> Option:
        return Option(
            id="back",
            label=text,
            description=f"{text} (press B).",
            legality=Legality.LEGAL,
            executor_ref=R.BACK,
            postcondition_ref=R.PC_LEFT,
            verb=verb,
            facts={"escape": True},
        )

    # -- party screens -----------------------------------------------------------------------------

    def _party(self, ctx: BuildContext, view: BattleView, phase: str) -> FrameDraft:
        options = self._switch_options(view, forced=False, ctx=ctx)
        options.append(self._back_option("Leave the party screen"))
        return FrameDraft(
            options=tuple(options),
            state_fingerprint=self._fp(ctx.scene.scene_id, view, phase=phase),
            context=self._context(view, {"menu": "party screen", "party_phase": phase}),
        )

    def _forced_switch(self, ctx: BuildContext, view: BattleView, phase: str) -> FrameDraft:
        options = self._switch_options(view, forced=True, ctx=ctx)
        return FrameDraft(
            options=tuple(options),
            state_fingerprint=self._fp(ctx.scene.scene_id, view, phase=phase),
            context=self._context(view, {"menu": "choose the next Pokemon", "party_phase": phase}),
        )

    def _item_target(self, ctx: BuildContext, view: BattleView, phase: str) -> FrameDraft:
        return FrameDraft(
            options=(self._back_option("Leave the item target screen", verb=None),),
            state_fingerprint=self._fp(ctx.scene.scene_id, view, phase=phase),
            context=self._context(view, {"menu": "item target"}),
        )

    def _bag(self, ctx: BuildContext, view: BattleView, phase: str) -> FrameDraft:
        return FrameDraft(
            options=(self._back_option("Close the bag", verb="CANCEL"),),
            state_fingerprint=self._fp(ctx.scene.scene_id, view, phase=phase),
            context=self._context(view, {"menu": "bag"}),
        )

    # -- text, level-up, ending --------------------------------------------------------------------

    def _message(self, ctx: BuildContext, view: BattleView, phase: str) -> FrameDraft:
        return self._single(
            ctx,
            view,
            "advance_text",
            "Continue",
            "Advance the battle text (press A).",
            R.ADVANCE_TEXT,
            R.PC_TEXT,
            "ADVANCE_TEXT",
            phase,
        )

    def _ended(self, ctx: BuildContext, view: BattleView, phase: str) -> FrameDraft:
        if phase == "nickname":
            option = Option(
                id="decline_nickname",
                label="Do not give a nickname",
                description="Answer NO to the nickname offer for the caught Pokemon.",
                legality=Legality.LEGAL,
                semantic_prompt="Do you want to give a nickname to the caught Pokemon?",
                effect_description="The Pokemon keeps its species name.",
                executor_ref=R.ANSWER,
                executor_args={"box": R.PROMPT_NICKNAME, "cursor": 1},
                postcondition_ref=R.PC_ANSWER,
                verb="ACKNOWLEDGE",
            )
            accept = option.model_copy(
                update={
                    "id": "give_nickname",
                    "label": "Give a nickname",
                    "description": "Answer YES to the nickname offer for the caught Pokemon.",
                    "effect_description": "Opens the keyboard; the next screen takes any name.",
                    "executor_args": FrozenDict({"box": R.PROMPT_NICKNAME, "cursor": 0}),
                    "verb": None,
                }
            )
            return FrameDraft(
                options=(option, accept) if ctx.open else (option,),
                state_fingerprint=self._fp(ctx.scene.scene_id, view, phase=phase),
                context=self._context(view, {"question": _said(view)}),
            )
        return self._single(
            ctx,
            view,
            "acknowledge",
            "Continue",
            "Advance the end-of-battle text (press A).",
            R.ADVANCE_TEXT,
            R.PC_TEXT,
            "ACKNOWLEDGE",
            phase,
        )

    def _level_up(self, ctx: BuildContext, view: BattleView, phase: str) -> FrameDraft:
        return self._single(
            ctx,
            view,
            "acknowledge",
            "Continue",
            "Close the level-up stat box (press A).",
            R.ACKNOWLEDGE,
            R.PC_LEVELUP,
            "ACKNOWLEDGE",
            phase,
            shows_text=False,  # the box stands over an empty message window
        )

    def _single(
        self, ctx, view, option_id, label, description, executor, post, verb, phase,
        shows_text=True,
    ) -> FrameDraft:
        option = Option(
            id=option_id,
            label=label,
            description=description,
            legality=Legality.LEGAL,
            executor_ref=executor,
            postcondition_ref=post,
            verb=verb,
        )
        ui = ctx.snapshot.ui
        printers = (
            [[p.window_id, p.state, p.current_char_ptr] for p in ui.text.printers] if ui else []
        )
        return FrameDraft(
            options=(option,),
            state_fingerprint=self._fp(
                ctx.scene.scene_id,
                view,
                phase=phase,
                printers=printers,
                text=view.block.message,
                lvl=view.block.lvlup_state,
                outcome=view.block.outcome,
            ),
            context=self._context(
                view, {"last_text": view.block.shown} if shows_text else None
            ),
        )

    # -- prompts -----------------------------------------------------------------------------------

    def _switch_offer(self, ctx: BuildContext, view: BattleView, phase: str) -> FrameDraft:
        question = _said(view) or "Do you want to change Pokemon?"
        foe = self._foe_name(view)
        rated = {mon.slot: self._provider("switch_facts", view, mon.slot) for mon in view.party}

        def line(mon: Any) -> str:
            return f"{mon.name}: {lines.switch_line(rated[mon.slot], foe)}"

        bench = [m for m in view.party if not (m.active or m.fainted or m.is_egg)]
        bench.sort(
            key=lambda m: matchup(rated[m.slot].get("strikes") or (),
                                  rated[m.slot].get("takes") or ()),
            reverse=True,
        )
        active = next((mon for mon in view.party if mon.active), None)
        keep = Option(
            id="keep_current",
            label="Keep the current Pokemon",
            description=f"Answer NO. {line(active)}" if active else "Answer NO.",
            legality=Legality.LEGAL,
            semantic_prompt=question,
            executor_ref=R.ANSWER,
            executor_args={"box": R.PROMPT_SWITCH_OFFER, "cursor": 1},
            postcondition_ref=R.PC_ANSWER,
            verb="KEEP_CURRENT",
        )
        accept = Option(
            id="accept_switch",
            label="Switch Pokemon",
            description="Answer YES: choose on the party screen whom to send in; nobody attacks "
            "meanwhile.",
            legality=Legality.LEGAL,
            semantic_prompt=question,
            executor_ref=R.ANSWER,
            executor_args={"box": R.PROMPT_SWITCH_OFFER, "cursor": 0},
            postcondition_ref=R.PC_ANSWER,
            verb="ACCEPT_SWITCH",
        )
        return FrameDraft(
            options=(keep, accept),
            state_fingerprint=self._fp(
                ctx.scene.scene_id, view, text=view.block.message, op=view.block.script_op
            ),
            context=self._context(
                view,
                {"question": question, f"your_bench_against_{foe}": [line(m) for m in bench]},
            ),
        )

    def _faint(self, ctx: BuildContext, view: BattleView, phase: str) -> FrameDraft:
        question = _said(view) or "Use next Pokemon?"
        nxt = Option(
            id="send_out_next",
            label="Choose the next Pokemon",
            description="Answer YES: open the party screen to send out another Pokemon.",
            legality=Legality.LEGAL,
            semantic_prompt=question,
            effect_description="Opens the party screen; sending out is mandatory there.",
            executor_ref=R.ANSWER,
            executor_args={"box": R.PROMPT_USE_NEXT, "cursor": 0},
            postcondition_ref=R.PC_ANSWER,
            verb="SEND_OUT",
        )
        flee = Option(
            id="flee",
            label="Run away instead",
            description="Answer NO: try to flee from the wild battle; the attempt can fail.",
            legality=Legality.CONDITIONAL if view.kind == "wild" else Legality.UNAVAILABLE,
            semantic_prompt=question,
            effect_description="A flee attempt; if it fails the party screen opens anyway.",
            executor_ref=R.ANSWER if view.kind == "wild" else None,
            executor_args={"box": R.PROMPT_USE_NEXT, "cursor": 1},
            postcondition_ref=R.PC_ANSWER if view.kind == "wild" else None,
            verb=None,
        )
        return FrameDraft(
            options=(nxt, flee),
            state_fingerprint=self._fp(ctx.scene.scene_id, view, text=view.block.message),
            context=self._context(view, {"question": _said(view)}),
        )

    def _learn_move(self, ctx: BuildContext, view: BattleView, phase: str) -> FrameDraft:
        if phase == "forget_move":
            return self._forget_move(ctx, view)
        block = view.block
        party = ctx.snapshot.party
        member = (
            party[block.learn_move_party_id]
            if 0 <= block.learn_move_party_id < len(party)
            else None
        )
        new = self._move_fact(block, block.move_to_learn, member)
        name = new["name"]
        known = [
            self._move_fact(block, move.move_id, member)
            for move in (member.moves if member is not None else ())
            if move.move_id
        ]

        def answer(option_id: str, box: str, cursor: int, label: str, text: str, **kw: Any):
            return Option(
                id=option_id, label=label, description=text, legality=Legality.LEGAL,
                semantic_prompt=_said(view) or "Delete a move to make room for a new move?",
                executor_ref=R.ANSWER, executor_args={"box": box, "cursor": cursor},
                postcondition_ref=R.PC_ANSWER, facts={"new_move": new, "known_moves": known}, **kw,
            )

        if phase == "learn_move":
            box = R.PROMPT_LEARN_MOVE
            options = (
                answer("decline_move", box, 1, f"Do not learn {name}",
                       "Answer NO: all current moves stay; the game asks once more."),
                answer("learn_move", box, 0, f"Forget a move to learn {name}",
                       "Answer YES: choose the move to replace; none is lost before that.",
                       verb="REPLACE_MOVE"),
            )
        else:
            box = R.PROMPT_STOP_LEARNING
            options = (
                answer("stop_learning", box, 0, f"Give up {name}",
                       "Answer YES: it is not learned and all current moves stay."),
                answer("continue_learning", box, 1, f"Learn {name} after all",
                       "Answer NO: the game asks again which move to replace."),
            )
        return FrameDraft(
            options=options,
            state_fingerprint=self._fp(
                ctx.scene.scene_id, view, phase=phase, text=block.message, op=block.script_op
            ),
            context=self._context(
                view, {"question": _said(view), **_move_cards(member, new, known)}
            ),
        )

    @staticmethod
    def _move_fact(block: S.BattleBlock, move_id: int, member: Any) -> dict[str, Any]:
        info = block.lookups.moves.get(move_id)
        if info is None or not info.name:
            return {"move_id": move_id, "name": f"move {move_id}"}
        types = block.lookups.species_types.get(member.species if member is not None else 0, ())
        return {
            "move_id": move_id,
            "name": info.name,
            "type": TYPE_NAMES[info.type],
            "power": info.power,
            "accuracy": info.accuracy,
            "never_misses": not info.accuracy and bool(info.power),
            "pp": info.pp,
            # Gen 3 splits physical and special by type; a move without power is neither.
            "category": "status" if not info.power
            else "physical" if is_physical_type(info.type) else "special",
            "stab": bool(info.power) and info.type in types,
            "description": info.description,
        }

    def _forget_move(self, ctx: BuildContext, view: BattleView) -> FrameDraft:
        block = view.block
        party_id = block.learn_move_party_id
        member = ctx.snapshot.party[party_id] if party_id < len(ctx.snapshot.party) else None
        new_fact = self._move_fact(block, block.move_to_learn, member)
        options: list[Option] = [
            Option(
                id="give_up_move",
                label=f"Give up learning {new_fact['name']}",
                description="Press B without replacing a move; the stop-learning question follows.",
                legality=Legality.LEGAL,
                executor_ref=R.BACK,
                postcondition_ref=R.PC_LEFT,
                semantic_prompt="Which move should be forgotten?",
                facts={"new_move": new_fact, "escape": True},
            )
        ]
        if member is not None:
            for slot, known in enumerate(member.moves):
                if not known.move_id:
                    continue
                old_fact = self._move_fact(block, known.move_id, member)
                is_hm = known.move_id in HM_MOVE_IDS
                options.append(
                    Option(
                        id=f"forget_move:{slot}",
                        label=f"Forget {old_fact['name']} for {new_fact['name']}",
                        description=(
                            "HM moves cannot be forgotten."
                            if is_hm
                            else f"loses {lines.move_card(old_fact)}"
                        ),
                        legality=Legality.UNAVAILABLE if is_hm else Legality.LEGAL,
                        executor_ref=None if is_hm else R.FORGET_MOVE,
                        executor_args=(
                            {}
                            if is_hm
                            else {
                                "slot": slot,
                                "old_move": known.move_id,
                                "new_move": block.move_to_learn,
                                "party_id": party_id,
                            }
                        ),
                        postcondition_ref=None if is_hm else R.PC_MOVE_REPLACED,
                        risk=Risk.HIGH,
                        verb="REPLACE_MOVE",
                        semantic_prompt="Which move should be forgotten?",
                        effect_description=f"{new_fact['name']} takes its place",
                        irreversible=not is_hm,
                        facts={
                            "slot": slot,
                            "forgets": old_fact,
                            "learns": new_fact,
                            **({"unavailable_reason": "hm_move"} if is_hm else {}),
                        },
                    )
                )
        return FrameDraft(
            options=tuple(options),
            state_fingerprint=self._fp(
                ctx.scene.scene_id,
                view,
                phase="forget_move",
                party_id=party_id,
                new_move=block.move_to_learn,
            ),
            context=self._context(view, {
                "question": "Which move should be forgotten?",
                "move_to_learn": lines.move_card(new_fact),
            }),
        )

    def _choose_target(self, ctx: BuildContext, view: BattleView, phase: str) -> FrameDraft:
        return self._diag(
            ctx.scene.scene_id,
            "unknown:target_menu",
            Legality.UNKNOWN,
            "Target menu",
            "A target menu only exists in double battles, which are not supported.",
            {"reason": "target menu in a single battle"},
        )


UNSUPPORTED_SCENES = _UNSUPPORTED_SCENES = frozenset(
    {
        "battle.link",
    }
)

_HANDLERS = {
    "battle.action": BattleBuilder._action,
    "battle.moves_ui": BattleBuilder._moves_ui,
    "battle.party": BattleBuilder._party,
    "battle.forced_switch": BattleBuilder._forced_switch,
    "battle.item_target": BattleBuilder._item_target,
    "battle.bag": BattleBuilder._bag,
    "battle.message": BattleBuilder._message,
    "battle.ended": BattleBuilder._ended,
    "battle.level_up": BattleBuilder._level_up,
    "battle.switch_offer": BattleBuilder._switch_offer,
    "battle.faint": BattleBuilder._faint,
    "battle.learn_move": BattleBuilder._learn_move,
    "battle.choose_target": BattleBuilder._choose_target,
}
