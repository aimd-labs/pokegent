"""The built-in player: read a decision, ask the model, act, remember.

Every turn is one self-contained prompt (guide, short memory, current decision). Cost per turn
stays flat over a run of any length, and small local models are never buried in old frames.
"""

from __future__ import annotations

import base64
import json
import re
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Protocol

from pokegent.agent.client import (
    Bridge,
    BridgeDown,
    BridgeError,
    ended,
    has_frame,
    needs_eyes,
)
from pokegent.agent.view import GUIDE, OBJECTIVE_HELP, render, since

ANSWER_HELP = f"""\
Answer with one JSON object and nothing else:
{{"option": "<offered id>", "why": "<a few words>", "notes": "<what to remember>", \
"objective": {{"kind": "...", "target": {{...}}}}}}
"notes" replaces your notebook; leave it out to keep the notebook as it is. "objective" is \
optional: include it only to set a new one.
{OBJECTIVE_HELP}"""
SYSTEM = f"{GUIDE}\n\n{ANSWER_HELP}"
NOTES_MAX = 1500
#: seconds without an answer after which the run is over
RECONNECT = 5.0


#: what an objective's target may say
TARGET_FIELDS = ("map", "npc", "item", "species", "level", "quantity", "count", "x", "y", "warp")


class Model(Protocol):
    model: str

    def complete(self, system: str, messages: list[dict[str, str]]) -> str: ...


class PlayerStopped(RuntimeError):
    """The model could not produce a usable decision; the game waits untouched."""


def _form(pattern: str) -> str:
    """``tile:x:y`` as a regular expression. ``<TEXT>`` is any text; bare blanks and ``<n>`` are
    numbers; every other ``<word>`` is a name or number, which the game side checks. A part in
    ``[...]`` may be left out."""
    def blank(found: re.Match[str]) -> str:
        name = found[0]
        if name in "[]":
            return "(?:" if name == "[" else ")?"
        if name == "<TEXT>":
            return r"\S.*"
        return r"[^:\n]+" if name.startswith("<") and name != "<n>" else r"\d+"

    head, colon, blanks = pattern.partition(":")
    return head + colon + re.sub(r"<[^>]*>|\w+|[\[\]]", blank, blanks)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _whole(value: Any) -> Any:
    """Without half characters: JSON allows a lone surrogate, files and consoles do not."""
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, dict):
        return {_whole(key): _whole(item) for key, item in value.items()}
    return [_whole(item) for item in value] if isinstance(value, list) else value


def parse_answer(
    text: str, offered: list[str], also: Iterable[str] = ()
) -> dict[str, Any] | None:
    """The decision in a model's answer, or ``None``. Never guesses between options.

    Accepts a JSON object anywhere in the text, a bare id, or prose that names exactly one
    offered id. Prose only counts for ids no sentence contains by accident ("tile:3:4", not "b").
    ``also``: the frame's ``also_accepted`` patterns; an id of that form counts as offered.
    """
    text = re.sub(r"<think(?:ing)?>.*?</think(?:ing)?>", "", text, flags=re.S)
    also = list(also)
    forms = [_form(pattern) for pattern in also]
    named_things = {pattern.partition(":")[0] for pattern in also
                    if re.search(r"<(?!n>|TEXT>)", pattern)}  # fmt: skip

    def known(option: str) -> bool:
        # What is wrong with a name only the game can say, so it gets to see it.
        head, _, rest = option.partition(":")
        return (option in offered or any(re.fullmatch(form, option) for form in forms)
                or head in named_things and bool(rest.strip()))  # fmt: skip

    decoder = json.JSONDecoder()
    for start in reversed([m.start() for m in re.finditer(r"\{", text)]):
        try:
            value, _ = decoder.raw_decode(text, start)
        except ValueError:
            continue
        if isinstance(value, dict) and "option" in value:
            value = _whole(value)
            option = str(value["option"]).strip()
            return {**value, "option": option} if known(option) else None
    bare = text.strip().strip("`\"'.").strip()
    if known(bare):
        return {"option": bare}
    named = {
        key for key in offered
        if ":" in key and re.search(rf"(?<![\w:]){re.escape(key)}(?![\w:])", text)
    }
    for form in forms:
        if re.fullmatch(r"\w+(:\\d\+)+", form):  # prose does not say where a name ends
            named |= set(re.findall(rf"(?<![\w:]){form}(?![\w:])", text))
    return {"option": named.pop()} if len(named) == 1 else None


