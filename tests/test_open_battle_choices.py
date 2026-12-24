"""Synthetic: battle questions carry the whole question and what a person compares before it."""

from types import SimpleNamespace as NS

import pytest

from pokegent.actions._exec.models import Tap
from pokegent.actions.battle import macros as BM
from pokegent.actions.battle import refs as R
from pokegent.actions.battle import state as S
from pokegent.actions.battle.builder import BattleBuilder, _pp_form
from pokegent.actions.battle.item_facts import _render
from pokegent.games.gen3.firered.rom.trainer import TrainerTable
from pokegent.games.gen3.moves.learn import replace_move
from pokegent.options.compact import flags
from pokegent.options.models import (
    DecisionFrame,
    Legality,
    Option,
    criterion_text,
    to_system_one_payload,
)
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult

GRASS, NORMAL = 12, 0


def _strike(name, damage, hits):
    return {"name": name, "type": "Normal", "priority": 0, "accuracy": [100, 100],
            "damage_pct": damage, "hits_to_ko": hits, "effectiveness": 1.0}


class _Provider:
    """What the mechanics say about each party slot against the next opponent."""

    tables = None
    rated = {
        0: ([_strike("Slam", [5, 9], [12, 20])], [_strike("Horn Drill", [40, 60], [2, 3])]),
        1: ([_strike("Tackle", [10, 20], [5, 10])], [_strike("Horn Drill", [30, 40], [3, 4])]),
        2: ([_strike("Absorb", [90, 120], [1, 2])], [_strike("Horn Drill", [10, 12], [9, 10])]),
    }

    def switch_facts(self, _view, slot):
        mine, theirs = self.rated[slot]
        return {"level": 20 + slot, "hp": 30, "max_hp": 30, "strikes": mine, "takes": theirs,
                "order": "first"}

    def opponent_battler(self, _view):
        return NS(name="RHYHORN", species=111, level=42, types=(4, 5))


def _mon(slot, name, **more):
    return NS(**{"slot": slot, "name": name, "active": slot == 0, "fainted": False,
                 "is_egg": False, "hp": 30, "max_hp": 30, "hp_percent": 100, "status": (),
                 "stat_stages": {}, "volatile": (), "types": (), "level": 20 + slot,
                 "species": slot + 1, **more})


def _view(message, **block):
    party = tuple(_mon(slot, name) for slot, name in enumerate(("PIKACHU", "MEOWTH", "ODDISH")))
    fallen = _mon(0, "ONIX", hp=0, hp_percent=0)
    return NS(
        kind="trainer", is_trainer=True, party=party, player=party[0], opponent=fallen,
        weather=(), enemy_party_alive=1, tables=None,
        block=NS(**{"message": message, "script_op": 1, "turn": 3, "sides": {}, "battlers": (),
                    "next_opponent": S.NextOpponent(species=111, level=42, hp=90, max_hp=90),
                    **block}),
    )


def _builder(monkeypatch):
    builder = BattleBuilder(facts=_Provider())
    monkeypatch.setattr(builder, "_fp", lambda *a, **k: "fp")
    return builder


def _payload(draft):
    """The text for the decider; building it fails when it names something internal."""
    frame = DecisionFrame.from_options(
        draft.options, decision_id="synthetic-42", run_id="synthetic-run", snapshot_seq=42,
        scene_id="battle.learn_move", scene_confidence=1, state_fingerprint="sha256:" + "0" * 64,
        context=draft.context)
    return str(to_system_one_payload(frame))


def _ctx(**snapshot):
    return BuildContext(snapshot=NS(**snapshot), scene=NS(scene_id="battle.switch_offer"))


def test_the_switch_offer_rates_every_bench_pokemon_against_the_next_opponent(monkeypatch):
    view = _view("GAMER STAN is\nabout to use RHYHORN.\nWill PLAYER change\nPOKeMON?")
    draft = _builder(monkeypatch)._switch_offer(_ctx(), view, "")
    assert draft.context["question"] == (
        "GAMER STAN is about to use RHYHORN. Will PLAYER change POKeMON?")
    bench = draft.context["your_bench_against_RHYHORN"]
    assert [line.split(":")[0] for line in bench] == ["ODDISH", "MEOWTH"]  # the best one first
    keep, accept = draft.options
    assert "PIKACHU" in keep.description and "Horn Drill 40-60%" in keep.description
    assert "ONIX" not in keep.description + "".join(bench)
    assert accept.chooseable and _payload(draft)


