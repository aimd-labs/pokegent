"""Free-mode direct movement: ``press(direction, duration)`` without a candidate id (#690).

In free mode the deciding agent may formulate a bounded D-pad movement itself instead of
choosing an offered id. This module does not add a second input lane: a request resolves to the
existing core walk control (``ctl:walk:<D>:<n>``, executor ``field.core_walk``, verifier
``field.core_moved``), and the ordinary executor runs it with the same emulator writer, input
bounds and RAM verification as a chosen option.

What differs is only where legality comes from. A chosen option must still be offered by the
rebuilt frame; a direct request is revalidated against fresh RAM by :func:`refusal`. A missing
candidate is therefore no reason to reject, while a concretely illegal input is: a scene that is
not free field movement, a busy or script-owned screen, a lock, forced movement or unreadable
evidence. Only the D-pad is reachable this way, so no confirmation prompt can be answered
through it and every irreversible-confirmation check stays where it is.
"""

from __future__ import annotations

from typing import Any

from pokegent.actions.field import controls as C
from pokegent.options.models import DecisionFrame, Form, Legality, Option, Risk

#: Accepted spellings of a direction; the canonical form is the controls' compass letter.
DIRECTION_ALIASES = {
    "up": "N", "down": "S", "left": "W", "right": "E",
    "n": "N", "s": "S", "w": "W", "e": "E",
    "north": "N", "south": "S", "west": "W", "east": "E",
}  # fmt: skip
#: Duration is counted in tiles: the walk stops early when blocked or when the game takes over.
MIN_DURATION, MAX_DURATION = 1, C.MAX_WALK_STEPS

#: Outcome vocabulary returned to the agent and logged as the verified stage.
MOVED = "moved"
BLOCKED = "blocked"
DIALOG_STARTED = "dialog_started"
BATTLE_STARTED = "battle_started"
MAP_CHANGED = "map_changed"
REJECTED = "rejected"
#: Another game scene (script, menu) took over on the same map; control returns to the agent.
INTERRUPTED = "interrupted"
#: A map load is in progress and the destination is not readable yet: not a map change.
TRANSITION = "transition"
#: No displacement and a typed executor/adapter failure (timeout, dead endpoint): not a wall.
FAILED = "failed"
#: RAM could not establish the result (unreadable position): never reported as success.
UNVERIFIED = "unverified"
OUTCOMES = (
    MOVED, BLOCKED, DIALOG_STARTED, BATTLE_STARTED, MAP_CHANGED, INTERRUPTED, TRANSITION, FAILED,
    REJECTED, UNVERIFIED,
)  # fmt: skip
#: ``ActionResult.failure_reason`` values that mean the avatar really stood against a wall.
_WALL_REASONS = frozenset({"blocked"})


#: Map coordinates are far smaller; this only bounds the number a request may carry.
MAX_COORDINATE = 1023


class PressRequestError(ValueError):
    """A ``press`` request that is malformed before any game state is consulted."""


def parse_press(raw: Any) -> tuple[str, int]:
    """``{"direction": "left", "duration": 2}`` -> ``("W", 2)``; raise on anything else."""
    if not isinstance(raw, dict):
        raise PressRequestError("press requires an object with direction and duration")
    extra = sorted(set(raw) - {"direction", "duration"})
    if extra:
        raise PressRequestError(f"press has unknown fields: {extra}")
    direction = raw.get("direction")
    if not isinstance(direction, str) or direction.strip().lower() not in DIRECTION_ALIASES:
        raise PressRequestError("press direction must be up, down, left or right")
    duration = raw.get("duration", 1)
    if not isinstance(duration, int) or isinstance(duration, bool):
        raise PressRequestError("press duration must be an integer number of tiles")
    if not MIN_DURATION <= duration <= MAX_DURATION:
        raise PressRequestError(
            f"press duration must be between {MIN_DURATION} and {MAX_DURATION} tiles"
        )
    return DIRECTION_ALIASES[direction.strip().lower()], duration


