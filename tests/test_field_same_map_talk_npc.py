"""Same-map talk objectives must keep their NPC when the navigation plan targets the map.

Regression for #847: once the player is on the objective's map, the navigation plan
resolves to a map-level target (local_id None), which shadowed the objective's own
``npc`` and dropped ``required_npc`` entirely — so an NPC outside the camera window
(live None) was never offered and the agent looped on the map exit.
"""

from test_field_planned_prefix import _FakeGraph
from test_field_targets_hidden_flags import _object, _state
from test_probe_primitives import snapshot

from pokegent.actions.field.builder import FieldBuilder
from pokegent.goals.models import Objective
from pokegent.goals.validate import ResolvedObjective, ResolvedTarget
from pokegent.navigation.adapter import NavigationAdapter, NavigationLookup
from pokegent.navigation.models import NavigationPlan, NavigationTarget
from pokegent.options.registry import BuildContext
from pokegent.state.scenes import SceneResult


def test_same_map_talk_keeps_required_npc_when_plan_targets_the_map():
    # ZAPDOS-like NPC outside the camera window: template only, not spawned,
    # hide flag clear (Power Plant hide flag 93).
    npc = _object(6, role="npc", x=3, y=3, hidden_flag_id=93, hidden_flag_set=False)
    state = _state((npc,))
    objective = Objective(
        objective_id="talk_zapdos", revision=1, kind="talk",
        target={"map": "DemoMap", "npc": 6},
    )
    resolved = ResolvedObjective(
        objective,
        ResolvedTarget(group=0, number=0, npc=6, x=3, y=3),
        (),
        # the map-level navigation target that shadowed the objective's NPC (#847):
        # once the player is on the map, the ROM navigation resolves to the map
        # itself (npc None) instead of the NPC outside the camera window.
        navigation_target=ResolvedTarget(group=0, number=0, x=2, y=2),
    )
    # The player is already on the map; the navigation plan degrades to the
    # map itself (local_id None) exactly as the issue reports.
    plan = NavigationPlan(
        NavigationTarget(0, 0, x=2, y=2),
        NavigationTarget(0, 0, x=2, y=2),
        0,
        (),
    )
    graph = _FakeGraph(names={(0, 0): "DemoMap"})
    adapter = NavigationAdapter(graph)
    adapter.plan_result = lambda *_args, **_kwargs: NavigationLookup(plan)
    builder = FieldBuilder(
        field_menu=False,
        objectives=lambda _: resolved,
        navigation=adapter,
    )
    snap = snapshot().model_copy(update={"map": state})
    ctx = BuildContext(
        snapshot=snap,
        scene=SceneResult(scene_id="field.free", confidence=1, detector="invented"),
        goal_id=objective.objective_id,
    )
    draft = builder.build(ctx)
    talk = [o for o in draft.options if o.id == "talk:6"]
    # pre-fix the plan target shadowed resolved.target.npc and dropped talk:6
    assert len(talk) == 1
    assert talk[0].chooseable is True
