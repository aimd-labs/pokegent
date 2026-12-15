"""A grass patch may claim a species-less dex objective only when it still offers a catch.

Live 2026-12-12: with a dex objective carrying ``target.map=null`` and ``species=null`` (only a
count), EVERY tall-grass patch read ``Objective: serves`` -- including Ruin Valley patches whose
whole encounter table was already owned -- so the player ground owned grass for an hour while
navigation had nothing to route.  ``serves_goal`` must only be ``True`` when acting on the patch
can actually advance the objective; the map-level ``unseen_species`` list says nothing about the
patch, so the decision belongs to the patch's own encounter rows.
"""

from types import SimpleNamespace

from pokegent.actions.field.builder import FieldBuilder
from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.serving import serves_goal
from pokegent.options.models import Legality, Option

MAP_KEY = (3, 41)


def _row(species: int, name: str, *, seen: bool | None, caught: bool | None,
         method: str = "land"):
    return SimpleNamespace(
        method=method,
        species=species,
        name=name,
        probability=20,
        min_level=10,
        max_level=14,
        seen=seen,
        caught=caught,
    )


def _patch(species: int, name: str) -> Option:
    return Option(
        id=f"grass:{species}",
        label=f"Walk in the tall grass at {name}",
        description="A patch of tall grass.",
        legality=Legality.LEGAL,
        facts={"target": {"kind": "grass", "patch": f"grass:{species}"}},
        executor_ref="field.grass",
        executor_args={},
        verb="WALK_IN_GRASS",
    )


def _view(rows) -> SimpleNamespace:
    return SimpleNamespace(dex=SimpleNamespace(encounters=tuple(rows)))


def _dex_objective(*, species: int | None = None, map_name: str | None = None) -> Objective:
    return Objective(
        objective_id="dex_goal",
        revision=1,
        kind="dex",
        target=Target(count=95, species=species, map=map_name),
        set_by="agent",
    )


def _enrich(options, rows, objective, *, resolved=None, snapshot=None):
    return FieldBuilder._world_options(
        options, _view(rows), objective, resolved=resolved, snapshot=snapshot
    )


def test_all_owned_patch_does_not_claim_a_species_less_dex_objective() -> None:
    options = _enrich(
        [_patch(19, "owned")],
        [_row(19, "Rattata", seen=True, caught=True), _row(20, "Raticate", seen=True, caught=True)],
        _dex_objective(),
    )
    assert options[0].facts["serves_goal"] is False


def test_patch_with_an_uncaught_species_still_serves_the_count_objective() -> None:
    options = _enrich(
        [_patch(19, "novel")],
        [_row(19, "Rattata", seen=True, caught=True), _row(21, "Spearow", seen=True, caught=False)],
        _dex_objective(),
    )
    assert options[0].facts["serves_goal"] is True


def test_unreadable_dex_rows_leave_the_patch_unjudged() -> None:
    options = _enrich(
        [_patch(19, "unknown")],
        [_row(19, "Rattata", seen=None, caught=None)],
        _dex_objective(),
    )
    assert "serves_goal" not in options[0].facts


def test_named_species_objective_keeps_its_exact_patch_match() -> None:
    objective = _dex_objective(species=19)
    served = _enrich([_patch(19, "hit")], [_row(19, "Rattata", seen=True, caught=False)],
                     objective)[0]
    missed = _enrich([_patch(21, "miss")], [_row(21, "Spearow", seen=True, caught=False)],
                     objective)[0]
    assert served.facts["serves_goal"] is True
    assert missed.facts["serves_goal"] is False


def test_serving_on_a_pinned_map_refuses_an_all_owned_patch() -> None:
    objective = _dex_objective(map_name="OneIsland_KindleRoad")
    resolved = ResolvedObjective(
        objective=objective,
        target=ResolvedTarget(group=MAP_KEY[0], number=MAP_KEY[1]),
        probes=(),
    )
    here = SimpleNamespace(group=MAP_KEY[0], number=MAP_KEY[1])
    owned = {
        "target": {"kind": "grass", "map": list(MAP_KEY)},
        "encounters": [{"species": 19, "caught": True}],
        "encounter_species": [19],
    }
    novel = {
        "target": {"kind": "grass", "map": list(MAP_KEY)},
        "encounters": [{"species": 21, "caught": False}],
        "encounter_species": [21],
    }
    assert serves_goal(owned, resolved, here) is False
    assert serves_goal(novel, resolved, here) is True
