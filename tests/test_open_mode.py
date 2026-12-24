"""The open mode (``field.open``): the agent can do what a person with the pad can do.

A synthetic menu runs through the real perception, executor and runner. No ROM, no save.
"""

from types import SimpleNamespace

import pytest
from test_field_start_menu_entry import START_MENU, _snap, _ui

from pokegent.actions import Registries, keys
from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus, ExecutionKind, Tap
from pokegent.actions._exec.registry import ExecutorSpec, VerifierSpec
from pokegent.actions.field import open as open_field
from pokegent.agent.model import ChatModel
from pokegent.agent.player import parse_answer
from pokegent.events import EventType, MemoryEventLog
from pokegent.games.gen3.firered.reader.menu_decoders import decode_start_menu
from pokegent.games.gen3.firered.reader.schemas import FlagSet, Health, StateSnapshot
from pokegent.games.gen3.firered.reader.screen_text import (
    CONFIRM_TASK,
    FORGET_TASK,
    PARTY_YES_NO_TASKS,
    visible_menu,
)
from pokegent.games.gen3.firered.reader.ui_schemas import UiEvidence
from pokegent.games.gen3.firered.rom import constants as C
from pokegent.loop import Runner, RunnerConfig, RunStatus
from pokegent.options.models import (
    ChoiceResult,
    Legality,
    Option,
    RejectedChoiceLimit,
    Risk,
    fingerprint,
    to_system_one_payload,
)
from pokegent.options.registry import FrameDraft
from pokegent.pipeline import Perceiver
from pokegent.state.scenes import FunctionDetector, PriorityClass, SceneResult

ROWS = ["BAG", "SAVE", "OPTIONS", "?", "EXIT"]
MENU = {"left": 0, "top": 0, "cursor_pos": 0, "min_cursor_pos": 0, "max_cursor_pos": 4,
        "window_id": 1, "font_id": 2, "option_width": 0, "option_height": 15, "columns": 0,
        "rows": 0, "window_in_use": True, "consistent": True}  # fmt: skip
CLOSED_BOX = {"window_id": 1, "window_in_use": True, "task_active": False, "input_ready": None,
              "field_prompt_open": False}  # fmt: skip


def _evidence(*, box=CLOSED_BOX, menu=MENU, in_battle=False, message=False):
    base = _ui().model_dump(mode="json")
    base["menu"] |= {"yes_no": box, "menu": menu}
    base["main"]["in_battle"] = in_battle
    base["text"]["field_message_task"] = message
    return UiEvidence.model_validate(base)


class Console:
    """A five-row menu that answers the buttons, as actor and as snapshot source."""

    def __init__(self, scene="menu.options", *, ui=None, stuck=False):
        self.scene, self.ui, self.stuck = scene, ui or _evidence(), stuck
        self.cursor = self.frame = self.seq = 0
        self.pressed, self.chosen = [], []
        self.busy, self.dark_until, self.drawn_at = False, 0, 0

    def read_snapshot(self):
        self.seq += 1
        return StateSnapshot.create(
            rom_profile="synthetic", snapshot_seq=self.seq, emulator_frame=self.frame,
            health=Health(valid=True), player=_snap().player, flags=FlagSet(),
            vars=_snap().vars,
        ).with_ui(self.ui)

    def advance_frames(self, frames):
        self.frame += frames
        return frames

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        button = buttons if isinstance(buttons, str) else buttons[0]
        self.pressed.append(button)
        self.frame += hold_frames + wait_frames
        if button == "A":
            self.chosen.append(ROWS[self.cursor])
        elif not self.stuck:
            self.cursor = (self.cursor + {"DOWN": 1, "UP": -1}.get(button, 0)) % len(ROWS)
        return hold_frames

    def release_all(self):
        pass

    def read_menu(self, _snapshot):
        return {"rows": ROWS, "cursor": self.cursor}

    def picture(self):
        """Blank while the screen loads, then drawn row by row until ``drawn_at``."""
        if self.frame < self.dark_until:
            return None
        return bytes([min(self.frame, self.drawn_at) % 251])


