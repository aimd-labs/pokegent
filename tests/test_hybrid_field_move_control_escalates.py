"""A provider-selected party-menu field move stays agent-owned.

Review objection on the closed #682: restoring the core controls to the frame System One
sees is a *visibility* change, but it also hands the provider an authority it had before --
a confident ``ctl:field_move:*`` pick flowed through the ordinary direct-return path
(``hybrid.py`` L348-390) and was applied.  The field-move verifier proves a usable
non-menu state after the attempt, not that the requested effect happened or that the game
refused it, so a model pick is no evidence the move did anything.  Until that verification
exists those picks must stay agent-owned; every other core control (walk, face, press) keeps
the fast path, because its effect is proven by the pixels/RAM the verifier reads.

The frame here is synthetic: an invented field frame with one planner option and two core
controls.  Nothing reads a ROM, a save, or captured game data.
"""

from types import SimpleNamespace

import pytest

from addons.system_one import hybrid
from addons.system_one.hybrid import HybridDecider
from pokegent.events import EventType, MemoryEventLog
from pokegent.options.models import ChoiceResult, DecisionFrame, Legality, Option, Risk

PLANNER = "warp:3:61:0"
WALK = "ctl:walk:N:1"
FIELD_MOVE = "ctl:field_move:cut"


def _planner_option() -> Option:
    return Option(
        id=PLANNER,
        label="Step into the doorway",
        legality=Legality.LEGAL,
        executor_ref="field.walk_to",
        executor_args={"x": 24, "y": 25},
        facts={"on_route": True, "serves_goal": True},
        risk=Risk.LOW,
    )


def _walk_control() -> Option:
    """A core control whose effect the verifier does read (the avatar moved)."""
    return Option(
        id=WALK,
        label="Walk north up to 1 step",
        legality=Legality.LEGAL,
        executor_ref="field.walk",
        executor_args={"direction": "N", "steps": 1},
        postcondition_ref="field.core_moved",
        facts={"core_control": True, "control": "walk", "direction": "N", "steps": 1},
        risk=Risk.LOW,
    )


def _field_move_control() -> Option:
    """The core control whose effect nothing proves (the party-menu field move)."""
    return Option(
        id=FIELD_MOVE,
        label="Use Cut on the tile in front",
        legality=Legality.CONDITIONAL,
        executor_ref="field.field_move",
        executor_args={"party_slot": 1, "move_id": 15},
        postcondition_ref="field.core_field_move_done",
        facts={
            "core_control": True,
            "control": "field_move",
            "field_move": "cut",
            "move_name": "Cut",
            "facing": "N",
        },
    )


def _frame(*options: Option) -> DecisionFrame:
    return DecisionFrame(
        decision_id="decision-682",
        run_id="run-682",
        snapshot_seq=12,
        scene_id="field.free",
        scene_confidence=1.0,
        state_fingerprint="sha256:" + "0" * 64,
        options=options,
    )


def _claim(option_id: str, *, confidence: float) -> ChoiceResult:
    return ChoiceResult(
        option_id=option_id,
        probabilities={option_id: confidence},
        confidence=confidence,
        model_id="mock",
        provider_id="mock",
        decision_id="decision-682",
    )


@pytest.fixture
def decider_factory(monkeypatch):
    def build(claim: ChoiceResult, *, events=None):
        class Bridge:
            port = 19762

            def __init__(self, *args, **kwargs):
                self.offers: list[dict] = []

            def bind_agent_request(self, callback):
                self.callback = callback

            def offer(self, offered, **kwargs):
                self.offers.append(kwargs)
                self.callback("synthetic-frame", offered)
                return ChoiceResult(option_id=PLANNER, confidence=1.0, provider_id="agent")

            def record_action_result(self, *args, **kwargs):
                pass

        monkeypatch.setattr(hybrid, "ExternalDecider", Bridge)
        system1 = SimpleNamespace(
            decide=lambda _frame: claim,
            health=lambda: SimpleNamespace(state="closed"),
        )
        decider = HybridDecider(system1, port=19762, external_timeout=1, events=events)
        return decider, decider.external

    return build


def test_a_confident_field_move_pick_is_handed_to_the_agent(decider_factory):
    """0.99 confidence is not evidence the move worked, so the provider pick is not applied."""
    events = MemoryEventLog("synthetic")
    decider, external = decider_factory(_claim(FIELD_MOVE, confidence=0.99), events=events)

    result = decider.decide(_frame(_planner_option(), _walk_control(), _field_move_control()))

    assert len(external.offers) == 1
    offer = external.offers[0]
    assert offer["metadata"]["escalation_reason"] == hybrid.FIELD_MOVE_CONTROL_ESCALATION
    assert offer["metadata"]["system1"]["option_id"] == FIELD_MOVE
    # The unproven pick is never the applied default.
    assert offer["default"] is None
    assert offer["interruptible_wait"] is True
    assert offer["handoff"]["escalation_reason"] == hybrid.FIELD_MOVE_CONTROL_ESCALATION
    assert result.provider_id == "agent"
    assert decider.last_decision["decided_by"] == "agent"
    rejected = events.of_type(EventType.DECISION_SYSTEMONE_COMPLETED)
    assert [(e.outcome, e.details["escalation_reason"]) for e in rejected] == [
        ("rejected", hybrid.FIELD_MOVE_CONTROL_ESCALATION)
    ]


def test_a_proven_core_control_pick_keeps_the_fast_path(decider_factory):
    """Narrowness control: the walking control is still applied without a handoff."""
    decider, external = decider_factory(_claim(WALK, confidence=0.9))

    result = decider.decide(_frame(_planner_option(), _walk_control(), _field_move_control()))

    assert external.offers == []
    assert result.option_id == WALK
    assert result.provider_id == "mock"
    assert decider.last_decision == {"decided_by": "system1", "escalated": False}


def test_the_helper_reads_the_pick_inside_the_frame_only(decider_factory):
    decider, _external = decider_factory(_claim(WALK, confidence=0.9))
    frame = _frame(_planner_option(), _walk_control(), _field_move_control())

    assert HybridDecider._field_move_control_choice(frame, _claim(FIELD_MOVE, confidence=0.9))
    assert not HybridDecider._field_move_control_choice(frame, _claim(WALK, confidence=0.9))
    assert not HybridDecider._field_move_control_choice(frame, _claim(PLANNER, confidence=0.9))
    assert not HybridDecider._field_move_control_choice(frame, None)
    assert not HybridDecider._field_move_control_choice(frame, _claim("outside", confidence=0.9))
