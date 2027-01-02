"""Applied options with unchanged synthetic state stay legal but gain advisory evidence."""

import pytest
from test_objective_completion_continue import harness as harness

from pokegent.actions._exec.models import ActionResult
from pokegent.errors import ErrorCode
from pokegent.events import EventEnvelope, EventType
from pokegent.games.gen3.firered.reader.schemas import BagItem, BagPocket, FlagSet
from pokegent.options.models import to_system_one_payload


def _step(h, option_id="tap:b"):
    h.session.refresh()
    perception = h.runner._perceive()
    assert h.runner._act(perception.frame, option_id, source="decider") is None
    return h.runner._perceive().frame


def _events(h):
    return [e for e in h.events.events if e.type == "options.ineffective"]


def test_three_applied_options_emit_once_and_reach_player_without_changing_legality(harness):
    h = harness(amount=999)
    h.session.refresh()
    before = h.runner._perceive().frame
    for count in range(1, 6):
        frame = _step(h)
        option = frame.get("tap:b")
        if count < 3:
            assert "ineffective" not in option.facts
            assert not _events(h)
        else:
            assert option.facts["ineffective"] is True
            assert option.facts["ineffective_count"] == count
            payload = to_system_one_payload(frame)  # includes assert_payload_clean
            assert f"did nothing {count} times" in payload["criteria"]["tap:b"]
        assert sorted(frame.chooseable_ids()) == sorted(before.chooseable_ids())
        if count >= 3:  # an option that did nothing repeatedly sinks to the end, still legal
            assert frame.chooseable_ids()[-1] == "tap:b"
        raw = h.perceiver.perceive("raw", None, ()).frame
        assert frame.state_fingerprint == raw.state_fingerprint
        assert option.legality == before.get("tap:b").legality
    assert len(_events(h)) == 1
    assert dict(_events(h)[0].details) == {
        "option_id": "tap:b", "count": 3, "map": (0, 0), "position": (0, 0),
        "objective_id": "first", "revision": 1,
    }
    assert "ineffective" not in before.get("tap:b").facts
    assert _events(h)[0].public_visibility is False


@pytest.mark.parametrize("change", ["position", "map", "party", "bag", "flags"])
def test_signature_change_resets_count(harness, monkeypatch, change):
    h = harness(amount=999)
    for _ in range(3):
        assert _step(h).get("tap:b").facts.get("ineffective") is (_ == 2 or None)
    read = h.source.read_snapshot

    def changed_snapshot():
        snapshot = read()
        if change in {"position", "map"}:
            field = "x" if change == "position" else "map_num"
            player = snapshot.player.model_copy(update={field: 1})
            return snapshot.model_copy(update={"player": player})
        value = {
            "party": ({"hp": 30},),
            "bag": (BagPocket(pocket="items", capacity=20,
                              items=(BagItem(item_id=1, quantity=1),)),),
            "flags": FlagSet(set_ids=(1,)),
        }[change]
        return snapshot.model_copy(update={change: value})

    monkeypatch.setattr(h.source, "read_snapshot", changed_snapshot)
    assert "ineffective" not in h.runner._perceive().frame.get("tap:b").facts
    for count in range(1, 4):
        frame = _step(h)
        assert frame.get("tap:b").facts.get("ineffective_count") == (count if count >= 3 else None)
    assert len(_events(h)) == 1  # event is once per option per run, even after reset


def test_different_options_have_independent_counts(harness):
    h = harness(amount=999)
    for oid in ("tap:b", "wait:30", "tap:b", "wait:30"):
        frame = _step(h, oid)
        assert all("ineffective" not in o.facts for o in frame.options)
    frame = _step(h, "tap:b")
    assert frame.get("tap:b").facts["ineffective_count"] == 3
    assert "ineffective" not in frame.get("wait:30").facts
    frame = _step(h, "wait:30")
    assert frame.get("wait:30").facts["ineffective_count"] == 3
    assert len(_events(h)) == 2


