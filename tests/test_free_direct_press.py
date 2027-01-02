"""Free-mode direct press (#690, PR 1): ``press(direction, duration)`` without a candidate id.

The press resolves to the shared core walk control and runs through the real executor and its
RAM verifier. Synthetic RAM only: no ROM, no save, no network.
"""

import json
from types import SimpleNamespace

import pytest
from test_core_field_controls import FREE, _Field, _planner_blind, _start
from test_field_start_menu_entry import _ScriptedPerceiver
from test_served_diagnostics import _frame, _start_offer

from pokegent import app, server
from pokegent.actions._exec.executor import Executor
from pokegent.actions._exec.models import ActionStatus
from pokegent.actions._exec.registry import ExecutorRegistry, VerifierRegistry
from pokegent.actions.field import controls, direct, macros, verify
from pokegent.actions.field.builder import FieldBuilder
from pokegent.errors import ErrorCode
from pokegent.events import EventType
from pokegent.loop import Runner
from pokegent.options.models import ChoiceResult, DecisionFrame, Legality, Option
from pokegent.options.registry import BuildContext
from pokegent.pipeline import Observation, Perception, PerceptionKind
from pokegent.state.scenes import SceneResult
from pokegent.user_config import load_user_config
from tools import direct_action_trace

BATTLE = SceneResult(scene_id="battle.entering", confidence=1, detector="synthetic")
DIALOG = SceneResult(scene_id="dialog.advance", confidence=1, detector="synthetic")
YES_NO = SceneResult(scene_id="dialog.yes_no", confidence=1, detector="synthetic")


# -- request shape -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"direction": "left", "duration": 1}, ("W", 1)),
        ({"direction": "UP", "duration": 4}, ("N", 4)),
        ({"direction": "east", "duration": 3}, ("E", 3)),
        ({"direction": "down"}, ("S", 1)),
    ],
)
def test_press_requests_are_parsed_to_the_shared_walk_id(raw, expected):
    assert direct.parse_press(raw) == expected
    assert direct.parse_option_id(direct.option_id(*expected)) == expected


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {"direction": "a", "duration": 1},  # no confirm button through press
        {"direction": "start", "duration": 1},
        {"direction": "left", "duration": 0},
        {"direction": "left", "duration": 13},
        {"direction": "left", "duration": True},
        {"direction": "left", "duration": 1.5},
        {"direction": "left", "duration": 1, "button": "A"},
    ],
)
def test_malformed_or_non_dpad_requests_are_refused(raw):
    with pytest.raises(direct.PressRequestError):
        direct.parse_press(raw)


def test_only_canonical_walk_ids_count_as_a_press():
    assert direct.parse_option_id("ctl:walk:W:3") == ("W", 3)
    for other in ("ctl:walk:W:0", "ctl:walk:W:13", "ctl:walk:NE:1", "ctl:walk:W:01",
                  "ctl:press:a", "ctl:face:W", "warp:3:61:0"):  # fmt: skip
        assert direct.parse_option_id(other) is None


# -- through the real executor -----------------------------------------------------------------


def _without_left(monkeypatch):
    """The candidate generator offers every control except walking left (west)."""
    original = controls.control_options

    def no_left(snapshot, scene, *, start=True):
        return [
            o for o in original(snapshot, scene)
            if not (o.facts.get("control") == "walk" and o.facts.get("direction") == "W")
        ]  # fmt: skip

    monkeypatch.setattr(controls, "control_options", no_left)


class _Game(_Field):
    """The scripted field, plus tiles that start a battle, a dialog or a new map on arrival."""

    def __init__(self, snap, blocked=frozenset(), events=None, script_running=False):
        super().__init__(snap, blocked)
        self.scene = FREE
        self.events = dict(events or {})
        if script_running:
            ui = snap.ui
            script = ui.script.model_copy(update={"running": True})
            self.snap = snap.model_copy(update={"ui": ui.model_copy(update={"script": script})})

    def observe(self):
        return Observation(self.snap, self.scene)

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        held = super().tap(buttons, hold_frames, wait_frames)
        player = self.snap.map.player
        event = self.events.get((player.x, player.y))
        if event == "battle":
            self.scene = BATTLE
        elif event == "dialog":
            self.scene = DIALOG
        elif event == "warp":
            self._place(5, 5, "N", map_key=(3, 67))
        return held


class _Perceiver(_ScriptedPerceiver):
    """Builds the real field frame for revalidation (the candidate generator under test)."""

    def __init__(self, game, scene=None, frame=None):
        super().__init__(game.observe)
        self.game, self.scene, self.frame = game, scene, frame

    def perceive(self, decision_id="", confirm=True, **_kw):
        scene = self.scene or self.game.scene
        frame = self.frame or _field_frame(self.game.snap, scene, decision_id or "d1")
        return Perception(PerceptionKind.READY, self.game.snap, scene, frame)


def _field_frame(snap, scene=FREE, decision_id="d1"):
    draft = FieldBuilder(field_menu=False).build(BuildContext(snapshot=snap, scene=scene))
    return DecisionFrame.from_options(
        draft.options, decision_id=decision_id, run_id="r", snapshot_seq=snap.snapshot_seq,
        scene_id=scene.scene_id, scene_confidence=1.0,
        state_fingerprint=draft.state_fingerprint, context=draft.context,
    )  # fmt: skip


def _executor(game, perceiver=None):
    executors, verifiers = ExecutorRegistry(), VerifierRegistry()
    for spec in macros.executor_specs():
        executors.register(spec)
    for spec in verify.verifier_specs():
        verifiers.register(spec)
    return Executor(
        game, executors, verifiers, perceiver or _Perceiver(game),
        clock=lambda: 0.0, interrupt_requested=lambda: False,
    )  # fmt: skip


def _press(game, direction, duration, *, perceiver=None, frame=None):
    frame = frame or _field_frame(game.snap)
    adopted = direct.with_press(frame, direction, duration)
    option_id = direct.option_id(direction, duration)
    return frame, adopted, _executor(game, perceiver).execute(adopted, option_id)


