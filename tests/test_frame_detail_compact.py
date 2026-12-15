"""Opt-in compact frame detail: same option ids, less prose, default byte-identical."""

import json
import threading
import time
from types import SimpleNamespace

import pytest

from pokegent import server
from pokegent.options.models import DecisionFrame, Legality, Option, Risk, fingerprint

WAIT_TIMEOUT = 5.0
FLAG_VOCABULARY = {
    "objective",
    "route",
    "wild",
    "trainer",
    "irreversible",
    "no_effect",
    "visited",
    "blocked",
    "uncertain",
    "ko",
    "no_damage",
}

DIRECTIONS = {"N": "north", "S": "south", "E": "east", "W": "west"}


@pytest.fixture
def no_sockets(monkeypatch):
    monkeypatch.setattr(
        server,
        "ThreadingHTTPServer",
        lambda *args: SimpleNamespace(
            server_address=("127.0.0.1", 19760),
            serve_forever=lambda: None,
            shutdown=lambda: None,
            server_close=lambda: None,
        ),
    )


def _walk(direction, steps, **facts):
    facts = {"target": {"kind": "tile"}, "steps": steps, **facts}
    return Option(
        id=f"ctl:walk:{direction}:{steps}",
        label=f"Walk {DIRECTIONS[direction]} up to {steps} steps",
        legality=Legality.LEGAL,
        executor_ref="field.walk",
        facts=facts,
    )


def _field_options():
    options = [_walk(direction, steps) for direction in "NSEW" for steps in (1, 2)]
    options.append(_walk("N", 4, route_step=True, serves_goal=True))
    options.append(
        Option(
            id="talk:2",
            label="Talk to the nearby NPC",
            legality=Legality.CONDITIONAL,
            executor_ref="field.talk",
            facts={
                "target": {"kind": "npc"},
                "steps": 1,
                "serves_goal": True,
                "talked_before": True,
            },
        )
    )
    options.append(
        Option(
            id="tile:11:3",
            label="Step onto the tall grass",
            legality=Legality.LEGAL,
            executor_ref="field.step",
            irreversible=True,
            risk=Risk.HIGH,
            semantic_prompt="step onto the tall grass",
            effect_description="a wild encounter may start",
            facts={
                "target": {"kind": "grass"},
                "steps": 1,
                "encounter_tiles": 3,
                "nothing_changed_streak": 2,
            },
        )
    )
    return tuple(options)


def _frame(*, all_options=(), decision_id="dec-1", seq=7):
    return DecisionFrame(
        decision_id=decision_id,
        run_id="synthetic",
        snapshot_seq=seq,
        scene_id="field.free",
        scene_confidence=1.0,
        state_fingerprint=fingerprint("field.free"),
        goal_id="objective-1",
        options=_field_options(),
        all_options=tuple(all_options),
    )


def _wait_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition was not reached")


