"""The agent side end to end over a real loopback bridge, with a synthetic runner."""

import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from pokegent.agent import mcp, play
from pokegent.agent.client import Bridge, BridgeDown, BridgeError
from pokegent.agent.model import ChatModel, ModelError
from pokegent.agent.player import Player, PlayerStopped, parse_answer
from pokegent.agent.view import prune, render
from pokegent.fsutil import lock_file, unlock_file
from pokegent.goals import ObjectiveStore
from pokegent.options.models import DecisionFrame, Legality, Option, fingerprint
from pokegent.server import ExternalDecider


def _frame(number, options=("ctl:walk:N:1", "ctl:walk:S:1"), scene="field.free"):
    return DecisionFrame(
        decision_id=f"dec-agent-{number}", run_id="synthetic", snapshot_seq=number,
        scene_id=scene, scene_confidence=1.0, state_fingerprint=fingerprint(scene, n=number),
        options=tuple(
            Option(id=key, label=f"Do {key}", legality=Legality.LEGAL, executor_ref="test.action",
                   facts={"steps": 1})
            for key in options
        ),
        context={"map": "Test Town", "badges": 0, "surfing": False, "bag": []},
    )


class Game:
    """Serves the given frames one after another, as the runner does."""

    def __init__(self, frames, *, refresh=None, busy=0.0):
        self.external = ExternalDecider(0)
        self.external.bind_pending_frame(refresh)
        self.port = self.external.port
        self.chosen, self.frames, self.busy = [], frames, busy
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        try:
            for frame in self.frames:
                result = self.external.decide(frame)
                self.chosen.append(result.option_id)
                time.sleep(self.busy)
                self.external.record_action_result(frame, SimpleNamespace(
                    status=SimpleNamespace(value="applied"), option_id=result.option_id,
                    verified_outcome=True, reason=None, dialog_text=("Hello!",)))
        except Exception:  # cancelled by the test
            return
        self.external._status, self.external._stop_reason = "stopped", "run ended"
        with self.external._condition:
            self.external._condition.notify_all()

    def close(self):
        self.external.close()
        self.thread.join(5)


@pytest.fixture
def game():
    games = []

    def start(*args, **kwargs):
        games.append(Game(*args, **kwargs))
        return games[-1]

    yield start
    for item in games:
        item.close()


class Script:
    model = "scripted"

    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    def complete(self, system, messages):
        self.prompts.append(messages[-1]["content"])
        return self.answers.pop(0)


# -- bridge ------------------------------------------------------------------------------------


def test_an_answered_frame_is_never_served_again(game):
    """The runner may be busy when the choice arrives; the client must not decide twice."""
    run = game([_frame(1), _frame(2)], refresh=lambda _frame: time.sleep(0.2))
    bridge = Bridge(run.port)
    for expected in (True, False):
        frame = bridge.frame()
        bridge._json("POST", "/choose", {"frame_id": frame["frame_id"],
                                         "option_id": "ctl:walk:N:1"})
        assert bridge.frame(wait=0).get("frame_id") != frame["frame_id"]
        following = bridge.frame(wait=5)
        assert ("frame_id" in following) is expected
        assert following.get("frame_id") != frame["frame_id"]


def test_act_returns_the_verified_result_with_the_next_decision(game):
    run = game([_frame(1), _frame(2)])
    bridge = Bridge(run.port)
    first = bridge.frame()
    answer = bridge.act(first["frame_id"], "ctl:walk:N:1")
    assert answer["accepted"] and answer["next"]["frame_id"] != first["frame_id"]
    assert answer["next"]["feedback"][0]["option_id"] == "ctl:walk:N:1"
    assert "last: ctl:walk:N:1: applied, verified, dialog: Hello!" in render(answer["next"])


def test_a_refused_act_presses_nothing_and_hands_over_the_open_frame(game):
    run = game([_frame(1), _frame(2)])
    bridge = Bridge(run.port)
    first = bridge.frame()
    unknown = bridge.act(first["frame_id"], "ctl:fly")
    assert not unknown["accepted"] and unknown["next"]["frame_id"] == first["frame_id"]
    second = bridge.act(first["frame_id"], "ctl:walk:N:1")["next"]
    stale = bridge.act(first["frame_id"], "ctl:walk:S:1")
    assert not stale["accepted"] and stale["next"]["frame_id"] == second["frame_id"]
    assert run.chosen == ["ctl:walk:N:1"]


