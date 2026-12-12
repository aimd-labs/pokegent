"""An interrupted action must say *which* scene interrupted it, on the wire.

``live-0753`` logged 56 ``action.interrupted`` rows and every one of them carried
``interrupted_scene: null``: the executor knows the token (its ``reason`` says
"interrupted by 'battle.message'"), and the in-memory recovery record keeps it,
but the emitted event used a details dict that never included it. Reading a run
back then cannot tell a battle hand-off from a menu or scene switch.
"""

from test_field_repeated_failure import PUSH, _runner

from pokegent.actions._exec.models import ActionResult, ActionStatus
from pokegent.errors import ErrorCode
from pokegent.events import EventType


def _interrupt(runner, **facts):
    frame = runner._perceive().frame
    assert frame.get(PUSH).chooseable
    runner._record_result(
        frame,
        PUSH,
        ActionResult(
            status=ActionStatus.INTERRUPTED,
            error_code=ErrorCode.E_INTERRUPTED_SCENE,
            **facts,
        ),
    )
    return frame


def test_interrupted_scene_reaches_the_wire():
    runner, _source, _goals = _runner()
    _interrupt(
        runner,
        interrupted_scene="battle.message",
        reason="interrupted by 'battle.message'",
        before_hash="before",
        after_hash="after",
    )
    events = runner.events.of_type(EventType.ACTION_INTERRUPTED)
    assert len(events) == 1
    details = events[0].details
    assert details["status"] == ActionStatus.INTERRUPTED.value
    assert details["interrupted_scene"] == "battle.message"


def test_other_outcomes_still_carry_the_key():
    """Additive only: the key is present (and null) when nothing interrupted."""
    runner, _source, _goals = _runner()
    frame = runner._perceive().frame
    runner._record_result(
        frame,
        PUSH,
        ActionResult(
            status=ActionStatus.INTERRUPTED,
            error_code=ErrorCode.E_WAIT_TIMEOUT_FRAMES,
            reason="wait timed out",
        ),
    )
    (event,) = runner.events.of_type(EventType.ACTION_INTERRUPTED)
    assert "interrupted_scene" in event.details
    assert event.details["interrupted_scene"] is None
