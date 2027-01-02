"""Core field controls: primitive actions that never depend on the planner (#673).

A person exploring the field walks, turns, presses A or B, and uses a known field move on the
tile in front. These controls give the deciding agent the same reach. They are offered whenever
fresh RAM shows a controllable avatar, whatever the route search or option planner produced, so
a missing or truncated planner option can never leave the agent without a legal action.

Every control keeps the ordinary safety contract: bounded inputs and frames, fresh-state
revalidation before input, and a RAM verifier with a typed failure reason. Pressing A grants
no new confirmation authority: dialogs and prompts it opens are owned by their usual families
and prompt policies.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Mapping

from pokegent.actions._exec.models import Advance, ExecutionKind, Tap, WaitUntil
from pokegent.actions._exec.registry import Arg, ExecutorSpec, StepContext, VerifierSpec
from pokegent.actions.field import evidence as E
from pokegent.games.gen3 import mechanics_ids as I
from pokegent.options.models import Legality, Option, Risk
from pokegent.options.registry import BuildContext, FrameDraft, relevant_state_signature

PREFIX = "ctl"
WALK = "field.core_walk"
PRESS = "field.core_press"
FIELD_MOVE = "field.core_field_move"
PC_MOVED = "field.core_moved"
PC_PRESSED = "field.core_pressed"
PC_FIELD_MOVE = "field.core_field_move_done"
#: the existing face executor and verifier (one turn tap, RAM facing)
FACE = "field.face"
PC_FACING = "field.facing"

DIRECTIONS = ("N", "S", "W", "E")
COMPASS = {"N": "north", "S": "south", "W": "west", "E": "east"}
#: Bounded step counts. The walk stops early when a step does not move the avatar.
WALK_STEPS = (1, 4, 12)
MAX_WALK_STEPS = max(WALK_STEPS)
#: frames a press may take to settle (a step is 16 frames, a turn 8; busy-but-owned frames wait)
STEP_SETTLE = 80
#: a step onto a spinner, ice or a current ends where the ride ends
RIDE_SETTLE = 1500
BUTTONS = ("A", "B", "SELECT", "START")
PRESS_HOLD, PRESS_WAIT = 2, 1
#: Field moves usable from the party menu on the faced tile: key -> (name, move id).
FIELD_MOVES = {
    "cut": ("Cut", I.MOVE_CUT),
    "surf": ("Surf", I.MOVE_SURF),
    "strength": ("Strength", I.MOVE_STRENGTH),
    "rock_smash": ("Rock Smash", I.MOVE_ROCK_SMASH),
    "waterfall": ("Waterfall", I.MOVE_WATERFALL),
}
_MOVE_IDS = tuple(move_id for _name, move_id in FIELD_MOVES.values())
_MOVEMENT_SCENES = frozenset({E.FREE, E.DARKNESS})
_LISTED = 16  # bound for the warps and objects listed in the observation


def is_control(option: Option) -> bool:
    return option.facts.get("core_control") is True


def withheld_reason(snapshot: Any, scene: Any) -> str | None:
    """Why fresh RAM does not show a free, controllable avatar; ``None`` when it does.

    ``PLAYER_AVATAR_FLAG_CONTROLLABLE`` is not a general input-ready bit: it is 0 on most idle
    overworld frames, so it never decides an ordinary tile. It only matters on a forced-movement
    tile, where it says whether the game skips the slide for the next step. Script locks and
    menus are covered by ``_free_field_observation``.

    The primitive controls need positively observed ready input ownership: ``preventStep``
    False (true or unknown withholds) and no active or pending forced move
    (:func:`~pokegent.actions.field.evidence.input_withheld`, shared with the classifier and
    ``_free_field_observation``). Checked before ``scene busy`` so the telemetry names the cause.
    """
    from pokegent.actions.field.macros import _free_field_observation
    from pokegent.pipeline import Observation

    state = getattr(snapshot, "map", None)
    player = getattr(state, "player", None)
    if scene.scene_id not in _MOVEMENT_SCENES:
        return "not a movement scene"
    if player is None:
        return "player unreadable"
    try:
        not_owned = E.input_withheld(snapshot)
    except Exception as exc:  # unreadable evidence withholds the controls (fail closed)
        return f"input ownership unreadable ({type(exc).__name__})"
    if not_owned is not None:
        return not_owned
    if scene.busy:
        return "scene busy"
    if player.forced:
        return "forced movement"
    if player.moving:
        return "player moving"
    try:
        free = _free_field_observation(Observation(snapshot, scene))
    except Exception as exc:  # unreadable UI evidence withholds the controls (fail closed)
        return f"field state unreadable ({type(exc).__name__})"
    return None if free else "field not free (script, lock, menu or forced movement)"


def controllable(snapshot: Any, scene: Any) -> bool:
    """Fresh RAM shows a free, controllable avatar in a movement scene (no script, no menu)."""
    return withheld_reason(snapshot, scene) is None


def carrier_slot(snapshot: Any, move_id: int) -> int | None:
    """The first non-egg party member that knows ``move_id``."""
    for member in getattr(snapshot, "party", ()):
        if getattr(member, "is_egg", False):
            continue
        if any(int(move.move_id) == move_id for move in member.moves):
            return int(member.slot)
    return None


def _usable_field_moves(snapshot: Any) -> list[tuple[str, str, int, int]]:
    from pokegent.navigation.capabilities import from_snapshot

    try:
        caps = from_snapshot(snapshot)
    except Exception:  # capability facts unreadable: no field-move control (fail closed)
        return []
    out = []
    for key, (name, move_id) in FIELD_MOVES.items():
        if not caps.has(key):
            continue
        slot = carrier_slot(snapshot, move_id)
        if slot is not None:
            out.append((key, name, move_id, slot))
    return out


def control_options(snapshot: Any, scene: Any, *, start: bool = True) -> list[Option]:
    """The core controls for this snapshot, or none when the avatar is not controllable.

    ``start`` is false when field menus are disabled by configuration.
    """
    if not controllable(snapshot, scene):
        return []
    player = snapshot.map.player
    base = {"core_control": True, "policy_note": "core control; always available"}
    options: list[Option] = []
    for d in DIRECTIONS:
        for steps in WALK_STEPS:
            noun = "step" if steps == 1 else "steps"
            options.append(Option(
                id=f"{PREFIX}:walk:{d}:{steps}",
                label=f"Walk {COMPASS[d]} up to {steps} {noun}",
                description=(
                    f"Face {COMPASS[d]} and walk up to {steps} {noun}; stops early when blocked "
                    "or when the game takes over (warp, battle, dialog)."
                ),
                legality=Legality.LEGAL,
                facts={**base, "control": "walk", "direction": d, "steps": steps},
                executor_ref=WALK,
                executor_args={"direction": d, "steps": steps},
                postcondition_ref=PC_MOVED,
                risk=Risk.LOW,
            ))  # fmt: skip
    for d in DIRECTIONS:
        if d == player.facing:
            continue
        options.append(Option(
            id=f"{PREFIX}:face:{d}",
            label=f"Turn to face {COMPASS[d]}",
            description=f"Turn to face {COMPASS[d]} without stepping.",
            legality=Legality.LEGAL,
            facts={**base, "control": "face", "direction": d},
            executor_ref=FACE,
            executor_args={"turn_to": d},
            postcondition_ref=PC_FACING,
            risk=Risk.LOW,
        ))  # fmt: skip
    what_for = {
        "A": "talk, read or interact with what is in front",
        "B": "cancel",
        "SELECT": "use the registered key item",
        "START": "open the start menu",
    }
    for button in BUTTONS if start else BUTTONS[:-1]:
        what = what_for[button]
        options.append(Option(
            id=f"{PREFIX}:press:{button.lower()}",
            label=f"Press {button}",
            description=f"Press {button} once ({what}).",
            legality=Legality.LEGAL,
            facts={**base, "control": "press", "button": button},
            executor_ref=PRESS,
            executor_args={"button": button},
            postcondition_ref=PC_PRESSED,
            risk=Risk.LOW,
        ))  # fmt: skip
    for key, name, move_id, slot in _usable_field_moves(snapshot):
        options.append(Option(
            id=f"{PREFIX}:field_move:{key}",
            label=f"Use {name} on the tile in front",
            description=(
                f"Use {name} from the party menu while facing {COMPASS[player.facing]}. "
                "If nothing in front can take it, the game refuses and the menu is closed."
            ),
            legality=Legality.CONDITIONAL,
            facts={**base, "control": "field_move", "field_move": key, "move_name": name,
                   "facing": player.facing},
            executor_ref=FIELD_MOVE,
            executor_args={"party_slot": slot, "move_id": move_id},
            postcondition_ref=PC_FIELD_MOVE,
        ))  # fmt: skip
    return options


def observation(snapshot: Any) -> dict[str, Any] | None:
    """Bounded position/surroundings facts for exploring without planner options.

    These are hints for the agent, never a gate: an unreadable neighbour is ``unknown`` and the
    walk controls stay offered. This dict reaches the model verbatim, so every key is a plain
    lowercase word and every text value is player prose (no ``snake_case`` or raw map
    constants): the payload guard rejects any executor-argument token, such as an option's
    ``local_id`` argument name, that appears in model-facing text (#673 hotfix).
    """
    state = getattr(snapshot, "map", None)
    player = getattr(state, "player", None)
    if state is None or player is None:
        return None
    from pokegent.actions.field.targets import pretty_map_name
    from pokegent.games.gen3.firered.maps.map_motion import predict_step

    around: dict[str, str] = {}
    for d in DIRECTIONS:
        try:
            prediction = predict_step(state, d)
            outcome = _prose(prediction.outcome)
            if prediction.outcome == "blocked" and prediction.reason:
                outcome += f" ({_prose(prediction.reason)})"
            around[d] = outcome
        except Exception:
            around[d] = "unknown"
    ident = state.identity
    return {
        "map": {
            "group": ident.group,
            "number": ident.number,
            "name": pretty_map_name(ident.name),
        },
        "position": [player.x, player.y],
        "facing": player.facing,
        "surfing": bool(player.surfing),
        "biking": bool(player.biking),
        "ahead": around,
        "warps": [
            {"x": w.x, "y": w.y, "to": pretty_map_name(w.dest_name)}
            for w in state.warps[:_LISTED]
        ],
        "objects": [
            {"npc": o.local_id, "x": o.x, "y": o.y, "kind": _prose(o.role)}
            for o in state.objects
            if o.hidden_flag_set is not True and (o.live is None or not o.live.invisible)
        ][:_LISTED],
    }


def _prose(value: object) -> str:
    """``item_ball`` -> ``item ball``: identifiers rendered as words for model-facing text."""
    return str(value).replace("_", " ")


_WALK_FAILURE_TOKENS = (
    "postcondition", "wall", "refused", "blocked", "no effect", "did not move",
)
_WALK_FAILURE_CODES = ("E_POSTCONDITION_NOT_MET", "E_WAIT_TIMEOUT_WALL")


def _is_walk_failure(record: Mapping[str, Any]) -> bool:
    reason = str(record.get("failure_reason") or record.get("reason") or "").lower()
    code = str(record.get("error_code") or "")
    return code in _WALK_FAILURE_CODES or any(token in reason for token in _WALK_FAILURE_TOKENS)


def _recent_blocked_walk_directions(records, snapshot: Any) -> frozenset[str]:
    """Directions whose newest attempt was refused on this exact map+tile (#948/#950).

    Mirrors ``open._not_again``: a walk refused at this very position stays choosable,
    but is demoted (moved after the other controls, ``selection_reason`` set) until the
    avatar leaves the tile or the relevant state changes.  An attempt the game
    interrupted is not evidence the tile is blocked.  A record without position
    provenance (older producers, synthetic rows) never blocks: it fails open.
    """
    if not records:
        return frozenset()
    map_ = getattr(snapshot, "map", None)
    player = getattr(map_, "player", None)
    identity = getattr(map_, "identity", None)
    if map_ is None or player is None or identity is None:
        return frozenset()  # fail open: cannot prove where the player stands
    here_map = (identity.group, identity.number)
    here_tile = (player.x, player.y)
    signature = relevant_state_signature(snapshot)
    blocked: set[str] = set()
    for direction in DIRECTIONS:
        prefix = f"{PREFIX}:walk:{direction}:"
        for row in reversed(records):
            option_id = str(row.get("option_id") or "")
            if row.get("relevant_state") != signature or not option_id.startswith(prefix):
                continue
            if tuple(row.get("map_key") or ()) != here_map:
                break  # refused on another map: not evidence here
            if tuple(row.get("tile") or ()) != here_tile:
                break  # a movement happened: the refusal no longer applies
            if not row.get("interrupted_scene") and _is_walk_failure(row):
                blocked.add(direction)
            break  # the newest attempt for this direction at this place decides
    return frozenset(blocked)


def with_controls(draft: FrameDraft, ctx: BuildContext, *, start: bool = True) -> FrameDraft:
    """Append the core controls (and their observation) to a field draft.

    A withheld control set is never silent: the draft context then carries
    ``controls = {"withheld": <reason>}`` (``options.built`` publishes it as ``controls_withheld``).
    ``start`` is false when field menus are disabled by configuration (#673).
    """
    controls = control_options(ctx.snapshot, ctx.scene, start=start)
    if not controls:
        reason = withheld_reason(ctx.snapshot, ctx.scene) or "no control applies"
        return replace(draft, context={**draft.context, "controls": {"withheld": reason}})
    blocked = _recent_blocked_walk_directions(ctx.recent_failed, ctx.snapshot)
    if blocked:
        def is_blocked_walk(option: Option) -> bool:
            return (
                option.facts.get("control") == "walk"
                and option.facts.get("direction") in blocked
            )

        # Demote, never remove: blocked directions move after every other control, so a
        # different direction is offered first while every walk stays choosable (#950).
        controls = [
            option for option in controls if not is_blocked_walk(option)
        ] + [
            option for option in controls if is_blocked_walk(option)
        ]
        controls = [
            option.model_copy(update={"facts": {
                **dict(option.facts),
                "selection_reason": "recent_walk_failure",
                "selection_suppressed": True,
                "reason": dict(option.facts).get("reason") or "filtered: recent_walk_failure",
            }})
            if option.facts.get("control") == "walk" and option.facts.get("direction") in blocked
            else option
            for option in controls
        ]
    taken = {option.id for option in draft.options}
    context = dict(draft.context)
    try:
        facts = observation(ctx.snapshot)
    except Exception:
        facts = None
    if facts is not None:
        if "map_view" in context:  # it draws both lists, and the options name their tiles
            facts = {k: v for k, v in facts.items() if k not in ("warps", "objects", "map")}
        if blocked:
            facts["recent_walk_failures"] = sorted(blocked)
        context["controls"] = facts
    return replace(
        draft,
        options=(*draft.options, *(option for option in controls if option.id not in taken)),
        context=context,
    )


# -- executors ---------------------------------------------------------------------------------


def _where(obs: Any) -> tuple[object, ...] | None:
    state = getattr(obs.snapshot, "map", None)
    player = getattr(state, "player", None)
    if state is None or player is None:
        return None
    return (state.identity.group, state.identity.number, player.x, player.y)


def _settled(obs: Any) -> bool:
    if obs.scene.scene_id not in _MOVEMENT_SCENES:
        return True  # the game took over (warp, battle, dialog): the walk ends here
    player = obs.snapshot.map.player if obs.snapshot.map is not None else None
    return player is not None and not player.moving and player.tile_transition_state == 0


def _owns_input(obs: Any) -> bool:
    """Fresh RAM still shows the d-pad as the player's (re-checked before every further step)."""
    try:
        return E.input_withheld(obs.snapshot) is None
    except Exception:
        return False


def _boundary(obs: Any) -> bool:
    """After a press: the game took over, or the avatar stands still and the frame is either
    ready again or no longer the player's (preventStep, a pending or active forced move)."""
    if obs.scene.scene_id not in _MOVEMENT_SCENES:
        return True
    return _settled(obs) and (not obs.scene.busy or not _owns_input(obs))


def walk(ctx: StepContext):
    """Face ``direction`` and step up to ``steps`` tiles, one verified tile at a time.

    The walk manages its own busy boundary (``macro_manages_busy``): after every press it waits
    for a still, ready avatar and ends as soon as fresh RAM no longer shows the d-pad as the
    player's, instead of waiting for the game to hand it back and pressing on (#683).
    """
    from pokegent.actions.field.macros import BUTTON, STEP_HOLD, STEP_WAIT, face_after_rest
    from pokegent.pipeline import Observation

    direction = ctx.args["direction"]
    steps = int(ctx.args["steps"])
    obs = Observation(ctx.snapshot, ctx.scene)
    player = ctx.snapshot.map.player
    if player.facing != direction:
        before = _where(obs)
        obs = yield from face_after_rest(obs, direction)
        obs = yield WaitUntil(_boundary, max_frames=RIDE_SETTLE)
        if obs.scene.scene_id not in _MOVEMENT_SCENES or not _owns_input(obs):
            return obs
        if _where(obs) != before:
            return obs  # the press stepped instead of turning: look again before walking on
    for _ in range(steps):
        before = _where(obs)
        obs = yield Tap(BUTTON[direction], hold_frames=STEP_HOLD, wait_frames=STEP_WAIT)
        obs = yield WaitUntil(_boundary, max_frames=RIDE_SETTLE)
        if obs.scene.scene_id not in _MOVEMENT_SCENES:
            return obs  # the game took over; its own family owns the next decision
        if not _owns_input(obs):
            return obs  # preventStep, a forced move (ice, current ...) or unknown: stop pressing
        after = _where(obs)
        if after is None or after == before or after[:2] != before[:2]:
            return obs  # blocked, unreadable or a new map: stop here
        if before is None or abs(after[2] - before[2]) + abs(after[3] - before[3]) > 1:
            return obs  # the tile carried the avatar on: the way ahead is a different one
    return obs


def press(ctx: StepContext):
    return Tap(ctx.args["button"].lower(), hold_frames=PRESS_HOLD, wait_frames=PRESS_WAIT)


class FieldMoveRefused(RuntimeError):
    failure_reason = "field_move_refused"


def _field_move_executor(macros: Any):
    def use(ctx: StepContext):
        """Use a known HM move from the party menu on the faced tile.

        The game's own field-move setup decides whether the faced tile can take the move.
        A refusal keeps the party menu open; that is a typed failure and the executor's
        cleanup closes the menu layers again.
        """
        obs = yield from macros._use_party_field_move(ctx)

        def left_party(current) -> bool:
            ui = current.snapshot.ui
            party = ui.menu.party if ui is not None and ui.valid and ui.menu else None
            return not (party is not None and party.active_hint is True)

        obs = yield WaitUntil(left_party, max_frames=240, max_wall_s=20.0,
                              failure_reason="field_move_refused")  # fmt: skip
        if not left_party(obs):
            raise FieldMoveRefused("the game refused the field move here")
        return (yield Advance(frames=2))

    return use


def executor_specs(macros: Any) -> list[ExecutorSpec]:
    from pokegent.actions.field.macros import _field_free_after_bag_failure

    walk_allowed = frozenset({*_MOVEMENT_SCENES, "field.map_transition", "scene.unknown"})
    menu_allowed = frozenset({
        *_MOVEMENT_SCENES, "menu.open", "menu.start", "party.list", "party.action",
        "field.map_transition", "field.scripted_movement", "scene.unknown",
    })  # fmt: skip
    return [
        ExecutorSpec(
            WALK, ExecutionKind.MACRO, walk,
            args={"direction": Arg(str, choices=DIRECTIONS),
                  # Offered walks use WALK_STEPS; a free-mode press may ask for any count
                  # within the same bound (#690).
                  "steps": Arg(int, min=1, max=MAX_WALK_STEPS)},
            allowed_scenes=walk_allowed,
            max_inputs=MAX_WALK_STEPS + 1,
            max_frames=(MAX_WALK_STEPS + 1) * (STEP_SETTLE + 10) + RIDE_SETTLE,
            settle_frames=300, settle_wall_s=20.0, macro_manages_busy=True,
        ),  # fmt: skip
        ExecutorSpec(
            PRESS, ExecutionKind.ATOMIC, press,
            args={"button": Arg(str, choices=BUTTONS)},
            allowed_scenes=_MOVEMENT_SCENES,
            max_inputs=1, max_frames=PRESS_HOLD + PRESS_WAIT + 8,
            settle_frames=120, settle_wall_s=10.0,
        ),  # fmt: skip
        ExecutorSpec(
            FIELD_MOVE, ExecutionKind.MACRO, _field_move_executor(macros),
            args={"party_slot": Arg(int, min=0, max=5),
                  "move_id": Arg(int, choices=_MOVE_IDS)},
            allowed_scenes=menu_allowed,
            max_inputs=60, max_frames=6000, settle_frames=1800, settle_wall_s=90.0,
            failure_cleanup=_field_free_after_bag_failure, macro_manages_busy=True,
        ),  # fmt: skip
    ]


# -- verifiers ---------------------------------------------------------------------------------


def _key(snapshot: Any) -> tuple[object, ...] | None:
    state = getattr(snapshot, "map", None)
    player = getattr(state, "player", None)
    if state is None or player is None:
        return None
    return (state.identity.group, state.identity.number, player.x, player.y)


def moved(ctx) -> bool:
    """The avatar changed tile or map, or the game took over during the walk.

    While ``field.map_transition`` is up the destination is not readable yet, so a differing
    map/tile key is the load itself, not a confirmed arrival: the verifier keeps polling
    through the fade and refuses to set ``verified_outcome`` on it (#690 review). A load that
    never lands ends as ``transition`` in ``direct.classify``, never as a success.

    A bare ``scene.unknown`` frame is the same (live #949): no detector claimed the scene, and
    the old *usable read* shortcut let a mid-fade walk be marked verified and its incoherent
    placement (SaveBlock != object event - 7) be captured as a checkpoint. A walk into a warp
    is a landing only when the arrival is readable and the reader's placement is consistent
    again, exactly as for Dig/Teleport (#879).
    """
    scene_id = ctx.scene.scene_id
    if scene_id not in _MOVEMENT_SCENES and scene_id != "field.map_transition":
        if scene_id == "scene.unknown":
            return False  # a load no detector claims is not a landing (#949)
        return ctx.after.usable  # battle/dialog/warp started by the walk
    before, after = _key(ctx.before), _key(ctx.after)
    if before is None or after is None or after == before:
        return False
    if scene_id != "field.map_transition" and after[:2] != before[:2]:
        # A changed map is an arrival only with the checkpoint-conformance placement the
        # reader already computes (SaveBlock == object event - 7): a populated-but-
        # inconsistent mid-fade destination keeps waiting instead of being accepted (#879).
        player = getattr(getattr(ctx.after, "map", None), "player", None)
        if player is None or getattr(player, "position_consistent", False) is not True:
            return False
    return scene_id != "field.map_transition"


def moved_failure(ctx) -> str | None:
    before, after = _key(ctx.before), _key(ctx.after)
    if after is None:
        return "position_unreadable"
    if before == after:
        return "blocked"
    return None


#: The tile a step in each facing direction lands on.
_STEP_DELTA = {"N": (0, -1), "S": (0, 1), "W": (-1, 0), "E": (1, 0)}


def walk_refused(ctx) -> bool:
    """The map itself declined the step: the tile the avatar pressed into is impassable.

    A refused live ``ctl:walk:*`` spent the whole 120-frame verifier window on a step the map had
    already declined, and ended ``field.core_moved not met (frame_limit); blocked``.  This only
    *ends the wait* -- the walk is still reported as a failed postcondition, so the counter and
    the reason are unchanged.

    Ruling out the step is per-step static evidence, not the absence of movement.  A still avatar
    proves nothing: the step can be queued behind a turn or behind a loaded runner's input
    latency, and it still arrives inside the verifier's window -- an elapsed-time predicate would
    cut that window short and reject a step the walk could have reported.  What no waiting
    changes is the map: ``MapState.collision`` on the faced tile is a property of the map, so a
    walk into a non-zero collision is decided at once, while every other refusal (an NPC in the
    way, an elevation mismatch) fails closed and keeps the original bounded window.

    The avatar must still be still, unforced and transition-settled on the tile it started from,
    so the refusal is judged against a finished step rather than a running one.
    """
    state = getattr(ctx.after, "map", None)
    player = getattr(state, "player", None)
    if state is None or player is None or ctx.scene.scene_id not in _MOVEMENT_SCENES:
        return False
    if player.moving or player.forced or getattr(player, "tile_transition_state", None) != 0:
        return False
    before, after = _key(ctx.before), _key(ctx.after)
    if before is None or before != after:
        return False
    delta = _STEP_DELTA.get(getattr(player, "facing", "") or "")
    collision = getattr(state, "collision", None)
    if delta is None or collision is None:
        return False
    return collision(player.x + delta[0], player.y + delta[1]) != 0


def pressed(ctx) -> bool:
    before, after = ctx.before.emulator_frame, ctx.after.emulator_frame
    return bool(ctx.after.usable and before is not None and after is not None and after > before)


def field_move_done(ctx) -> bool:
    """The party menu closed and the game is back in the field or running the move's script."""
    ui = ctx.after.ui
    party = ui.menu.party if ui is not None and ui.valid and ui.menu is not None else None
    if party is not None and party.active_hint is True:
        return False
    return bool(ctx.after.usable) and not ctx.scene.scene_id.startswith(("party.", "menu."))


def field_move_failure(ctx) -> str | None:
    return None if field_move_done(ctx) else "field_move_refused"


def verifier_specs() -> list[VerifierSpec]:
    return [
        VerifierSpec(PC_MOVED, moved, max_frames=120, max_wall_s=10.0,
                     failure_reason=moved_failure, give_up=walk_refused),  # fmt: skip
        VerifierSpec(PC_PRESSED, pressed, max_frames=4, max_wall_s=2.0),
        VerifierSpec(PC_FIELD_MOVE, field_move_done, max_frames=240, max_wall_s=20.0,
                     failure_reason=field_move_failure),  # fmt: skip
    ]
