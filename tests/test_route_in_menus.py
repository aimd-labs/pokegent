"""A lift asks for the floor: the screen says where the player was going."""

from types import SimpleNamespace

from pokegent.actions.field.builder import FieldBuilder
from pokegent.actions.field.open import Route
from pokegent.options.models import fingerprint
from pokegent.options.registry import BuildContext, BuilderRegistry, FrameDraft
from pokegent.state.scenes import SceneResult


def shown(scene, *, open_mode=True, goal="gym", revision=1):
    field = object.__new__(FieldBuilder)
    field.route = Route()
    field.route.told = ("gym", 1), {
        "next": "Use the elevator panel at 0,2", "option": "sign:0", "then": ("Tower 1F", "Town")}
    field.objectives = lambda _goal: SimpleNamespace(objective_id=goal, revision=revision)
    registry = BuilderRegistry()
    registry.open, registry.way = open_mode, field.on_the_way
    registry.register_scenes((scene,), SimpleNamespace(
        build=lambda _ctx: FrameDraft(options=(), state_fingerprint=fingerprint("x"), context={})))
    frame = registry.build(BuildContext(
        snapshot=SimpleNamespace(snapshot_seq=1, run_id="run"),
        scene=SceneResult(scene_id=scene, confidence=1, detector="synthetic"),
        goal_id="gym"), "d1")  # fmt: skip
    return frame.context.get("route")


def test_a_menu_or_question_on_the_way_says_where_the_way_leads():
    way = {"before_this": "Use the elevator panel at 0,2", "then": ("Tower 1F", "Town")}
    assert shown("menu.elevator") == way == shown("dialog.yes_no")


def test_a_battle_another_objective_or_the_closed_mode_say_nothing():
    assert shown("battle.action") is None
    assert shown("menu.elevator", goal="another") is None
    assert shown("menu.elevator", revision=2) is None
    assert shown("menu.elevator", open_mode=False) is None