@pytest.mark.parametrize("extra", [{"wait": 31}, {"wait": True}, {"detail": "none"}])
def test_act_checks_its_own_fields_before_choosing(game, extra):
    run = game([_frame(1)])
    frame = Bridge(run.port).frame()
    code, _ = run.external.act({"frame_id": frame["frame_id"], "option_id": "ctl:walk:N:1",
                                **extra})
    assert code == 400 and run.external._choice is None


def test_agent_detail_keeps_the_criterion_where_the_prose_decides(game):
    run = game([_frame(1), _frame(2, options=("move:1", "move:2"), scene="battle.action")])
    bridge = Bridge(run.port)
    field = bridge.frame()
    assert "criterion" not in field["options"][0]
    battle = bridge.act(field["frame_id"], "ctl:walk:N:1")["next"]
    assert battle["options"][0]["criterion"]


# -- text --------------------------------------------------------------------------------------


def test_view_drops_only_uninformative_facts():
    assert prune({"a": None, "b": False, "c": 0, "d": [], "e": {"f": ""}, "g": [0, None]}) == {
        "c": 0, "g": [0, None]}


@pytest.mark.parametrize(("text", "option"), [
    ('{"option": "tile:3:4", "why": "x"}', "tile:3:4"),
    ('<think>maybe {"option": "b"}</think>```json\n{"option":"tile:3:40"}\n```', "tile:3:40"),
    ('{"option": "b", "objective": {"kind": "heal", "target": {}}}', "b"),
    ("I will take tile:3:40.", "tile:3:40"),
    ("`b`", "b"),
    ("Plan b sounds good", None),
    ("tile:3:4 or tile:3:40", None),
    ('{"option": "tile:9:9"} although tile:3:4 is near', None),
    ("", None),
])
def test_answers_are_read_tolerantly_but_never_guessed(text, option):
    answer = parse_answer(text, ["tile:3:4", "tile:3:40", "b"])
    assert (answer and answer["option"]) == option


# -- player ------------------------------------------------------------------------------------


@pytest.fixture
def no_reoffer(monkeypatch):
    """The synthetic runner never rebuilds an open decision, so waiting for that is lost time."""
    monkeypatch.setattr(Bridge, "frame_after", lambda self, _frame_id: self.frame(wait=0))


def test_player_plays_to_the_end_and_remembers(game, tmp_path):
    run = game([_frame(1), _frame(2, options=("only",), scene="dialog.advance"), _frame(3)])
    notes = tmp_path / "notes.txt"
    model = Script('{"option": "ctl:walk:N:1", "notes": "go north"}', "hm", "ctl:walk:S:1")
    player = Player(Bridge(run.port), model, notes_file=notes, log=lambda _line: None)
    assert player.play() == "run ended"
    assert run.chosen == ["ctl:walk:N:1", "only", "ctl:walk:S:1"]
    assert player.model_calls == 3  # the single option cost no call, "hm" cost one repair
    assert "go north" in model.prompts[1] and "ctl:walk:N:1: applied" in model.prompts[1]
    assert Player(Bridge(run.port), model, notes_file=notes).notes == "go north"


def test_the_bare_buttons_do_not_turn_a_text_page_into_a_choice(game):
    page = ("advance_text", "key:a", "key:b", "key:wait")
    run = game([_frame(1, options=page, scene="intro.professor_text"),
                _frame(2, options=("key:a", "key:b"), scene="intro.professor_text"), _frame(3)])
    answer = Bridge(run.port).frame(auto=True)
    assert run.chosen == ["advance_text"]  # with buttons only, the agent has to look
    assert [row["id"] for row in answer["options"]] == ["key:a", "key:b"]


def test_player_never_invents_a_choice(game):
    run = game([_frame(1)])
    player = Player(Bridge(run.port), Script("a", "b"), invalid_limit=2, log=lambda _l: None)
    with pytest.raises(PlayerStopped):
        player.play()
    assert run.chosen == []


