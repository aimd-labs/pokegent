"""What an option of the open field is called: by what the screen shows, not by its event type."""

from __future__ import annotations

from typing import Any

from pokegent.actions.field.targets import pretty_map_name
from pokegent.games.gen3.firered.maps import looks
from pokegent.games.gen3.firered.maps.map_schema import MapState
from pokegent.options.models import Option


def label(option: Option, state: MapState, snapshot: Any, graph: Any = None) -> str:
    target = option.facts.get("target", {})
    kind = target.get("kind")
    if kind == "npc":
        return _person(option, state, target)
    if kind == "sign":
        return _sign(option, state, target)
    if kind == "grass":
        return option.label.replace("Train in this tall-grass patch",
                                    "Walk around in the tall grass")  # fmt: skip
    if kind == "warp":
        return _way(option, state, target, snapshot, graph)
    return option.label


def somebody(state: MapState | None, local_id: int) -> str:
    person = state.object_by_local_id(local_id) if state is not None else None
    return (looks.look(person.graphics_id) if person is not None else None) or "a person"


def _person(option: Option, state: MapState, target: dict[str, Any]) -> str:
    person = state.object_by_local_id(int(target.get("local_id", -1)))
    look = looks.look(person.graphics_id) if person is not None else None
    if look is None:
        return option.label
    if person.graphics_id in looks.THINGS:
        return f"Look at {look}"
    facts = option.facts
    said = f"Talk to {look}"
    if facts.get("trainer_kind") == "gym_leader":
        said += ", the gym leader"
    if facts.get("trainer_defeated") is not None:
        beaten = facts["trainer_defeated"]
        said += " (already beaten)" if beaten else " (a trainer you have not beaten yet)"
    return said


def _sign(option: Option, state: MapState, target: dict[str, Any]) -> str:
    event = next((bg for bg in state.bg_events if bg.index == target.get("bg")), None)
    if event is None:
        return option.label
    if (state.identity.name or "").endswith("Elevator"):
        return "Use the elevator panel"
    thing = looks.furniture(state.behavior(event.x, event.y))
    if thing is not None:
        return f"Look at {thing}"
    if looks.behavior_info(state.behavior(event.x, event.y)).kind == "sign":
        return "Read the sign"
    return option.label if option.label == "Read the sign" else "Examine this spot"


def _way(option: Option, state: MapState, target: dict[str, Any], snapshot: Any, graph: Any) -> str:
    text = option.label
    if target.get("dynamic") is True:
        # The game remembers where this exit leads: the floor an elevator was sent to.
        way = getattr(snapshot, "dynamic_warp", None)
        where = pretty_map_name((way.map_group, way.map_number)) if way is not None else ""
        return text.replace("an unknown place", where) if where else text
    if "cave entrance" in text:
        there = graph.state(tuple(target.get("dest") or ())) if graph is not None else None
        if there is not None and there.identity.map_type_name != "underground":
            leaving = state.identity.map_type_name == "underground"
            text = text.replace("cave entrance", "cave exit" if leaving else "door")
    return text
