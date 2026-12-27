"""Issue #1010: name a same-map objective tile the planner proved unreachable.

Live-1133 (27.12., Mt Moon B1F tile (10,10); Route 4 tile (45,4) behind one-way ledges): with
a ``reach`` objective whose target tile is ``no_path`` the ``field.free`` frame offered zero
chooseable ``tile:*`` options -- the target sat in ``diagnostics`` only -- so the Player had
just ``ctl:walk``/``face`` and bounced for minutes.  The frame context now carries
``objective_unreachable`` so the agent re-aims the objective instead of walking into the wall.
"""

from test_field_sealed_unreachable_tile_walk_fallback import (
    MAP_KEY,
    TILE,
    _sealed_state,
)
from test_probe_primitives import snapshot

from pokegent.actions.field.builder import FieldBuilder, _unreachable_objective_tile
from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.options.models import Legality
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult

FREE = SceneResult(scene_id="field.free", confidence=1, detector="synthetic")


def _reach_objective(kind: str = "reach") -> ResolvedObjective:
    return ResolvedObjective(
        objective=Objective(
            objective_id="reach_rubypath_b5f",
            revision=1,
            kind=kind,
            target=Target(map="Mt Ember Ruby Path B5F", x=TILE[0], y=TILE[1]),
        ),
        target=ResolvedTarget(group=MAP_KEY[0], number=MAP_KEY[1], x=TILE[0], y=TILE[1]),
        probes=(),
    )


class _Opt:
    def __init__(
        self,
        option_id: str,
        chooseable: bool,
        reason: str | None,
        legality: Legality | None = None,
    ) -> None:
        self.id = option_id
        self.chooseable = chooseable
        self.facts = {"reason": reason} if reason else {}
        self.legality = legality if legality is not None else (
            Legality.LEGAL if chooseable else Legality.UNAVAILABLE
        )


def test_unreachable_reach_tile_is_named_in_the_context():
    resolved = _reach_objective()
    builder = FieldBuilder(field_menu=False, objectives=lambda _goal: resolved)
    draft = builder.build(BuildContext(
        snapshot=snapshot().model_copy(update={"map": _sealed_state()}),
        scene=FREE,
        goal_id=resolved.objective.objective_id,
    ))
    note = draft.context.get("objective_unreachable")
    assert note is not None, "the no_path objective tile must be named in the context"
    assert note["target"] == f"tile ({TILE[0]}, {TILE[1]})"
    assert note["reason"] == "no path"
    assert "objective" in note["advice"]


def test_helper_ignores_reachable_or_other_map_tiles():
    resolved = _reach_objective()
    assert _unreachable_objective_tile(resolved, [_Opt("tile:7:7", True, None)], MAP_KEY) is None
    assert _unreachable_objective_tile(
        resolved, [_Opt("tile:7:7", False, "no_path")], (1, 99)
    ) is None
    note = _unreachable_objective_tile(
        resolved, [_Opt("tile:7:7", False, "no_path")], MAP_KEY
    )
    assert note is not None and note["reason"] == "no path"
    # other tile ids never trip it
    assert _unreachable_objective_tile(
        resolved, [_Opt("tile:8:8", False, "no_path")], MAP_KEY
    ) is None


def test_missing_reason_is_not_treated_as_no_path():
    resolved = _reach_objective()
    assert _unreachable_objective_tile(resolved, [_Opt("tile:7:7", False, None)], MAP_KEY) is None


def test_recoverable_or_temporary_blocks_keep_their_own_facts():
    resolved = _reach_objective()
    for reason in ("needs_surf", "needs_field_move", "repeated_failure", "forced_movement"):
        assert (
            _unreachable_objective_tile(
                resolved, [_Opt("tile:7:7", False, reason)], MAP_KEY
            ) is None
        ), reason


def test_non_reach_objectives_never_get_abandon_advice():
    for kind in ("dex", "collect", "train", "fight"):
        resolved = _reach_objective(kind=kind)
        assert (
            _unreachable_objective_tile(resolved, [_Opt("tile:7:7", False, "no_path")], MAP_KEY)
            is None
        ), kind


def test_conditional_legality_is_not_physical_impossibility():
    resolved = _reach_objective()
    assert (
        _unreachable_objective_tile(
            resolved, [_Opt("tile:7:7", False, "no_path", Legality.CONDITIONAL)], MAP_KEY
        )
        is None
    )