def test_left_is_executed_and_verified_although_the_generator_does_not_offer_it(monkeypatch):
    _planner_blind(monkeypatch)
    _without_left(monkeypatch)
    game = _Game(_start())  # (20, 30) facing south
    frame, adopted, result = _press(game, "W", 1)

    assert "ctl:walk:W:1" not in frame.all_chooseable_ids()  # the generator lacks "left"
    assert "ctl:walk:E:1" in frame.all_chooseable_ids()  # ... but offers the other walks
    assert "ctl:walk:W:1" in adopted.chooseable_ids()
    assert result.status is ActionStatus.APPLIED, result.reason
    assert result.verified_outcome is True
    assert result.movement_outcome == direct.MOVED
    assert (game.snap.map.player.x, game.snap.map.player.y) == (19, 30)
    assert game.taps == ["left", "left"]  # one turn, one step: the shared walk executor


def test_an_offered_walk_and_a_press_share_one_executor_and_verifier(monkeypatch):
    _planner_blind(monkeypatch)
    game = _Game(_start())
    offered = _field_frame(game.snap).get("ctl:walk:W:4")
    pressed = direct.press_option("W", 4)
    assert offered.id == pressed.id
    assert (pressed.executor_ref, dict(pressed.executor_args), pressed.postcondition_ref) == (
        offered.executor_ref, dict(offered.executor_args), offered.postcondition_ref,
    )  # fmt: skip
    # Already offered: the entry is replaced by the press, never duplicated, so the press
    # still reports a movement outcome.
    frame = _field_frame(game.snap)
    adopted = direct.with_press(frame, "W", 4)
    assert sorted(adopted.all_chooseable_ids()) == sorted(frame.all_chooseable_ids())
    assert direct.is_direct(adopted.get("ctl:walk:W:4"))


def test_a_blocked_press_returns_blocked_not_success_and_no_retry(monkeypatch):
    _planner_blind(monkeypatch)
    _without_left(monkeypatch)
    game = _Game(_start(), blocked={(19, 30)})
    _frame_, _adopted, result = _press(game, "W", 4)

    assert result.status is not ActionStatus.APPLIED
    assert result.error_code is ErrorCode.E_POSTCONDITION_NOT_MET
    assert result.failure_reason == "blocked"
    assert result.movement_outcome == direct.BLOCKED
    assert (game.snap.map.player.x, game.snap.map.player.y) == (20, 30)
    assert game.taps == ["left", "left"]  # one turn, one refused step: the walk stops there


@pytest.mark.parametrize(
    ("event", "outcome", "scene"),
    [
        ("battle", direct.BATTLE_STARTED, "battle.entering"),
        ("dialog", direct.DIALOG_STARTED, "dialog.advance"),
        ("warp", direct.MAP_CHANGED, "field.free"),
    ],
)
def test_the_press_ends_when_the_game_takes_over(event, outcome, scene, monkeypatch):
    _planner_blind(monkeypatch)
    game = _Game(_start(), events={(18, 30): event})
    _frame_, _adopted, result = _press(game, "W", 4)

    assert result.movement_outcome == outcome, (result.status, result.reason)
    assert game.scene.scene_id == scene
    # Turn, two steps; the walk never continues past the takeover (4 were requested).
    assert game.taps == ["left", "left", "left"]


def test_a_press_while_a_script_runs_is_rejected_without_input(monkeypatch):
    _planner_blind(monkeypatch)
    game = _Game(_start(), script_running=True)
    frame, _adopted, result = _press(game, "W", 1)

    assert not any(o.id.startswith("ctl:walk:") for o in frame.options)
    assert result.status is ActionStatus.REJECTED
    assert result.error_code is ErrorCode.E_NOT_CHOOSEABLE
    assert "direct press refused" in result.reason
    assert result.movement_outcome == direct.REJECTED
    assert game.taps == [] and game.frames == 0


@pytest.mark.parametrize("scene", [DIALOG, YES_NO, BATTLE])
def test_a_press_outside_the_free_field_is_rejected_without_input(scene, monkeypatch):
    """No confirmation or battle input can be reached through press: zero input, typed reason."""
    _planner_blind(monkeypatch)
    game = _Game(_start())
    game.scene = scene
    held = Option(id="dialog:advance", label="Advance", legality=Legality.LEGAL,
                  executor_ref="test.none")  # fmt: skip
    frame = DecisionFrame.from_options(
        (held,), decision_id="d1", run_id="r", snapshot_seq=game.snap.snapshot_seq,
        scene_id=scene.scene_id, scene_confidence=1.0, state_fingerprint="sha256:" + "0" * 64,
    )  # fmt: skip
    perceiver = _Perceiver(game, scene=scene, frame=frame)
    _frame_, _adopted, result = _press(game, "W", 1, perceiver=perceiver, frame=frame)

    assert result.status is ActionStatus.REJECTED
    assert "not a free field movement scene" in result.reason
    assert result.movement_outcome == direct.REJECTED
    assert game.taps == []


def test_a_builder_verdict_that_the_walk_is_unavailable_still_wins(monkeypatch):
    _planner_blind(monkeypatch)
    game = _Game(_start())
    frame = _field_frame(game.snap)
    unavailable = Option(id="ctl:walk:W:1", label="no", legality=Legality.UNAVAILABLE,
                         executor_ref=controls.WALK)  # fmt: skip
    rebuilt = frame.model_copy(update={
        "options": tuple(o for o in frame.options if o.id != "ctl:walk:W:1"),
        "diagnostics": (unavailable,),
    })  # fmt: skip
    perceiver = _Perceiver(game, frame=rebuilt)
    decided = frame.model_copy(update={
        "options": tuple(o for o in frame.options if o.id != "ctl:walk:W:1"),
    })  # fmt: skip
    _frame_, _adopted, result = _press(game, "W", 1, perceiver=perceiver, frame=decided)
    assert result.status is ActionStatus.REJECTED and game.taps == []


# -- the agent bridge --------------------------------------------------------------------------


@pytest.fixture
def no_sockets(monkeypatch):
    monkeypatch.setattr(
        server, "ThreadingHTTPServer",
        lambda *args: SimpleNamespace(
            server_address=("127.0.0.1", 19760), serve_forever=lambda: None,
            shutdown=lambda: None, server_close=lambda: None,
        ),
    )  # fmt: skip


