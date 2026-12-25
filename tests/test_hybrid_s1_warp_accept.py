"""Cover hybrid acceptance of a legal forward warp at low model confidence.

The frame must identify one reversible on-route warp that serves the current goal.
Irreversible choices still require escalation to the agent.
"""

from types import SimpleNamespace

import pytest
from test_hybrid_route_first import _draft, _frame, _tactical

from addons.system_one import hybrid
from addons.system_one.hybrid import HybridDecider
from pokegent.options.models import ChoiceResult, Legality, Option, Risk


class FakeExternal:
    def __init__(self, port, timeout, *, autoplay="off", **kwargs):
        self.port = port
        self.offers = []
        self.results = []

    def bind_agent_request(self, callback):
        self.callback = callback

    def bind_pending_frame(self, refresh):
        pass

    def bind_decision_valid(self, valid):
        pass

    def take_decided_frame(self):
        return None

    def discard_stale_decision(self):
        pass

    def update_briefing(self, *args, **kwargs):
        pass

    def offer(self, frame, **kwargs):
        self.offers.append((frame, kwargs))
        return ChoiceResult(option_id="talk:7", provider_id="agent",
                            decision_id=frame.decision_id)

    def record_action_result(self, frame, result, *, decided_by=None):
        self.results.append(decided_by)

    def clear_autoplay_pending(self):
        pass


class FakeSystem1:
    def __init__(self, option_id, confidence):
        self.option_id = option_id
        self.confidence = confidence
        self.frames = []

    def decide(self, frame):
        self.frames.append(frame)
        return ChoiceResult(
            option_id=self.option_id,
            probabilities={self.option_id: self.confidence},
            confidence=self.confidence,
            model_id="mock",
            provider_id="system1",
            decision_id=frame.decision_id,
        )

    def health(self):
        return SimpleNamespace(state="closed")


def _decider(monkeypatch, *, system1=None, **kwargs):
    monkeypatch.setattr(hybrid, "ExternalDecider", FakeExternal)
    return HybridDecider(
        system1 if system1 is not None else FakeSystem1("warp:0:0:0", 0.9),
        port=0,
        external_timeout=1,
        **kwargs,
    )


def _forward_warp(**changes):
    facts = {
        "target": {"kind": "warp", "map": (0, 0), "index": 0},
        "route_relation": "next route step",
        "next_route_step": True,
        "on_route": True,
        "serves_goal": True,
    }
    facts.update(changes.pop("facts", {}))
    return Option(
        id=changes.pop("id", "warp:0:0:0"),
        label="Take the forward door",
        legality=Legality.LEGAL,
        facts=facts,
        executor_ref="field.enter_warp",
        postcondition_ref="field.warp_done",
        risk=changes.pop("risk", Risk.NORMAL),
        **changes,
    )


@pytest.fixture
def warp_frame():
    """field.free, one legal forward warp + the normal face/swap UI and an incidental
    high-risk off-route alternative, so deterministic pre-provider admission refuses and
    the frame reaches the hybrid decide() path (the live warp-only-forward shape)."""
    frame = _draft(wall=True)
    # The build's own warp has on_route/serves_goal facts in _draft(wall=True).
    return _frame(frame, options=(_tactical(),))


def test_legal_obvious_forward_warp_is_accepted_at_low_confidence(monkeypatch, warp_frame):
    """RED: previously this chose an agent handoff; the fast layer must take it."""
    system1 = FakeSystem1("warp:0:0:0", confidence=0.20)
    decider = _decider(monkeypatch, system1=system1)

    choice = decider.decide(warp_frame)

    assert choice.option_id == "warp:0:0:0"
    assert choice.provider_id == "system1"
    assert decider.last_decision["escalated"] is False
    assert decider.last_decision["decided_by"] == "system1"
    # The slow agent lane must never have been consulted.
    assert decider.external.offers == []


def test_low_confidence_irreversible_warp_still_escalates(monkeypatch):
    """The fast-lane accept must not paper over an irreversible forward move."""
    draft = _draft(wall=True)
    # Mark the frame's own forward warp irreversible; all other facts unchanged.
    replaced = tuple(
        option.model_copy(update={"facts": {**option.facts, "irreversible": True}})
        if option.id == "warp:0:0:0"
        else option
        for option in draft.options
    )
    frame = _frame(draft, options=(_tactical(),))
    frame = frame.model_copy(update={"options": replaced + (_tactical(),)})
    system1 = FakeSystem1("warp:0:0:0", confidence=0.20)
    decider = _decider(monkeypatch, system1=system1)

    decider.decide(frame)

    # Irreversible is protected: it must hand off rather than auto-accept.
    assert decider.external.offers, "irreversible warp must escalate, not auto-accept"