MOVES = {
    71: S.MoveInfo(move_id=71, name="Absorb", type=GRASS, power=20, accuracy=100, pp=20),
    78: S.MoveInfo(move_id=78, name="Stun Spore", type=GRASS, accuracy=75, pp=30,
                   description="A move that may paralyze the foe."),
    15: S.MoveInfo(move_id=15, name="Cut", type=NORMAL, power=50, accuracy=95, pp=30),
}


@pytest.mark.parametrize("phase", ["learn_move", "forget_move"])
def test_learning_a_move_compares_the_new_and_the_known_moves(monkeypatch, phase):
    view = _view(
        "Delete a move to make\nroom for STUN SPORE?", next_opponent=None, move_to_learn=78,
        learn_move_party_id=0,
        lookups=S.BattleLookups(moves=MOVES, species_types={43: (GRASS, 3)}),
    )
    member = NS(species=43, nickname="ODDISH", level=17,
                moves=(NS(move_id=71, pp=3), NS(move_id=15, pp=30)))
    draft = _builder(monkeypatch)._learn_move(_ctx(party=(member,)), view, phase)
    said = _payload(draft)
    assert "Stun Spore (grass, status, accuracy 75, PP 30): A move that may paralyze" in said
    assert "Absorb (grass, special, power 20, accuracy 100, PP 20, STAB)" in said
    assert "move 78" not in said
    if phase == "learn_move":
        assert draft.context["question"] == "Delete a move to make room for STUN SPORE?"
    else:
        forget = {option.id: option for option in draft.options}
        assert forget["forget_move:0"].irreversible
        assert not forget["forget_move:1"].chooseable  # Cut is an HM move


def test_items_say_what_is_left_once_and_nothing_obvious():
    assert _render({"item_id": 13, "hp_restored": 20, "target_hp": 5, "hp_after": 25,
                    "target_max_hp": 40, "quantity": 3}) == ["HP 5 -> 25/40", "3 left"]
    assert _render({"quantity": 3, "price": 200}) == []


def _ui(callback, cursor=0):
    return NS(valid=True, main=NS(callback2=NS(name=callback, ptr=hash(callback)), held_keys=0),
              menu=NS(summary_cursor=cursor))


SUMMARY = "obs_cb2_pokemon_summary_screen"


class _Summary:
    """The move list of the summary screen: presses are lost while it still opens."""

    def __init__(self, slot=0, opening=3):
        self.opening, self.cursor, self.taps, self.open = opening, 0, [], True
        self.args = {"slot": slot, "party_id": 0, "old_move": 1 + slot, "new_move": 9}
        self.moves = [1, 2, 3, 4]

    @property
    def snapshot(self):
        party = (NS(moves=tuple(NS(move_id=move) for move in self.moves)),)
        return NS(usable=True, party=party, battle=None,
                  ui=_ui(SUMMARY if self.open else "CB2_BattleMain", self.cursor))

    @property
    def scene(self):
        return SceneResult(scene_id="battle.learn_move" if self.open else "battle.message",
                           confidence=1)

    def step(self, step):
        if not isinstance(step, Tap):
            return
        self.taps.append(step.buttons)
        if self.opening:
            self.opening -= 1
        elif step.buttons in ("up", "down"):
            self.cursor += 1 if step.buttons == "down" else -1
        else:
            if step.buttons == "a":
                self.moves[self.cursor] = 9
            self.open = False

    def run(self, macro):
        try:
            step = next(macro)
            for _ in range(500):
                self.step(step)
                step = macro.send(self)
        except StopIteration:
            return
        raise AssertionError("the macro does not end")


@pytest.mark.parametrize("slot", [0, 2, 3])
def test_replacing_a_move_follows_the_cursor_and_does_not_wait_blindly(slot):
    screen = _Summary(slot)
    screen.run(replace_move(screen))
    assert screen.moves[slot] == 9 and screen.moves.count(9) == 1
    assert len(screen.taps) == 3 + slot + 1


def test_replacing_a_move_without_a_readable_cursor_presses_nothing():
    screen = _Summary(2)
    screen.cursor = None
    with pytest.raises(RuntimeError, match="not readable"):
        screen.run(replace_move(screen))
    assert screen.taps == []