def _parts(console, *options):
    registries = Registries.new()
    registries.detectors.register(FunctionDetector(
        "synthetic", PriorityClass.MENU,
        lambda _s: SceneResult(scene_id=console.scene, confidence=1, detector="synthetic",
                               busy=console.busy)))
    if options:
        registries.builders.register_scenes((console.scene,), SimpleNamespace(
            build=lambda _ctx: FrameDraft(
                options=options, state_fingerprint=fingerprint(console.scene))))
    pad = keys.register(registries, console.read_menu,
                        picture=lambda: console.picture())
    perceiver = Perceiver(console, registries.detectors, registries.builders, keys=pad)
    return perceiver, Executor(console, registries.executors, registries.verifiers, perceiver)


def _option(key, **fields):
    return Option(id=key, label=key.upper(), legality=Legality.LEGAL, executor_ref="keys.wait",
                  **fields)


def _ids(perceiver):
    return [option.id for option in perceiver.perceive("d-1").frame.options]


# -- what is offered -----------------------------------------------------------------------------


def test_a_screen_without_any_typed_option_offers_its_rows_and_the_buttons():
    perceiver, _ = _parts(Console())
    ids = _ids(perceiver)
    assert ids[:4] == ["pick:0", "pick:1", "pick:2", "pick:4"]  # row 3 is unreadable
    assert {"key:a", "key:b", "key:start", "key:wait"} <= set(ids)
    assert perceiver.perceive("d-1").frame.context["menu_rows"]["rows"][1] == "SAVE"


def test_a_row_a_typed_option_stands_for_is_not_offered_twice():
    perceiver, _ = _parts(Console(), _option("bag"), _option("exit"))
    ids = _ids(perceiver)
    assert ids[:2] == ["bag", "exit"]
    assert "pick:0" not in ids and "pick:4" not in ids and "pick:1" in ids


@pytest.mark.parametrize("way_out, hidden", [("cancel", True), ("party:cancel", True),
                                             ("quit", True), ("bag", False)])
def test_the_row_that_closes_a_list_is_offered_once(way_out, hidden):
    typed = SimpleNamespace(options=[SimpleNamespace(id=way_out, label="Close the list")])
    picks = keys.pick_options({"rows": ["POTION", "CANCEL"], "cursor": 0}, typed)
    assert [pick.facts["row"] for pick in picks] == ["POTION"] + ["CANCEL"] * (not hidden)


@pytest.mark.parametrize("typed, row, same", [
    ("close the open menu", "OPEN", False), ("buy super potion", "POTION", False),
    ("pokedex", "POK\N{LATIN SMALL LETTER E WITH ACUTE}DEX", True),
    ("buy potion", "POTION  $300", True),
])
def test_when_a_typed_option_stands_for_a_row(typed, row, same):
    assert keys._stands_for(typed, row) is same


def test_plain_text_stays_a_single_option():
    perceiver, _ = _parts(Console("dialog.advance"), _option("advance", facts={"inputs": 0}))
    assert _ids(perceiver) == ["advance"]


def test_a_single_way_out_is_not_mistaken_for_plain_text():
    perceiver, _ = _parts(Console(), _option("cancel", facts={"escape": True}))
    assert "pick:1" in _ids(perceiver) and "key:a" in _ids(perceiver)


OPEN_BOX = {**CLOSED_BOX, "task_active": True, "field_prompt_open": True}
TWO_ROWS = {**MENU, "max_cursor_pos": 1}


@pytest.mark.parametrize("ui", [
    _evidence(box=OPEN_BOX, menu=TWO_ROWS),
    _evidence(box={**CLOSED_BOX, "task_active": None}),  # unknown is not proof
    _evidence(menu=TWO_ROWS, message=True),  # a box of another owner
    _evidence(box=None),
    _evidence(in_battle=True),
], ids=["open", "task-unknown", "other-owner", "unreadable", "battle"])  # fmt: skip
def test_no_blind_yes_while_a_question_may_be_open(ui):
    perceiver, _ = _parts(Console(ui=ui))
    ids = _ids(perceiver)
    assert "key:a" not in ids and "key:b" in ids
    assert not [key for key in ids if key.startswith("pick:")]
    assert "withheld" in perceiver.perceive("d-1").frame.context["keys"]


