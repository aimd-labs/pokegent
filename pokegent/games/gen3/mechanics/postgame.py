"""Post-Champion progression facts for FireRed: the Sevii quest that restores Celio's Network
Machine (Bill -> One Island/Celio -> Ruby from Mt. Ember -> Sapphire -> both to Celio).

Facts come only from RAM flags, vars and the bag (ids and the scripts that set them are named in
``rom.constants``). Nothing is inferred from objective text or memory. A step whose proof is
unreadable is ``unknown``; a later proven step discharges every earlier one (the game cannot
reach it otherwise). Before the Hall of Fame this module reports nothing, so pre-Champion
behaviour is unchanged.
"""
from __future__ import annotations

from typing import Any

from pokegent.games.gen3.firered.rom import constants as C

SCHEMA = "postgame/1"
QUEST = "sevii_network_machine"
_CELIO = C.VAR_MAP_SCENE_ONE_ISLAND_POKEMON_CENTER_1F

# (id, proof, next-step label). Proof kinds: ("flag", id) | ("var_at_least", var, value) |
# ("national_dex",). Labels name places and people only; the coach turns them into objectives.
STEPS: tuple[tuple[str, tuple, str], ...] = (
    ("meet_celio", ("var_at_least", _CELIO, 1),
     "Travel with Bill from Cinnabar Island to One Island and meet Celio (Tri-Pass)"),
    ("national_dex", ("national_dex",),
     "Get the National Pokedex from Professor Oak in Pallet Town "
     "(needs 60 Kanto Pokemon caught and One Island visited)"),
    ("ruby_requested", ("var_at_least", _CELIO, 4),
     "Talk to Celio in the One Island Pokemon Center; he asks for the Ruby"),
    ("ruby", ("flag", C.FLAG_GOT_RUBY),
     "Get the Ruby: Mt. Ember (Kindle Road, One Island), Ruby Path to the bottom"),
    ("ruby_delivered", ("var_at_least", _CELIO, 5),
     "Bring the Ruby to Celio in the One Island Pokemon Center (Rainbow Pass)"),
    ("sapphire", ("flag", C.FLAG_RECOVERED_SAPPHIRE),
     "Get the Sapphire: Dotted Hole on Six Island, then the Rocket Warehouse on Five Island"),
    ("network_machine", ("flag", C.FLAG_SYS_CAN_LINK_WITH_RS),
     "Bring the Sapphire to Celio in the One Island Pokemon Center"),
)
STEP_LABELS = {key: label for key, _, label in STEPS}

_KEY_ITEMS = (
    ("tri_pass", C.ITEM_TRI_PASS),
    ("rainbow_pass", C.ITEM_RAINBOW_PASS),
    ("ruby", C.ITEM_RUBY),
    ("sapphire", C.ITEM_SAPPHIRE),
)


def _flag(snapshot: Any, flag: int) -> bool | None:
    flags = getattr(snapshot, "flags", None)
    if flags is None:
        return None
    try:
        return bool(flags.is_set(flag))
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _var(snapshot: Any, var: int) -> int | None:
    table = getattr(snapshot, "vars", None)
    if table is None:
        return None
    try:
        return int(table.get(var))
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _proof(snapshot: Any, proof: tuple) -> bool | None:
    if proof[0] == "flag":
        return _flag(snapshot, proof[1])
    if proof[0] == "var_at_least":
        value = _var(snapshot, proof[1])
        return None if value is None else value >= proof[2]
    # EnableNationalPokedex sets the flag and the var together (plus an unread SaveBlock2 byte).
    flag = _flag(snapshot, C.FLAG_SYS_NATIONAL_DEX)
    value = _var(snapshot, C.VAR_NATIONAL_DEX)
    if flag is False or (value is not None and value != C.NATIONAL_DEX_VAR_VALUE):
        return False
    return None if flag is None or value is None else True


def champion(snapshot: Any) -> bool | None:
    """Hall of Fame entered at least once (``FLAG_SYS_GAME_CLEAR`` stays set afterwards)."""
    return _flag(snapshot, C.FLAG_SYS_GAME_CLEAR)


def quest_complete(snapshot: Any) -> bool | None:
    """Celio's Network Machine restored, i.e. the post-Champion quest is finished."""
    return _flag(snapshot, C.FLAG_SYS_CAN_LINK_WITH_RS)


def _key_items(snapshot: Any) -> dict[str, bool] | None:
    try:
        held = {item.item_id for pocket in snapshot.bag for item in pocket.items
                if item.quantity > 0}
    except (AttributeError, TypeError):
        return None
    return {name: item_id in held for name, item_id in _KEY_ITEMS}