def test_giving_up_a_move_presses_b_until_the_move_list_is_really_left(monkeypatch):
    """One action, one result: a B during the opening is lost and must not count as done."""
    screen = _Summary()
    monkeypatch.setattr(BM, "_obs0", lambda ctx: screen)
    monkeypatch.setattr(BM, "press", lambda obs, button, wait: (yield Tap(button, 4, wait)))
    screen.run(BM.back(screen))
    assert screen.taps == ["b"] * 4 and not screen.open and screen.args["_done"]


def test_a_missing_power_point_is_shown_not_hidden():
    from test_battle_move_option_facts import _options

    option = _options((0, 10, 10, 10))["move:0"]
    assert "PP 0/16" in criterion_text(option) and "no pp" in criterion_text(option)


@pytest.mark.parametrize("all_moves,ids", [
    (False, ["item:35:0:1", "item:35:0:3"]),  # "Restore which move?": one choice per move
    (True, ["item:35:0"]),
])
def test_pp_items_are_offered_for_the_moves_that_lack_pp(monkeypatch, all_moves, ids):
    party = (_mon(0, "ODDISH", pp_missing=((1, 71, 3, 20), (3, 78, 15, 30))),
             _mon(1, "MEOWTH", pp_missing=()))
    effect = S.ItemEffectInfo(heal_pp=True, heal_pp_all_moves=all_moves)
    items = {35: S.ItemInfo(item_id=35, role="pp_restore", effect=effect)}
    moves = {71: S.MoveInfo(move_id=71, name="ABSORB"), 78: S.MoveInfo(move_id=78, name="SPORE")}
    view = NS(party=party, player=party[0], bag={35: 1}, bag_pocket={35: "items"}, tables=None,
              mon=lambda slot: party[slot], block=NS(lookups=NS(items=items, moves=moves)))
    builder = _builder(monkeypatch)
    monkeypatch.setattr(builder, "_provider",
                        lambda *a: {"name": "Ether", "restores_pp": 10}, raising=False)
    options = {o.id: o for o in builder._item_options(view)}
    assert [i for i in options if options[i].executor_ref] == ids
    assert options["item:35:1"].facts["unavailable_reason"] == "full_pp"
    if not all_moves:
        first = options["item:35:0:1"]
        assert (first.label, first.description) == ("Use Ether on ODDISH's ABSORB", "PP 3 -> 13/20")
        assert first.executor_args["move_slot"] == 1


def _bag_view(bag, roles, party, **pockets):
    """A battle with ``bag``; every item is a key item unless ``pockets`` says otherwise."""
    names = {number: pocket for pocket, numbers in pockets.items() for number in numbers}
    items = {
        number: S.ItemInfo(item_id=number, role=role, effect=S.ItemEffectInfo(**effect))
        for number, (role, effect) in roles.items()
    }
    moves = {71: S.MoveInfo(move_id=71, name="ABSORB"), 78: S.MoveInfo(move_id=78, name="SPORE")}
    return NS(party=party, player=party[0], opponent=_mon(0, "DODUO"), bag=bag, tables=None,
              bag_pocket={number: names.get(number, "key_items") for number in bag},
              mon=lambda slot: next((m for m in party if m.slot == slot), None),
              is_trainer=False, block=NS(lookups=NS(items=items, moves=moves)))


def _items(monkeypatch, view):
    builder = _builder(monkeypatch)
    monkeypatch.setattr(builder, "_provider", lambda *a: {"name": "X"}, raising=False)
    return {option.id: option for option in builder._item_options(view)}


def test_the_poke_flute_can_be_played_whoever_sleeps(monkeypatch):
    view = _bag_view({350: 1}, {350: ("poke_flute", {})}, (_mon(0, "PIKACHU"),))
    assert _items(monkeypatch, view)["item:350:-1"].chooseable


BERRY, POUCH = 139, 365


@pytest.mark.parametrize("pouch", [True, False])
def test_berries_are_used_out_of_the_berry_pouch(monkeypatch, pouch):
    party = (_mon(0, "PIKACHU", hp=5), _mon(1, "MEOWTH"))
    view = _bag_view(
        {BERRY: 2, **({POUCH: 1} if pouch else {})},
        {BERRY: ("medicine", {"heals_hp": True}), POUCH: ("berry_pouch", {})},
        party, berries=(BERRY,))
    options = _items(monkeypatch, view)
    offered = {key: option for key, option in options.items() if option.chooseable}
    assert set(offered) == ({f"item:{BERRY}:0"} if pouch else set())
    if pouch:  # the pouch lies among the key items
        assert offered[f"item:{BERRY}:0"].executor_args == {
            "item_id": BERRY, "target_slot": 0, "pocket": 1, "pouch": POUCH}


