"""A clearable field obstacle may ADVISORISE a gated exit, never arm it.

Follow-up to PR #648 (consolidated #649).  The rejected shape was: when *any*
non-boulder clearable obstacle was selectable, the blocked ``warp``/``edge``
exit was rebuilt from its UNSUPPORTED ``needs_field_move`` diagnostic into a
chooseable route exit.  An unrelated breakable rock cannot prove it clears
*this* door, so the exit must keep ``UNSUPPORTED`` legality and must not gain an
executor.  What it may gain is prose naming the move to clear first, so the
decider can take the real ``smash:*`` step and re-observe.

These tests pin that contract on ``_gated_exit_conditional_options`` directly,
option in and option out, so a future relaxation of the legality is a failing
assertion rather than a silent route to an illegal input.
"""

from __future__ import annotations

from pokegent.actions.field.builder import _gated_exit_conditional_options
from pokegent.options.models import Legality, Option


def _exit(
    *,
    legality: Legality = Legality.UNSUPPORTED,
    reason: str = "needs_field_move",
    kind: str = "warp",
    option_id: str = "warp:3:61:0",
    executor_ref: str | None = None,
) -> Option:
    """The blocked exit as the builder emits it: a typed, non-chooseable diagnostic."""
    return Option(
        id=option_id,
        label="Cross the warp",
        description="The way out is blocked by breakable rock.",
        legality=legality,
        facts={"target": {"kind": kind, "index": 0, "dest": (3, 61)}, "reason": reason},
        executor_ref=executor_ref,
    )


def _obstacle(
    *,
    move: str = "rock_smash",
    role: str = "breakable_rock",
    legality: Legality = Legality.LEGAL,
) -> Option:
    """A selectable clearable-field-move obstacle: the only thing that may advise."""
    return Option(
        id=f"smash:{role}",
        label=f"Use {move} on the rock",
        legality=legality,
        facts={
            "target": {"kind": "obstacle", "role": role, "local_id": 4},
            "requirement": {"kind": "field_move", "move": move},
        },
        executor_ref="field.use_move" if legality.chooseable else None,
    )


def test_a_selectable_rock_advises_the_exit_without_arming_it():
    exit_option = _exit()
    upgraded = _gated_exit_conditional_options([exit_option, _obstacle()])

    assert len(upgraded) == 1
    gated = upgraded[0]

    # The load-bearing assertion: still not legal input.
    assert gated.legality is Legality.UNSUPPORTED
    assert gated.chooseable is False
    assert gated.executor_ref is None
    assert gated.executor_args == {}

    # ... but the decider now reads which move it must clear first.
    assert gated.facts["prereq_move"] == ["rock_smash"]
    assert gated.facts["typed_reason"] == "clear the rock_smash rocks first"
    assert gated.description.endswith("Advisory: clear the rock_smash rocks first.")

    # Nothing about the exit's identity or its typed reason is rewritten.
    assert gated.id == exit_option.id
    assert gated.facts["reason"] == "needs_field_move"
    assert gated.facts["target"] == exit_option.facts["target"]


def test_the_clearing_step_stays_the_chooseable_option():
    """The advisory must never displace the real step: exactly one chooseable option."""
    options = [_exit(), _obstacle()]
    advised = {g.id for g in _gated_exit_conditional_options(options)}
    merged = [o for o in options if o.id not in advised]
    merged += _gated_exit_conditional_options(options)

    assert [o.id for o in merged if o.chooseable] == ["smash:breakable_rock"]


def test_an_unselectable_obstacle_does_not_advise_anything():
    """A diagnostic-only rock proves nothing; no advisory is attached."""
    blocked_rock = _obstacle(legality=Legality.UNSUPPORTED)
    assert _gated_exit_conditional_options([_exit(), blocked_rock]) == []


def test_a_pushable_boulder_is_not_a_clearable_gate():
    """A Strength boulder is a plan, not a breakable gate: never an advisory source."""
    boulder = _obstacle(move="strength", role="boulder")
    assert _gated_exit_conditional_options([_exit(), boulder]) == []


def test_a_non_field_move_requirement_is_not_a_clearable_gate():
    rock_slide = Option(
        id="obstacle:4",
        label="A boulder that needs Strength",
        legality=Legality.LEGAL,
        facts={
            "target": {"kind": "obstacle", "role": "breakable_rock"},
            "requirement": {"kind": "badge", "badge": "Rainbow"},
        },
        executor_ref="field.use_move",
    )
    assert _gated_exit_conditional_options([_exit(), rock_slide]) == []


def test_only_needs_field_move_exits_are_advised():
    """Other UNSUPPORTED reasons have their own typed answer; leave them alone."""
    for reason in ("static_npc", "needs_badge", "forced_movement"):
        assert _gated_exit_conditional_options([_exit(reason=reason), _obstacle()]) == []


def test_a_legal_exit_is_not_re_explained():
    legal = _exit(legality=Legality.LEGAL, executor_ref="field.core_step")
    assert _gated_exit_conditional_options([legal, _obstacle()]) == []


def test_edges_are_advised_like_warps_and_moves_are_listed_sorted():
    edge = _exit(kind="edge", option_id="edge:9")
    upgraded = _gated_exit_conditional_options(
        [edge, _obstacle(), _obstacle(move="cut", role="cut_tree")]
    )

    assert [o.id for o in upgraded] == ["edge:9"]
    assert upgraded[0].facts["prereq_move"] == ["cut", "rock_smash"]
    assert upgraded[0].facts["typed_reason"] == "clear the cut rocks first"
    assert upgraded[0].chooseable is False