def test_player_sets_an_objective_after_its_action(game, tmp_path, no_reoffer):
    run = game([_frame(1), _frame(2)])
    store = ObjectiveStore(tmp_path / "objective.json")
    run.external.bind_planning(store)
    model = Script('{"option": "ctl:walk:N:1", "objective": {"kind": "heal", "target": {}}}',
                   '{"option": "ctl:walk:S:1", "objective": {"kind": "nonsense"}}')
    player = Player(Bridge(run.port), model, log=lambda _line: None)
    player.play()
    assert run.chosen == ["ctl:walk:N:1", "ctl:walk:S:1"]
    assert store.current().kind == "heal" and store.current().objective_id == "heal"
    assert any("objective set" in line for line in player.recent)
    assert any("REFUSED" in line for line in player.recent)


def test_player_sends_a_repeated_objective_once(game, tmp_path, no_reoffer):
    shown = {"context": {"objective": "Heal the team"}}  # as the real run shows an open one
    run = game([_frame(1), *(_frame(n).model_copy(update=shown) for n in (2, 3))])
    run.external.bind_planning(ObjectiveStore(tmp_path / "objective.json"))
    heal = '{"option": "ctl:walk:N:1", "objective": {"kind": "heal", "target": {}}}'
    player = Player(Bridge(run.port), Script(heal, heal, heal), log=lambda _line: None)
    player.play()
    assert run.chosen == ["ctl:walk:N:1"] * 3
    assert sum("objective" in line for line in player.recent) == 1


def test_pages_turned_by_the_runner_take_one_line_of_the_memory(game):
    player = Player(Bridge(game([_frame(1)]).port), Script(), log=lambda _line: None)
    page = {"option_id": "advance_text", "outcome": "applied", "decided_by": "autoplay"}
    player._remember_results({"scene": "field.free", "feedback": [
        {"option_id": "move:2", "outcome": "applied", "verified": True},
        *({**page, "dialog_text": [text]} for text in ("It fainted!", "", "72 for winning!")),
    ]})
    assert len(player.recent) == 2
    assert player.recent[0].startswith("move:2") and "72 for winning!" in player.recent[1]


def test_a_model_is_told_which_id_was_wrong():
    from pokegent.agent.player import _wrong

    assert _wrong('Fine. {"option": "warp:9", "notes": "x"}') == '"warp:9" is not offered here'
    assert _wrong("I would rest.") == "That names no single offered option"


@pytest.mark.parametrize(("pattern", "option", "fits"), [
    ("item:<item>:<member>:<move>", "item:Max Ether:0:2", True),
    ("item:<item>:<member>:<move>", "item:Max Ether:0", True),
    ("quantity:<n>", "quantity:3", True),
    ("quantity:<n>", "quantity:three", False),
    ("tile:x:y", "tile:3:x", False),
    ("name:<TEXT>", "name:Mr: X", True),
])
def test_free_forms_take_names_where_the_blank_is_a_word(pattern, option, fits):
    assert (parse_answer(json.dumps({"option": option}), [], [pattern]) is not None) is fits


# -- MCP ---------------------------------------------------------------------------------------


def _rpc(bridge, *messages):
    source = io.BytesIO(b"".join(json.dumps(m).encode() + b"\n" for m in messages))
    sink = io.BytesIO()
    assert mcp.serve(bridge, source, sink) == 0
    return [json.loads(line) for line in sink.getvalue().splitlines()]


def test_mcp_session_observes_and_acts(game):
    run = game([_frame(1), _frame(2)])
    bridge = Bridge(run.port)
    hello, tools, seen = _rpc(
        bridge,
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-03-26"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "observe"}},
    )
    assert hello["result"]["protocolVersion"] == "2025-03-26"
    assert {t["name"] for t in tools["result"]["tools"]} >= {"observe", "act", "set_objective"}
    text = seen["result"]["content"][0]["text"]
    assert "map: Test Town" in text and "surfing" not in text
    frame = text.splitlines()[0].removeprefix("frame: ")
    acted, missing, refused = _rpc(
        bridge,
        {"id": 4, "method": "tools/call", "params": {
            "name": "act", "arguments": {"frame": frame, "option": "ctl:walk:N:1"}}},
        {"id": 5, "method": "tools/call", "params": {"name": "act", "arguments": {}}},
        {"id": 6, "method": "tools/call", "params": {
            "name": "act", "arguments": {"frame": frame, "option": "ctl:walk:N:1"}}},
    )
    assert "last: ctl:walk:N:1: applied" in acted["result"]["content"][0]["text"]
    assert missing["result"]["isError"] and refused["result"]["isError"]
    assert run.chosen == ["ctl:walk:N:1"]


