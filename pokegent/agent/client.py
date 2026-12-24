"""The loopback bridge as a small client: observe, act, objective, screenshot."""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

DEFAULT_PORT = 19760
#: Long-poll length. Below the 60 s request limit many harnesses put on one tool call.
DEFAULT_WAIT = 25.0
#: Statuses after which a run never serves another frame.
ENDED = frozenset({"safe_pause", "stopped"})
#: Scenes that only show text or play out. A single option there is not a decision.
TEXT_SCENES = frozenset({
    "dialog.printing", "dialog.advance", "dialog.end", "dialog.item_receive",
    "battle.entering", "battle.animation", "battle.message", "battle.level_up", "battle.ended",
    "evolution.animation", "evolution.done", "system.whiteout",
    "intro.professor_text", "intro.script_movement",
    "field.scripted_movement", "field.map_transition", "field.trainer_vision",
})
#: Bounds of one auto-advance. The time stays below a harness's tool call limit with the wait.
AUTO_STEPS = 30
AUTO_SECONDS = 20.0
#: Characters of collected text handed on with the next decision.
TEXT_LIMIT = 2000
TEXT_CUT = "(earlier text cut)"


class BridgeError(RuntimeError):
    """The bridge refused a request; ``payload`` is its JSON answer."""

    def __init__(self, message: str, *, status: int = 0, payload: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload if isinstance(payload, dict) else {}


class BridgeDown(BridgeError):
    """No run is listening (not started yet, or already over)."""


def has_frame(answer: Mapping[str, Any]) -> bool:
    return isinstance(answer.get("frame_id"), str)


def ended(answer: Mapping[str, Any]) -> bool:
    return not has_frame(answer) and answer.get("status") in ENDED


def needs_eyes(answer: Mapping[str, Any]) -> bool:
    """The screen has no typed options: its picture says more than the state."""
    return bool((answer.get("state") or {}).get("screen"))


def only_option(answer: Mapping[str, Any], refused: frozenset[str] | set[str]) -> str | None:
    """The option an auto-advance may take on this frame, or ``None``: the agent decides."""
    # A question is a prompt to answer. The full detail has no flags, so nothing can be ruled out.
    if (answer.get("scene") not in TEXT_SCENES or answer.get("question")
            or answer.get("detail") not in ("agent", "compact")):
        return None
    # The bare buttons stand on every screen of the open mode; they make no choice of a text page.
    options = [row for row in answer.get("options") or () if not row["id"].startswith("key:")]
    if len(options) != 1:
        return None
    option, key = options[0], options[0]["id"]
    if any(other["id"] != key and not other["id"].startswith("key:")
           for other in answer.get("all_options") or ()):
        return None
    # High risk is not served as such; the builders give it to irreversible and yes/no options.
    if "irreversible" in (option.get("flags") or ()) or key in refused:
        return None
    if key in ("yes", "no", "pause_and_escalate") or key.startswith("decline"):
        return None
    return key


def _failed(item: Mapping[str, Any]) -> bool:
    reason = str(item.get("reason") or "")
    return (item.get("outcome") not in ("applied", "interrupted")
            or "external interrupt" in reason or "snapshot invalid" in reason)


def _add_text(lines: list[str], value: Any) -> None:
    """Append one text; a page that repeats or extends the previous one replaces it."""
    text = " ".join(str(value or "").split())
    if not text or (lines and lines[-1].startswith(text)):
        return
    if lines and text.startswith(lines[-1]):
        lines[-1] = text
    else:
        lines.append(text)


def _screen_text(answer: Mapping[str, Any]) -> list[Any]:
    state = answer.get("state") or {}
    keys = ["dialog_text", "last_text"]
    if str(answer.get("scene")).startswith("evolution."):
        keys.append("summary")
    return [state[key] for key in keys if state.get(key)]


def _newest(lines: list[str]) -> list[str]:
    kept: list[str] = []
    room = TEXT_LIMIT
    for line in reversed(lines):
        if len(line) > room:
            if not kept:
                kept.append(line[-room:])
            kept.append(TEXT_CUT)
            break
        kept.append(line)
        room -= len(line)
    return kept[::-1]


class Bridge:
    def __init__(self, port: int = DEFAULT_PORT, *, detail: str = "agent",
                 player: str = "") -> None:
        self.port = port
        #: who plays, for the run ledger, where an action does not name its model
        self.player = player
        self.detail = detail
        self._refused: set[str] = set()
        # The bridge is loopback only: never route it through a configured proxy.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _open(self, method: str, path: str, body: Any = None, *, timeout: float = 15.0) -> bytes:
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, method=method
        )
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with self._opener.open(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = None
            detail = payload.get("error") or payload.get("reason") if isinstance(
                payload, dict) else None
            raise BridgeError(
                str(detail or f"HTTP {exc.code}"), status=exc.code, payload=payload
            ) from None
        except (OSError, http.client.HTTPException) as exc:  # refused, reset, timed out
            raise BridgeDown(
                f"no Pokegent run answers on 127.0.0.1:{self.port} ({exc}); "
                "start one with: pokegent play --rom /path/to/firered.gba"
            ) from None

    def _json(self, method: str, path: str, body: Any = None, *, timeout: float = 15.0) -> Any:
        return json.loads(self._open(method, path, body, timeout=timeout))

    def status(self) -> dict[str, Any]:
        return self._json("GET", "/status")

    def frame(self, *, wait: float = DEFAULT_WAIT, all_options: bool = False,
              auto: bool = False) -> dict[str, Any]:
        """The open decision, or a status object when none opens within ``wait`` seconds.

        ``auto`` first pages through text that leaves nothing to decide (:meth:`advance`).
        """
        extra = "&all=1" if all_options else ""
        answer = self._json(
            "GET", f"/frame?wait={wait}&detail={self.detail}{extra}", timeout=wait + 15
        )
        return self.advance(answer, wait=wait, all_options=all_options) if auto else answer

    def act(self, frame_id: str, option_id: str, *, wait: float = DEFAULT_WAIT,
            model_id: str = "", auto: bool = False, all_options: bool = False) -> dict[str, Any]:
        """Choose and wait for the next decision. A refusal is an answer, not an exception."""
        body = {"frame_id": frame_id, "option_id": option_id, "wait": wait,
                "detail": self.detail, "model_id": model_id or self.player}
        if all_options:
            body["all"] = True
        try:
            result = self._json("POST", "/act", body, timeout=wait + 15)
        except BridgeError as exc:
            if "next" not in exc.payload:
                raise
            self._refused.add(option_id)
            return exc.payload
        self._refused.clear()
        if auto and result.get("accepted"):
            result["next"] = self.advance(result.get("next") or {}, wait=wait, model_id=model_id)
        return result

    def advance(self, answer: dict[str, Any], *, wait: float = DEFAULT_WAIT, model_id: str = "",
                all_options: bool = False) -> dict[str, Any]:
        """Take the only option of pure text scenes until there is something to decide.

        Returns ``answer`` itself when nothing was pressed. Otherwise the reached frame (or status
        object) with the first ``feedback`` plus later failures, the text seen on the way in
        ``story`` and the number of presses in ``auto_steps``.
        """
        deadline = time.monotonic() + AUTO_SECONDS
        # The scene that followed an action says what interrupted it; keep it past this frame.
        feedback = [{**item, "after_scene": answer.get("scene")}
                    for item in answer.get("feedback") or ()]
        refused = self._refused | {str(i.get("option_id")) for i in feedback if _failed(i)}
        story: list[str] = []
        for item in feedback:
            for page in item.get("dialog_text") or ():
                _add_text(story, page)
        current, seen, steps = answer, {answer.get("frame_id")}, 0
        while has_frame(current) and steps < AUTO_STEPS:
            option = only_option(current, refused)
            left = deadline - time.monotonic()
            if option is None or left <= 0:
                break
            for text in _screen_text(current):
                _add_text(story, text)
            try:
                result = self.act(current["frame_id"], option, wait=round(min(wait, left), 2),
                                  model_id=model_id, all_options=all_options)
                if not result.get("accepted"):
                    current = result.get("next") or current
                    break
                steps += 1
                current = result.get("next") or {}
                # The press is still running: its result and text come with the next frame.
                while not (has_frame(current) or ended(current)
                           or current.get("waiting_for_objective")):
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    current = self.frame(wait=round(min(wait, left), 2), all_options=all_options)
            except BridgeError:
                break  # what was reached so far is still true; the next call reports the error
            later = current.get("feedback") or ()
            for item in later:
                for page in item.get("dialog_text") or ():
                    _add_text(story, page)
                if _failed(item) or item.get("decided_by") not in (None, "agent"):
                    feedback.append(item)
            if any(_failed(item) for item in later) or current.get("frame_id") in seen:
                break
            seen.add(current.get("frame_id"))
        if not steps:
            return answer
        shown = [" ".join(str(text).split()) for text in _screen_text(current)]
        if story and any(text.startswith(story[-1]) for text in shown):
            story.pop()  # the reached frame shows it itself
        return {
            **current,
            "feedback": [{k: v for k, v in item.items() if k != "dialog_text"}
                         for item in feedback] or None,
            "story": _newest(story),
            "auto_steps": steps,
        }

    def save(self, name: str) -> dict[str, Any]:
        """Keep this moment of the game under a name."""
        return self._json("POST", "/save", {"name": name}, timeout=60)

    def objective(self) -> dict[str, Any]:
        return self._json("GET", "/objective")

    def set_objective(
        self, kind: str, target: Mapping[str, Any] | str | None = None, *, rationale: str = "",
        objective_id: str | None = None, success_probes: list | None = None,
    ) -> dict[str, Any]:
        """Replace the objective. The revision and a readable id are filled in here."""
        if isinstance(target, str):
            target = {"name": target}
        target = {key: value for key, value in (target or {}).items() if value is not None}
        slug = "_".join([kind, *(str(value) for value in target.values())]).lower()
        slug = re.sub(r"[^a-z0-9]+", "_", slug).strip("_")[:48]
        body = {
            "objective_id": objective_id or slug,
            "kind": kind,
            "target": target,
            "success_probes": success_probes or [],
            "rationale": rationale,
            "set_by": "agent",
            "revision": int(self.objective().get("revision") or 0) + 1,
        }
        try:
            return self._json("POST", "/objective", body)
        except BridgeError as exc:
            if exc.status == 422:
                return exc.payload
            raise

    def frame_after(self, frame_id: str | None, *, patience: float = 15.0) -> dict[str, Any]:
        """The decision as re-offered after an objective change.

        The run rebuilds an open decision under a new frame id a moment after the objective
        changed, once the way is planned (a few seconds across the whole map). Waiting for that id
        avoids deciding on options that are about to go stale.
        """
        deadline = time.monotonic() + patience
        while True:
            answer = self.frame(wait=0)
            if answer.get("frame_id") != frame_id or time.monotonic() >= deadline:
                return answer
            time.sleep(0.05)

    def clear_objective(self) -> dict[str, Any]:
        revision = self.objective().get("revision")
        return self._json(
            "DELETE", f"/objective?expected_revision={quote(str(revision))}&set_by=agent"
        )

    def briefing(self) -> dict[str, Any]:
        return self._json("GET", "/briefing")

    def interrupt(self) -> dict[str, Any]:
        return self._json("POST", "/interrupt", {})

    def screenshot(self, scale: int = 2) -> bytes:
        return self._open("GET", f"/screenshot?scale={scale}")
