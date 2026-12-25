"""Who decided, as the event log tells it (#132): synthetic frames, real runner and log."""

from types import SimpleNamespace

from test_hybrid_route_first import (
    FakeExternal,
    FakeSystem1,
    _decider,
    _draft,
    _exit,
    _frame,
    _tactical,
)
from test_probe_primitives import snapshot

from addons.system_one import hybrid as hybrid_module
from addons.system_one.hybrid import HybridDecider
from pokegent.actions._exec.models import ActionResult
from pokegent.events import EventType, MemoryEventLog
from pokegent.loop import Runner, RunnerConfig
from pokegent.pipeline import Perception, PerceptionKind
from pokegent.state.scenes import SceneResult


def _runner(frame, decider, events):
    def perceive(decision_id, *_args):
        current = frame.model_copy(update={"decision_id": decision_id})
        perception = Perception(
            PerceptionKind.READY,
            snapshot(),
            SceneResult(scene_id=frame.scene_id, confidence=1, detector="invented"),
            current,
        )
        return perception

    def execute(current, option_id):
        return ActionResult(
            status="applied", option_id=option_id, progressed=True, verified_outcome=True
        )

    executor = SimpleNamespace(perceiver=True, last_emulator_frame=None, execute=execute)
    runner = Runner(
        decider=decider,
        executor=executor,
        events=events,
        perceiver=SimpleNamespace(perceive=perceive),
        config=RunnerConfig(max_steps=1, no_progress_limit=2),
    )
    return runner


def test_a_route_step_is_logged_as_the_routes_decision(monkeypatch):
    frame = _frame(_draft(wall=True))
    events = MemoryEventLog("synthetic")

    _runner(frame, _decider(monkeypatch), events).run()

    (route,) = events.of_type(EventType.DECISION_ROUTE)
    assert (route.provider, route.outcome) == ("route", "accepted")
    assert route.details["option_id"] == "warp:0:0:0"
    assert route.details["decided_by"] == "route"
    assert not events.of_type(EventType.DECISION_SYSTEMONE_REQUESTED)
    # the later action belongs to the same decision
    (done,) = events.of_type(EventType.ACTION_VERIFIED)
    assert done.request_id == route.request_id


class _CountingExternal(FakeExternal):
    """The existing fake agent lane, recording whether it was ever offered a choice."""

    def __init__(self, port, timeout, *, autoplay="off", **kwargs):
        super().__init__(port, timeout, autoplay=autoplay, **kwargs)
        self.offers = []

    def offer(self, frame, **kwargs):
        self.offers.append({"frame": frame, **kwargs})
        return super().offer(frame, **kwargs)


def test_post_veto_replacement_is_route_owned_with_one_real_decider_call(monkeypatch):
    """#132: the runner emits the real claim's rejection and the route's acceptance once.

    Pre-call route admission is deliberately ineligible (a high-risk tactical option), but the
    old safe veto still replaces the off-route model claim. The real provider call, its measured
    latency sample both survive the attribution fix.
    """
    frame = _frame(_draft(wall=True), options=(_exit(), _tactical()))
    events = MemoryEventLog("synthetic")
    system1 = FakeSystem1(option_id="warp:1:1:1", confidence=0.76)
    monkeypatch.setattr(hybrid_module, "ExternalDecider", _CountingExternal)
    decider = HybridDecider(system1, port=0, external_timeout=1)

    _runner(frame, decider, events).run()

    assert decider.deterministic_route_step(frame) is None
    assert len(system1.frames) == 1
    assert decider.external.offers == []
    completed = events.of_type(EventType.DECISION_SYSTEMONE_COMPLETED)
    assert len(completed) == 1
    rejected = completed[0]
    assert rejected.outcome == "rejected"
    assert rejected.provider == "system1"
    assert rejected.details["option_id"] == "warp:1:1:1"
    assert rejected.details["model_id"] == "mock"
    assert rejected.details["confidence"] == 0.76
    assert rejected.details["measured_ms"] >= 0
    route_events = events.of_type(EventType.DECISION_ROUTE)
    assert len(route_events) == 1
    assert route_events[0].outcome == "accepted"
    assert route_events[0].details["option_id"] == "warp:0:0:0"
    assert route_events[0].details["decided_by"] == "route"
    assert decider.external.results == ["route"]
    started = events.of_type(EventType.ACTION_STARTED)
    assert [event.details["source"] for event in started] == ["route"]