def test_rejected_attempts_do_not_count(harness, monkeypatch):
    h = harness(amount=999)
    monkeypatch.setattr(h.executor, "execute", lambda frame, oid: ActionResult.rejected(
        ErrorCode.E_STALE_DECISION, "synthetic stale frame", option_id=oid))
    for _ in range(4):
        assert "ineffective" not in _step(h).get("tap:b").facts
    assert not _events(h)


def test_real_iteration_records_applied_options(harness):
    h = harness(amount=999)
    for _ in range(4):
        assert h.runner._iteration() is None
    assert h.seen[3][1].get("tap:b").facts["ineffective_count"] == 3
    assert len(_events(h)) == 1


def test_a_small_no_progress_limit_still_escalates(harness, monkeypatch):
    """QA on #1074: matched positive boundary control.  With no_progress_limit=4 an APPLIED
    option that reports no progress still trips the stuck escalation on the fourth decision, so
    the fishing exemption did not disable the decision-budget accounting."""
    from pokegent.actions._exec.models import ActionStatus

    h = harness(amount=999, no_progress_limit=4, max_steps=8)

    def applied_without_progress(frame, oid):
        return ActionResult(
            status=ActionStatus.APPLIED, decision_id=frame.decision_id, option_id=oid,
            executor_ref="unknown.tap_stable", verified_outcome=True, progressed=False,
            non_positional_progress=False,
        )

    monkeypatch.setattr(h.executor, "execute", applied_without_progress)
    for _ in range(3):
        assert h.runner._iteration() is None
    status = h.runner._iteration()
    assert status is not None
    stuck = [e for e in h.events.events if e.type == EventType.PROGRESS_STUCK]
    assert len(stuck) == 1
    assert dict(stuck[0].details)["option_id"] == "tap:b"
    assert dict(stuck[0].details)["repeats"] == 4
    assert len(_events(h)) == 1  # the ineffective advisory fired on the way


def test_the_fishing_cast_still_hits_the_no_progress_stop_without_the_ineffective_advisory(
        harness, monkeypatch):
    """QA on #1074: matched control at the same small no_progress_limit.  The decision-budget
    accounting still stops the run (PROGRESS_STUCK, repeats == the limit) while the fishing
    exemption keeps the ineffective advisory off."""
    from dataclasses import replace

    from pokegent.actions._exec.models import ActionStatus, ExecutionKind, Tap
    from pokegent.actions._exec.registry import ExecutorSpec

    h = harness(amount=999, no_progress_limit=4, max_steps=8)
    h.registries.executors.register(ExecutorSpec(
        "field.fish", ExecutionKind.ATOMIC, lambda ctx: Tap("a"), max_frames=60))
    builder = h.registries.builders.for_scene("field.free")
    real_build = builder.build

    def build(ctx):
        draft = real_build(ctx)
        options = tuple(
            option.model_copy(update={"executor_ref": "field.fish"})
            if option.id == "tap:b"
            else option
            for option in draft.options
        )
        return replace(draft, options=options)

    builder.build = build

    def applied_without_progress(frame, oid):
        return ActionResult(
            status=ActionStatus.APPLIED, decision_id=frame.decision_id, option_id=oid,
            executor_ref="field.fish", verified_outcome=True, progressed=False,
            non_positional_progress=False,
        )

    monkeypatch.setattr(h.executor, "execute", applied_without_progress)
    for _ in range(3):
        assert h.runner._iteration() is None
    status = h.runner._iteration()
    assert status is not None
    stuck = [e for e in h.events.events if e.type == EventType.PROGRESS_STUCK]
    assert len(stuck) == 1
    assert dict(stuck[0].details)["option_id"] == "tap:b"
    assert dict(stuck[0].details)["repeats"] == 4
    assert not _events(h)


def test_event_type_is_registered_and_validated():
    assert EventType.OPTIONS_INEFFECTIVE.value == "options.ineffective"
    assert EventEnvelope(id="synthetic:1", run_id="synthetic", seq=1,
                         observed_at="2026-11-30T00:00:00Z",
                         type=EventType.OPTIONS_INEFFECTIVE).type == "options.ineffective"