def test_mcp_survives_bad_input_and_a_missing_game():
    parse, unknown, down = _rpc_raw(
        b"{nope\n", b'{"id": 1, "method": "nope"}\n',
        b'{"id": 2, "method": "tools/call", "params": {"name": "observe"}}\n')
    assert parse["error"]["code"] == -32700 and unknown["error"]["code"] == -32601
    assert down["result"]["isError"] and "pokegent play" in down["result"]["content"][0]["text"]


def _rpc_raw(*lines):
    sink = io.BytesIO()
    mcp.serve(Bridge(9), io.BytesIO(b"".join(lines)), sink)
    return [json.loads(line) for line in sink.getvalue().splitlines()]


# -- model -------------------------------------------------------------------------------------


@pytest.fixture
def endpoint():
    """A chat server that gives the queued (status, headers, body) answers."""
    seen, answers = [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, dict(self.headers), body))
            code, headers, answer = answers.pop(0)
            data = json.dumps(answer).encode()
            self.send_response(code)
            for key, value in {**headers, "Content-Length": str(len(data))}.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_address[1]}",
                          seen=seen, answers=answers)
    server.shutdown()
    server.server_close()


OK = {"choices": [{"message": {"role": "assistant", "content": "hi"}}]}


def test_model_retries_transient_failures_and_adapts_the_token_field(endpoint):
    pauses = []
    model = ChatModel("m", endpoint.url, "secret", sleep=pauses.append)
    endpoint.answers += [
        (429, {"Retry-After": "7"}, {}),
        (400, {}, {"error": "use max_completion_tokens instead"}),
        (200, {}, OK),
    ]
    assert model.complete("s", [{"role": "user", "content": "u"}]) == "hi"
    assert pauses == [7.0]
    path, headers, body = endpoint.seen[-1]
    assert path == "/v1/chat/completions" and headers["Authorization"] == "Bearer secret"
    assert "max_tokens" not in body and body["max_completion_tokens"] == 8192


def test_model_fails_fast_without_leaking_the_key(endpoint):
    model = ChatModel("m", endpoint.url + "/v1", "secret", sleep=lambda _s: None)
    endpoint.answers.append((401, {}, {"error": "bad key secret"}))
    with pytest.raises(ModelError) as refused:
        model.complete("s", [])
    assert "401" in str(refused.value) and "secret" not in str(refused.value)
    assert "secret" not in repr(model) and len(endpoint.seen) == 1


def test_model_does_not_follow_redirects(endpoint):
    model = ChatModel("m", endpoint.url, "secret")
    endpoint.answers.append((302, {"Location": endpoint.url + "/elsewhere"}, {}))
    with pytest.raises(ModelError):
        model.complete("s", [])
    assert len(endpoint.seen) == 1


def test_model_speaks_anthropic_messages():
    model = ChatModel("m", "https://api.anthropic.com", "secret")
    request = model._request("sys", [{"role": "user", "content": "u"}])
    assert request.full_url == "https://api.anthropic.com/v1/messages"
    assert request.get_header("X-api-key") == "secret"
    assert json.loads(request.data)["system"] == "sys"
    assert model._text({"content": [{"type": "text", "text": "hi"}]}) == "hi"


@pytest.mark.parametrize("url", ["ftp://x", "nonsense", "http://models.example/v1"])
def test_model_refuses_unsafe_endpoints(url):
    with pytest.raises(ModelError):
        ChatModel("m", url, "secret")


# -- play --------------------------------------------------------------------------------------


def _args(tmp_path, *argv):
    import argparse

    parser = argparse.ArgumentParser()
    play.add_parser(parser.add_subparsers())
    return parser.parse_args(["play", "--home", str(tmp_path / "home"), *argv])


