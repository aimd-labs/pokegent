"""One decision as short text a language model reads well.

Facts that are false, null or empty are left out (the guide says so), which removes most of a
field frame without hiding anything. Option ids are never changed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

#: State keys that have their own line, or repeat the option list.
_OWN_LINE = frozenset({"scene", "objective", "prompt", "goal", "summary"})
#: Bookkeeping of the runner and of the menu structures, which no player would look at.
_INTERNAL = frozenset({
    "menu_rows",
    "recent_choices", "repetition_scope", "menu_variant", "entries_labelled", "callback",
    "max_showed", "scroll_offset", "team_facts_text",
})
#: Slots of a rendered menu choice that say nothing: there is no news in "Risk: none".
_FILLER = re.compile(
    r"(Objective: (not stated|no active objective|adapter choice)|Repetition: not chosen here yet"
    r"|Cost: (one menu action|unknown)|Prerequisites: (enabled|unknown)|Risk: none|reversible yes"
    r"|Novelty: (n/a|not previously selected))\.?")

GUIDE = """\
You play Pokemon FireRed through Pokegent. It reads the game's memory and offers only legal \
actions; you decide, it presses the buttons and verifies the result.

Each turn you get the scene, the result of your last action, the state and a list of options \
"id - what it does | cost | flags". Pick exactly one id.
- In the field the whole map is open to you. map_view draws it, options name what is on it. \
You are free to explore.
- also_accepted shows ids that are valid but too many to list. Fill in the blanks yourself: \
tile:12:7 walks to any reachable tile, name:ASH types a name, quantity:7 sets an amount.
- In menus pick:<n> chooses a row and key:* are the buttons themselves, for everything a listed \
option does not cover. "on the screen" is the text you would see (\N{REPLACEMENT CHARACTER} is \
unreadable, \N{BLACK RIGHT-POINTING TRIANGLE} the cursor). Look at the screenshot if it is unclear.
- State facts that are missing are false, none or empty.
- "last" is the truth about your previous action. If it failed or changed nothing, do not repeat \
it: try something else.
- "route" is the planned way to your objective and names the option that takes the next step. It \
is a signpost, not a rule. In a menu or a question it says where you were going ("then"): the \
floor to choose, the door you wanted through.
- "steps and buttons" are choices too: ctl:walk:N|S:1|4 stands for ctl:walk:N:1, ctl:walk:N:4 and \
so on (one step or up to four), ctl:face turns, ctl:press and key press a button.
- Keep an objective set, so that the way there is planned for you. When it is done or missing, set \
the next one from the story so far.
- An option flagged irreversible (release, toss, forget a move) cannot be undone. Choose it only \
if you mean it.
- Heal before the party gets weak, keep the team levelled, and talk to people and read signs \
when you do not know where to go.
- Text with nothing to choose is paged through for you and listed under "Since your last action"."""

OBJECTIVE_HELP = """\
kind and target:
- reach {map, x?, y?} | talk {map, npc} | fight {map, npc} | collect {item | species, map?}
- shop {item, quantity? | until?, map?} | heal {map?} | train {level, map?} | dex {species | count}
- hold {} | team-prep {}
Write names as you know them: Pallet Town, Silph Scope, pidgey, Brock; a wrong one is refused with \
the closest match. The name alone is enough: talk Professor Oak, shop Potion, reach Pewter City. \
An objective ends by itself when it is achieved, and "objective" then says so. \
Without a map, heal and shop go to the nearest place, and of several people with one name the \
nearest is meant. quantity is how many more to buy; until=10 instead buys until you have 10. \
level is what your first Pokémon is to reach."""


def prune(value: Any) -> Any:
    """Drop null, false and empty facts, recursively. Zero is a fact and stays."""
    if isinstance(value, Mapping):
        kept = {key: prune(item) for key, item in value.items()}
        return {key: item for key, item in kept.items() if _informative(item)}
    if isinstance(value, (list, tuple)):
        return [prune(item) for item in value]  # positions in a list carry meaning
    return value


def _informative(value: Any) -> bool:
    return not (value is None or value is False or value in ("", [], {}))


def _compact(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _took_over(item: Mapping[str, Any], scene: Any) -> str | None:
    """What cut an interrupted action short, when that is the game going on and not a fault."""
    reason = str(item.get("reason") or "")
    if "external interrupt" in reason or "snapshot invalid" in reason:
        return None
    known = {"dialog_started": "a dialog started", "battle_started": "a battle started",
             "map_changed": "the map changed"}
    if item.get("movement_outcome") in known:
        return known[item["movement_outcome"]]
    found = re.search(r"\b(dialog|battle|evolution)\.", reason) or re.match(
        r"(dialog|battle|evolution)\.", str(scene or ""))
    names = {"dialog": "a dialog", "battle": "a battle", "evolution": "an evolution"}
    return f"{names[found[1]]} started" if found else None


def feedback_line(item: Mapping[str, Any], scene: Any = None) -> str:
    """One action result; ``scene`` is the scene that followed it."""
    outcome = item.get("outcome")
    after = item.get("after_scene") or scene
    takeover = _took_over(item, after) if outcome == "interrupted" else None
    if takeover:
        parts = [f"{item.get('option_id')}: stopped early because {takeover}"]
    elif outcome in ("failed", "rejected", "stale"):
        parts = [f"{item.get('option_id')}: FAILED" + ("" if outcome == "failed" else
                                                       f" ({outcome})")]
    else:
        parts = [f"{item.get('option_id')}: {outcome}"]
    verified = item.get("verified")
    if takeover:
        pass  # "not verified" and the executor's reason would read like a fault
    elif isinstance(verified, bool):
        parts.append("verified" if verified else "NOT verified")
    elif verified:
        parts.append(f"verified {_compact(verified)}")
    if item.get("movement_outcome") and not takeover:
        parts.append(str(item["movement_outcome"]))
    if item.get("reason") and not takeover:
        parts.append(str(item["reason"]))
    if item.get("decided_by") not in (None, "agent"):
        parts.append(f"by {item['decided_by']}")
    if item.get("dialog_text"):
        parts.append("dialog: " + " / ".join(str(page) for page in item["dialog_text"]))
    return ", ".join(parts)


def _plain(text: str) -> str:
    """A criterion without its empty slots: ``BAG: opens the bag``."""
    name, colon, slots = text.partition(": ")
    if not colon or "; " not in slots:
        return text
    kept = [slot.removeprefix("Outcome: ") for slot in slots.split("; ")
            if not _FILLER.fullmatch(slot)]
    return name + ("" if not kept else ": " + "; ".join(kept))


def button_lines(ids: list[str]) -> list[str]:
    """Steps and buttons on one line; their ids say what they do."""
    groups: dict[str, list[str]] = {}
    for option_id in ids:
        head, _, last = option_id.rpartition(":")
        groups.setdefault(head, []).append(last)
    return ["steps and buttons: " + "  ".join(
        f"{head}:{'|'.join(last)}" for head, last in groups.items())] if groups else []


def _listed(options: Any) -> list[str]:
    options = list(options or ())
    pad = [o["id"] for o in options if o["id"].startswith(("ctl:", "key:"))]
    return [*(option_line(o) for o in options if o["id"] not in pad), *button_lines(pad)]


def option_line(option: Mapping[str, Any]) -> str:
    text = _plain(option.get("criterion") or option.get("label") or "")
    line = f"{option['id']} - {text}"
    if option.get("criterion") is None and option.get("cost_steps") is not None:
        line += f" | {option['cost_steps']} steps"
    if option.get("flags"):
        line += " | " + ",".join(option["flags"])
    if option.get("filtered_reason"):
        line += f" | hidden: {option['filtered_reason']}"
    return line


def since(answer: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    said: list[str] = []
    for item in answer.get("feedback") or ():
        if item.get("decided_by") in (None, "agent") or item.get("outcome") != "applied":
            lines.append("last: " + feedback_line(item, answer.get("scene")))
        else:  # text that was paged through: the words matter, the button presses do not
            for page in map(str, item.get("dialog_text") or ()):
                if not said or page != said[-1]:
                    said.append(page)
    if said:
        lines.append("text: " + " / ".join(said))
    if answer.get("story"):
        lines.append("Since your last action:")
        lines += [f"  {text}" for text in answer["story"]]
    return lines


def _map_lines(view: Mapping[str, Any]) -> list[str]:
    """The map as rows under a ruler, so that a tile's x and y can be read off."""
    left, top, rows = view.get("left", 0), view.get("top", 0), view.get("rows") or []
    width = max(map(len, rows), default=0)
    ruler = "".join(str((left + i) % 10) for i in range(width))
    return [f"map_view (x from {left}, y at the left; {view.get('legend', '')}):", f"    {ruler}",
            *(f"{top + i:>3} {row}" for i, row in enumerate(rows))]


