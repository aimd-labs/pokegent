"""Named games, saves on request, and the ledger that fills itself (synthetic runs only)."""

import argparse
import json
import os
from contextlib import closing
from types import SimpleNamespace

import pytest

from pokegent import journal
from pokegent.agent import games, play
from pokegent.agent.client import Bridge, BridgeError
from pokegent.agent.games import GameError, Games
from pokegent.agent.mcp import call, handle
from pokegent.agent.play import PlayError
from pokegent.app import AppConfig, _StateWriter
from pokegent.ledger import open_ledger
from pokegent.options.models import DecisionFrame, Legality, Option, fingerprint
from pokegent.server import ExternalDecider


def news(number=1, *, badges=(), map_id="3:1", clock=60, **facts):
    return {"snapshot_seq": number, "rom_profile": "demo", "game_seconds": clock,
            "badges": list(badges), "key_items": [], "hms": [], "map": map_id,
            "pokedex": {"seen": 1, "owned": 1}, **facts}  # fmt: skip


def write_run(home, game, name, *, lines=(), events=(), saves=(), wall=None, end=False):
    run = home / "games" / game / "runs" / name
    (run / "saves").mkdir(parents=True)
    rows = [{"at": f"2026-12-24T10:{minute:02}:00+00:00", **row} for minute, row in lines]
    (run / journal.FILE).write_text("".join(json.dumps(row) + "\n" for row in rows), "utf-8")
    kinds = ["runtime.started", *events]
    (run / "events.jsonl").write_text("".join(json.dumps({
        "schema_rev": 1, "id": f"{game}-{name}:{n}", "run_id": f"{game}-{name}", "seq": n,
        "observed_at": f"2026-12-24T10:{n - 1:02}:00+00:00", "source": "runner",
        "type": kind if isinstance(kind, str) else kind[0],
        "details": {} if isinstance(kind, str) else kind[1],
    }) + "\n" for n, kind in enumerate(kinds, 1)), "utf-8")
    for at, save in enumerate(saves):
        (run / "saves" / f"{save}.state").write_bytes(b"s")
        os.utime(run / "saves" / f"{save}.state", (1_000_000 + at, 1_000_000 + at))
    if end:
        (run / "final.state").write_bytes(b"s")
        os.utime(run / "final.state", (2_000_000, 2_000_000))
    if wall is not None:
        (run / "summary.json").write_text(json.dumps(
            {"run_id": f"{game}-{name}", "wall_seconds": wall, "stop_reason": "stopped"}), "utf-8")
    return run


def choose(home, *argv):
    parser = argparse.ArgumentParser()
    play.add_parser(parser.add_subparsers())
    return play.choose_game(parser.parse_args(["play", *argv]), Games(home))


# -- which game --------------------------------------------------------------------------------


def test_play_goes_on_with_the_game_played_last_and_never_mixes_two(tmp_path):
    assert choose(tmp_path) == ("main", None)
    old = write_run(tmp_path, "main", "a", saves=["before brock"], end=True)
    assert choose(tmp_path) == ("main", old / "final.state")
    assert choose(tmp_path, "--new-game") == ("game-2", None)
    write_run(tmp_path, "nuzlocke", "b")
    with pytest.raises(PlayError, match="which game.*main, nuzlocke"):
        choose(tmp_path)
    Games(tmp_path).remember(game="nuzlocke")
    assert choose(tmp_path) == ("nuzlocke", None)  # never the save of the other one
    assert choose(tmp_path, "--game", "main") == ("main", old / "final.state")


def test_an_older_save_is_gone_on_from_or_copied_into_a_new_game(tmp_path):
    save = write_run(tmp_path, "main", "a", saves=["before brock"], end=True) / "saves"
    save = save / "before brock.state"
    assert choose(tmp_path, "--from", "Before Brock") == ("main", save)
    assert choose(tmp_path, "--from", "before brock", "--game", "second try") == (
        "second try", save)
    write_run(tmp_path, "other", "b")
    Games(tmp_path).remember(game="other")
    assert choose(tmp_path, "--from", "main/before brock") == ("main", save)