def test_no_blind_yes_next_to_an_irreversible_option():
    final = _option("yes", irreversible=True, risk=Risk.HIGH, semantic_prompt="Release it?",
                    effect_description="It is gone.")
    perceiver, _ = _parts(Console(), final, _option("no"))
    ids = _ids(perceiver)
    assert "yes" in ids and "key:a" not in ids and "pick:0" not in ids


def test_an_animation_does_not_make_a_button_stale():
    console = Console()
    perceiver, _ = _parts(console)
    before = perceiver.perceive("d-1").frame.state_fingerprint
    main = console.ui.main.model_copy(update={"state": 77})
    console.ui = console.ui.model_copy(update={"main": main})
    assert perceiver.perceive("d-2").frame.state_fingerprint == before
    console.ui = _evidence(box=OPEN_BOX, menu=TWO_ROWS)  # a question opened
    assert perceiver.perceive("d-3").frame.state_fingerprint != before


# -- what is pressed -----------------------------------------------------------------------------


def _act(console, option_id):
    perceiver, executor = _parts(console)
    return executor.execute(perceiver.perceive("d-1").frame, option_id)


def test_pick_walks_the_cursor_and_confirms_the_proven_row():
    console = Console()
    result = _act(console, "pick:2")
    assert result.status is ActionStatus.APPLIED
    assert console.pressed == ["DOWN", "DOWN", "A"] and console.chosen == ["OPTIONS"]


def test_pick_presses_nothing_else_when_the_cursor_does_not_move():
    console = Console(stuck=True)
    result = _act(console, "pick:2")
    assert result.status is not ActionStatus.APPLIED
    assert console.chosen == [] and "cursor does not move" in result.reason


def test_pick_reads_the_message_in_front_of_the_list_first():
    console = Console(stuck=True)
    tap = console.tap

    def read_on(buttons, *args, **kwargs):
        tap(buttons, *args, **kwargs)
        console.stuck = "B" not in console.pressed
    console.tap = read_on
    result = _act(console, "pick:2")
    assert result.status is ActionStatus.APPLIED and console.chosen == ["OPTIONS"]
    assert console.pressed.count("B") == 1


def test_pick_finds_the_row_again_when_the_list_scrolls():
    console = Console()
    items = ["POTION  x3", "ANTIDOTE  x1", "REPEL  x2", "ROPE  x1", "CANCEL"]
    # A window of three rows whose cursor stays in the middle while the list moves.
    def visible(_snapshot):
        top = max(0, min(console.cursor - 1, 2))
        return {"rows": items[top:top + 3], "cursor": console.cursor - top}
    console.read_menu = visible
    result = _act(console, "pick:2")
    assert result.status is ActionStatus.APPLIED
    assert console.pressed == ["DOWN", "DOWN", "A"] and console.cursor == 2


class Picture:
    def __init__(self, rows, row):
        self.rows, self.row = rows, row
        self.lines = [cell for line in rows for cell in line]

    def menu(self):
        return self if self.rows else None


def test_the_menu_under_the_visible_cursor_wins_over_what_ram_still_holds():
    known = {"rows": ["TEACHY TV", "TM CASE", "CANCEL"], "cursor": 0, "above": 0, "below": 2}
    on_top = Picture((("USE",), ("REGISTER",), ("CANCEL",)), 0)
    assert visible_menu(known, on_top) == {"rows": ["USE", "REGISTER", "CANCEL"], "cursor": 0}
    assert visible_menu(known, Picture((("TEACHY TV", "x1"), ("TM CASE",)), 0)) is known
    assert visible_menu(known, None) is known  # no picture to compare with
    assert visible_menu(known, Picture((), 0)) is None  # RAM holds it, nobody sees it
    covered = Picture((("A\N{REPLACEMENT CHARACTER}",), ("NO",)), 1)
    assert visible_menu(None, covered)["rows"] == ["?", "NO"]