def option_id(direction: str, duration: int) -> str:
    """The shared control id: a direct press and an offered walk use one vocabulary."""
    return f"{C.PREFIX}:walk:{direction}:{duration}"


def parse_option_id(value: str) -> tuple[str, int] | None:
    """``ctl:walk:W:2`` -> ``("W", 2)``; ``None`` for any other id."""
    parts = value.split(":")
    if len(parts) != 4 or parts[0] != C.PREFIX or parts[1] != "walk":
        return None
    direction, raw_steps = parts[2], parts[3]
    if direction not in C.DIRECTIONS or not raw_steps.isdigit():
        return None
    steps = int(raw_steps)
    if not MIN_DURATION <= steps <= MAX_DURATION or option_id(direction, steps) != value:
        return None
    return direction, steps


def parse_tile_id(value: str) -> tuple[int, int] | None:
    """``tile:12:7`` -> ``(12, 7)``; ``None`` for any other id."""
    parts = value.split(":")
    numbers = parts[1:]
    if parts[0] != "tile" or len(numbers) != 2:
        return None
    if not all(number.isascii() and number.isdigit() for number in numbers):
        return None
    x, y = int(numbers[0]), int(numbers[1])
    return (x, y) if f"tile:{x}:{y}" == value and max(x, y) <= MAX_COORDINATE else None


def tile_option(x: int, y: int) -> Option:
    """Walk to any tile of the open field. The walk itself finds the way on fresh RAM."""
    return Option(
        id=f"tile:{x}:{y}",
        label=f"Walk to {x},{y}",
        description=f"Walk to the tile {x},{y} of this map; stops when the game takes over.",
        legality=Legality.LEGAL,
        facts={
            "core_control": True, "control": "walk", "direct_action": "walk_to",
            "target": {"kind": "tile", "x": x, "y": y},
        },
        executor_ref="field.walk_to",
        executor_args={"x": x, "y": y},
        postcondition_ref="field.at_tile",
        risk=Risk.NORMAL,
        verb="WALK_TO",
    )  # fmt: skip


def _tile(text: str) -> Option | str:
    at = parse_tile_id(f"tile:{text}")
    return tile_option(*at) if at else "tile:x:y takes the two coordinates of map_view"


#: Any tile of the open field, offered without being listed.
TILES = Form("tile:x:y", "walk to any reachable tile of this map", _tile)


def is_direct(option: Option | None) -> bool:
    return option is not None and option.facts.get("direct_action") in ("press", "walk_to")


def press_option(direction: str, duration: int) -> Option:
    """The walk control for a direct request, marked so revalidation reads fresh RAM."""
    noun = "tile" if duration == 1 else "tiles"
    return Option(
        id=option_id(direction, duration),
        label=f"Press {C.COMPASS[direction]} for up to {duration} {noun}",
        description=(
            f"Requested by the agent: face {C.COMPASS[direction]} and walk up to {duration} "
            f"{noun}; stops early when blocked or when the game takes over."
        ),
        legality=Legality.LEGAL,
        facts={
            "core_control": True, "control": "walk", "direction": direction,
            "steps": duration, "direct_action": "press",
        },
        executor_ref=C.WALK,
        executor_args={"direction": direction, "steps": duration},
        postcondition_ref=C.PC_MOVED,
        risk=Risk.LOW,
    )  # fmt: skip


def with_press(frame: DecisionFrame, direction: str, duration: int) -> DecisionFrame:
    """``frame`` carrying the direct press option.

    When the generator already offers the same walk, its entry is replaced by the press (same
    executor, arguments and verifier) so every press reports a movement outcome. A diagnostic
    with that id (offered but not chooseable) keeps the builder's verdict: the frame is
    returned unchanged and the choice is refused as not in the frame.
    """
    wanted = option_id(direction, duration)
    existing = frame.get(wanted)
    if existing is not None and not existing.chooseable:
        return frame
    press = press_option(direction, duration)
    return frame.model_copy(update={
        "options": (*(o for o in frame.options if o.id != wanted), press),
        "all_options": tuple(o for o in frame.all_options if o.id != wanted),
    })  # fmt: skip


