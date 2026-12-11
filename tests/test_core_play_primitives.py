"""Core play: controller primitives exist even when no semantic field option fits.

The planner/target builders are allowed to produce nothing; a controllable field frame must still
offer the ordinary buttons. These are the actions a person can always try, and the game verifies
them against fresh RAM afterwards.
"""

from test_no_objective_local_movement import _context, _corridor, _frame, _state
from test_probe_primitives import snapshot

from pokegent.actions import core_play
from pokegent.actions._exec.registry import ExecutorRegistry, VerifierRegistry
from pokegent.actions.field.builder import FieldBuilder
from pokegent.options.models import Legality, Option
from pokegent.options.ranking import rank_field_options
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult

PRIMITIVE_IDS = {
    "tap:up",
    "tap:down",
    "tap:left",
    "tap:right",
    "tap:a",
    "tap:b",
    "tap:start",
    "tap:select",
}


def test_core_controls_survive_a_frame_with_no_semantic_option():
    # One walkable tile only: no adjacent walk target, no local object, no route.
    draft = _frame(_corridor(((2, 2),)))
    ids = {option.id for option in draft.options if option.chooseable}
    assert ids == PRIMITIVE_IDS
    assert all(
        option.executor_ref == core_play.TAP
        and option.postcondition_ref == core_play.OBSERVED
        and option.facts["bounded_inputs"] == 1
        for option in draft.options
        if option.chooseable
    )


def test_core_controls_are_additive_to_semantic_field_options():
    draft = _frame(_state(()))
    ids = {option.id for option in draft.options if option.chooseable}
    assert "tile:2:0" in ids  # a normal planner-produced option still exists
    assert PRIMITIVE_IDS <= ids


def test_invalid_or_busy_frames_keep_fail_closed():
    invalid = FieldBuilder(field_menu=False).build(_context(_state(()), usable=False))
    assert not PRIMITIVE_IDS & {option.id for option in invalid.options}
    busy = FieldBuilder(field_menu=False).build(_context(_state(()), busy=True))
    assert not PRIMITIVE_IDS & {option.id for option in busy.options}


def test_core_executor_is_one_bounded_tap_and_verifier_is_registered():
    executors = ExecutorRegistry()
    verifiers = VerifierRegistry()
    core_play.register(executors, verifiers)

    spec = executors.get(core_play.TAP)
    assert spec.kind.value == "atomic"
    assert spec.max_inputs == 1
    verifiers.get(core_play.OBSERVED)  # raises when missing


def test_a_press_interacts_and_directions_are_one_step():
    a = next(option for option in core_play.options() if option.id == "tap:a")
    north = next(option for option in core_play.options() if option.id == "tap:up")
    assert a.executor_args == {"button": "a"}
    assert a.facts["interaction"] is True
    assert a.facts["steps"] == 0
    assert north.executor_args == {"button": "up"}
    assert north.facts["steps"] == 1
    assert north.facts["interaction"] is False


def test_core_controls_are_never_cut_by_the_visible_option_cap():
    semantic = tuple(
        Option(
            id=f"tile:{x}:2",
            label=f"Walk to {x},2",
            legality=Legality.LEGAL,
            facts={"target": {"kind": "tile"}, "steps": 1},
            executor_ref="field.walk_to",
        )
        for x in range(20)
    )
    visible, hidden = rank_field_options(
        "field.free", (*semantic, *core_play.options()), None, max_visible_options=5
    )
    visible_ids = {option.id for option in visible}
    hidden_ids = {option.id for option in hidden}
    assert PRIMITIVE_IDS <= visible_ids
    assert not PRIMITIVE_IDS & hidden_ids


def test_the_loop_guard_cannot_retire_a_core_control():
    options = list(core_play.options())
    records = ({"scene_id": "loop_guard", "alternating": "options=tap:up/tap:a"},)
    filtered = FieldBuilder()._filter_alternating_exits(options, records)
    assert {option.id for option in filtered if option.chooseable} == PRIMITIVE_IDS


def test_snapshot_of_the_frame_is_still_the_same_shape():
    # Guard the synthetic fixture: these assertions are about options, not observations.
    context = BuildContext(
        snapshot=snapshot(),
        scene=SceneResult(scene_id="field.free", confidence=1, detector="synthetic"),
    )
    assert context.snapshot.usable