def test_a_key_gives_the_game_time_to_answer():
    console = Console()
    assert _act(console, "key:down").status is ActionStatus.APPLIED
    assert console.pressed == ["DOWN"] and console.frame >= keys.ANSWER_FRAMES


def _wait(console, *options):
    perceiver, _ = _parts(console, *options)
    perceiver.settle = console.advance_frames
    return perceiver.wait_for_picture(perceiver.perceive("d-1").frame)


def test_the_agent_is_asked_when_the_screen_is_drawn():
    console = Console()
    console.dark_until, console.drawn_at = 90, 110
    assert _wait(console) and 110 <= console.frame <= 180


def test_waiting_for_the_picture_is_short_and_ends():
    console = Console()
    assert not _wait(console) and console.frame == keys.MOMENT  # nothing moves: ask at once
    console.drawn_at = 10_000  # an animation never stands still
    assert _wait(console) and console.frame < 200


@pytest.mark.parametrize("scene, option", [
    ("field.free", _option("walk")), ("battle.action", _option("move")),
    ("dialog.advance", _option("advance", facts={"inputs": 0})),
])
def test_no_time_is_lost_where_the_picture_is_not_shown_to_the_agent(scene, option):
    console = Console(scene)
    console.drawn_at = 10_000
    assert not _wait(console, option) and console.frame == 0


# -- no progress ---------------------------------------------------------------------------------


@pytest.mark.parametrize("stops", [True, False])
def test_looking_around_never_ends_an_open_run(stops):
    console = Console()
    console.stuck = True  # nothing the agent does changes anything
    perceiver, executor = _parts(console)
    notes, events = [], MemoryEventLog("synthetic")

    def decide(frame):
        notes.append(frame.context.get("without_progress"))
        return ChoiceResult(option_id="key:down")

    status = Runner(
        decider=SimpleNamespace(decide=decide), executor=executor, perceiver=perceiver,
        events=events,
        config=RunnerConfig(max_steps=12, no_progress_limit=3, hand_over=not stops),
    ).run().status
    if stops:
        assert status is RunStatus.ESCALATED and len(notes) == 3
        return
    assert len(notes) == 12 and status is RunStatus.MAX_STEPS
    assert any("try something else" in note for note in notes if note)
    assert notes[4] is None  # told once, then the slate is clean
    assert [e for e in events.events if e.type == EventType.PROGRESS_STUCK.value]


def test_reading_through_menus_is_not_a_standstill():
    console = Console()
    perceiver, executor = _parts(console)
    perceiver.keys.read_text = lambda: [f"page {console.frame}"]
    notes = []

    def decide(frame):
        notes.append(frame.context.get("without_progress"))
        return ChoiceResult(option_id="key:b")

    Runner(decider=SimpleNamespace(decide=decide), executor=executor, perceiver=perceiver,
           events=MemoryEventLog("synthetic"),
           config=RunnerConfig(max_steps=12, no_progress_limit=3, hand_over=True)).run()
    assert len(notes) == 12 and not any(notes)


class Broken:
    """A builder with a defect."""

    def build(self, ctx):
        raise KeyError("synthetic defect")


def _play(perceiver, executor, choose, steps):
    frames = []

    def decide(frame):
        frames.append(frame)
        return ChoiceResult(option_id=choose)

    result = Runner(
        decider=SimpleNamespace(decide=decide), executor=executor, perceiver=perceiver,
        events=MemoryEventLog("synthetic"), config=RunnerConfig(max_steps=steps, hand_over=True),
    ).run()
    return result.status, frames


def test_a_defect_in_a_builder_costs_its_options_and_not_the_game():
    console = Console()
    perceiver, executor = _parts(console)
    perceiver.builders.register_scenes((console.scene,), Broken())
    status, frames = _play(perceiver, executor, "key:down", 3)
    assert status is RunStatus.MAX_STEPS and len(frames) == 3
    assert "synthetic defect" in frames[0].context["trouble"]