def render(answer: Mapping[str, Any]) -> str:
    """The text of a frame, or of the status object the bridge returns without one."""
    if "frame_id" not in answer:
        so_far = "".join(f"{line}\n" for line in since(answer))
        status = answer.get("status")
        text = f"{so_far}No decision is open. status: {status}"
        if answer.get("stop_reason"):
            text += f" ({answer['stop_reason']})"
        if answer.get("waiting_for_objective"):
            return text + "\nThe objective is done. Set the next objective to continue."
        if status in ("safe_pause", "stopped"):
            return text + "\nThe run is over. `pokegent play` resumes from its last save."
        return text + "\nThe last action is still running. Observe again."
    state = answer.get("state") or {}
    lines = [f"frame: {answer['frame_id']}", f"scene: {answer.get('scene')}"]
    lines += since(answer)
    objective = answer.get("objective") or state.get("objective")
    lines.append(f"objective: {_compact(prune(objective)) if objective else 'none set'}")
    # ``controls`` holds position, facing, warps and the outcome of a step each way; ``map_info``
    # spells the same surroundings out tile by tile.
    skip = _OWN_LINE | _INTERNAL | ({"map_info", "facing"} if state.get("controls") else set())
    for key, value in state.items():
        value = prune(value)
        if key == "map_view" and isinstance(value, Mapping):
            lines += _map_lines(value)
        elif key == "screen_text" and value:
            lines += ["on the screen:", *(f"  {line}" for line in value)]
        elif key not in skip and _informative(value):
            lines.append(f"{key}: {_compact(value)}")
    # On the field nobody asks: there the prompt only belongs to an irreversible item option.
    asked = [] if str(answer.get("scene")).startswith("field.") else [
        state.get("summary"), answer.get("question")]
    shown = "\n".join(lines)
    lines += [f"question: {text}" for text in dict.fromkeys(asked)
              if text and str(text) not in shown and "could not be read" not in str(text)]
    offered = [option["id"] for option in answer.get("options") or ()]
    lines.append("options:")
    lines += _listed(answer.get("options"))
    hidden = [o for o in answer.get("all_options") or () if o["id"] not in offered]
    if hidden:
        lines.append("also legal:")
        lines += _listed(hidden)
    if answer.get("legend"):
        lines.append("flags: " + "; ".join(f"{k} = {v}" for k, v in answer["legend"].items()))
    return "\n".join(lines)
