"""Safari Zone frame fingerprint (#1016): only decision-relevant facts may withdraw a choice.

The live run paused after 3 ``E_FINGERPRINT_CHANGED`` rejections of ``safari_ball`` because the
safari frame hashed the whole battle domain: the shown text and gBattleCommunication move while
the decision is waited on.  The frame now uses the same curated fingerprint as every other
battle frame.
"""

from types import SimpleNamespace as NS

from pokegent.actions.battle.adapter import CompleteBattleBuilder


def _battler(**fields):
    base = dict(
        battler=0,
        side="player",
        species=25,
        name="Pikachu",
        level=20,
        hp_percent=100,
        status=(),
        volatile=(),
        stat_stages={},
        types=("Electric",),
        hp=40,
        max_hp=40,
        ability=None,
        held_item=0,
        moves=(),
        stats={},
        personality=7,
        status1=0,
        status2=0,
        status3=0,
        item=0,
        disable=NS(disabled_move=0, taunt_timer=0, encore_timer=0),
        choiced_move=0,
    )
    base.update(fields)
    return NS(**base)


class _Block:
    def __init__(self, me, foe, **fields):
        self._battlers = {me.battler: me, foe.battler: foe}
        self.sides = None
        self.__dict__.update(fields)

    def battler_at(self, index):
        return self._battlers.get(index)


def _draft(**over):
    fields = dict(
        safari_balls=30,
        safari_bait_turns=0,
        safari_rock_turns=0,
        safari_catch_factor=0,
        safari_escape_factor=0,
        turn=2,
        turn_marker=9,
        message="",
        shown="",
        comm=(0, 0, 0, 0),
        kind="safari",
        type_flags=0,
        weather=(),
        next_opponent=None,
    )
    fields.update(over)
    me = _battler()
    foe = _battler(
        battler=1, side="opponent", species=111, name="Rhyhorn", level=26, types=("Ground",)
    )
    block = _Block(me, foe, **fields)
    party = (NS(slot=0, personality=7, hp=40, status=(), is_egg=False, fainted=False),)
    view = NS(
        kind="safari",
        is_trainer=False,
        weather=(),
        player=me,
        opponent=foe,
        party=party,
        bag={5: 30},
        bag_pocket={},
        block=block,
        tables=None,
        enemy_party_alive=None,
    )
    ctx = NS(scene=NS(scene_id="battle.safari", evidence={}))

    class _Domain:
        def __init__(self, block):
            self.block = block

        def model_dump(self, mode="json"):
            # The pre-fix frame hashed this whole dump, volatile block bytes included.
            return {"block": {key: value for key, value in vars(block).items()
                              if key != "_battlers"}}

    return CompleteBattleBuilder()._safari(ctx, view, _Domain(block))


def test_safari_frame_offers_the_four_throws():
    draft = _draft()
    assert [option.id for option in draft.options] == [
        "safari_ball",
        "safari_bait",
        "safari_rock",
        "safari_run",
    ]
    assert all(option.chooseable for option in draft.options)


def test_shown_text_and_battle_comm_do_not_withdraw_the_choice():
    base = _draft()
    # Text and gBattleCommunication keep moving while the decider is waited on.
    assert _draft(message="You threw a Safari Ball!").state_fingerprint == base.state_fingerprint
    assert _draft(shown="You threw bait!").state_fingerprint == base.state_fingerprint
    assert _draft(comm=(9, 4, 2, 1)).state_fingerprint == base.state_fingerprint


def test_decision_relevant_safari_facts_change_the_fingerprint():
    base = _draft()
    assert _draft(safari_balls=29).state_fingerprint != base.state_fingerprint
    assert _draft(safari_bait_turns=1).state_fingerprint != base.state_fingerprint
    assert _draft(safari_rock_turns=1).state_fingerprint != base.state_fingerprint
    assert _draft(safari_catch_factor=3).state_fingerprint != base.state_fingerprint
    assert _draft(turn_marker=10).state_fingerprint != base.state_fingerprint