def test_a_scene_that_plays_by_itself_is_waited_out():
    console = Console()
    console.busy = True
    perceiver, executor = _parts(console)
    # The old man's catching lesson: about a minute in which no button does anything.
    console.advance_frames = lambda frames: (
        setattr(console, "frame", console.frame + frames),
        setattr(console, "busy", console.frame < 4000), frames)[-1]
    _status, frames = _play(perceiver, executor, "key:b", 60)
    assert "trouble" not in frames[0].context and console.frame >= 4000


def test_a_screen_that_stays_busy_is_handed_to_the_agent():
    console = Console()
    console.busy = True
    perceiver, executor = _parts(console)
    status, frames = _play(perceiver, executor, "key:b", 200)
    assert status is RunStatus.MAX_STEPS and frames
    assert "busy_stuck" in frames[0].context["trouble"]
    assert console.pressed and "key:wait" in frames[0].chooseable_ids()
    assert len(frames) > 10  # each button gets a short wait, not the long first one again


def test_a_row_of_a_busy_screen_can_be_chosen_like_any_key():
    console = Console()
    console.busy = True
    _status, frames = _play(*_parts(console), "pick:2", 130)
    assert "pick:2" in frames[0].chooseable_ids() and console.chosen[0] == "OPTIONS"


def test_repeated_mistakes_do_not_end_the_game():
    perceiver, executor = _parts(Console())
    asked = []

    def decide(frame):
        asked.append(frame)
        raise RejectedChoiceLimit("move:0", 3)

    runner = Runner(
        decider=SimpleNamespace(decide=decide), executor=executor, perceiver=perceiver,
        events=MemoryEventLog("synthetic"), config=RunnerConfig(max_steps=4, hand_over=True))
    assert runner.run().status is RunStatus.MAX_STEPS and len(asked) == 4


# -- reading -------------------------------------------------------------------------------------


@pytest.mark.parametrize(("flags", "count", "first"), [
    ((), 5, "start:bag"),
    ((C.FLAG_SYS_POKEMON_GET,), 6, "start:pokemon"),
    ((C.FLAG_SYS_POKEMON_GET, C.FLAG_SYS_POKEDEX_GET), 7, "start:pokedex"),
])
def test_the_start_menu_is_read_at_every_stage_of_the_game(flags, count, first):
    ui = _ui(start={**START_MENU, "num_items": count}, menu_type="start_menu")
    snapshot = _snap(members=0, ui=ui).model_copy(update={"flags": FlagSet(set_ids=flags)})
    model = decode_start_menu(snapshot)
    assert model is not None and model.entries[0].stable_key == first
    assert len(model.entries) == count


def test_the_map_view_shows_the_player_and_people():
    view = open_field.map_view(_snap().map)
    rows = view["rows"]
    player = _snap().map.player
    assert rows[player.avatar_y - view["top"]][player.avatar_x - view["left"]] == "@"
    assert len({len(row) for row in rows}) == 1


# -- the model side ------------------------------------------------------------------------------


def test_an_unlisted_tile_counts_only_where_walking_anywhere_is_offered():
    text = '{"option": "tile:12:7", "why": "look there"}'
    assert parse_answer(text, ["key:a"]) is None
    assert parse_answer(text, ["key:a"], ["tile:x:y"])["option"] == "tile:12:7"
    assert parse_answer('{"option": "tile:x:7"}', ["key:a"], ["tile:x:y"]) is None


@pytest.mark.parametrize("host", ["https://api.anthropic.com", "http://127.0.0.1:1/v1"])
def test_a_picture_is_sent_in_the_form_of_the_api_and_left_out_for_text_models(host):
    model = ChatModel("m", host)
    message = {"role": "user", "content": "look", "image": "UE5H"}
    parts = model._message(message)["content"]
    assert parts[0]["text"] == "look" and "UE5H" in str(parts[1])
    model.vision = False
    assert model._message(message) == {"role": "user", "content": "look"}