@pytest.mark.parametrize("argv, says", [
    (("--game", "mian"), "no game 'mian'.*main"),
    (("--from", "before misty"), "no save 'before misty'.*before brock"),
    (("--new-game", "--game", "main"), "exists already"),
    (("--new-game", "--game", "../x"), "a game name is"),
])
def test_a_wrong_name_is_refused_with_the_right_ones(tmp_path, argv, says):
    write_run(tmp_path, "main", "a", saves=["before brock"])
    with pytest.raises((PlayError, GameError), match=says):
        choose(tmp_path, *argv)


def test_going_back_in_time_leaves_the_later_plan_behind(tmp_path):
    write_run(tmp_path, "main", "a", saves=["early"])
    folder = tmp_path / "games/main"
    (folder / "notes.txt").write_text("beat Koga next", "utf-8")
    Games(tmp_path).set_aside("main")
    assert [path.suffix for path in folder.glob("notes*")] == [".old"]


def test_tidy_keeps_named_saves_ends_and_the_newest_run(tmp_path):
    for name in ("a", "b"):
        run = write_run(tmp_path, "main", name, saves=["mine"], end=True)
        (run / "checkpoints").mkdir()
        (run / "checkpoints/ckpt-0000050.state").write_bytes(b"12345")
    assert Games(tmp_path).tidy() == 5
    left = {path.relative_to(tmp_path / "games/main/runs").as_posix()
            for path in tmp_path.rglob("*.state")}
    assert left == {"a/final.state", "a/saves/mine.state", "b/final.state", "b/saves/mine.state",
                    "b/checkpoints/ckpt-0000050.state"}


# -- the overview ------------------------------------------------------------------------------


DECIDED = ("decision.agent.completed", {"model_id": "small-model"})


def test_the_ledger_fills_itself_and_a_second_look_adds_nothing(tmp_path):
    write_run(tmp_path, "main", "a", wall=600, events=[DECIDED, DECIDED, "action.failed",
                                                       "battle.won", "battle.lost"],
              lines=[(0, news(badges=[1])), (4, news(2, badges=[1, 2], clock=300)),
                     (5, news(3, badges=[1, 2], map_id="3:2", clock=360))])  # fmt: skip
    for _ in range(2):
        [row] = games.report(games.sync(tmp_path))
        assert row["player"] == "small-model" and row["seconds"] == 600
        assert (row["decisions"], row["failed"], row["won"], row["lost"]) == (2, 1, 1, 1)
        assert row["badges"] == 2 and row["badges_won"] == {"2": 240}  # the first was there before
    with closing(open_ledger(tmp_path / "ledger.sqlite3")) as db:
        stored = db.execute("SELECT count(*) FROM milestones WHERE kind='badge'").fetchone()[0]
    assert stored == 2  # one row per news, not per line


def test_a_killed_run_counts_and_is_picked_up_again_when_it_grew(tmp_path):
    run = write_run(tmp_path, "main", "a", events=[DECIDED], lines=[(0, news())])
    assert games.report(games.sync(tmp_path))[0]["seconds"] == 60  # up to its last sign of life
    with (run / "events.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps({"schema_rev": 1, "id": "main-a:3", "run_id": "main-a", "seq": 3,
                              "observed_at": "2026-12-24T10:09:00+00:00", "source": "runner",
                              "type": DECIDED[0], "details": DECIDED[1]}) + "\n")  # fmt: skip
    [row] = games.report(games.sync(tmp_path))
    assert (row["seconds"], row["decisions"]) == (540, 2)


def test_players_are_compared_by_their_sums():
    row = {"seconds": 60, "decisions": 10, "failed": 1, "won": 2, "lost": 0, "badges_won": {"1": 5}}
    [a, b] = games.by_player([{**row, "player": "x"}, {**row, "player": "x"},
                              {**row, "player": None}])  # fmt: skip
    assert (a["player"], a["runs"]) == ("?", 1)
    assert (b["runs"], b["decisions"], b["badges_won"]) == (2, 20, 2)