def test_the_bridge_accepts_press_only_in_free_mode(no_sockets):
    selector = server.ExternalDecider()
    thread, _outcome = _start_offer(selector, _frame(), wait_timeout=5.0)
    body = selector.frame_response(wait_timeout=0.0)[1]
    assert "free_actions" not in body
    with pytest.raises(ValueError, match="free mode"):
        selector.choose({"frame_id": body["frame_id"], "press": {"direction": "left"}})
    selector.choose({"frame_id": body["frame_id"], "option_id": body["options"][0]["id"]})
    thread.join(2)


def test_a_free_mode_press_is_queued_as_the_shared_walk_id(no_sockets):
    external = server.ExternalDecider(free_actions=True)
    thread, outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    assert body["free_actions"]["press"]["directions"] == ["up", "down", "left", "right"]

    for bad in (
        {"frame_id": body["frame_id"], "press": {"direction": "a"}, "evidence": "text"},
        {
            "frame_id": body["frame_id"],
            "press": {"direction": "left", "duration": 20},
            "evidence": "text",
        },
        {
            "frame_id": body["frame_id"],
            "press": {"direction": "left"},
            "option_id": "sign",
            "evidence": "text",
        },
    ):
        with pytest.raises(ValueError):
            external.choose(bad)
    with pytest.raises(LookupError):
        external.choose(
            {"frame_id": "external-999", "press": {"direction": "left"}, "evidence": "text"}
        )

    reply = external.choose(
        {
            "frame_id": body["frame_id"],
            "press": {"direction": "left", "duration": 2},
            "evidence": "text",
        }
    )
    assert external._frame is not None
    served = external._frame[server._CAPTURE_IDENTITY_KEY]
    assert reply == {
        "accepted": True, "frame_id": body["frame_id"], "option_id": "ctl:walk:W:2",
        "action": "press", "status": "queued", "evidence": "text_only",
        "decision_id": served["decision_id"], "snapshot_seq": served["snapshot_seq"],
        "restore_epoch": served["restore_epoch"],
        "proves": server._PRESS_PROVES["text_only"],
    }  # fmt: skip
    thread.join(2)
    assert outcome["result"].option_id == "ctl:walk:W:2"
    request = external.take_direct_request()
    assert request is not None
    assert {k: request[k] for k in ("action", "direction", "duration", "evidence")} == {
        "action": "press", "direction": "W", "duration": 2, "evidence": "text_only"
    }  # fmt: skip
    assert request["decision_id"] == reply["decision_id"]
    assert external.take_direct_request() is None  # consumed once


def test_the_outcome_feedback_names_the_movement_result(no_sockets):
    external = server.ExternalDecider(free_actions=True)
    result = SimpleNamespace(
        status=ActionStatus.UNCERTAIN, option_id="ctl:walk:W:1", verified_outcome=False,
        reason="blocked", dialog_text=(), movement_outcome=direct.BLOCKED,
    )  # fmt: skip
    external.record_action_result(None, result)
    assert external._outcome["movement_outcome"] == "blocked"
    assert external._outcome["applied"] is False


# -- the runner's three-stage log --------------------------------------------------------------


class _Events:
    def __init__(self):
        self.seen = []

    def __call__(self, type, **kw):
        self.seen.append((type, kw))


def _runner(decider):
    events = _Events()
    return SimpleNamespace(decider=decider, _emit=events), events


def _selector_frame():
    walk_e = direct.press_option("E", 1).model_copy(update={"facts": {"core_control": True}})
    return DecisionFrame.from_options(
        (walk_e,), decision_id="d1", run_id="r", snapshot_seq=1, scene_id="field.free",
        scene_confidence=1.0, state_fingerprint="sha256:" + "0" * 64,
    )  # fmt: skip


def test_the_runner_adopts_a_press_and_logs_the_request():
    decider = SimpleNamespace(
        free_actions=True,
        take_direct_request=lambda: {"action": "press", "direction": "W", "duration": 1},
    )
    runner, events = _runner(decider)
    frame = _selector_frame()
    choice = ChoiceResult(option_id="ctl:walk:W:1", provider_id="agent")
    adopted = Runner._adopt_direct_request(runner, frame, choice)

    assert "ctl:walk:W:1" in adopted.chooseable_ids()
    assert direct.is_direct(adopted.get("ctl:walk:W:1"))
    [(kind, kw)] = events.seen
    assert kind is EventType.DIRECT_ACTION_REQUESTED
    assert kw["details"]["offered"] is False and kw["details"]["direction"] == "W"


def test_the_runner_ignores_press_without_free_mode_or_from_another_provider():
    frame = _selector_frame()
    choice = ChoiceResult(option_id="ctl:walk:W:1", provider_id="agent")
    request = {"action": "press", "direction": "W", "duration": 1}
    off, events = _runner(SimpleNamespace(free_actions=False, take_direct_request=lambda: request))
    assert Runner._adopt_direct_request(off, frame, choice) is frame and not events.seen
    on, events = _runner(SimpleNamespace(free_actions=True, take_direct_request=lambda: request))
    system_one = ChoiceResult(option_id="ctl:walk:W:1", provider_id="system1")
    assert Runner._adopt_direct_request(on, frame, system_one) is frame and not events.seen


def test_the_runner_logs_rejection_and_verified_outcome_separately():
    frame = direct.with_press(_selector_frame(), "W", 1)
    runner, events = _runner(SimpleNamespace())
    rejected = SimpleNamespace(status=ActionStatus.REJECTED, reason="direct press refused: x",
                               error_code=ErrorCode.E_NOT_CHOOSEABLE,
                               movement_outcome=direct.REJECTED)  # fmt: skip
    Runner._log_direct_result(runner, frame, "ctl:walk:W:1", rejected)
    assert [(k, kw["outcome"]) for k, kw in events.seen] == [
        (EventType.DIRECT_ACTION_RESOLVED, "rejected"),
    ]
    assert events.seen[0][1]["details"]["reason"] == "direct press refused: x"

    events.seen.clear()
    moved = SimpleNamespace(status=ActionStatus.APPLIED, reason="", error_code=None,
                            verified_outcome=True, interrupted_scene=None, failure_reason=None,
                            movement_outcome=direct.MOVED)  # fmt: skip
    Runner._log_direct_result(runner, frame, "ctl:walk:W:1", moved)
    assert [(k, kw["outcome"]) for k, kw in events.seen] == [
        (EventType.DIRECT_ACTION_RESOLVED, "accepted"),
        (EventType.DIRECT_ACTION_OUTCOME, "moved"),
    ]
    # An ordinary (offered) option produces no direct-action log at all.
    events.seen.clear()
    Runner._log_direct_result(runner, _selector_frame(), "ctl:walk:E:1", moved)
    assert events.seen == []