@pytest.mark.parametrize("fields", [
    {"description": "Runs Task_HandleSecret now."},
    {"facts": {"effect": "Runs Task_HandleSecret now."}},
], ids=["text", "facts"])
def test_an_internal_name_in_one_text_does_not_cost_the_screen(fields):
    console = Console()
    option = _option("bag", executor_args={"task": "Task_HandleSecret"}, **fields)
    perceiver, executor = _parts(console, option)
    status, frames = _play(perceiver, executor, "key:down", 2)
    assert status is RunStatus.MAX_STEPS and len(frames) == 2
    shown = to_system_one_payload(frames[0])
    assert "bag" in shown["criteria"] and "Task_HandleSecret" not in str(shown)
    assert frames[0].get("bag").executor_args == {"task": "Task_HandleSecret"}


# -- nothing hangs in silence --------------------------------------------------------------------


def _run(console, *options, steps=400, text=None):
    perceiver, executor = _parts(console, *options)
    if text is not None:
        executor.executors.register(ExecutorSpec(
            "synthetic.page", ExecutionKind.ATOMIC, lambda _c: Tap("A"), autoplay_safe=True))
        executor.verifiers.register(VerifierSpec("synthetic.never", lambda _c: False,
                                                 max_frames=20))
    asked = []

    def decide(frame):
        asked.append(frame)
        return ChoiceResult(option_id="key:b")

    runner = Runner(decider=SimpleNamespace(decide=decide), executor=executor,
                    perceiver=perceiver, events=MemoryEventLog("synthetic"),
                    config=RunnerConfig(max_steps=steps, hand_over=True))
    runner.run()
    return asked


@pytest.mark.parametrize("scene", ["battle.link", "dialog.unknown", "special.game_corner"])
def test_a_scene_that_never_settles_is_handed_over_after_a_while(scene):
    console = Console(scene)
    console.busy = True
    asked = _run(console)
    assert asked and "trouble" in asked[0].context and console.frame > 3000


def test_text_that_does_not_go_away_is_handed_over_with_the_buttons():
    page = Option(id="advance", label="Next", legality=Legality.LEGAL,
                  executor_ref="synthetic.page", postcondition_ref="synthetic.never")
    asked = _run(Console("dialog.advance"), page, steps=60, text=True)
    assert asked and {"advance", "key:b"} <= {option.id for option in asked[0].options}
    assert "without_progress" in asked[0].context


def test_a_fault_in_reading_the_picture_costs_only_the_picture():
    console = Console()
    perceiver, _ = _parts(console)
    console.read_menu = None
    perceiver.keys.read_menu = lambda _snapshot: max(())
    perceiver.keys.read_text = lambda: max(())
    perceiver.keys.picture = lambda: max(())
    frame = perceiver.perceive("d-1").frame
    assert {"key:a", "key:b"} <= {option.id for option in frame.options}
    perceiver.keys.wait_for_picture(frame, lambda _frames: None)


def test_an_internal_name_among_the_hidden_options_costs_only_its_text():
    from test_agent_play import _frame

    from pokegent.options.models import unfiltered, without_leaks

    frame = _frame(1)
    hidden = frame.options[0].model_copy(update={"id": "x", "label": "Use test.action"})
    cleaned = without_leaks(frame.model_copy(update={"all_options": (hidden, *frame.options)}))
    assert "test.action" not in str(to_system_one_payload(unfiltered(cleaned)))
    assert [option.id for option in cleaned.options] == [option.id for option in frame.options]


@pytest.mark.parametrize("task", [CONFIRM_TASK, FORGET_TASK, *PARTY_YES_NO_TASKS])
def test_a_question_of_any_owner_withholds_a(task):
    base = _evidence().model_dump(mode="json")
    base["tasks"]["active"] = [{
        "slot": 0, "priority": 0, "prev": 0, "next": 0, "data": [0] * 16, "item_use_anim": None,
        "func": {"ptr": task | 1, "name": None, "verified": False, "thumb_rom": True}}]
    assert keys.question_ruled_out(_evidence())
    assert not keys.question_ruled_out(UiEvidence.model_validate(base))