@pytest.fixture
def launched(monkeypatch, tmp_path):
    """Run ``pokegent play`` with the emulator, the data build and the game replaced."""
    import pokegent.cli

    calls = {"setup": [], "run": []}
    # setenv first, so that whatever play exports is undone after the test
    for name in ("POKEGENT_LOCAL_DATA_DIR", "POKEGENT_ROM_DATA_CACHE", "FIRERED_ROM_PATH"):
        monkeypatch.setenv(name, "x")
        monkeypatch.delenv(name)
    monkeypatch.setattr(play, "check_backend", lambda: None)

    def setup(argv, check):
        calls["setup"].append(argv)
        (tmp_path / "home" / "data").mkdir()
        return SimpleNamespace(returncode=0)

    def game(argv):
        calls["run"].append(argv)
        raise SystemExit(0)

    monkeypatch.setattr(play.subprocess, "run", setup)
    monkeypatch.setattr(pokegent.cli, "main", game)
    (tmp_path / "game.gba").write_bytes(b"synthetic")
    return calls


def test_play_sets_up_once_then_resumes_the_newest_save(launched, tmp_path):
    assert play.run(_args(tmp_path, "--rom", str(tmp_path / "game.gba"))) == 0
    assert "--new-game" in launched["run"][0]
    checkpoint = tmp_path / "home/games/main/runs/a/checkpoints/ckpt-0000050.state"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_bytes(b"s")
    assert play.run(_args(tmp_path)) == 0  # the ROM path is remembered
    argv = launched["run"][1]
    assert argv[argv.index("--state") + 1] == str(checkpoint.resolve())
    assert "--new-game" not in argv and len(launched["setup"]) == 1
    assert play.run(_args(tmp_path, "--new-game")) == 0
    assert "--new-game" in launched["run"][2] and checkpoint.is_file()


def test_play_arguments_are_accepted_by_the_run_command(launched, tmp_path, monkeypatch):
    import pokegent.app
    import pokegent.cli

    play.run(_args(tmp_path, "--rom", str(tmp_path / "game.gba")))
    monkeypatch.undo()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("POKEGENT_FIELD_MENU", "1")
    seen = {}
    monkeypatch.setattr(pokegent.app, "run_offline",
                        lambda **kw: seen.update(kw) or SimpleNamespace(exit_code=0))
    with pytest.raises(SystemExit):
        pokegent.cli.main(launched["run"][0])
    assert seen["decider"] == "agent" and seen["new_game"] and seen["checkpoint_every"] == 50
    assert seen["on_objective_done"] == "continue"


@pytest.mark.parametrize("argv", [(), ("--rom", "missing.gba"), ("--model", "m"),
                                  ("--base-url", "http://127.0.0.1:1")])
def test_play_names_the_missing_prerequisite(launched, tmp_path, capsys, argv):
    assert play.run(_args(tmp_path, *argv)) == 2
    assert capsys.readouterr().err.startswith("ERROR: ") and not launched["run"]


def test_play_refuses_a_second_writer(launched, tmp_path, capsys):
    (tmp_path / "home").mkdir()
    with (tmp_path / "home" / "play.lock").open("a+") as held:
        lock_file(held)
        assert play.run(_args(tmp_path, "--rom", str(tmp_path / "game.gba"))) == 2
        unlock_file(held)
    assert "already uses" in capsys.readouterr().err
    assert play.run(_args(tmp_path, "--rom", str(tmp_path / "game.gba"))) == 0


def test_a_failing_player_ends_the_waiting_run(game, tmp_path):
    run = game([_frame(1)])
    model = SimpleNamespace(model="m", complete=lambda *_a: (_ for _ in ()).throw(ModelError("x")))
    thread, failure = play.start_player(model, run.port, tmp_path)
    thread.join(5)
    run.thread.join(5)
    assert failure == ["ModelError: x"] and not run.thread.is_alive() and run.chosen == []


def test_client_reports_a_missing_run():
    with pytest.raises(BridgeDown, match="pokegent play"):
        Bridge(9).frame(wait=0)


def test_one_lost_answer_does_not_end_the_player(game, tmp_path, monkeypatch):
    run = game([_frame(1), _frame(2), _frame(3)])
    act, calls = Bridge.act, []

    def lossy(self, *args, **kwargs):
        calls.append(args)
        answer = act(self, *args, **kwargs)
        if len(calls) == 2:
            raise BridgeDown("reset")
        return answer

    monkeypatch.setattr(Bridge, "act", lossy)
    model = SimpleNamespace(model="m", complete=lambda *_a: '{"option": "ctl:walk:N:1"}')
    thread, failure = play.start_player(model, run.port, tmp_path)
    thread.join(20)
    assert not thread.is_alive() and failure == [] and run.chosen == ["ctl:walk:N:1"] * 3