def test_the_way_to_a_berry_opens_the_pouch_and_the_berrys_own_menu(monkeypatch):
    """KEY ITEMS, the pouch, OPEN, the row of the berry, A: USE is under the cursor."""
    ctx = NS(args={}, snapshot=NS(bag=(NS(pocket="berries", items=(
        NS(item_id=133), NS(item_id=BERRY))),)), abort_reason=None)
    seen = []

    def pick(_ctx, obs, item, pocket):
        seen.append(("bag", item, pocket))
        return obs
        yield

    def open_context(_ctx, obs, index, rows, phase, last):
        seen.append((index, rows, phase, last))
        return obs
        yield

    monkeypatch.setattr(BM, "_pick_bag_item", pick)
    monkeypatch.setattr(BM, "_open_context", open_context)
    monkeypatch.setattr(BM, "press", lambda obs, button, wait: (yield Tap(button, 4, wait)))
    monkeypatch.setattr(BM, "phase_of", lambda obs: "pouch_list")
    walk = BM._pick_berry(ctx, object(), BERRY, POUCH)
    assert next(walk).buttons == "a"  # OPEN
    with pytest.raises(StopIteration):
        walk.send(object())
    assert seen == [("bag", POUCH, 1), (1, 2, "pouch_context", 2)]


def test_items_for_moves_with_plenty_of_pp_are_a_form_not_a_list(monkeypatch):
    party = (_mon(0, "ODDISH", pp_missing=((1, 71, 3, 20), (3, 78, 15, 30))),)
    view = _bag_view({35: 1}, {35: ("pp_restore", {"heal_pp": True})}, party, items=(35,))
    options = _items(monkeypatch, view)
    assert options["item:35:0:1"].facts["move_pp"] == (3, 20)
    form = _pp_form({"item:35:0:3": options["item:35:0:3"]})
    assert "X = 35" in form.help
    assert form.make("35:0:3") is options["item:35:0:3"]
    assert isinstance(form.make("35:0:2"), str)


def test_only_choices_that_leave_you_in_name_the_critical_hit():
    def option(key, **facts):
        return Option(id=key, label=key, description="d.", legality=Legality.LEGAL,
                      executor_ref="battle.use_move", facts=facts)

    foe_move = {"max_damage": 20, "crit_damage": 40}
    view = NS(player=NS(hp=30), mon=lambda slot: NS(active=slot == 0) if slot >= 0 else None)
    builder = BattleBuilder(facts=NS(foe_strikes=lambda _view: [foe_move]))
    options = [
        option("move:0"), option("move:1", ko_chance_pct=100, order="first"),
        option("move:2", ko_chance_pct=100, order="second"), option("switch:1", target_slot=1),
        option("item:13:0", target_slot=0, hp_after=50), option("item:14:0", target_slot=0),
        option("ball:4"), option("escape"),
    ]
    risky = [o.id for o in builder._with_crit_risk(view, options) if "critical" in o.description]
    assert risky == ["move:0", "move:2", "item:14:0", "ball:4"]
    view.player.hp = 60
    assert builder._with_crit_risk(view, options) == options


def test_a_stated_chance_is_not_called_uncertain_as_well():
    option = Option(id="escape", label="Run away", description="chance 60%",
                    legality=Legality.CONDITIONAL, executor_ref=R.ESCAPE,
                    facts={"escape_chance_pct": [60, 60]})
    assert "uncertain" not in flags(option)
    assert "uncertain" in flags(option.model_copy(update={"facts": {}}))


def test_the_rival_has_no_name_of_his_own():
    record = bytearray(40)
    record[4:7] = b"\xCE\xBF\xFF"  # the name in the ROM, which the game never shows
    classes = b"\xCC\xFF".ljust(13, b"\xFF") * 100
    for trainer_class, name in ((81, ""), (90, ""), (3, "TE")):
        record[1] = trainer_class
        assert TrainerTable.metadata_from_record(1, bytes(record), classes)[2] == name