def postgame_progress(snapshot: Any) -> dict[str, Any] | None:
    """Post-Champion progress and the next quest step; ``None`` before the Hall of Fame.

    ``next_step`` is the first step not yet proven. ``league`` says whether League objectives
    are admitted (``closed`` until the Network Machine is restored, then ``rematch``).
    """
    cleared = champion(snapshot)
    if cleared is None:
        return {"schema": SCHEMA, "unknown": "event flags unreadable"}
    if not cleared:
        return None
    proofs = [_proof(snapshot, proof) for _, proof, _ in STEPS]
    states: list[str] = []
    for index, value in enumerate(proofs):
        if value is True or any(later is True for later in proofs[index + 1:]):
            states.append("done")
        else:
            states.append("unknown" if value is None else "todo")
    pending = next((i for i, state in enumerate(states) if state != "done"), None)
    result: dict[str, Any] = {
        "schema": SCHEMA,
        "stage": "post_champion",
        "source": "flags",
        "quest": QUEST,
        "complete": pending is None,
        "league": "rematch" if pending is None else "closed",
        "steps": {key: state for (key, _, _), state in zip(STEPS, states, strict=True)},
    }
    if pending is not None:
        key = STEPS[pending][0]
        result["next_step"] = {"id": key, "label": STEP_LABELS[key],
                               "state": states[pending]}
    items = _key_items(snapshot)
    if items is not None:
        result["key_items"] = items
    return result


def next_step_text(snapshot: Any) -> str | None:
    """One readable line for rejection reasons; ``None`` when nothing is pending or unknown."""
    progress = postgame_progress(snapshot)
    step = (progress or {}).get("next_step")
    return None if step is None else step["label"]


# -- League objective recognition (admission) --------------------------------------------------

#: Map-name prefixes genuinely behind the League guard door (Elite Four/Champion rooms and the
#: corridor). ``IndigoPlateau`` maps (the PC lobby ``IndigoPlateau_PokemonCenter_1F``, the
#: building and exterior) stay accessible even mid-quest: the guard only blocks the door.
LEAGUE_MAP_PREFIXES = ("pokemonleague",)
#: include/constants/opponents.h: Elite Four 410..413, first Champion 438..440, rematches 735..741.
LEAGUE_TRAINERS = frozenset((*range(410, 414), *range(438, 441), *range(735, 742)))
_DEFEAT_FLAGS = frozenset(range(C.FLAG_DEFEATED_LORELEI, C.FLAG_DEFEATED_CHAMP + 1))


def _league_map(name: str | None) -> bool:
    if not name:
        return False
    from pokegent.goals.validate import normalize_map_name

    return normalize_map_name(name).startswith(LEAGUE_MAP_PREFIXES)


def _probe_target(probe: Any) -> str | None:
    if probe.kind == "any_of":
        # any_of is OR: the objective is satisfied by the first reachable branch, so a League
        # member is only mandatory when EVERY satisfiable branch is a League target. A mixed
        # OR with a reachable non-League alternative is admitted, mirroring
        # ObjectiveStore._probe_satisfied.
        matches = [_probe_target(child) for child in probe.children]
        if matches and all(match is not None for match in matches):
            return matches[0]
        return None
    if probe.kind == "map_arrival" and probe.map_key is not None:
        from pokegent.games.gen3.firered.maps import map_names

        try:
            name = map_names.map_name(*probe.map_key)
        except Exception:  # an unreadable name table recognises nothing
            return None
        return f"the League map {name}" if _league_map(name) else None
    if probe.kind == "flag" and probe.flag is not None and probe.expected:
        from pokegent.goals.validate import TRAINER_FLAGS_START

        if probe.flag in _DEFEAT_FLAGS or probe.flag - TRAINER_FLAGS_START in LEAGUE_TRAINERS:
            return "an Elite Four/Champion battle"
    return None


def league_target(resolved: Any) -> str | None:
    """What makes a resolved objective a League objective, or ``None``.

    Only typed facts count: the target or navigation map, an arrival probe's map, or an Elite
    Four/Champion defeat flag (also as a trainer-defeated probe). Free text is never read.
    """
    for target in (resolved.target, resolved.navigation_target):
        name = getattr(target, "map_name", None)
        if _league_map(name):
            return f"the League map {name}"
    return next(filter(None, (_probe_target(probe) for probe in resolved.probes)), None)