def test_half_characters_and_a_missing_picture_do_not_stop_the_player(game, tmp_path, monkeypatch):
    frame = _frame(1, options=("key:a", "key:b"), scene="menu.options")
    frame = frame.model_copy(update={"context": {**frame.context, "screen": "no typed option"}})
    run = game([frame])

    def none(*_a):
        raise BridgeError("no frame yet")

    monkeypatch.setattr(Bridge, "screenshot", none)
    model = Script('{"option": "key:b", "why": "ok \\ud83d", "notes": "plan \\ud83d"}')
    model.vision = True
    player = Player(Bridge(run.port), model, notes_file=tmp_path / "n.txt",
                    log=lambda line: line.encode("utf-8"))
    player.play()
    assert run.chosen == ["key:b"] and player.notes == "plan ?"


def test_player_passes_an_objective_that_is_only_a_name():
    sent = []
    bridge = SimpleNamespace(
        set_objective=lambda kind, target=None, **_k: sent.append((kind, target)) or {})
    player = Player(bridge, Script(), log=lambda _line: None)
    player._apply_objective({"kind": "talk", "target": "Professor Oak"})
    player._apply_objective({"kind": "shop", "item": "Potion", "quantity": 3, "note": "x"})
    assert sent.pop() == ("shop", {"item": "Potion", "quantity": 3})
    assert sent == [("talk", "Professor Oak")]


def test_model_retries_an_error_that_came_as_a_success(endpoint):
    model = ChatModel("m", endpoint.url, sleep=lambda _s: None)
    endpoint.answers += [(200, {}, {"error": {"message": "overloaded"}}), (200, {}, OK)]
    assert model.complete("s", []) == "hi"


def test_mcp_interrupt_overtakes_a_running_action_and_never_ends_the_run_by_itself():
    acting, stopped = threading.Event(), threading.Event()

    class Fake:
        clear_objective = briefing = None

        def frame(self, **_k):
            return {"status": "running"} if acting.is_set() else {"frame_id": "f"}

        def act(self, *_a, **_k):
            acting.set()
            assert stopped.wait(5), "the interrupt waited behind the action"
            return {"accepted": True, "next": {"status": "stopped"}}

        def interrupt(self):
            stopped.set()
            return {"accepted": True}

    def lines():
        yield _call(1, "interrupt")  # a decision is open: refused
        assert not stopped.is_set()
        yield _call(2, "act", frame="f", option="a")
        assert acting.wait(5)
        yield _call(3, "interrupt")

    def _call(key, name, **arguments):
        return json.dumps({"id": key, "method": "tools/call",
                           "params": {"name": name, "arguments": arguments}}).encode() + b"\n"

    sink = io.BytesIO()
    mcp.serve(Fake(), lines(), sink)
    replies = map(json.loads, sink.getvalue().splitlines())
    answers = {reply["id"]: reply["result"]["isError"] for reply in replies}
    assert answers == {1: True, 2: False, 3: False}


def test_the_goal_and_an_objective_set_aside_stay_in_sight():
    bridge = SimpleNamespace(set_objective=lambda *_a, **_k: {"accepted": True})
    player = Player(bridge, Script(), log=lambda _line: None, goal="Rescue Mr. Fuji")
    fuji = {"kind": "talk", "target": {"npc": "Mr. Fuji"}}
    player._apply_objective(fuji)
    assert "set aside" not in player.prompt({})
    player._apply_objective({"kind": "heal", "target": {"map": "Lavender Town"}})
    player._apply_objective({"kind": "heal", "target": {"map": "Pokemon Center"}})
    prompt = player.prompt({})
    assert "Your goal in this run: Rescue Mr. Fuji" in prompt
    assert player.set_aside == [fuji] and "Mr. Fuji" in prompt.split("set aside")[1]
    player.objective = None  # healed; reached objectives are not set aside
    player._apply_objective(fuji)
    assert player.set_aside == []