# -- configuration -----------------------------------------------------------------------------


def test_free_actions_is_an_agent_only_boolean(tmp_path):
    def load(text):
        path = tmp_path / "pokegent.yaml"
        path.write_text(text, encoding="utf-8")
        return load_user_config(path)

    assert load("decider: agent\nexternal:\n  free_actions: true\n")["external"]["free_actions"]
    with pytest.raises(ValueError, match="boolean"):
        load("decider: agent\nexternal:\n  free_actions: 'yes'\n")
    with pytest.raises(ValueError, match="requires decider: agent"):
        load("decider: hybrid\nexternal:\n  free_actions: true\n")


def test_build_decider_refuses_free_actions_outside_agent_mode(no_sockets):
    with pytest.raises(app.AppError, match="requires --decider agent"):
        app.build_decider("hybrid", config_raw={"external": {"free_actions": True}},
                          events=None, out_dir=None)  # fmt: skip
    # The guard is applied before the local deciders are dispatched, never after: `first` and
    # `forced` used to be returned before the config was even read (#690 review).
    for kind in ("first", "forced"):
        with pytest.raises(app.AppError, match="requires --decider agent"):
            app.build_decider(
                kind, config_raw={"external": {"free_actions": True}}, events=None, out_dir=None,
            )  # fmt: skip
    decider, _warnings, closer = app.build_decider(
        "agent", config_raw={"external": {"free_actions": True}}, events=None, out_dir=None,
    )  # fmt: skip
    try:
        assert decider.free_actions is True
    finally:
        closer()


# -- old vs new contract trace (offline tooling for the stuck-save comparison) -------------------


