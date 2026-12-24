"""Auto-advance over text pages, the collected story, rendering and probe parsing."""

import argparse
import json

import pytest

from pokegent.agent import client, mcp
from pokegent.agent.client import Bridge, BridgeError
from pokegent.agent.player import Player
from pokegent.agent.view import feedback_line, render


def frame(number, scene="dialog.advance", options=("advance_text",), *, text="", flags=(),
          question=None, feedback=None):
    return {
        "frame_id": f"external-{number}", "scene": scene, "detail": "agent", "question": question,
        "state": {"scene": scene, **({"dialog_text": text} if text else {})},
        "options": [{"id": key, "label": key, "flags": list(flags)} for key in options],
        "feedback": feedback,
    }


def done(option="advance_text", outcome="applied", **extra):
    return [{"option_id": option, "outcome": outcome, "verified": outcome == "applied",
             "decided_by": "agent", **extra}]


class Fake(Bridge):
    """A bridge whose game is a list of frames; every accepted act moves to the next one."""

    def __init__(self, frames, *, refuse=()):
        super().__init__()
        self.frames, self.refuse, self.chosen, self.at = frames, set(refuse), [], 0

    def _json(self, method, path, body=None, *, timeout=15.0):
        if method == "GET":
            return self.frames[self.at]
        if body["option_id"] in self.refuse:
            raise BridgeError("refused", status=409, payload={
                "accepted": False, "error": "refused", "next": self.frames[self.at]})
        self.chosen.append(body["option_id"])
        self.at += 1
        return {"accepted": True, "next": self.frames[self.at]}


def test_text_pages_are_passed_until_the_next_decision():
    bridge = Fake([
        frame(0, "field.free", ("talk", "walk")),
        frame(1, text="Hello!", feedback=done("talk", "interrupted", dialog_text=["Hello!"])),
        frame(2, "dialog.printing", ("wait_for_text",), text="Hello! I am Oak.",
              feedback=done()),
        frame(3, text="Hello! I am Oak.", feedback=done("wait_for_text")),
        frame(4, "battle.message", text="Bye.", feedback=done()),
        frame(5, "field.free", ("a", "b"), feedback=done()),
    ])
    answer = bridge.act("external-0", "talk", auto=True)["next"]
    assert answer["frame_id"] == "external-5" and answer["auto_steps"] == 4
    assert answer["story"] == ["Hello! I am Oak.", "Bye."]
    assert [item["option_id"] for item in answer["feedback"]] == ["talk"]
    text = render(answer)
    assert "talk: stopped early because a dialog started" in text
    assert text.index("Since your last action:") < text.index("options:")


def test_plain_calls_press_nothing():
    bridge = Fake([frame(0, text="Hi")])
    assert bridge.frame()["frame_id"] == "external-0" and bridge.chosen == []


@pytest.mark.parametrize("blocked", [
    frame(0, "dialog.yes_no", ("yes",)),
    frame(0, "battle.ended", ("decline_nickname",), question="Give a nickname?"),
    frame(0, "dialog.advance", ("yes", "no")),
    frame(0, flags=("irreversible",)),
    frame(0, "field.free", ("ctl:a",)),
    frame(0, options=("pause_and_escalate",)),
    frame(0, feedback=done(outcome="failed")),
    {**frame(0), "detail": "full"},
])
def test_a_decision_is_never_taken_for_the_agent(blocked):
    bridge = Fake([blocked, frame(1)])
    assert bridge.frame(auto=True) is blocked and bridge.chosen == []


def test_refusal_stops_and_the_refused_option_is_not_repeated():
    bridge = Fake([frame(0), frame(1)], refuse={"advance_text"})
    assert bridge.frame(auto=True)["frame_id"] == "external-0"
    assert bridge.frame(auto=True)["frame_id"] == "external-0"
    assert bridge.chosen == []


def test_the_same_frame_twice_and_the_step_bound_stop():
    stuck = Fake([frame(0), frame(0), frame(1)])
    assert stuck.frame(auto=True)["auto_steps"] == 1
    long = Fake([frame(n, text=f"page {n}") for n in range(50)])
    answer = long.frame(auto=True)
    assert answer["auto_steps"] == client.AUTO_STEPS and len(long.chosen) == client.AUTO_STEPS


def test_the_time_bound_stops(monkeypatch):
    monkeypatch.setattr(client, "AUTO_SECONDS", 0.0)
    bridge = Fake([frame(0), frame(1)])
    assert bridge.frame(auto=True)["frame_id"] == "external-0" and bridge.chosen == []


def test_an_ended_run_keeps_the_text():
    over = {"status": "stopped", "stop_reason": "run ended"}
    answer = Fake([frame(0, text="The end."), over]).frame(auto=True)
    assert "The end." in render(answer) and "The run is over" in render(answer)


def test_long_text_keeps_the_newest_and_says_so():
    pages = [frame(n, text=f"{n:02d} " + "x" * 200) for n in range(20)]
    story = Fake([*pages, frame(20, "field.free", ("a", "b"))]).frame(auto=True)["story"]
    assert story[0] == client.TEXT_CUT and story[-1].startswith("19 ")
    assert sum(map(len, story[1:])) <= client.TEXT_LIMIT


def test_real_failures_stay_marked():
    failed = done("tile:1:2", "failed", reason="blocked")[0]
    assert feedback_line(failed) == "tile:1:2: FAILED, NOT verified, blocked"
    stopped = done("tile:1:2", "interrupted", reason="external interrupt at safe boundary")[0]
    assert "interrupted" in feedback_line(stopped, "dialog.advance")


def test_player_remembers_one_line_per_action():
    over = {"status": "stopped", "stop_reason": "run ended"}
    bridge = Fake([
        frame(0, "field.free", ("talk", "walk")),
        frame(1, text="One.", feedback=done("talk", "interrupted")),
        frame(2, text="Two.", feedback=done()),
        over,
    ])
    model = type("Model", (), {"model": "m", "complete": lambda *_: '{"option": "talk"}'})()
    player = Player(bridge, model, log=lambda _line: None)
    assert player.play() == "run ended" and player.model_calls == 1
    assert len(player.recent) == 1 and "text: One. / Two." in player.recent[0]


def test_probes_are_read_from_arguments_and_files(tmp_path):
    path = tmp_path / "probes.json"
    path.write_text(json.dumps([{"kind": "flag", "flag": 1}]), encoding="utf-8")
    probes = mcp.read_probes([f"@{path}", '{"kind": "flag", "flag": 2}'])
    assert [probe["flag"] for probe in probes] == [1, 2]
    for bad in ("{nope", "[1]", "@" + str(tmp_path / "missing")):
        with pytest.raises(ValueError, match="--success-probe"):
            mcp.read_probes([bad])


def test_the_shell_reports_bad_probe_json(capfdbinary):
    parser = argparse.ArgumentParser()
    mcp.add_shell_parser(parser.add_subparsers())
    args = parser.parse_args(["agent", "objective", "hold", "--success-probe", "{nope"])
    assert mcp.shell(args) == 1
    assert b"not readable JSON" in capfdbinary.readouterr().out