def test_the_commands_print_what_a_person_needs(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("POKEGENT_LOCAL_DATA_DIR", str(tmp_path / "none"))
    args = argparse.Namespace(home=str(tmp_path), game=None, json=False, all=False, tidy=False)
    assert games.run_saves(args) == 0 and "No games yet" in capsys.readouterr().out
    assert games.run_runs(args) == 2
    write_run(tmp_path, "main", "a", saves=["before brock"], end=True, wall=60, events=[DECIDED],
              lines=[(0, news(badges=[1], save="saves/before brock.state"))])  # fmt: skip
    assert games.run_saves(args) == 0
    shown = capsys.readouterr().out
    assert "before brock" in shown and "1 badge, clock 0:01:00" in shown and "newest" in shown
    assert games.run_runs(args) == 0 and "small-model" in capsys.readouterr().out


# -- saving on request -------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["", "../x", "a/b", ".hidden", "x" * 41, None, "a\\b", "dot."])
def test_a_save_name_is_a_plain_file_name(name):
    with pytest.raises(ValueError):
        journal.save_name(name)
    assert journal.save_name("  vor  Rocko ") == "vor Rocko"


def test_the_journal_writes_news_once_and_every_save(tmp_path, monkeypatch):
    now = news()
    monkeypatch.setattr(journal, "observation_block", lambda _snapshot: dict(now))
    book = journal.Journal(tmp_path)
    for clock in (60, 61):
        now["game_seconds"] = clock  # the clock alone is no news
        book.note(object())
    now["badges"] = [1]
    book.note(object())
    book.note(object(), save="saves/x.state")
    with book.path.open("a", encoding="utf-8") as out:
        out.write('{"at": "cut o')
    rows = [row for _, row in journal.read(tmp_path)]
    assert [(row["badges"], row.get("save")) for row in rows] == [
        ([], None), ([1], None), ([1], "saves/x.state")]  # fmt: skip


def writer(tmp_path, decider=None):
    actor = SimpleNamespace(save_state=lambda path: open(path, "wb").write(b"state") and None,
                            load_state=lambda _path: None)  # fmt: skip
    runner = SimpleNamespace(after_iteration=[], decider=decider, _last_snapshot=None,
                             _emit=lambda *_a, **_k: None)  # fmt: skip
    return _StateWriter(actor, SimpleNamespace(runner=runner), AppConfig(), tmp_path / "run")


def frame():
    walk = Option(id="ctl:walk:N:1", label="Walk", legality=Legality.LEGAL,
                  executor_ref="test.action")
    return DecisionFrame(
        decision_id="dec-save-1", run_id="synthetic", snapshot_seq=1, scene_id="field.free",
        scene_confidence=1.0, state_fingerprint=fingerprint("field.free", n=1), options=(walk,),
        context={"map": "Test Town"})


def test_the_player_saves_while_a_decision_is_open(tmp_path):
    import threading

    decider = ExternalDecider(0)
    state = writer(tmp_path, decider)
    bridge = Bridge(decider.port)
    try:
        with pytest.raises(BridgeError, match="decision is open"):
            bridge.save("too early")
        waiting = threading.Thread(target=lambda: decider.decide(frame()), daemon=True)
        waiting.start()
        shown = bridge.frame(wait=5)
        answer = call(bridge, "save", {"name": "before brock"})
        assert "before brock" in answer["content"][0]["text"]
        assert (tmp_path / "run/saves/before brock.state").read_bytes() == b"state"
        with pytest.raises(BridgeError, match="letters, digits"):
            bridge.save("../out")
        assert bridge.act(shown["frame_id"], "ctl:walk:N:1", wait=0)["accepted"]  # still open
        waiting.join(5)
        assert state.finish() and state.save_as("too late") is None
    finally:
        decider.close()


def test_the_ledger_learns_the_harness_from_mcp():
    bridge = Bridge(1)
    handle(bridge, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"clientInfo": {"name": "some-harness"}}})  # fmt: skip
    assert bridge.player == "some-harness"