def _write_events(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def test_the_trace_attributes_each_press_to_model_validator_or_executor(tmp_path, capsys):
    old = _write_events(tmp_path / "old.jsonl", [
        {"type": "decision.agent.completed", "request_id": "d1"},
        {"type": "option.rejected", "request_id": "d2", "outcome": "E_CHOICE_NOT_IN_FRAME"},
        {"type": "progress.stuck", "request_id": "d3"},
    ])  # fmt: skip
    new = _write_events(tmp_path / "new.jsonl", [
        {"type": "action.direct.requested", "request_id": "d1", "scene_id": "field.free",
         "details": {"direction": "W", "duration": 1, "offered": False}},
        {"type": "action.direct.resolved", "request_id": "d1", "outcome": "accepted"},
        {"type": "action.direct.outcome", "request_id": "d1", "outcome": "map_changed"},
        {"type": "action.direct.requested", "request_id": "d2",
         "details": {"direction": "N", "duration": 2, "offered": True}},
        {"type": "action.direct.resolved", "request_id": "d2", "outcome": "rejected",
         "details": {"reason": "direct press refused: not a free field movement scene"}},
        {"type": "action.direct.requested", "request_id": "d3",
         "details": {"direction": "E", "duration": 1, "offered": False}},
        {"type": "action.direct.resolved", "request_id": "d3", "outcome": "accepted"},
        {"type": "action.direct.outcome", "request_id": "d3", "outcome": "blocked"},
    ])  # fmt: skip
    assert direct_action_trace.main([f"old={old}", f"new={new}"]) == 0
    value = json.loads(capsys.readouterr().out)
    assert value["runs"]["old"]["counts"] == {
        "agent_decisions": 1, "options_rejected": 1, "stuck_verdicts": 1,
    }  # fmt: skip
    run = value["runs"]["new"]
    assert run["counts"]["press_requested"] == 3
    assert run["press_outcomes"] == {"blocked": 1, "map_changed": 1}
    assert run["press_rejections"] == {"direct press refused: not a free field movement scene": 1}
    assert run["effective_presses_not_offered"] == 1  # d1; d3 was blocked
    assert [p.get("outcome", p.get("resolved")) for p in run["presses"]] == [
        "map_changed",
        "rejected",
        "blocked",
    ]


def test_the_trace_refuses_bad_input_without_echoing_it(tmp_path, capsys):
    bad = tmp_path / "bad.jsonl"
    bad.write_text("not json secret-token\n", encoding="utf-8")
    assert direct_action_trace.main([f"run={bad}"]) == 2
    err = capsys.readouterr().err
    assert "not JSON" in err and "secret-token" not in err
    assert direct_action_trace.main([f"a={bad}", f"a={bad}"]) == 2


# -- one accepted intent per served frame ------------------------------------------------------


def test_a_second_intent_for_the_same_frame_is_refused(no_sockets):
    """The frame token admits exactly one action: no second overwrite, no second input."""
    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    external.choose(
        {"frame_id": body["frame_id"], "press": {"direction": "left"}, "evidence": "text"}
    )

    with pytest.raises(server.IntentRefused, match="already accepted") as refused:
        external.choose({"frame_id": body["frame_id"], "option_id": body["options"][0]["id"]})
    assert refused.value.intent == {
        "frame_id": body["frame_id"], "action": "press", "option_id": "ctl:walk:W:1",
    }  # fmt: skip
    with pytest.raises(server.IntentRefused, match="already accepted"):
        external.choose(
            {"frame_id": body["frame_id"], "press": {"direction": "right"}, "evidence": "text"}
        )

    assert external._choice == "ctl:walk:W:1"  # the first intent still stands
    thread.join(2)
    assert _outcome["result"].option_id == "ctl:walk:W:1"


def test_an_identical_intent_replay_keeps_the_first_admission(no_sockets):
    """A retried identical request is idempotent, not a second admission."""
    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    request = {
        "frame_id": body["frame_id"],
        "press": {"direction": "left", "duration": 2},
        "evidence": "text",
    }
    first = external.choose(request)

    assert external.choose(request) == first
    assert external._choice == "ctl:walk:W:2"
    thread.join(2)


def test_choosing_the_same_option_twice_stays_idempotent(no_sockets):
    """The queued choose is idempotent; a different live-frame choose keeps #664 first-wins.

    The rejection below is main's first-wins answer for a different choose on the same
    live frame (#664); the one-intent-per-frame conflict (IntentRefused) is exercised by
    the press tests, since ``press`` is the intent that shares the admission record.
    """
    external = server.ExternalDecider()
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    request = {"frame_id": body["frame_id"], "option_id": body["options"][0]["id"]}

    first = external.choose(request)
    assert external.choose(request) == first
    with pytest.raises(LookupError, match="already queued"):
        external.choose({"frame_id": body["frame_id"], "option_id": body["options"][-1]["id"]})
    assert external._choice == first["option_id"]
    thread.join(2)


def test_a_conflicting_intent_is_reported_as_a_conflict_on_the_wire(no_sockets):
    """The refusal is translated to 409 carrying the intent that owns the frame."""
    refused = server.IntentRefused(
        "an action was already accepted for this frame",
        {"frame_id": "external-7", "action": "press", "option_id": "ctl:walk:W:1"},
    )
    code, payload = server._intent_refused_response(refused)
    assert code == 409
    assert payload["error"] == "decision already accepted"
    assert payload["accepted"] is False
    assert payload["accepted_intent"] == {
        "frame_id": "external-7", "action": "press", "option_id": "ctl:walk:W:1",
    }  # fmt: skip


# -- the press is bound to the decision it was served for --------------------------------------


def test_a_press_refuses_a_stale_capture_identity(no_sockets):
    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    identity = dict(external._frame[server._CAPTURE_IDENTITY_KEY], snapshot_seq=0)
    external._frame[server._CAPTURE_IDENTITY_KEY] = identity

    with pytest.raises(ValueError, match="capture identity"):
        external.choose(
            {"frame_id": body["frame_id"], "press": {"direction": "left"}, "evidence": "text"}
        )
    assert external._choice is None
    thread.join(2)


def test_a_press_refuses_evidence_bound_to_another_decision(no_sockets):
    from test_capture_evidence import Source, identity, pair

    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    assert external._frame is not None
    served = identity()
    external._frame[server._CAPTURE_IDENTITY_KEY] = served
    external._capture_identity = served
    foreign = pair(int(served["snapshot_seq"]) + 1, int(served["restore_epoch"]))
    external._frame[server._CAPTURE_EVIDENCE_KEY] = server.bind_evidence(
        server.capture_pair(Source(foreign)),
        decision_id=served["decision_id"],
        run_id=served["run_id"],
        snapshot_seq=foreign.snapshot.frame,
        restore_epoch=served["restore_epoch"],
        state_fingerprint=served["state_fingerprint"],
    )

    with pytest.raises(ValueError, match="capture"):
        external.choose(
            {"frame_id": body["frame_id"], "press": {"direction": "left"}, "evidence": "text"}
        )
    assert external._choice is None
    thread.join(2)


def test_a_press_records_whether_a_capture_was_bound(no_sockets):
    """Text mode is an explicit choice: no evidence bound, the press still admits the input."""
    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    reply = external.choose(
        {"frame_id": body["frame_id"], "press": {"direction": "left"}, "evidence": "text"}
    )

    assert reply["evidence"] == "text_only"
    assert reply["proves"] == server._PRESS_PROVES["text_only"]
    request = external.take_direct_request()
    assert request is not None
    assert request["evidence"] == "text_only"
    assert request["decision_id"] == reply["decision_id"]
    thread.join(2)


def test_a_press_accepts_evidence_that_matches_the_served_decision(no_sockets):
    from test_capture_evidence import Source, identity, pair

    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    assert external._frame is not None
    served = identity()
    external._frame[server._CAPTURE_IDENTITY_KEY] = served
    external._capture_identity = served
    bound = pair(int(served["snapshot_seq"]), int(served["restore_epoch"]))
    external._frame[server._CAPTURE_EVIDENCE_KEY] = server.bind_evidence(
        server.capture_pair(Source(bound)),
        decision_id=served["decision_id"],
        run_id=served["run_id"],
        snapshot_seq=bound.snapshot.frame,
        restore_epoch=served["restore_epoch"],
        state_fingerprint=served["state_fingerprint"],
    )

    reply = external.choose(
        {
            "frame_id": body["frame_id"],
            "press": {"direction": "left"},
            "evidence": "vision",
            "capture": {
                "decision_id": served["decision_id"],
                "snapshot_seq": served["snapshot_seq"],
                "restore_epoch": served["restore_epoch"],
            },
        }
    )
    assert reply == {
        "accepted": True, "frame_id": body["frame_id"], "option_id": "ctl:walk:W:1",
        "action": "press", "status": "queued", "evidence": "bound",
        "decision_id": served["decision_id"], "snapshot_seq": served["snapshot_seq"],
        "restore_epoch": served["restore_epoch"],
        "proves": server._PRESS_PROVES["bound"],
    }  # fmt: skip
    thread.join(2)


# -- the evidence mode is explicit, and vision proves the served frame ---------------------------


def test_a_press_without_an_evidence_mode_is_refused(no_sockets):
    """No silent downgrade: the server has to be told whether the press was read from the frame."""
    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    with pytest.raises(ValueError, match="explicit evidence"):
        external.choose({"frame_id": body["frame_id"], "press": {"direction": "left"}})
    assert external._choice is None
    thread.join(2)


def test_a_vision_press_must_name_the_capture_it_was_read_from(no_sockets):
    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    with pytest.raises(ValueError, match="requires the capture identity"):
        external.choose(
            {"frame_id": body["frame_id"], "press": {"direction": "left"}, "evidence": "vision"}
        )
    assert external._choice is None
    thread.join(2)


def test_text_evidence_must_not_carry_a_capture(no_sockets):
    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    with pytest.raises(ValueError, match="must not carry a capture"):
        external.choose(
            {
                "frame_id": body["frame_id"],
                "press": {"direction": "left"},
                "evidence": "text",
                "capture": {"decision_id": "d1", "snapshot_seq": 1, "restore_epoch": 0},
            }
        )
    assert external._choice is None
    thread.join(2)


def test_a_vision_press_from_an_old_capture_is_refused(no_sockets):
    """A press read from an older observation cannot ride the fresher decision's token."""
    from test_capture_evidence import Source, identity, pair

    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    assert external._frame is not None
    served = identity()
    external._frame[server._CAPTURE_IDENTITY_KEY] = served
    external._capture_identity = served
    current = pair(int(served["snapshot_seq"]), int(served["restore_epoch"]))
    external._frame[server._CAPTURE_EVIDENCE_KEY] = server.bind_evidence(
        server.capture_pair(Source(current)),
        decision_id=served["decision_id"],
        run_id=served["run_id"],
        snapshot_seq=current.snapshot.frame,
        restore_epoch=served["restore_epoch"],
        state_fingerprint=served["state_fingerprint"],
    )

    with pytest.raises(ValueError, match="does not match the served decision"):
        external.choose(
            {
                "frame_id": body["frame_id"],
                "press": {"direction": "left"},
                "evidence": "vision",
                "capture": {
                    "decision_id": served["decision_id"],
                    "snapshot_seq": int(served["snapshot_seq"]) - 1,
                    "restore_epoch": served["restore_epoch"],
                },
            }
        )
    assert external._choice is None
    thread.join(2)


def test_a_vision_press_is_refused_after_a_restore(no_sockets):
    """A reset moves the restore epoch: the pre-reset capture is no longer this decision's."""
    from test_capture_evidence import Source, identity, pair

    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    assert external._frame is not None
    served = identity()
    external._frame[server._CAPTURE_IDENTITY_KEY] = served
    external._capture_identity = served
    before_restore = pair(int(served["snapshot_seq"]), int(served["restore_epoch"]))
    external._frame[server._CAPTURE_EVIDENCE_KEY] = server.bind_evidence(
        server.capture_pair(Source(before_restore)),
        decision_id=served["decision_id"],
        run_id=served["run_id"],
        snapshot_seq=before_restore.snapshot.frame,
        restore_epoch=served["restore_epoch"],
        state_fingerprint=served["state_fingerprint"],
    )

    with pytest.raises(ValueError, match="does not match the served decision"):
        external.choose(
            {
                "frame_id": body["frame_id"],
                "press": {"direction": "left"},
                "evidence": "vision",
                "capture": {
                    "decision_id": served["decision_id"],
                    "snapshot_seq": served["snapshot_seq"],
                    "restore_epoch": int(served["restore_epoch"]) + 1,
                },
            }
        )
    assert external._choice is None
    thread.join(2)


def test_a_vision_press_needs_a_served_capture(no_sockets):
    """A correct capture claim cannot invent evidence the server never served."""
    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    assert external._frame is not None
    served = external._frame[server._CAPTURE_IDENTITY_KEY]
    with pytest.raises(ValueError, match="serves no usable capture"):
        external.choose(
            {
                "frame_id": body["frame_id"],
                "press": {"direction": "left"},
                "evidence": "vision",
                "capture": {
                    "decision_id": served["decision_id"],
                    "snapshot_seq": served["snapshot_seq"],
                    "restore_epoch": served["restore_epoch"],
                },
            }
        )
    assert external._choice is None
    thread.join(2)


# -- the outcome is the evidence, not the intention --------------------------------------------


def _obs(scene_id, *, group=3, number=64, x=20, y=30):
    identity = SimpleNamespace(group=group, number=number)
    player = SimpleNamespace(x=x, y=y, position_consistent=True)
    snapshot = SimpleNamespace(map=SimpleNamespace(identity=identity, player=player))
    return SimpleNamespace(snapshot=snapshot, scene=SimpleNamespace(scene_id=scene_id))


def _outcome_result(status, *, verified, failure_reason=None, reason=""):
    return SimpleNamespace(
        status=ActionStatus(status), verified_outcome=verified,
        failure_reason=failure_reason, reason=reason,
    )  # fmt: skip


def test_a_coordinate_change_alone_is_not_a_verified_move():
    before, after = _obs(FREE.scene_id), _obs(FREE.scene_id, x=19)
    unverified = _outcome_result("uncertain", verified=False)
    assert direct.classify(before, after, unverified) == direct.UNVERIFIED
    verified = _outcome_result("applied", verified=True)
    assert direct.classify(before, after, verified) == direct.MOVED


def test_no_displacement_separates_a_wall_from_an_executor_failure():
    before = after = _obs(FREE.scene_id)
    assert (
        direct.classify(
            before, after, _outcome_result("uncertain", verified=False, failure_reason="blocked")
        )
        == direct.BLOCKED
    )
    assert direct.classify(
        before, after,
        _outcome_result("timed_out", verified=False, failure_reason="endpoint_unavailable"),
    ) == direct.FAILED  # fmt: skip
    assert direct.classify(before, after, _outcome_result("uncertain", verified=False)) == (
        direct.UNVERIFIED
    )


def test_a_transition_scene_is_only_a_map_change_with_a_readable_destination():
    before = _obs(FREE.scene_id)
    assert (
        direct.classify(
            before, _obs("field.map_transition"), _outcome_result("timed_out", verified=False)
        )
        == direct.TRANSITION
    )
    assert "transition" in direct.OUTCOMES and "failed" in direct.OUTCOMES


def test_a_verified_read_under_the_fade_is_still_a_transition():
    """A load in progress is not an arrival, verified or not (#690 review).

    ``field.map_transition`` means the destination is not readable yet, so a differing map key
    read under the fade is the load itself. The existing walk verifier can return true the
    moment a key differs, so a verified mid-transition read used to be reported as
    ``map_changed`` -- a confirmed arrival the client would act on while the map is still
    loading. Contracts section 23.5: ``map_changed`` is a destination read on a settled
    movement scene; anything read mid-transition stays ``transition``.
    """
    before = _obs(FREE.scene_id)
    mid = _obs("field.map_transition", group=3, number=67, x=5, y=5)
    assert direct.classify(before, mid, _outcome_result("applied", verified=True)) == (
        direct.TRANSITION
    )
    # Positive control: the same displacement, read once the fade is over, is an arrival.
    landed = _obs(FREE.scene_id, group=3, number=67, x=5, y=5)
    assert direct.classify(before, landed, _outcome_result("applied", verified=True)) == (
        direct.MAP_CHANGED
    )


def test_the_walk_verifier_does_not_confirm_an_arrival_mid_transition():
    """The verifier must not end the wait on a key that changed under the fade (#690 review).

    ``moved`` is the walk postcondition: returning true there sets ``verified_outcome`` and
    stops the settle wait immediately, which is what let a mid-load screen be classified as a
    verified arrival. It has to keep polling; if the load never lands, the outcome is
    ``transition``, decided by ``direct.classify``, not a success.
    """
    from pokegent.actions.field import controls

    loading = SimpleNamespace(
        scene=SimpleNamespace(scene_id="field.map_transition"),
        before=_obs(FREE.scene_id).snapshot,
        after=_obs("field.map_transition", group=3, number=67, x=5, y=5).snapshot,
    )
    assert controls.moved(loading) is False
    # Positive control: the same displacement on a settled movement scene is movement.
    landed = SimpleNamespace(
        scene=SimpleNamespace(scene_id=FREE.scene_id),
        before=_obs(FREE.scene_id).snapshot,
        after=_obs(FREE.scene_id, group=3, number=67, x=5, y=5).snapshot,
    )
    assert controls.moved(landed) is True


def test_a_readable_destination_without_verification_is_not_an_arrival():
    """A different map readable under the fade is travel in progress, not an arrival.

    The walk verifier can fail while the destination is already readable (a timeout in the middle
    of the fade), and a map read is not a confirmation that the avatar arrived where it asked to
    go. Contracts section 23.5: `map_changed` requires the verifier to confirm the displacement,
    so the unconfirmed case has to stay `transition` -- never a success on ambiguity, never a
    wall either.
    """
    before = _obs(FREE.scene_id)
    moved_map = _obs("field.map_transition", group=3, number=67, x=5, y=5)
    timed_out = _outcome_result(
        "timed_out",
        verified=False,
        failure_reason="field.core_moved not met (frame_limit)",
    )
    assert direct.classify(before, moved_map, timed_out) == direct.TRANSITION
    # On the same map the same unconfirmed read stays unverified, never `moved`.
    same_map = _obs(FREE.scene_id, x=13, y=27)
    assert direct.classify(before, same_map, timed_out) == direct.UNVERIFIED


def test_a_changed_map_under_a_takeover_scene_is_interrupted_not_an_arrival():
    """A verified read on a different map still needs a settled movement scene.

    The walk verifier returns `after.usable` for a takeover scene such as `menu.open`, so a
    verified result can coexist with a scene that owns the frame. With the map changed as well,
    calling that `map_changed` hands the agent a success while a menu waits for an answer
    (contracts section 23.5: `map_changed` is a settled arrival).
    """
    before = _obs(FREE.scene_id)
    arrived = {"group": 3, "number": 67, "x": 5, "y": 5}
    verified = _outcome_result("applied", verified=True)
    menu_after_warps = _obs("menu.open", **arrived)
    assert direct.classify(before, menu_after_warps, verified) == direct.INTERRUPTED
    # The same takeover on the same map is already interrupted.
    assert direct.classify(before, _obs("menu.open", x=13, y=27), verified) == direct.INTERRUPTED
    # A settled movement scene on the new map is still the arrival.
    assert direct.classify(before, _obs(FREE.scene_id, **arrived), verified) == direct.MAP_CHANGED


# -- the real executor and verifier across a map load -------------------------------------------


TRANSITION = SceneResult(scene_id="field.map_transition", confidence=1, detector="synthetic")


class _LoadGame(_Game):
    """A warp at (20, 29) whose destination reads under the fade and only lands afterwards.

    ``fade=None`` keeps the fade up forever (a load that never settles); ``cut=DIALOG`` ends it
    with a scene that owns the next decision.
    """

    def __init__(self, snap, *, fade=4, cut=None):
        super().__init__(snap, events={(20, 29): "warp"})
        self.fade, self.cut = fade, cut
        self.loading = False
        self.fade_seen = 0
        self.landed = False

    def tap(self, buttons, hold_frames=2, wait_frames=1):
        ident = self.snap.map.identity
        held = super().tap(buttons, hold_frames, wait_frames)
        now = self.snap.map.identity
        if (now.group, now.number) != (ident.group, ident.number):
            self.loading = True  # the step crossed into the warp tile
        return held

    def observe(self):
        if not self.loading:
            return Observation(self.snap, self.scene)
        if self.cut is not None:
            self.loading = False
            return Observation(self.snap, self.cut)
        if self.fade is None or self.fade_seen < self.fade:
            self.fade_seen += 1
            return Observation(self.snap, TRANSITION)
        self.loading = False
        self.landed = True
        return Observation(self.snap, FREE)


def _press_into_a_load(**kw):
    game = _LoadGame(_start(), **kw)
    _frame, _adopted, result = _press(game, "N", 1)
    return game, result


def test_a_load_that_settles_is_one_press_and_a_verified_arrival(monkeypatch):
    """Executor + walk verifier over a real fade: the arrival is confirmed only once settled."""
    _planner_blind(monkeypatch)
    game, result = _press_into_a_load(fade=6)

    assert result.status is ActionStatus.APPLIED, result.reason
    assert result.verified_outcome is True
    assert result.movement_outcome == direct.MAP_CHANGED
    assert game.fade_seen >= 2 and game.landed  # the verifier polled through the fade
    assert game.taps == ["up", "up"]  # one turn, one step: no input during the transition
    assert [s.kind for s in result.input_trace].count("tap") == 2  # the fade added no input


def test_a_load_that_never_lands_is_a_transition_not_a_success(monkeypatch):
    """The discriminating control: a differing map key under the fade is the load, not arrival."""
    _planner_blind(monkeypatch)
    game, result = _press_into_a_load(fade=None)

    assert result.status is not ActionStatus.APPLIED
    assert result.verified_outcome is not True
    assert result.movement_outcome == direct.TRANSITION
    assert game.fade_seen >= 2 and not game.landed
    assert game.taps == ["up", "up"]  # the fade is waited out with no input


def test_a_load_cut_by_a_dialog_is_typed_as_the_dialog_not_an_arrival(monkeypatch):
    _planner_blind(monkeypatch)
    game, result = _press_into_a_load(cut=DIALOG)

    assert result.movement_outcome == direct.DIALOG_STARTED
    assert result.movement_outcome != direct.MAP_CHANGED
    assert game.taps == ["up", "up"]


# -- replay identity is the whole press: mode, capture claim and the walk -----------------------


def _served_decision_with_capture(external):
    """Bind a usable capture to the served frame; returns the served identity triple."""
    from test_capture_evidence import Source, identity, pair

    served = identity()
    external._frame[server._CAPTURE_IDENTITY_KEY] = served
    external._capture_identity = served
    bound = pair(int(served["snapshot_seq"]), int(served["restore_epoch"]))
    external._frame[server._CAPTURE_EVIDENCE_KEY] = server.bind_evidence(
        server.capture_pair(Source(bound)),
        decision_id=served["decision_id"],
        run_id=served["run_id"],
        snapshot_seq=bound.snapshot.frame,
        restore_epoch=served["restore_epoch"],
        state_fingerprint=served["state_fingerprint"],
    )
    return {
        name: served[name]
        for name in ("decision_id", "snapshot_seq", "restore_epoch")
    }  # fmt: skip


def test_a_changed_evidence_mode_is_a_conflict_not_a_replay(no_sockets):
    """A text press and a vision press are different intents, even for the same walk."""
    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    claim = _served_decision_with_capture(external)
    text_request = {
        "frame_id": body["frame_id"],
        "press": {"direction": "left"},
        "evidence": "text",
    }
    first = external.choose(text_request)
    assert first["evidence"] == "text_only"

    with pytest.raises(server.IntentRefused, match="already accepted") as refused:
        external.choose(
            {
                "frame_id": body["frame_id"],
                "press": {"direction": "left"},
                "evidence": "vision",
                "capture": claim,
            }
        )
    assert refused.value.intent["option_id"] == "ctl:walk:W:1"
    assert external._choice == "ctl:walk:W:1"
    assert external.choose(text_request) == first  # the accepted identity still replays
    thread.join(2)


def test_a_non_string_evidence_mode_is_a_shape_error(no_sockets):
    """An unhashable or non-text mode is a refused request, never a TypeError."""
    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    for bad in (["text"], {"mode": "text"}, 1, 1.5, True):
        with pytest.raises(ValueError, match="explicit evidence"):
            external.choose(
                {"frame_id": body["frame_id"], "press": {"direction": "left"}, "evidence": bad}
            )
    assert external._choice is None
    thread.join(2)


@pytest.mark.parametrize("field", ["snapshot_seq", "restore_epoch"])
@pytest.mark.parametrize("value", [True, 1.5, "1"])
def test_a_capture_claim_with_a_non_integer_number_is_refused(field, value, no_sockets):
    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    claim = {"decision_id": "d1", "snapshot_seq": 1, "restore_epoch": 0}
    claim[field] = value
    with pytest.raises(ValueError, match=f"{field} must be an integer"):
        external.choose(
            {
                "frame_id": body["frame_id"],
                "press": {"direction": "left"},
                "evidence": "vision",
                "capture": claim,
            }
        )
    assert external._choice is None
    thread.join(2)


def test_text_evidence_carrying_a_null_capture_is_refused(no_sockets):
    """``text`` must carry no capture: a present-and-null field is still the field."""
    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    with pytest.raises(ValueError, match="must not carry a capture"):
        external.choose(
            {
                "frame_id": body["frame_id"],
                "press": {"direction": "left"},
                "evidence": "text",
                "capture": None,
            }
        )
    assert external._choice is None
    thread.join(2)


def test_a_different_capture_claim_never_replays_an_accepted_intent(no_sockets):
    """The claim is part of the admitted identity, not a decoration of the request."""
    external = server.ExternalDecider(free_actions=True)
    claim = {"decision_id": "d1", "snapshot_seq": 4, "restore_epoch": 0}
    accepted = {"action": "press", "direction": "W", "duration": 1, "evidence": "vision",
                "capture": claim}  # fmt: skip
    with external._condition:
        external._record_intent(
            "f1", kind="press", option_id="ctl:walk:W:1", ack={"accepted": True},
            request=accepted,
        )  # fmt: skip
        assert external._admit_one_intent(
            {"frame_id": "f1"}, kind="press", option_id="ctl:walk:W:1", request=accepted
        ) == {"accepted": True}
        changed = {**accepted, "capture": {**accepted["capture"], "snapshot_seq": 5}}
        with pytest.raises(server.IntentRefused, match="already accepted"):
            external._admit_one_intent(
                {"frame_id": "f1"}, kind="press", option_id="ctl:walk:W:1", request=changed
            )


def test_an_identical_retry_after_consumption_replays_without_a_second_input(no_sockets):
    """The retry window is the frame token, not the queued request: replaying adds no input."""
    external = server.ExternalDecider(free_actions=True)
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    request = {
        "frame_id": body["frame_id"],
        "press": {"direction": "left", "duration": 2},
        "evidence": "text",
    }
    first = external.choose(request)
    assert external.take_direct_request() is not None
    assert external.choose(request) == first
    assert external.take_direct_request() is None
    thread.join(2)


def test_an_identical_retry_replays_after_the_decision_went_stale(no_sockets):
    """The admitted intent owns its acknowledgement.

    The runner consumed the press and then the served decision stopped matching RAM.  The
    retry is the same intent, so it replays the ack: telling the client its press failed when
    the input is already in the queue is the failure mode this record exists to prevent.
    """
    external = server.ExternalDecider(free_actions=True)
    state = {"valid": True}
    external.bind_decision_valid(lambda: state["valid"])
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    request = {
        "frame_id": body["frame_id"],
        "press": {"direction": "left", "duration": 2},
        "evidence": "text",
    }
    first = external.choose(request)
    assert external.take_direct_request() is not None
    state["valid"] = False
    assert external.choose(request) == first
    assert external.take_direct_request() is None
    thread.join(2)


def test_a_changed_press_is_still_a_conflict_while_the_decision_is_stale(no_sockets):
    """Hoisting the replay lookup must not turn a changed intent into a replay."""
    external = server.ExternalDecider(free_actions=True)
    state = {"valid": True}
    external.bind_decision_valid(lambda: state["valid"])
    thread, _outcome = _start_offer(external, _frame(), wait_timeout=5.0)
    body = external.frame_response(wait_timeout=0.0)[1]
    accepted = {
        "frame_id": body["frame_id"],
        "press": {"direction": "left", "duration": 2},
        "evidence": "text",
    }
    external.choose(accepted)
    assert external.take_direct_request() is not None
    state["valid"] = False
    with pytest.raises(server.IntentRefused, match="already accepted"):
        external.choose({**accepted, "press": {"direction": "up", "duration": 2}})
    assert external.take_direct_request() is None
    thread.join(2)
