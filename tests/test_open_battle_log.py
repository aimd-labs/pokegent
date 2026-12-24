"""Synthetic: the battle messages, HP and level changes a person sees reach the decider once."""

import threading
from types import SimpleNamespace as NS

import pytest

from pokegent.actions._exec.executor import drain_battle_log
from pokegent.games.gen3.firered.reader import battle_log as BL
from pokegent.games.gen3.firered.reader import battle_reader as BR
from pokegent.games.gen3.firered.rom.text import WESTERN_CHARMAP
from pokegent.server import ExternalDecider

BATTLE, VAR4 = 0x02022000, 0x02021D18
STATS = dict(attack=20, defense=20, sp_attack=20, sp_defense=20, speed=20)


def _encode(text):
    codes = {char: code for code, char in WESTERN_CHARMAP.items()} | {"|": 0xFB}
    return bytes([*(codes[char] for char in text), 0xFF])


class _Screen:
    """A game whose printers draw one of two buffers; ``|`` in a text waits for A (0xFB)."""

    def __init__(self, monkeypatch):
        self.buffers = {}
        monkeypatch.setattr(BR, "text_buffer_address", lambda _profile: VAR4)
        self.profile = NS(symbols={"gDisplayedStringBattle": NS(address=BATTLE)})

    def read_range(self, address, size):
        return self.buffers[address].ljust(size, b"\0")

    def show(self, log, text, hp=(20, 20), *, address=BATTLE, level=5, drawn=True, evolving=False,
             active=True, at=5, waits=False):
        self.buffers[address] = _encode(text)
        printers = (NS(current_char_ptr=address + at, waiting_for_button=waits),) if drawn else ()
        block = NS(active=active, valid=True, battlers=tuple(
            NS(side=side, personality=number, nickname=name, hp=now, max_hp=20, present=True)
            for number, (side, name, now) in enumerate(
                zip(("player", "opponent"), ("CHARMANDER", "SQUIRTLE"), hp, strict=True))))
        mon = NS(personality=9, nickname="CHARMANDER", level=level, max_hp=15 + level,
                 stats=NS(**{**STATS, "speed": 15 + level}))
        log.note(self, self.profile, NS(valid=True, text=NS(printers=printers)),
                 NS(usable=True, party=(mon,)), block, evolving=evolving)


@pytest.fixture
def screen(monkeypatch):
    return _Screen(monkeypatch)


def test_a_turn_is_told_once_with_hp_before_and_after(screen):
    log = BL.BattleLog()
    screen.show(log, "Go! CHARMANDER!")
    log.drain()
    for text, hp in (("CHARMANDER used SCRATCH!", (20, 20)), ("CHARMANDER used SCRATCH!", (20, 11)),
                     ("A critical hit!", (20, 11)), ("Foe SQUIRTLE used TACKLE!", (15, 11))):
        screen.show(log, text, hp)
    assert log.drain() == (
        "CHARMANDER used SCRATCH!", "A critical hit!", "Foe SQUIRTLE used TACKLE!",
        "HP: CHARMANDER 20 -> 15/20; foe SQUIRTLE 100% -> 55%",
    )
    assert log.drain() == ()


def test_the_same_message_in_two_turns_is_two_messages(screen):
    log = BL.BattleLog()
    for _ in range(2):
        screen.show(log, "Foe SQUIRTLE used TACKLE!")
        screen.show(log, "", drawn=False)
    assert log.drain() == ("Foe SQUIRTLE used TACKLE!",) * 2


def test_a_long_message_is_told_page_by_page_as_it_is_read(screen):
    """OAK talks for three pages out of one buffer; the screen shows one at a time."""
    log, text = BL.BattleLog(), "OAK: Hm!|Excellent!|Battle on!"
    screen.show(log, text, at=9, waits=True)  # the pointer is already behind the first wait
    assert log.drain() == ("OAK: Hm!",)
    screen.show(log, text, at=9, waits=True)
    assert log.drain() == ()
    screen.show(log, text, at=12)
    assert log.drain() == ("Excellent!",)
    screen.show(log, text, at=30)
    assert log.drain() == ("Battle on!",)


def test_the_page_on_the_screen_is_known_from_the_printer(screen):
    def shown(at, waits):
        ui = NS(valid=True, text=NS(printers=(
            NS(current_char_ptr=BATTLE + at, waiting_for_button=waits),)))
        found = BR.drawn_text(screen, screen.profile, ui)
        return found.pages[found.index]

    screen.buffers[BATTLE] = _encode("OAK: Hm!|Excellent!")
    assert shown(9, True) == "OAK: Hm!"
    assert shown(9, False) == "Excellent!"  # A was pressed: the next page is being drawn
    assert BR.drawn_text(screen, screen.profile, NS(valid=True, text=NS(printers=()))) is None


def test_a_buffer_nobody_draws_is_not_on_the_screen(screen):
    log = BL.BattleLog()
    screen.show(log, "left over from the last battle", drawn=False)
    screen.show(log, "a talk in the field", active=False)
    assert log.drain() == ()


def test_a_level_gain_names_the_pokemon_and_its_stats(screen):
    log = BL.BattleLog()
    screen.show(log, "CHARMANDER gained 70 EXP. Points!")
    log.drain()
    screen.show(log, "CHARMANDER grew to LV. 6!", level=6)
    assert log.drain()[-1] == "CHARMANDER Lv5 -> Lv6: HP +1, Speed +1"


def test_evolution_messages_are_collected_outside_a_battle(screen):
    log = BL.BattleLog()
    screen.show(log, "What? CHARMANDER is evolving!", address=VAR4, evolving=True, active=False)
    assert log.drain() == ("What? CHARMANDER is evolving!",)


def test_draining_without_a_battle_log_is_empty():
    assert drain_battle_log(NS(source=NS())) == () == drain_battle_log(NS())


def test_text_after_an_action_belongs_to_that_action():
    """The game goes on after the result was recorded, for example with the foe's half."""
    server = ExternalDecider.__new__(ExternalDecider)
    server._condition = threading.Condition()
    server._actions_since_decision = [{"option_id": "move:0", "dialog_text": ["You used IT!"]}]
    server.note_text(())
    server.note_text(("Foe used THAT!",))
    assert server._actions_since_decision[-1]["dialog_text"] == ["You used IT!", "Foe used THAT!"]
    server._actions_since_decision = []
    server.note_text(("Wild DODUO appeared!",))
    assert server._actions_since_decision[0]["dialog_text"] == ["Wild DODUO appeared!"]


def test_a_repeated_message_is_told_again_but_an_open_page_is_not():
    server = ExternalDecider.__new__(ExternalDecider)
    server._actions_since_decision = [
        {"option_id": "move:0", "dialog_text": ["You used IT!", "It missed!"]}]
    again = ["You used IT!", "It missed!"]
    assert server._new_pages(("It missed!", *again)) == again == server._new_pages(tuple(again))