def refusal(snapshot: Any, scene: Any) -> str | None:
    """Why fresh RAM forbids a direct D-pad walk now, or ``None`` when it is allowed.

    The same evidence as the offered walk controls (:func:`controls.controllable`): a movement
    scene, not busy, avatar readable, no forced or ongoing movement, and free field UI (no script,
    lock or menu). Unreadable evidence refuses (fail closed).
    """
    scene_id = getattr(scene, "scene_id", None)
    if scene_id not in C._MOVEMENT_SCENES:
        return f"not a free field movement scene ({scene_id})"
    if getattr(scene, "busy", False):
        return "the game is not processing input"
    state = getattr(snapshot, "map", None)
    if getattr(state, "player", None) is None:
        return "the avatar position is unreadable"
    if not C.controllable(snapshot, scene):
        return "the avatar is not under player control (script, lock, menu or forced movement)"
    return None


def _where(snapshot: Any) -> tuple[int, int, int, int] | None:
    state = getattr(snapshot, "map", None)
    player = getattr(state, "player", None)
    if state is None or player is None:
        return None
    ident = state.identity
    return (ident.group, ident.number, player.x, player.y)


def classify(before: Any, after: Any, result: Any) -> str:
    """The movement outcome of an executed (or rejected) direct press.

    ``before`` is the revalidated observation the input was based on, ``after`` the last
    observation of the run (either may be ``None``). Only RAM decides: no outcome is inferred
    from the request itself, and a change is reported as ``moved``/``map_changed`` only when the
    walk verifier also confirmed it. Everything else stays typed: a mid-transition screen is
    ``transition``, a typed non-wall executor failure is ``failed``, and missing or unconfirmed
    evidence is ``unverified`` -- never silently a success and never silently a wall.
    """
    status = getattr(getattr(result, "status", None), "value", None)
    if status == "rejected":
        return REJECTED
    if after is None:
        return UNVERIFIED
    scene_id = after.scene.scene_id
    if scene_id.startswith("battle."):
        return BATTLE_STARTED
    if scene_id.startswith("dialog."):
        return DIALOG_STARTED
    verified = getattr(result, "verified_outcome", None) is True
    failure = getattr(result, "failure_reason", None)
    start = _where(before.snapshot) if before is not None else None
    end = _where(after.snapshot)
    transitioning = scene_id == "field.map_transition"
    if transitioning:
        # A load in progress is not an arrival, verified or not: the destination is not
        # readable yet, so a differing map key read under the fade is the load itself (#690
        # review). The verifier now refuses to confirm one, and this stays typed regardless.
        return TRANSITION
    if start is not None and end is not None and end[:2] != start[:2]:
        if scene_id not in C._MOVEMENT_SCENES:
            # A takeover scene (menu, script, forced movement) on the new map owns the frame, so
            # the change is real but the arrival is not settled: `moved` returns `after.usable`
            # for those scenes, which would otherwise let a verified read of a menu-labelled map
            # become `map_changed` (contracts section 23.5).
            return INTERRUPTED
        if verified:
            return MAP_CHANGED
        # A readable destination is not an arrival: the fade can still be up and the walk verifier
        # can have failed mid-transition, so a different map on its own proves travel, not a
        # confirmed destination (contracts section 23.5).
        return UNVERIFIED
    if start is None or end is None:
        return UNVERIFIED
    if scene_id not in C._MOVEMENT_SCENES:
        return INTERRUPTED  # a script, menu or other scene took over on the same map
    if end != start:
        return MOVED if verified else UNVERIFIED
    if failure in _WALL_REASONS:
        # The walk verifier's own no-displacement verdict (typed, postcondition not met).
        return BLOCKED
    if failure or status == "timed_out" or getattr(result, "error_code", None) == "E_EMULATOR":
        return FAILED  # a typed executor/adapter failure that is not a wall
    return UNVERIFIED