def _wrong(text: str) -> str:
    """What to tell a model whose answer cannot be used: the id it asked for, if it named one."""
    named = re.findall(r'"option"\s*:\s*"([^"\n]{1,80})"', text)
    return f'"{named[-1]}" is not offered here' if named else "That names no single offered option"


class Player:
    def __init__(self, bridge: Bridge, model: Model, *, memory: int = 12,
                 invalid_limit: int = 4, notes_file: Path | None = None,
                 log: Callable[[str], None] = print, goal: str = "") -> None:
        #: What the person wants from this run. The model cannot overwrite it.
        self.goal = goal.strip()
        self.bridge, self.model, self.log = bridge, model, log
        self.invalid_limit = invalid_limit
        #: The notebook outlives the run, so a resumed game keeps its plan.
        self.notes_file = notes_file
        self.notes = (
            notes_file.read_text(encoding="utf-8")[:NOTES_MAX]
            if notes_file is not None and notes_file.is_file() else ""
        )
        self.recent: deque[str] = deque(maxlen=memory)
        self.decisions = self.model_calls = 0
        self.objective: str | None = None
        #: replaced before they were reached (healing on the way to somebody), newest last
        self.set_aside: list[dict[str, Any]] = []

    def prompt(self, frame: Mapping[str, Any]) -> str:
        parts = [f"Your goal in this run: {self.goal}"] if self.goal else []
        if self.set_aside:
            parts.append("Objectives you set aside before they were reached. Set one again when "
                         "it still matters:\n" + "\n".join(map(_json, self.set_aside)))
        if self.notes:
            parts.append(f"Your notebook:\n{self.notes}")
        if self.recent:
            parts.append("Recent actions, oldest first:\n" + "\n".join(self.recent))
        return "\n\n".join([*parts, f"Current decision:\n{render(frame)}"])

    def decide(self, frame: Mapping[str, Any]) -> dict[str, Any]:
        offered = [option["id"] for option in frame.get("options") or ()]
        also = list((frame.get("state") or {}).get("also_accepted") or ())
        messages = [{"role": "user", "content": self.prompt(frame)}]
        if needs_eyes(frame) and getattr(self.model, "vision", False):
            try:
                messages[0]["image"] = base64.b64encode(self.bridge.screenshot()).decode("ascii")
            except BridgeDown:
                raise
            except BridgeError:
                pass  # no picture yet: the text alone is still a complete decision
        for _ in range(self.invalid_limit):
            text = self.model.complete(SYSTEM, messages)
            self.model_calls += 1
            answer = parse_answer(text, offered, also)
            if answer is not None:
                return answer
            self.log(f"no offered option in the answer: {text.strip()[-300:] or '(empty)'}")
            messages = [
                messages[0],
                {"role": "assistant", "content": text.strip()[-2000:] or "(empty)"},
                {"role": "user", "content": f"{_wrong(text)}. Answer with "
                 'the JSON object; "option" must be one of: ' + ", ".join([*offered, *also])},
            ]
        raise PlayerStopped(
            f"{self.model.model} gave no valid option in {self.invalid_limit} tries"
        )

    def _write_notes(self, notes: Any) -> None:
        if not isinstance(notes, str) or not notes.strip():
            return
        self.notes = notes.strip()[:NOTES_MAX]
        if self.notes_file is not None:
            self.notes_file.write_text(self.notes, encoding="utf-8")

    def _apply_objective(self, objective: Any) -> bool:
        if not isinstance(objective, Mapping) or not objective.get("kind"):
            return False
        target = objective.get("target") or {  # {"kind": "collect", "item": "Potion"} is clear too
            key: value for key, value in objective.items()
            if key in TARGET_FIELDS and value is not None} or objective.get("target")
        what = _json(new := {"kind": str(objective["kind"]), "target": target})
        if what == self.objective:
            return False  # models like to repeat it with every answer
        try:
            result = self.bridge.set_objective(
                str(objective["kind"]), target if isinstance(target, Mapping | str) else None,
                rationale=str(objective.get("why") or "")[:600],
                success_probes=objective.get("success_probes"),
            )
        except BridgeDown:
            raise
        except BridgeError as exc:
            result = {"accepted": False, "error": str(exc)}
        if result.get("accepted"):
            old = json.loads(self.objective) if self.objective else new
            aside = [*self.set_aside, old]  # one of a kind: the same place spelled anew is no news
            self.set_aside = [one for n, one in enumerate(aside) if one["kind"] != new["kind"]
                              and all(later["kind"] != one["kind"] for later in aside[n + 1:])]
            self.objective = what
            self._remember(f"objective set: {what}")
        else:
            why = result.get("reason") or result.get("error")
            self._remember(f"objective REFUSED: {what}: {why}")
        return result.get("accepted") is True

    def _remember(self, line: str) -> None:
        self.recent.append(line[:400])
        self.log(line)

    def play(self, *, max_decisions: int | None = None) -> str:
        """Play until the run ends; returns why it ended."""
        answer, lost_at = self._first_frame(), None
        while True:
            try:
                return self._loop(answer, max_decisions)
            except BridgeDown as lost:
                # One lost answer is not the end of the run: what was chosen shows in the next
                # frame, and an outdated choice is refused. Twice at the same decision is.
                if lost_at == self.decisions:
                    raise PlayerStopped(f"the same answer was lost twice: {lost}") from None
                lost_at = self.decisions
                self.log(f"connection lost, trying again: {lost}")
                try:
                    answer = self._first_frame(patience=RECONNECT)
                except BridgeDown:
                    return "the run ended"

    def _loop(self, answer: dict[str, Any], max_decisions: int | None) -> str:
        while max_decisions is None or self.decisions < max_decisions:
            self._remember_results(answer)
            if not (answer.get("objective") or (answer.get("state") or {}).get("objective")):
                self.objective = None  # done or cleared: the same one may be set again
            if ended(answer):
                return str(answer.get("stop_reason") or answer.get("status"))
            if not has_frame(answer):
                answer = self.bridge.frame(auto=True)
                continue
            choice = self.decide(answer)
            self._write_notes(choice.get("notes"))
            self.log(f"[{answer.get('scene')}] {choice['option']} - {choice.get('why', '')}")
            # Act before changing the objective: a new objective re-offers the open decision under
            # a new id, and this choice was made for the frame the model saw.
            answer = self._act(answer, choice["option"]).get("next") or {}
            if self._apply_objective(choice.get("objective")):
                # Keep the feedback of the action: the re-offered frame repeats it.
                offered = self.bridge.frame_after(answer.get("frame_id"))
                kept = {k: answer[k] for k in ("feedback", "story") if k in answer}
                answer = {**offered, **kept}
        return "decision limit reached"

    def _remember_results(self, answer: Mapping[str, Any]) -> None:
        """One memory line per action, with the end of the text it led to."""
        told = {key: value for key, value in answer.items() if key != "story"}
        lines = [line.removeprefix("last: ") for line in since(told)]
        if answer.get("story"):
            text = "text: " + " / ".join(answer["story"])[-200:]
            lines = [*lines[:-1], f"{lines[-1][:190]}, {text}"] if lines else [text]
        for line in lines:
            self._remember(line)

    def _act(self, frame: Mapping[str, Any], option: str) -> dict[str, Any]:
        result = self.bridge.act(frame["frame_id"], option, model_id=self.model.model, auto=True)
        if result.get("accepted"):
            self.decisions += 1
        else:  # stale: the game or the objective moved on; decide again on the open frame
            self._remember(f"{option}: not executed, {result.get('error')}")
        return result

    def _first_frame(self, patience: float = 120.0) -> dict[str, Any]:
        """The bridge opens a moment after the emulator starts."""
        deadline = time.monotonic() + patience
        while True:
            try:
                return self.bridge.frame(auto=True)
            except BridgeDown:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.5)
