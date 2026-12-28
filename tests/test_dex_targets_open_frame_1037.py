"""The open frame carries the same ``dex_targets`` as the planner frame (#1037).

``field.open`` builds its own context, so the rows added for #1013 only reached the planner frame
and the briefing.  Real ``FieldBuilder`` on an invented map, species table and encounter index.
"""

from dataclasses import replace
from types import SimpleNamespace as N

import pytest
from test_dex_targets_1013 import ENCOUNTERS, EVOLUTIONS, GIFTS, NAMES, Tables, World
from test_dex_targets_frame_context import map_resolution  # noqa: F401  (autouse map names)
from test_no_objective_local_movement import _context
from test_objective_budget_reuse import _state

from pokegent.actions.field.builder import FieldBuilder
from pokegent.agent.view import render
from pokegent.games.gen3.firered.reader.schemas import Pokedex
from pokegent.goals.models import Objective, Target
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget


class FrameWorld(World):
    """The dex sources plus the empty per-map view the field builder names options from."""

    def pokemon_gift_sources(self, snap, species, include_used=False):
        return super().pokemon_gift_sources(snap, species)

    def view(self, _snapshot):
        dex = N(seen_count=2, caught_count=2, new_species=(), oak_next_count=None,
                oak_next_reward=None)  # fmt: skip
        return N(items=(), npcs=(), marts=(), party_need=(), party_facts=(), dex=dex)


def _frame_facts(objective, *, open_field, owned=(1, 129)):
    resolved = objective and ResolvedObjective(
        objective, ResolvedTarget(species=objective.target.species), ()
    )
    builder = FieldBuilder(
        field_menu=False,
        open_field=open_field,
        objectives=lambda _goal_id: resolved,
        world=FrameWorld(ENCOUNTERS, GIFTS),
        tables=Tables(NAMES, EVOLUTIONS),
    )
    ctx = _context(_state(), goal_id=objective and objective.objective_id)
    snap = ctx.snapshot.model_copy(update={"pokedex": Pokedex(owned=owned, seen=owned)})
    return builder.build(replace(ctx, snapshot=snap)).context


def _objective(kind, **target):
    return Objective(objective_id=f"{kind}_goal", revision=1, kind=kind, target=Target(**target))


DEX = _objective("dex", count=151)
TRAIN = _objective("train", level=20)


@pytest.mark.parametrize("objective", [None, DEX], ids=["no objective", "dex"])
def test_open_and_planner_frames_carry_the_same_dex_targets(objective):
    opened = _frame_facts(objective, open_field=True)
    planned = _frame_facts(objective, open_field=False)

    assert opened["dex_targets"][0]["species"] == "Ivysaur"
    assert opened["dex_targets"] == planned["dex_targets"]


@pytest.mark.parametrize("open_field", [True, False], ids=["open", "planner"])
def test_another_objective_kind_has_no_dex_targets(open_field):
    assert "dex_targets" not in _frame_facts(TRAIN, open_field=open_field)


def test_an_open_frame_without_a_pokedex_list_has_no_dex_targets():
    assert "dex_targets" not in _frame_facts(None, open_field=True, owned=())


def test_the_built_in_player_reads_the_rows_of_an_open_frame():
    facts = dict(_frame_facts(None, open_field=True))

    text = render({"frame_id": "d-1", "scene": "field.free", "state": facts})

    [line] = [line for line in text.splitlines() if line.startswith("dex_targets:")]
    assert '"species":"Ivysaur"' in line