def test_third_application_that_changes_state_is_not_ineffective(harness, monkeypatch):
    h = harness(amount=999)
    _step(h)
    _step(h)
    read = h.source.read_snapshot

    def moved_after_third_action():
        snapshot = read()
        return snapshot.model_copy(update={"player": snapshot.player.model_copy(
            update={"x": int(h.state.actions >= 3)})})

    monkeypatch.setattr(h.source, "read_snapshot", moved_after_third_action)
    assert "ineffective" not in _step(h).get("tap:b").facts
    assert not _events(h)


def test_field_move_payload_shows_plain_word_evidence(harness):
    h = harness(amount=999)
    frame = h.runner._perceive().frame
    option = frame.get("tap:b").model_copy(update={
        "id": "fly:DemoTown", "label": "Fly to Demo Town",
        "executor_ref": "field.fly", "executor_args": {"target": "private_destination"},
        "facts": {"target": {"kind": "fly"}, "ineffective": True, "ineffective_count": 3},
    })
    frame = frame.model_copy(update={"options": (option,)})
    payload = to_system_one_payload(frame)
    assert "did nothing 3 times" in payload["criteria"]["fly:DemoTown"]
    assert "private_destination" not in payload["criteria"]["fly:DemoTown"]


SCENES = ["dialog.text", "menu.start", "battle.main", "shop.buy", None, ""]


@pytest.mark.parametrize("scene", SCENES)
def test_only_field_scenes_are_eligible(scene):
    """Dialog, menu and battle advances never leave the world signature: not flagged (#479)."""
    from pokegent.recovery import ineffective_eligible

    assert ineffective_eligible(scene) is False


def test_field_scenes_are_eligible():
    from pokegent.recovery import ineffective_eligible

    assert ineffective_eligible("field.free") is True


def test_a_fishing_cast_never_counts_as_an_ineffective_offer():
    """A rod cast is a chance try: a no-bite cast leaves the signature unchanged by design."""
    from types import SimpleNamespace as NS

    from pokegent.recovery import ineffective_option_eligible

    assert ineffective_option_eligible(NS(executor_ref="field.fish")) is False
    assert ineffective_option_eligible(NS(executor_ref="field.talk")) is True
    assert ineffective_option_eligible(NS()) is True


def test_fishing_cast_never_reaches_the_ineffective_event(harness):
    """Runner-level (#1071 QA): an applied field.fish cast with unchanged state is a chance try."""
    from dataclasses import replace

    from pokegent.actions._exec.models import ExecutionKind, Tap
    from pokegent.actions._exec.registry import ExecutorSpec

    h = harness(amount=999)
    h.registries.executors.register(ExecutorSpec(
        "field.fish", ExecutionKind.ATOMIC, lambda ctx: Tap("a"), max_frames=60))
    builder = h.registries.builders.for_scene("field.free")
    real_build = builder.build

    def build(ctx):
        draft = real_build(ctx)
        options = tuple(
            option.model_copy(update={"executor_ref": "field.fish"})
            if option.id == "tap:b"
            else option
            for option in draft.options
        )
        return replace(draft, options=options)

    builder.build = build
    for _ in range(4):
        assert h.runner._iteration() is None
    # QA on #1072: the four decisions really executed and verified (an unsuccessful
    # execution would also satisfy the absence of the advisory), and the stuck/escalation
    # budget accounting is still in place for the unchanged signature.
    from pokegent.actions._exec.models import ActionStatus

    assert h.state.actions == 4
    assert len(h.results) == 4
    assert all(r.option_id == "tap:b" and r.executor_ref == "field.fish" for r in h.results)
    assert all(r.status is ActionStatus.APPLIED for r in h.results)
    assert all(r.verified_outcome is True for r in h.results)
    assert not _events(h)
    assert "ineffective" not in h.seen[-1][1].get("tap:b").facts
    assert not [
        event
        for event in h.events.events
        if event.type in (EventType.PROGRESS_STUCK, EventType.ESCALATION_REQUESTED)
    ]