def _start_offer(external, frame, **kwargs):
    outcome = {}

    def run():
        try:
            outcome["result"] = external.offer(frame, **kwargs)
        except BaseException as exc:  # surfaced by the test, never swallowed
            outcome["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    _wait_until(lambda: external._frame is not None and external._status == "waiting_for_choice")
    return thread, outcome


def _finish(external, body, thread, outcome, option_id=None):
    external.choose(
        {"frame_id": body["frame_id"], "option_id": option_id or body["options"][0]["id"]}
    )
    thread.join(2)
    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")


def _http_get(external, path):
    replies = []
    request = SimpleNamespace(path=path, _send=lambda code, body: replies.append((code, body)))
    external._handler().do_GET(request)
    assert len(replies) == 1
    return replies[0]


def test_default_detail_is_unchanged_and_carries_criterion(no_sockets):
    """The opt-in must not touch the bytes an ordinary caller already gets."""
    external = server.ExternalDecider()
    thread, outcome = _start_offer(external, _frame(), wait_timeout=WAIT_TIMEOUT)

    default = external.frame_response(wait_timeout=0.0)[1]
    explicit_full = external.frame_response(detail="full", wait_timeout=0.0)[1]

    assert json.dumps(default, sort_keys=True) == json.dumps(explicit_full, sort_keys=True)
    assert set(default) == {
        "frame_id",
        "scene",
        "objective",
        "state",
        "question",
        "instructions",
        "options",
        "feedback",
    }
    assert all(set(row) == {"id", "criterion"} for row in default["options"])
    assert not [key for key in default if key.startswith("_")]

    _finish(external, default, thread, outcome, option_id="ctl:walk:N:1")


def test_compact_rows_keep_ids_shrink_and_use_the_pinned_shape(no_sockets):
    external = server.ExternalDecider()
    thread, outcome = _start_offer(external, _frame(), wait_timeout=WAIT_TIMEOUT)

    full = external.frame_response(wait_timeout=0.0)[1]
    compact = external.frame_response(detail="compact", wait_timeout=0.0)[1]

    assert compact["detail"] == "compact"
    assert compact["frame_id"] == full["frame_id"]
    assert [row["id"] for row in compact["options"]] == [row["id"] for row in full["options"]]
    assert all(set(row) == {"id", "label", "cost_steps", "flags"} for row in compact["options"])

    by_id = {row["id"]: row for row in compact["options"]}
    assert by_id["ctl:walk:N:2"]["label"] == "Walk north up to 2 steps"
    assert by_id["ctl:walk:N:2"]["cost_steps"] == 2
    assert by_id["talk:2"]["cost_steps"] == 1
    assert by_id["tile:11:3"]["flags"] == ["wild", "irreversible", "no_effect"]
    assert by_id["ctl:walk:N:4"]["flags"] == ["objective", "route"]

    full_bytes = len(json.dumps(full["options"]))
    compact_bytes = len(json.dumps(compact["options"]))
    assert compact_bytes < full_bytes * 0.55, (compact_bytes, full_bytes)

    _finish(external, compact, thread, outcome, option_id="ctl:walk:N:2")


def test_legend_explains_every_flag_and_nothing_else(no_sockets):
    external = server.ExternalDecider()
    thread, outcome = _start_offer(external, _frame(), wait_timeout=WAIT_TIMEOUT)
    compact = external.frame_response(detail="compact", wait_timeout=0.0)[1]

    used = {flag for row in compact["options"] for flag in row["flags"]}
    assert used, "fixture must exercise flags"
    assert set(compact["legend"]) == used
    assert all(isinstance(text, str) and text for text in compact["legend"].values())
    assert used <= FLAG_VOCABULARY

    _finish(external, compact, thread, outcome)


def test_compact_grants_no_new_authority_and_leaks_no_executor_identity(no_sockets):
    external = server.ExternalDecider()
    thread, outcome = _start_offer(external, _frame(), wait_timeout=WAIT_TIMEOUT)

    compact = external.frame_response(detail="compact", wait_timeout=0.0)[1]
    rendered = json.dumps(compact)

    assert "field.walk" not in rendered
    assert "executor_ref" not in rendered
    assert "sha256:" not in rendered
    with pytest.raises(ValueError):
        external.choose({"frame_id": compact["frame_id"], "option_id": "diag:unknown"})

    _finish(external, compact, thread, outcome, option_id="talk:2")


def test_option_identity_and_handoff_hash_do_not_depend_on_detail(no_sockets):
    """The hash is computed from the full criterion, so `detail` cannot move option identity."""
    external = server.ExternalDecider()
    handoff = {"ownership": "hybrid", "escalation_reason": "hybrid_handoff", "timeout_s": 30}
    thread, outcome = _start_offer(
        external, _frame(), wait_timeout=WAIT_TIMEOUT, handoff_timeout=True, handoff=handoff
    )

    full = external.frame_response(wait_timeout=0.0)[1]
    compact = external.frame_response(detail="compact", wait_timeout=0.0)[1]

    assert full["handoff"]["option_set_hash"] == compact["handoff"]["option_set_hash"]
    assert full["frame_id"] == compact["frame_id"]
    assert full["handoff"]["snapshot"] == compact["handoff"]["snapshot"]
    assert [row["id"] for row in compact["options"]] == [row["id"] for row in full["options"]]

    external.choose({"frame_id": compact["frame_id"], "option_id": compact["options"][0]["id"]})
    thread.join(2)
    assert not thread.is_alive()
    assert "error" not in outcome, outcome.get("error")
    assert outcome["result"].option_id == compact["options"][0]["id"]


def test_unknown_detail_value_is_refused_not_ignored(no_sockets):
    external = server.ExternalDecider()
    thread, outcome = _start_offer(external, _frame(), wait_timeout=WAIT_TIMEOUT)

    code, body = _http_get(external, "/frame?detail=loud")
    assert code == 400
    assert "detail" in body["error"]
    served_code, served_body = _http_get(external, "/frame?detail=compact")
    assert served_code == 200
    assert served_body["detail"] == "compact"

    _finish(external, served_body, thread, outcome)


def test_all_options_and_refresh_follow_the_compact_shape(no_sockets):
    external = server.ExternalDecider()
    extra = Option(
        id="warp:31:3:1",
        label="Enter the door",
        legality=Legality.LEGAL,
        executor_ref="field.warp",
        facts={"target": {"kind": "warp"}, "steps": 2},
    )
    refreshed = _frame(all_options=(extra,), decision_id="dec-2")

    def refresh(_frame):
        if refresh.done:
            return None
        refresh.done = True
        return refreshed

    refresh.done = False
    thread, outcome = _start_offer(
        external, _frame(all_options=(extra,)), wait_timeout=WAIT_TIMEOUT
    )
    first = external.frame_response(all_options=True, detail="compact", wait_timeout=0.0)[1]

    assert {row["id"] for row in first["all_options"]} == {"warp:31:3:1"}
    assert all(
        set(row) == {"id", "label", "cost_steps", "flags", "filtered_reason"}
        for row in first["all_options"]
    )

    external.bind_pending_frame(refresh)
    _wait_until(
        lambda: external._frame is not None and external._frame["frame_id"] != first["frame_id"]
    )
    second = external.frame_response(all_options=True, detail="compact", wait_timeout=0.0)[1]

    assert second["frame_id"] != first["frame_id"]
    assert [row["id"] for row in second["options"]] == [row["id"] for row in first["options"]]
    assert all(set(row) == {"id", "label", "cost_steps", "flags"} for row in second["options"])
    assert set(second["legend"]) == {flag for row in second["options"] for flag in row["flags"]}

    _finish(external, second, thread, outcome)
