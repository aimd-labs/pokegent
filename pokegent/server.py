"""Loopback HTTP decider for agents that are not bundled with pokegent."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import threading
import time
from collections.abc import Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from pokegent.capture_evidence import (
    MATCH,
    UNAVAILABLE,
    Evidence,
    bind_evidence,
    capture_pair,
    encode_png,
)
from pokegent.options.compact import legend_for, served_compact
from pokegent.options.diagnostics import served_diagnostics
from pokegent.options.models import (
    OBJECTIVE_RELATION_NOT_SERVING,
    AgentHandoffTimeout,
    ChoiceResult,
    DeciderTimeout,
    DecisionFrame,
    Form,
    RejectedChoiceLimit,
    StaleDecision,
    assert_payload_clean,
    fill_form,
    sanitize_internal_text,
    to_system_one_payload,
    unfiltered,
)
from pokegent.state.briefing import BRIEFING_MAX_BYTES, build_briefing, trim_briefing
from pokegent.visual_diagnosis import (
    DiagnosisRejected,
    assess_advisory,
    validate_advisory,
)

logger = logging.getLogger(__name__)

FILTERED_REASONS = frozenset(
    {
        "local_objective_focus",
        "route_focus",
        "alternating_without_progress",
        "closed",
    }
)
NO_EFFECT_HIDDEN_PREFIX = "hidden: repeated with no effect "
BLOCKED_DIALOG_PREFIX = "blocked by the same dialog "
_SERVED_DIAGNOSTICS_KEY = "_served_diagnostics"
#: Private opt-in projection of the served options (`detail=compact`); never part of the default.
_SERVED_COMPACT_KEY = "_served_compact"
#: `/frame?detail=` values. `full` is the default and keeps the payload byte-identical.
DETAIL_FULL = "full"
DETAIL_COMPACT = "compact"
#: Compact rows for walking around, plus the criterion wherever its prose carries the decision
#: (battle, dialog, menus). This is what the bundled agent clients read.
DETAIL_AGENT = "agent"
DETAIL_VALUES = (DETAIL_FULL, DETAIL_COMPACT, DETAIL_AGENT)

#: Server-assigned diagnosis request bound to the pending handoff; private, never served raw.
_DIAGNOSIS_REQUEST_KEY = "_diagnosis_request"
#: Public diagnosis key on a served frame; the value is the request with truthful image state.
_DIAGNOSIS_SERVED_KEY = "diagnosis"
#: Private, never-served identity used to bind optional image evidence to one decision (#619).
_CAPTURE_IDENTITY_KEY = "_capture_identity"
#: A consumer may attach an already bound image to this pending frame.
_CAPTURE_EVIDENCE_KEY = "_capture_evidence"
_DEFAULT_WAIT = object()
#: Identical not-in-frame submissions allowed before the bridge stops serving retries. Each is
#: rejected without input; the bound only prevents an external decider from churning one stale
#: id forever (issues #629, #664).
REPEATED_REJECTED_CHOICE_LIMIT = 3


class IntentRefused(ValueError):
    """One served frame already admitted a different intent (#690 review).

    Refused before any state change or input. The HTTP layer reports it as 409 with the intent
    that already owns the frame, so the agent can tell a conflict from a malformed request and
    reconcile against the decision of record instead of guessing.
    """

    code = "E_NOT_CHOOSEABLE"

    def __init__(self, message: str, intent: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.intent = dict(intent or {})


def _intent_refused_response(exc: IntentRefused) -> tuple[int, dict[str, Any]]:
    """A second intent on a served frame is a conflict, not a shape error.

    ``409`` plus the intent that already owns the frame lets the agent reconcile with the
    decision of record instead of treating the refusal as a malformed request.
    """
    return 409, {
        "error": "decision already accepted",
        "detail": str(exc),
        "code": exc.code,
        "accepted": False,
        "accepted_intent": exc.intent,
    }


#: Served with every frame in free mode (#690): the agent may answer with ``press`` instead of
#: an ``option_id``. Legality is decided from fresh game state when the input would be sent.
_FREE_ACTIONS = {
    "press": {
        "body": {
            "frame_id": "<frame id>",
            "press": {"direction": "left", "duration": 1},
            "evidence": "text",
        },
        "directions": ["up", "down", "left", "right"],
        "duration_tiles": [1, 8],
        "evidence_modes": {
            "text": "no capture; RAM legality only, no view of the served frame",
            "vision": "the capture identity this press is bound to; refused if the claim is "
            "not the served decision's or the decision carries no usable capture",
        },
        "outcomes": [
            "moved", "blocked", "dialog_started", "battle_started", "map_changed",
            "interrupted", "transition", "failed", "rejected", "unverified",
        ],  # fmt: skip
        "note": (
            "Walks in the free overworld only. It stops early when blocked or when a dialog, "
            "battle or map change starts, and the next frame reports what happened. The evidence "
            "mode is explicit and staged: acceptance binds the press to the served frame's "
            "capture identity (or refuses it), and the runner re-checks that capture when it "
            "executes the press. Text carries no view of the served frame."
        ),
    },
}  # fmt: skip

#: What each accepted evidence mode actually proves at acceptance, echoed in the press ack
#: (#690 review): the ack says what is bound, not what a later execution stage will confirm.
_PRESS_PROVES = {
    "bound": "bound to the served frame for this decision; the runner re-checks it against the "
    "live capture when it executes the press",
    "text_only": "server RAM legality only; no view of the served frame is part of this decision",
}  # fmt: skip

_PRESS_EVIDENCE_MODES = frozenset({"vision", "text"})
_CAPTURE_CLAIM_FIELDS = ("decision_id", "snapshot_seq", "restore_epoch")


def _press_evidence(body: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """The evidence mode a press asked for, with the capture identity it claims it acted on.

    The mode is explicit so the server never downgrades a vision press to a text one behind the
    agent's back: ``vision`` has to name the observation it read, ``text`` has to carry none.
    Raises ``ValueError`` before anything is queued.
    """
    mode = body.get("evidence")
    if not isinstance(mode, str) or mode not in _PRESS_EVIDENCE_MODES:
        raise ValueError("press requires an explicit evidence field: vision or text")
    capture = body.get("capture")
    if mode == "text":
        if "capture" in body:
            raise ValueError("press refused: text evidence must not carry a capture")
        return mode, {}
    if not isinstance(capture, Mapping):
        raise ValueError(
            "press refused: vision evidence requires the capture identity the press was read from"
        )
    extra = sorted(set(capture) - set(_CAPTURE_CLAIM_FIELDS))
    if extra:
        raise ValueError(f"press capture has unknown fields: {extra}")
    claim = {name: capture.get(name) for name in _CAPTURE_CLAIM_FIELDS}
    if not isinstance(claim["decision_id"], str) or not claim["decision_id"]:
        raise ValueError("press refused: capture needs decision_id, snapshot_seq, restore_epoch")
    missing = [name for name in _CAPTURE_CLAIM_FIELDS if name not in capture]
    if missing:
        raise ValueError("press refused: capture needs decision_id, snapshot_seq, restore_epoch")
    for name in ("snapshot_seq", "restore_epoch"):
        value = claim[name]
        # ``null`` is the frame saying it served no boundary at all; that is a served-capture
        # problem, refused below with a message that blames the frame, not the client. A JSON
        # number that is not an integer (a float, a string, a bool) is the client lying.
        if value is not None and type(value) is not int:
            raise ValueError(f"press refused: capture {name} must be an integer")
    return mode, claim


def _capture_identity(frame: DecisionFrame) -> dict[str, Any]:
    """The immutable identity a captured image must agree with to be bound to this decision.

    It carries the objective too, so a decision re-scoped after the capture cannot inherit its
    image: the identity -- and therefore the binding -- changes with the objective revision.
    """
    return {
        "decision_id": frame.decision_id,
        "run_id": frame.run_id,
        "snapshot_seq": frame.snapshot_seq,
        "restore_epoch": frame.restore_epoch,
        "state_fingerprint": frame.state_fingerprint,
        "goal_id": frame.goal_id,
        "goal_revision": frame.goal_revision,
    }


def _capture_objective(identity: Mapping[str, Any]) -> tuple[str, int] | None:
    goal_id, revision = identity.get("goal_id"), identity.get("goal_revision")
    if isinstance(goal_id, str) and type(revision) is int:
        return goal_id, revision
    return None


def _evidence_matches_identity(evidence: Evidence, identity: Mapping[str, Any]) -> bool:
    """Compare cached pixels with the independently published observation."""
    objective = evidence.objective or {}
    epoch = identity.get("restore_epoch")
    return (
        type(epoch) is int
        and evidence.restore_epoch == epoch
        and evidence.decision_id == identity.get("decision_id")
        and evidence.run_id == identity.get("run_id")
        and evidence.snapshot_seq == identity.get("snapshot_seq")
        and evidence.state_fingerprint == identity.get("state_fingerprint")
        and objective.get("id") == identity.get("goal_id")
        and objective.get("revision") == identity.get("goal_revision")
    )


def _filtered_reason(option: Any) -> str:
    facts = option.facts
    reason = facts.get("selection_reason")
    # Field enrichment keeps the builder's reason under ``focus_filtered`` when it restores a
    # hidden option's original lineage.
    if not (
        reason in FILTERED_REASONS
        or (isinstance(reason, str) and reason.startswith(NO_EFFECT_HIDDEN_PREFIX))
        or (isinstance(reason, str) and reason.startswith(BLOCKED_DIALOG_PREFIX))
    ):
        reason = facts.get("focus_filtered")
    if reason not in FILTERED_REASONS and facts.get("objective_relation") == (
        OBJECTIVE_RELATION_NOT_SERVING
    ):
        reason = "local_objective_focus"
    return (
        reason
        if reason in FILTERED_REASONS
        or (isinstance(reason, str) and reason.startswith(NO_EFFECT_HIDDEN_PREFIX))
        or (isinstance(reason, str) and reason.startswith(BLOCKED_DIALOG_PREFIX))
        else "situational_focus"
    )


MAX_OBJECTIVE_BODY = 16 * 1024
BODY_READ_TIMEOUT = 5.0

#: Byte bound for a ``POST /diagnose`` advisory body.
MAX_DIAGNOSIS_BODY = 16 * 1024


HANDOFF_SCHEMA = "handoff/1"
HANDOFF_OPTION_SCOPE = "selectable_union"


def _option_set_hash(served_frame: Mapping[str, Any]) -> str:
    """Identity of everything an agent may choose from on the served frame.

    The digest covers the normal options and the ``?all=1`` extended set by option id and the
    rendered criterion the agent actually sees. Order is canonicalised, so a rebuild that only
    reorders options keeps its identity, while a changed description or option set changes it.
    Executor references, arguments and internal identity are deliberately absent.
    """
    rendered = sorted(
        (
            [item["id"], item["criterion"]]
            for item in (*served_frame.get("options", ()), *served_frame.get("all_options", ()))
        ),
        key=lambda entry: entry[0],
    )
    canonical = json.dumps(
        {"scope": HANDOFF_OPTION_SCOPE, "options": rendered},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return "sha256:" + hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _handoff_record(
    served_frame: Mapping[str, Any],
    frame: DecisionFrame,
    context: Mapping[str, Any],
    deadline: float | None,
    now: float,
) -> dict[str, Any]:
    """Agent-only sidecar for one bounded hybrid handoff; never part of the provider payload.

    ``remaining_s`` is generated from the one private monotonic deadline, so a refreshed record
    can be told apart from a new wait without publishing an absolute wall clock.
    """
    remaining = None if deadline is None else max(0.0, deadline - now)
    return {
        "schema": HANDOFF_SCHEMA,
        "controller": "AGENT_PENDING",
        "ownership": context.get("ownership"),
        "decision_id": frame.decision_id,
        "frame_id": served_frame["frame_id"],
        "snapshot": {"seq": frame.snapshot_seq, "fingerprint": frame.state_fingerprint},
        "objective": {"id": frame.goal_id, "revision": frame.goal_revision},
        "option_set_hash": _option_set_hash(served_frame),
        "option_scope": HANDOFF_OPTION_SCOPE,
        "escalation_reason": context.get("escalation_reason"),
        "deadline": {
            "policy": "safe_pause",
            "timeout_s": context.get("timeout_s"),
            "remaining_s": None if remaining is None else round(remaining, 3),
        },
    }


def _json_bytes(value: Any) -> bytes:
    # Keep the response encoding used before the planning API: in particular, json.dumps's
    # ensure_ascii=True default and its default separators are part of existing clients' output.
    return (json.dumps(value, sort_keys=True) + "\n").encode("utf-8")


def _serve_compact(
    result: dict[str, Any], compact: Mapping[str, Any], detail: str = DETAIL_COMPACT
) -> None:
    """Replace a served frame's criterion prose with its compact rows, in place.

    Option ids are copied verbatim so ``/choose`` keeps reading the same identity, and the
    ``filtered_reason`` of an extended row is carried over from the full row it replaces. The
    legend is rebuilt from the rows this response actually serves.
    """
    rows = [dict(item) for item in compact.get("options", ())]
    criteria: dict[str, Any] = {}
    if detail == DETAIL_AGENT and not str(result.get("scene") or "").startswith("field."):
        criteria = {
            str(item.get("id")): item.get("criterion")
            for item in (*(result.get("options") or ()), *(result.get("all_options") or ()))
        }
        for item in rows:
            item["criterion"] = criteria.get(item["id"])
    reasons = {
        str(item.get("id")): item.get("filtered_reason")
        for item in result.get("all_options") or ()
        if isinstance(item, Mapping)
    }
    result["options"] = rows
    all_rows: list[dict[str, Any]] = []
    if "all_options" in result:
        all_rows = [
            {**dict(item), "filtered_reason": reasons.get(str(item.get("id")))}
            for item in compact.get("all_options", ())
        ]
        for item in all_rows if criteria else ():
            item["criterion"] = criteria.get(item["id"])
        result["all_options"] = all_rows
    result["legend"] = legend_for([*rows, *all_rows])
    result["detail"] = detail


_DROP_FIELD = object()


def _clean_briefing_fields(value: Any, frame: DecisionFrame) -> Any:
    """Sanitize readable values and drop any field that still fails the leak guard."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if key == "nickname" and isinstance(item, str):
                item = sanitize_internal_text(item, frame)
            candidate = _clean_briefing_fields(item, frame)
            if candidate is _DROP_FIELD:
                continue
            try:
                assert_payload_clean(
                    {"state": {str(key): candidate}, "instructions": "", "criteria": {}},
                    frame,
                )
            except Exception:
                continue
            cleaned[str(key)] = candidate
        return cleaned
    if isinstance(value, list):
        return [
            candidate
            for item in value
            if (candidate := _clean_briefing_fields(item, frame)) is not _DROP_FIELD
        ]
    try:
        assert_payload_clean({"state": {"value": value}, "instructions": "", "criteria": {}}, frame)
    except Exception:
        return _DROP_FIELD
    return value


class ExternalDecider:
    """A blocking decider served by a localhost-only HTTP endpoint."""

    external_control = True
    supervisor_control = True

    #: the open frame a new objective was set on: it knows nothing of it yet
    _planning_on: str | None = None

    def __init__(
        self,
        port: int = 19760,
        timeout: float = 300.0,
        frame_wait_timeout: float = 30.0,
        *,
        autoplay: str = "off",
        free_actions: bool = False,
        wait_liveness_interval: float = 60.0,
        unknown_screenshot_dir: str | None = None,
    ) -> None:
        if not isinstance(free_actions, bool):
            raise ValueError("free_actions must be a boolean")
        if wait_liveness_interval and wait_liveness_interval < 1.0:
            raise ValueError("wait_liveness_interval must be >= 1.0 (or 0 to disable)")
        #: Free mode (#690): the agent may also answer ``press(direction, duration)``.
        self.free_actions = free_actions
        #: Where the bound screenshot of every served scene.unknown decision is persisted, so
        #: the incident can be named afterwards (issue #934, owner review 2026-12-25).
        self.unknown_screenshot_dir = (
            Path(unknown_screenshot_dir) if unknown_screenshot_dir else None
        )
        self._unknown_screenshot_written: set[int] = set()
        self._direct_request: dict[str, Any] | None = None
        self._forms: tuple[Form, ...] = ()
        if port and not 19700 <= port <= 19799:  # 0 takes any free port
            raise ValueError("external port must be within 19700-19799")
        if timeout <= 0:
            raise ValueError("external timeout must be > 0")
        if frame_wait_timeout <= 0:
            raise ValueError("frame wait timeout must be > 0")
        if autoplay != "off":
            raise ValueError("autoplay=forced was removed: the decider owns action selection")
        self.timeout = timeout
        self.frame_wait_timeout = frame_wait_timeout
        self._autoplay = autoplay
        self._condition = threading.Condition()
        self._frame: dict[str, Any] | None = None
        self._choice: str | None = None
        self._choice_at: float | None = None
        self._choice_model = ""
        self._frame_published_at: float | None = None
        #: The one intent this served frame already admitted (#690 review).
        self._accepted_intent: dict[str, Any] | None = None
        self._decided_frame: DecisionFrame | None = None
        self._outcome: dict[str, Any] | None = None
        self._feedback: list[dict[str, Any]] | None = None
        self._actions_since_decision: list[dict[str, Any]] = []
        self._agent_choice_pending = False
        self._autoplay_pending: dict[str, Any] | None = None
        self._has_external_decision = False
        self._status = "starting"
        self._stop_reason: str | None = None
        self._interrupt_requested = threading.Event()
        self._stop_requested = threading.Event()
        self._macro_running = False
        self._interruptible_wait = False
        self._sequence = 0
        self._capture_source: Any = None
        self._capture_identity: dict[str, Any] | None = None
        self._server = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self.port = self._server.server_address[1]
        self._wait_liveness_interval = wait_liveness_interval
        self._briefing: dict[str, Any] = {"schema": "briefing/1", "summary": "No game frame yet."}
        self._objective_store: Any = None
        self._objective_status: Any = None
        self._objective_status_cache: dict[str, Any] = {}
        self._objective_status_refreshing = False
        self._pending_frame_refresh: Any = None
        self._save: Any = None
        self._decision_valid: Any = None
        self._stale_decision = False
        self._choice_rejection: RejectedChoiceLimit | None = None
        self._rejected_choice_option: str | None = None
        self._rejected_choice_repeats = 0
        self._agent_request_observer: Any = None
        self._wait_liveness_observer: Any = None
        self._last_liveness_at: float | None = None
        self._diagnosis_observer: Any = None
        self._diagnosis_request: dict[str, Any] | None = None
        self._diagnosis_advisory: dict[str, Any] | None = None
        self._planning_lock = threading.RLock()
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self._status = "running"

    def _handler(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                return

            def _write_response(self, code: int, body: bytes, content_type: str) -> None:
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    logging.getLogger(__name__).debug("client disconnected while sending response")

            def _send(self, code: int, value: Any) -> None:
                body = _json_bytes(value)
                self._write_response(code, body, "application/json")

            def _authorized(self) -> bool:
                """Allow only loopback Host and a same-origin browser request."""
                host_header = self.headers.get("Host", "")
                host_name = ""
                try:
                    host_name = urlsplit(f"//{host_header}").hostname or ""
                    host = ipaddress.ip_address(host_name)
                except ValueError:
                    host_name = host_name.lower() if "host_name" in locals() else ""
                    host = None if host_name != "localhost" else host_name
                if host is None or (host != "localhost" and not host.is_loopback):
                    self._send(403, {"error": "loopback Host required"})
                    return False
                origin = self.headers.get("Origin")
                if origin:
                    origin_name = ""
                    try:
                        origin_parts = urlsplit(origin)
                        origin_name = (origin_parts.hostname or "").lower()
                        origin_host = ipaddress.ip_address(origin_name)
                    except ValueError:
                        origin_parts = None
                        origin_host = "localhost" if origin_name == "localhost" else None
                    if (
                        origin_parts is None
                        or origin_parts.scheme != "http"
                        or origin_host is None
                        or (origin_host != "localhost" and not origin_host.is_loopback)
                        or origin_parts.netloc.lower() != host_header.lower()
                    ):
                        self._send(403, {"error": "same-origin loopback request required"})
                        return False
                return True

            def _read_json_body(self, max_bytes: int = MAX_OBJECTIVE_BODY) -> Any:
                raw_length = self.headers.get("Content-Length")
                if raw_length is None:
                    raise ValueError("Content-Length is required")
                try:
                    length = int(raw_length)
                except (TypeError, ValueError):
                    raise ValueError("Content-Length must be an integer") from None
                if length < 0:
                    raise ValueError("Content-Length must not be negative")
                if length > max_bytes:
                    raise OverflowError("request body is too large")
                content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                if content_type != "application/json":
                    raise ValueError("Content-Type must be application/json")
                previous_timeout = self.connection.gettimeout()
                self.connection.settimeout(BODY_READ_TIMEOUT)
                try:
                    body = self.rfile.read(length)
                except (OSError, TimeoutError) as exc:
                    raise ValueError(f"request body read timed out: {exc}") from None
                finally:
                    self.connection.settimeout(previous_timeout)
                return json.loads(body)

            def do_GET(self) -> None:  # noqa: N802
                from urllib.parse import parse_qs, urlsplit

                parsed = urlsplit(self.path)
                if parsed.path == "/screenshot":
                    query = parse_qs(parsed.query, keep_blank_values=True)
                    try:
                        scale = int(query.get("scale", ["1"])[0])
                    except ValueError:
                        self._send(400, {"error": "scale must be an integer from 1 to 4"})
                        return
                    if not 1 <= scale <= 4:
                        self._send(400, {"error": "scale must be an integer from 1 to 4"})
                        return
                    picture = owner._picture()
                    if picture is None:
                        self._send(503, {"error": "the game picture cannot be read now"})
                        return
                    body = encode_png(picture, scale)
                    if body is None:
                        self._send(500, {"error": "could not encode screenshot"})
                        return
                    self._write_response(200, body, "image/png")
                    return
                if parsed.path == "/capture":
                    # Opt-in image evidence bound to the pending decision. It reads through the
                    # existing read-only source and serves no pixels unless the backend proves the
                    # pair belongs to this decision.
                    if not self._authorized():
                        return
                    query = parse_qs(parsed.query, keep_blank_values=True)
                    try:
                        scale = int(query.get("scale", ["1"])[0])
                    except ValueError:
                        self._send(400, {"error": "scale must be an integer from 1 to 4"})
                        return
                    if not 1 <= scale <= 4:
                        self._send(400, {"error": "scale must be an integer from 1 to 4"})
                        return
                    want_png = query.get("png") == ["1"]
                    asked = query.get("decision", [None])[0]
                    with owner._condition:
                        pending = dict(owner._frame) if owner._frame is not None else None
                    if pending is None:
                        self._send(409, {"error": "no pending decision to bind image evidence to"})
                        return
                    identity = pending.get(_CAPTURE_IDENTITY_KEY) or {}
                    if asked is not None and asked != identity.get("decision_id"):
                        # The decision moved on (a new snapshot or objective): its image is stale.
                        self._send(
                            409,
                            {
                                "error": "decision_superseded",
                                "pending_decision_id": identity.get("decision_id"),
                            },
                        )
                        return
                    try:
                        code, body, content_type = owner.capture_response(
                            pending, scale=scale, png=want_png
                        )
                    except Exception as exc:  # noqa: BLE001 - never escape as an HTML 500
                        logging.getLogger(__name__).debug("capture evidence failed: %s", exc)
                        self._send(503, {"error": "image evidence is unavailable"})
                        return
                    if content_type == "application/json":
                        self._send(code, body)
                    else:
                        self._write_response(code, body, content_type)
                    return
                if parsed.path == "/frame":
                    query = parse_qs(parsed.query)
                    raw_wait = query.get("wait", [None])[0]
                    raw_detail = query.get("detail", [DETAIL_FULL])[0]
                    try:
                        wait = None if raw_wait is None else float(raw_wait)
                    except (TypeError, ValueError):
                        self._send(400, {"error": "wait must be a number between 0 and 30"})
                        return
                    if wait is not None and not 0 <= wait <= 30:
                        self._send(400, {"error": "wait must be a number between 0 and 30"})
                        return
                    if raw_detail not in DETAIL_VALUES:
                        self._send(400, {"error": "detail must be 'full', 'compact' or 'agent'"})
                        return
                    self._send(
                        *owner.frame_response(
                            all_options=query.get("all") == ["1"],
                            diagnostics=query.get("diagnostics") == ["1"],
                            detail=raw_detail,
                            wait_timeout=wait,
                        )
                    )
                    return
                if parsed.path == "/status":
                    with owner._condition:
                        status = owner._status
                        stop_reason = owner._stop_reason
                        autoplay = owner._autoplay
                    owner._refresh_objective_status()
                    with owner._condition:
                        objective_status = dict(owner._objective_status_cache)
                    self._send(
                        200,
                        {
                            "status": status,
                            "stop_reason": stop_reason,
                            "autoplay": autoplay,
                            **objective_status,
                        },
                    )
                    return
                if parsed.path == "/briefing":
                    if not self._authorized():
                        return
                    with owner._planning_lock:
                        value = owner.briefing_response()
                    self._send(200, value)
                    return
                if parsed.path == "/objective":
                    if not self._authorized():
                        return
                    with owner._planning_lock:
                        value = owner.objective_response()
                    self._send(200, value)
                    return
                self._send(404, {"error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                if self.path == "/interrupt":
                    if not self._authorized():
                        return
                    self._send(202, owner.interrupt())
                    return
                if self.path == "/diagnose":
                    if not self._authorized():
                        return
                    try:
                        body = self._read_json_body(MAX_DIAGNOSIS_BODY)
                    except OverflowError as exc:
                        self._send(413, {"accepted": False, "error": str(exc)})
                        return
                    except Exception as exc:  # malformed framing/JSON must remain JSON
                        self._send(400, {"accepted": False, "error": str(exc)})
                        return
                    code, result = owner.diagnose(body)
                    self._send(code, result)
                    return
                if self.path in ("/act", "/save"):
                    if not self._authorized():
                        return
                    try:
                        body = self._read_json_body()
                    except OverflowError as exc:
                        self._send(413, {"accepted": False, "error": str(exc)})
                        return
                    except Exception as exc:  # malformed framing/JSON must remain JSON
                        self._send(400, {"accepted": False, "error": str(exc)})
                        return
                    self._send(*(owner.act if self.path == "/act" else owner.save)(body))
                    return
                if self.path == "/objective":
                    if not self._authorized():
                        return
                    try:
                        body = self._read_json_body()
                    except OverflowError as exc:
                        self._send(413, {"accepted": False, "reason": str(exc)})
                        return
                    except Exception as exc:  # malformed framing/JSON must remain JSON
                        self._send(400, {"accepted": False, "reason": str(exc)})
                        return
                    if not isinstance(body, dict):
                        self._send(
                            400,
                            {"accepted": False, "reason": "objective requires one JSON object"},
                        )
                        return
                    try:
                        with owner._planning_lock:
                            result = owner.objective_propose(body)
                    except Exception as exc:  # propose must never escape as an HTML 500
                        self._send(500, {"accepted": False, "reason": str(exc)})
                        return
                    self._send(200 if result.get("accepted") else 422, result)
                    return
                if self.path != "/choose":
                    self._send(404, {"error": "not found"})
                    return
                if not self._authorized():
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    body = json.loads(self.rfile.read(length))
                    result = owner.choose(body)
                except IntentRefused as exc:
                    self._send(*_intent_refused_response(exc))
                    return
                except ValueError as exc:
                    self._send(400, {"error": str(exc)})
                    return
                except LookupError as exc:
                    self._send(409, {"error": str(exc)})
                    return
                self._send(202, result)

            def do_DELETE(self) -> None:  # noqa: N802
                parsed = urlsplit(self.path)
                if parsed.path != "/objective":
                    self._send(404, {"error": "not found"})
                    return
                if not self._authorized():
                    return
                from urllib.parse import parse_qs

                query = parse_qs(parsed.query)
                raw_revision = query.get("expected_revision", [None])[0]
                try:
                    expected_revision = int(raw_revision) if raw_revision is not None else None
                except ValueError:
                    self._send(400, {"cleared": False, "reason": "bad_expected_revision"})
                    return
                set_by = query.get("set_by", [None])[0]
                with owner._planning_lock:
                    result = owner.objective_clear(
                        expected_revision=expected_revision, set_by=set_by
                    )
                self._send(200 if result.get("cleared") else 409, result)

        return Handler

    def _wait_for_choice(
        self,
        frame: DecisionFrame,
        *,
        metadata: dict[str, Any] | None = None,
        default: ChoiceResult | None = None,
        wait_timeout: float | None | object = _DEFAULT_WAIT,
        interruptible_wait: bool = False,
        handoff_timeout: bool = False,
        handoff: Mapping[str, Any] | None = None,
        diagnosis: Mapping[str, Any] | None = None,
    ) -> ChoiceResult:
        payload = to_system_one_payload(frame)
        assert_payload_clean(payload, frame)
        with self._condition:
            if self._stop_requested.is_set():
                raise DeciderTimeout("external choice cancelled")
            # Include autonomous work that happened before the first agent choice as well as
            # work since the previous frame.  The agent must be able to account for every action
            # it did not explicitly request.
            self._feedback = list(self._actions_since_decision) or None
            self._actions_since_decision.clear()
            self._sequence += 1
            frame_id = f"external-{self._sequence}"
            options = [
                {"id": option_id, "criterion": criterion}
                for option_id, criterion in payload["criteria"].items()
            ]
            self._capture_identity = _capture_identity(frame)
            self._forms = frame.forms
            served_frame = {
                "frame_id": frame_id,
                "scene": payload["state"].get("scene"),
                "objective": payload["state"].get("objective"),
                "state": payload["state"],
                "question": payload["state"].get("prompt"),
                "instructions": payload["instructions"],
                "options": options,
                "feedback": self._feedback,
                _SERVED_DIAGNOSTICS_KEY: served_diagnostics(frame),
                _SERVED_COMPACT_KEY: served_compact(frame),
                # Private identity for the optional bound-capture endpoint (#619): never part of
                # the served frame and never of the provider payload.
                _CAPTURE_IDENTITY_KEY: dict(self._capture_identity),
            }
            if self.free_actions:
                served_frame["free_actions"] = _FREE_ACTIONS
            if frame.all_options:
                all_frame = unfiltered(frame)
                all_payload = to_system_one_payload(all_frame)
                assert_payload_clean(all_payload, all_frame)
                served_frame["all_options"] = [
                    {
                        "id": option.id,
                        "criterion": all_payload["criteria"][option.id],
                        "filtered_reason": _filtered_reason(option),
                    }
                    for option in frame.all_options
                ]
                for item in served_frame["all_options"]:
                    assert_payload_clean(
                        {
                            "state": {"filtered_reason": item["filtered_reason"]},
                            "instructions": "The controller may choose a legal option.",
                            "criteria": {},
                        },
                        frame,
                    )
            if metadata:
                served_frame.update(metadata)
                metadata_payload = dict(payload)
                metadata_payload["state"] = {
                    **payload["state"],
                    "_hybrid_metadata": metadata,
                }
                assert_payload_clean(metadata_payload, frame)
            deadline = (
                time.monotonic() + self.timeout
                if wait_timeout is _DEFAULT_WAIT
                else None
                if wait_timeout is None
                else time.monotonic() + wait_timeout
            )
            if handoff is not None:
                served_frame["handoff"] = _handoff_record(
                    served_frame, frame, handoff, deadline, time.monotonic()
                )
            if diagnosis is not None:
                # One bounded, advisory-only request per escalated handoff (#620). The private
                # copy carries the server-assigned identity; the served view is built from it
                # below, so a reader of /frame sees the same identity the server validates.
                self._diagnosis_request = {
                    **diagnosis,
                    "decision_id": frame.decision_id,
                    "frame_id": frame_id,
                }
                self._diagnosis_advisory = None
            else:
                self._diagnosis_request = None
                self._diagnosis_advisory = None
            served_frame = self._with_diagnosis_view(served_frame)
            self._frame = served_frame
            self._frame_published_at = time.monotonic()
            self._last_liveness_at = self._frame_published_at
            self._interrupt_requested.clear()
            self._macro_running = False
            self._choice = None
            self._choice_at = None
            self._choice_model = ""
            self._direct_request = None
            self._accepted_intent = None
            self._stale_decision = False
            self._choice_rejection = None
            self._rejected_choice_option = None
            self._rejected_choice_repeats = 0
            self._outcome = None
            self._status = "waiting_for_choice"
            self._interruptible_wait = interruptible_wait
            self._condition.notify_all()
            observer = self._agent_request_observer
            diagnosis_observer = self._diagnosis_observer
            diagnosis_request = self._diagnosis_request
            if observer is not None and interruptible_wait:
                self._condition.release()
                try:
                    self._notify_agent_request(observer, frame_id, frame)
                finally:
                    self._condition.acquire()
            if diagnosis_observer is not None and diagnosis_request is not None:
                self._condition.release()
                try:
                    self._notify_diagnosis_requested(diagnosis_observer, diagnosis_request)
                finally:
                    self._condition.acquire()
            while self._choice is None:
                if self._choice_rejection is not None:
                    rejection = self._choice_rejection
                    self._choice_rejection = None
                    self._frame = None
                    self._status = "running"
                    self._interruptible_wait = False
                    self._condition.notify_all()
                    raise rejection
                if self._stale_decision or (
                    self._decision_valid is not None and not self._decision_valid()
                ):
                    self._frame = None
                    self._status = "running"
                    self._interruptible_wait = False
                    self._condition.notify_all()
                    raise StaleDecision("observable state changed during decision idle")
                if self._stop_requested.is_set():
                    self._frame = None
                    self._status = "stopped"
                    self._stop_reason = (
                        "external choice interrupted"
                        if self._interruptible_wait
                        else "external choice cancelled"
                    )
                    self._interruptible_wait = False
                    self._condition.notify_all()
                    raise DeciderTimeout(self._stop_reason)
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    if default is not None:
                        self._status = "running"
                        self._frame = None
                        self._interruptible_wait = False
                        self._condition.notify_all()
                        return default
                    self._status = "safe_pause"
                    self._stop_reason = "external choice timed out"
                    self._frame = None
                    self._interruptible_wait = False
                    self._condition.notify_all()
                    if handoff_timeout:
                        raise AgentHandoffTimeout(self._stop_reason)
                    raise DeciderTimeout(self._stop_reason)
                refresh = self._pending_frame_refresh
                served_frame_id = self._frame["frame_id"] if self._frame is not None else None
                liveness = self._wait_liveness_observer
                if (
                    callable(liveness)
                    and self._wait_liveness_interval > 0
                    and self._last_liveness_at is not None
                    and time.monotonic() - self._last_liveness_at >= self._wait_liveness_interval
                ):
                    now = time.monotonic()
                    self._last_liveness_at = now
                    frame_id_now = self._frame["frame_id"] if self._frame is not None else None
                    # Telemetry only: never retire the frame, never mutate state. A concurrent
                    # choice must still win, so the observer runs outside the condition.
                    self._condition.release()
                    try:
                        self._notify_wait_liveness(
                            liveness, frame_id_now, served_frame_id, now - self._frame_published_at
                        )
                    finally:
                        self._condition.acquire()
                if callable(refresh):
                    # Rebuilding may re-plan a route and take seconds. Never hold the condition
                    # while invoking runner-owned refresh code; a concurrent choice wins.
                    self._condition.release()
                    try:
                        updated = updated_payload = updated_all_options = None
                        try:  # a frame that cannot be served leaves the open one as it is
                            updated = refresh(frame)
                            if updated is not None:
                                updated_payload = to_system_one_payload(updated)
                                assert_payload_clean(updated_payload, updated)
                                if updated.all_options:
                                    every = to_system_one_payload(unfiltered(updated))
                                    updated_all_options = [
                                        {
                                            "id": option.id,
                                            "criterion": every["criteria"][option.id],
                                            "filtered_reason": _filtered_reason(option),
                                        }
                                        for option in updated.all_options
                                    ]
                        except Exception:
                            logger.warning("the open decision was not rebuilt", exc_info=True)
                            updated = updated_payload = updated_all_options = None
                    finally:
                        self._condition.acquire()
                    still_waiting = (
                        updated_payload is not None
                        and self._choice is None
                        and self._status == "waiting_for_choice"
                        and self._frame is not None
                        and self._frame.get("frame_id") == served_frame_id
                    )
                    if still_waiting:
                        frame = updated
                        self._forms = frame.forms
                        self._sequence += 1
                        self._capture_identity = _capture_identity(frame)
                        self._frame["frame_id"] = f"external-{self._sequence}"
                        self._frame_published_at = time.monotonic()
                        self._last_liveness_at = self._frame_published_at
                        self._frame[_CAPTURE_IDENTITY_KEY] = dict(self._capture_identity)
                        self._frame.pop(_CAPTURE_EVIDENCE_KEY, None)
                        self._frame["objective"] = updated_payload["state"].get("objective")
                        self._frame["state"] = updated_payload["state"]
                        self._frame["question"] = updated_payload["state"].get("prompt")
                        self._frame["instructions"] = updated_payload["instructions"]
                        self._frame["options"] = [
                            {"id": option_id, "criterion": criterion}
                            for option_id, criterion in updated_payload["criteria"].items()
                        ]
                        self._frame[_SERVED_DIAGNOSTICS_KEY] = served_diagnostics(frame)
                        self._frame[_SERVED_COMPACT_KEY] = served_compact(frame)
                        if updated_all_options is None:
                            self._frame.pop("all_options", None)
                        else:
                            self._frame["all_options"] = updated_all_options
                        if handoff is not None:
                            # Rebuild identity from this refreshed frame under the same token
                            # update; the private deadline is never extended by a refresh.
                            self._frame["handoff"] = _handoff_record(
                                self._frame, frame, handoff, deadline, time.monotonic()
                            )
                        if self._diagnosis_request is not None:
                            # The refreshed decision supersedes the request's identity: rebind it
                            # under the same token update, exactly like the capture identity.
                            self._diagnosis_request = {
                                **self._diagnosis_request,
                                "decision_id": frame.decision_id,
                                "frame_id": self._frame["frame_id"],
                            }
                            self._diagnosis_advisory = None
                        self._frame = self._with_diagnosis_view(self._frame)
                        self._condition.notify_all()
                        new_frame_id = self._frame["frame_id"]
                        self._condition.release()
                        try:
                            self._notify_agent_request(observer, new_frame_id, frame)
                        finally:
                            self._condition.acquire()
                self._condition.wait(min(remaining, 0.1) if remaining is not None else 0.1)
            choice = self._choice
            decided_in_ms = 0.0
            if self._choice_at is not None and self._frame_published_at is not None:
                decided_in_ms = round(
                    max(0.0, self._choice_at - self._frame_published_at) * 1000.0, 1
                )
            chosen_model = self._choice_model
            self._decided_frame = frame
            self._agent_choice_pending = True
            self._has_external_decision = True
            self._frame = None
            self._status = "running"
            self._interruptible_wait = False
            return ChoiceResult(
                option_id=choice,
                provider_id="agent",
                decision_id=frame.decision_id,
                model_id=chosen_model,
                latency_ms=decided_in_ms,
            )

    def decide(self, frame: DecisionFrame) -> ChoiceResult:
        return self._wait_for_choice(frame, wait_timeout=None, interruptible_wait=True)

    def bind_planning(self, store: Any) -> None:
        self._objective_store = store
        # Rebinding replaces the early, schema-only store with the runner's fully configured
        # store (including map-name validation). Re-read now so an early accepted objective is
        # subjected to the same semantic validation before it becomes active.
        current = getattr(store, "current", None)
        if callable(current):
            current()

    def bind_pending_frame(self, refresh: Any) -> None:
        """Bind a same-snapshot frame refresh used while an agent is choosing."""
        self._pending_frame_refresh = refresh

    def bind_save(self, save: Any) -> None:
        """``save(name)`` writes a named savestate and returns its name, or ``None``."""
        self._save = save

    def save(self, body: Any) -> tuple[int, dict[str, Any]]:
        """``POST /save``: keep this moment under a name, while a decision is open."""
        if self._save is None:
            return 409, {"saved": False, "error": "this run keeps no savestates"}
        with self._condition:
            if not self._frame_open():
                return 409, {"saved": False, "error": "an action is running; save when a decision "
                                                      "is open"}
        try:
            name = self._save(body.get("name") if isinstance(body, dict) else None)
        except ValueError as exc:
            return 400, {"saved": False, "error": str(exc)}
        if name is None:
            return 500, {"saved": False, "error": "the savestate could not be written"}
        return 200, {"saved": True, "name": name}

    def bind_decision_valid(self, valid: Any) -> None:
        """Read a latched actor guard; never read the emulator on the HTTP thread."""
        self._decision_valid = valid

    def discard_stale_decision(self) -> None:
        """Withdraw a choice invalidated after its provisional HTTP acknowledgement."""
        with self._condition:
            if self._choice is not None:
                outcome = {
                    "option_id": self._choice,
                    "status": "stale",
                    "outcome": "stale",
                    "applied": False,
                    "verified": False,
                    "agent_choice": True,
                    "decided_by": "agent",
                    "reason": "state changed before input",
                }
                self._outcome = outcome
                self._actions_since_decision.append(outcome)
            self._decided_frame = None
            self._agent_choice_pending = False
            self._autoplay_pending = None
            self._frame = None
            self._choice = None
            self._interruptible_wait = False
            self._status = "running"
            self._condition.notify_all()

    def bind_agent_request(self, observer: Any) -> None:
        """Observe an agent frame after it is published, before waiting for its choice."""
        self._agent_request_observer = observer

    def bind_wait_liveness(self, observer: Any) -> None:
        """Observe long external waits for telemetry (never retires or mutates the frame)."""
        self._wait_liveness_observer = observer

    def take_decided_frame(self) -> DecisionFrame | None:
        """Return the frame atomically paired with the most recent accepted choice."""
        with self._condition:
            frame = self._decided_frame
            self._decided_frame = None
            return frame

    def bind_objective_status(self, status: Any) -> None:
        self._objective_status = status
        if callable(status):
            try:
                value = dict(status())
            except Exception:
                value = {}
            with self._condition:
                self._objective_status_cache = value

    def update_briefing(
        self,
        snapshot: Any,
        tables: Any = None,
        world: Any = None,
        events: list[dict[str, Any]] | None = None,
        frame: DecisionFrame | None = None,
    ) -> None:
        try:
            objective = (
                self._objective_store.current() if self._objective_store is not None else None
            )
            briefing = build_briefing(
                snapshot,
                tables=tables,
                world=world,
                objective=objective,
                events=events,
                trim=False,
                story_facts=frame.context.get("story_facts") if frame is not None else None,
            )
            if frame is not None:
                if "team_review" in frame.context:
                    briefing["team_review"] = frame.context["team_review"]
                if "repeat_without_progress" in frame.context:
                    briefing["repeat_without_progress"] = frame.context["repeat_without_progress"]
                keys = briefing.get("keys")
                readable = {key: value for key, value in briefing.items() if key != "keys"}
                readable = sanitize_internal_text(readable, frame)
                cleaned = _clean_briefing_fields(readable, frame)
                briefing = cleaned if isinstance(cleaned, dict) else {}
                if isinstance(keys, dict):
                    briefing["keys"] = keys
            briefing = trim_briefing(briefing, max_bytes=BRIEFING_MAX_BYTES)
            with self._condition:
                self._briefing = briefing
        except Exception as exc:  # a planning view must never stop the run loop
            logging.getLogger(__name__).warning("briefing update failed: %s", exc)

    def objective_response(self) -> dict[str, Any]:
        if self._objective_store is None:
            return {"active": None, "revision": 0}
        obj = self._objective_store.current()
        return {
            "active": obj.model_dump(mode="json") if obj else None,
            "revision": self._objective_store.revision(),
        }

    def briefing_response(self) -> dict[str, Any]:
        """Return the latest RAM view with a just-in-time objective read."""
        briefing = dict(self._briefing)
        if self._objective_store is not None:
            briefing["objective"] = self.objective_response()["active"]
        return briefing

    def objective_propose(self, body: Any) -> dict[str, Any]:
        if self._objective_store is None:
            return {"accepted": False, "reason": "objective store unavailable"}
        if not isinstance(body, dict):
            raise ValueError("objective requires one JSON object")
        result = self._objective_store.propose(body)
        if result.accepted:
            with self._condition:
                self._planning_on = (self._frame or {}).get("frame_id")
        return {
            "accepted": result.accepted,
            **({} if result.accepted else {"reason": result.refusal()}),
            "proposal": result.as_dict(),
            # What is worked towards now: a refused proposal changes nothing.
            "active": self.objective_response()["active"],
        }

    def objective_clear(
        self, *, expected_revision: int | None = None, set_by: str | None = None
    ) -> dict[str, Any]:
        if self._objective_store is None:
            return {"cleared": False, "reason": "objective store unavailable"}
        return self._objective_store.clear(expected_revision=expected_revision, set_by=set_by)

    def offer(
        self,
        frame: DecisionFrame,
        *,
        metadata: dict[str, Any] | None = None,
        default: ChoiceResult | None = None,
        wait_timeout: float | None | object = _DEFAULT_WAIT,
        interruptible_wait: bool = False,
        handoff_timeout: bool = False,
        handoff: Mapping[str, Any] | None = None,
        diagnosis: Mapping[str, Any] | None = None,
    ) -> ChoiceResult:
        """Expose a frame to an agent, optionally returning a local default on timeout."""
        return self._wait_for_choice(
            frame,
            metadata=metadata,
            default=default,
            wait_timeout=wait_timeout,
            interruptible_wait=interruptible_wait,
            handoff_timeout=handoff_timeout,
            handoff=handoff,
            diagnosis=diagnosis,
        )

    def _pending_capture_current(self, token: Any, identity: Any) -> bool:
        """Validate a capture request while holding the decider condition."""
        return (
            self._frame is not None
            and isinstance(token, str)
            and self._frame.get("frame_id") == token
            and self._frame.get(_CAPTURE_IDENTITY_KEY) == self._capture_identity == identity
            and self._choice is None
            and not self._stale_decision
            and (self._decision_valid is None or self._decision_valid())
        )

    def _capture_superseded(self) -> tuple[int, dict[str, Any], str]:
        current = self._capture_identity if self._frame is not None else None
        return (
            409,
            {
                "error": "decision_superseded",
                "pending_decision_id": current.get("decision_id") if current else None,
            },
            "application/json",
        )

    def _persist_unknown_screenshot(self, evidence: Any, identity: Mapping[str, Any]) -> None:
        """Write the decision screenshot of a scene.unknown decision once per snapshot.

        Requirement from the #934 owner review (2026-12-25): every unknown-screen case is
        logged with the picture the player saw, so the screen can be named afterwards. The
        capture layer binds the pixels; this writes them next to the run. Refused or
        superseded evidence is never persisted.
        """
        if getattr(self, "unknown_screenshot_dir", None) is None or not evidence.usable():
            return
        sequence = identity.get("snapshot_seq")
        written = getattr(self, "_unknown_screenshot_written", None)
        if written is None:
            written = set()
            self._unknown_screenshot_written = written
        if type(sequence) is not int or sequence in written:
            return
        if self._frame is None or self._frame.get("scene") != "scene.unknown":
            return
        try:
            self.unknown_screenshot_dir.mkdir(parents=True, exist_ok=True)
            target = self.unknown_screenshot_dir / f"unknown-{sequence}.png"
            target.write_bytes(evidence.png)
            written.add(sequence)
        except OSError:
            return

    def capture_response(
        self,
        pending: Mapping[str, Any],
        *,
        scale: int = 1,
        png: bool = False,
    ) -> tuple[int, Any, str]:
        """Bind optional game-only image evidence to one served decision identity.

        The capture reuses the existing single actor read path: one queued read-only grab supplies
        both the RAM snapshot and the framebuffer, so fetching evidence never advances gameplay and
        never becomes a second writer. The image is served only when the pair proves the decision's
        live boundary (emulator frame plus restore epoch); otherwise the record says which fact is
        missing and carries no pixels. The read and image encoding happen outside the condition.
        The final check covers the pending token, decision validity and pixel age.
        """
        if type(scale) is not int or not 1 <= scale <= 4:
            return 400, {"error": "scale must be an integer from 1 to 4"}, "application/json"
        identity = pending.get(_CAPTURE_IDENTITY_KEY)
        if not isinstance(identity, Mapping):
            return 409, {"error": "this decision has no capture identity"}, "application/json"
        token = pending.get("frame_id")
        with self._condition:
            if not self._pending_capture_current(token, identity):
                return self._capture_superseded()
            # Use server-owned identity for binding, including the original objective revision.
            identity = self._capture_identity
            evidence = self._frame.get(_CAPTURE_EVIDENCE_KEY)
            source = self._capture_source
        if evidence is not None:
            if not _evidence_matches_identity(evidence, identity):
                return 409, {"error": "snapshot_changed", "png": None}, "application/json"
        else:
            epoch = identity.get("restore_epoch")
            known_epoch = type(epoch) is int and epoch >= 0
            if source is None and known_epoch:
                return 503, {"error": "image evidence is unavailable"}, "application/json"
            objective = _capture_objective(identity)
            evidence = bind_evidence(
                capture_pair(source) if known_epoch else None,
                decision_id=identity["decision_id"],
                run_id=identity["run_id"],
                snapshot_seq=identity["snapshot_seq"],
                restore_epoch=epoch,
                state_fingerprint=identity["state_fingerprint"],
                objective=objective,
                proven_objective=objective,
            )
        if png:
            evidence = evidence.scaled(scale)
        self._persist_unknown_screenshot(evidence, identity)
        with self._condition:
            if not self._pending_capture_current(token, identity):
                return self._capture_superseded()
            if png and evidence.usable():
                return 200, evidence.png, "image/png"
            record = evidence.public()
            status = {MATCH: 200, UNAVAILABLE: 503}.get(record["association"], 409)
            return status, record, "application/json"

    def _frame_open(self) -> bool:
        """Whether a served frame still needs an answer. Caller holds ``self._condition``."""
        return self._frame is not None and self._choice is None

    def act(self, body: Any) -> tuple[int, dict[str, Any]]:
        """``POST /act``: submit one choice and return the next decision in the same call.

        The body is a ``/choose`` body plus optional ``wait`` (0-30 s), ``detail`` and ``all``.
        ``next`` is what ``GET /frame`` would return: the next frame, whose ``feedback`` holds the
        verified outcome of this choice, or a status object while the action is still running. A
        refused choice carries the frame that is open now, so a client recovers in one round trip.
        """
        if not isinstance(body, dict):
            return 400, {"accepted": False, "error": "act requires one JSON object"}
        choice = dict(body)
        wait = choice.pop("wait", None)
        detail = choice.pop("detail", DETAIL_FULL)
        view = {"all_options": choice.pop("all", False) is True, "detail": detail}
        if isinstance(wait, bool) or not (
            wait is None or (isinstance(wait, (int, float)) and 0 <= wait <= 30)
        ):
            return 400, {"accepted": False, "error": "wait must be a number between 0 and 30"}
        if detail not in DETAIL_VALUES:
            return 400, {"accepted": False, "error": f"detail must be one of {DETAIL_VALUES}"}
        try:
            ack = self.choose(choice)
        except IntentRefused as exc:
            code, refusal = _intent_refused_response(exc)
        except ValueError as exc:
            code, refusal = 400, {"accepted": False, "error": str(exc)}
        except LookupError as exc:
            code, refusal = 409, {"accepted": False, "error": str(exc.args[0])}
        else:
            return 200, {**ack, "next": self.frame_response(wait_timeout=wait, **view)[1]}
        return code, {**refusal, "next": self.frame_response(wait_timeout=0.0, **view)[1]}

    def frame_response(
        self,
        *,
        all_options: bool = False,
        diagnostics: bool = False,
        detail: str = DETAIL_FULL,
        wait_timeout: float | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Return the current frame, long-polling across perception transitions.

        ``detail="compact"`` replaces the per-option criterion prose with
        ``{id, label, cost_steps, flags}`` plus one legend line per flag used; option ids are
        unchanged, so `/choose` reads exactly the same ids. The default stays byte-identical.
        """
        with self._condition:
            timeout = self.frame_wait_timeout if wait_timeout is None else wait_timeout
            deadline = time.monotonic() + timeout
            # A frame whose choice is queued is already answered: the runner may still need a
            # moment to pick the choice up, and serving it again would make the client decide
            # twice. Wait for the next decision instead.
            while not self._frame_open() and self._status not in {"safe_pause", "stopped"}:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(remaining)
            if self._frame_open():
                result = dict(self._frame)
                if self._planning_on is not None and self._planning_on == result.get("frame_id"):
                    result["objective"] = (
                        "set; the way there is still being worked out: observe again for it, "
                        "or act on what you see")
                diagnostic_rows = result.pop(_SERVED_DIAGNOSTICS_KEY, None)
                compact_rows = result.pop(_SERVED_COMPACT_KEY, None)
                if not all_options:
                    result.pop("all_options", None)
                else:
                    result.setdefault("all_options", [])
                if diagnostics:
                    result["diagnostics"] = diagnostic_rows or {"total": 0, "items": []}
                if detail != DETAIL_FULL:
                    _serve_compact(result, compact_rows or {}, detail)
                status_result = (200, result)
            else:
                status = "running" if self._frame is not None else self._status
                stop_reason = self._stop_reason
                autoplay = self._autoplay
                status_result = None
        if status_result is not None:
            self._refresh_objective_status()
            evidence = result.pop(_CAPTURE_EVIDENCE_KEY, None)
            diagnosis = result.get(_DIAGNOSIS_SERVED_KEY)
            if isinstance(diagnosis, Mapping) and diagnosis.get("image") is not None:
                with self._condition:
                    image_current = (
                        evidence is not None
                        and self._pending_capture_current(
                            result.get("frame_id"), result.get(_CAPTURE_IDENTITY_KEY)
                        )
                        and _evidence_matches_identity(evidence, self._capture_identity)
                        and evidence.usable()
                    )
                if not image_current:
                    # Preserve the issued request for advisory validation. This view only
                    # reports whether its image is still available to a reader of /frame.
                    result[_DIAGNOSIS_SERVED_KEY] = {**diagnosis, "image": None}
            result.pop(_CAPTURE_IDENTITY_KEY, None)
            return status_result
        self._refresh_objective_status()
        with self._condition:
            objective_status = dict(self._objective_status_cache)
        return 200, {
            "status": status,
            "stop_reason": stop_reason,
            "autoplay": autoplay,
            **objective_status,
        }

    def _refresh_objective_status(self) -> None:
        if not callable(self._objective_status):
            return
        with self._condition:
            if self._objective_status_refreshing:
                return
            self._objective_status_refreshing = True
        try:
            value = dict(self._objective_status())
        except Exception:
            value = {}
        finally:
            with self._condition:
                if "value" in locals():
                    self._objective_status_cache = value
                self._objective_status_refreshing = False

    @staticmethod
    def _notify_agent_request(observer: Any, frame_id: str, frame: DecisionFrame) -> None:
        try:
            observer(frame_id, frame)
        except Exception:
            logging.getLogger(__name__).debug("agent request observer failed", exc_info=True)

    @staticmethod
    def _notify_wait_liveness(
        observer: Any, frame_id: str | None, since_frame_id: str | None, elapsed_s: float
    ) -> None:
        """Best-effort telemetry for a still-open external wait; never retires the frame."""
        try:
            observer(frame_id, since_frame_id, elapsed_s)
        except Exception:
            logging.getLogger(__name__).debug("wait liveness observer failed", exc_info=True)

    @staticmethod
    def _notify_diagnosis_requested(observer: Any, request: Mapping[str, Any]) -> None:
        """Best-effort notification that one diagnosis request is pending; never blocks the wait."""
        try:
            observer(dict(request))
        except Exception:
            logging.getLogger(__name__).debug("diagnosis observer failed", exc_info=True)

    def _with_diagnosis_view(self, served_frame: Mapping[str, Any]) -> dict[str, Any]:
        """Return the served frame with a truthful public ``diagnosis`` view, if one is pending.

        The public view carries the request identity, trigger and an ``image`` summary that is
        only advertised while the bound evidence is actually usable at this instant; a late or
        refused view advertises ``"image": null`` instead of claiming an available image.
        """
        request = self._diagnosis_request
        if request is None:
            served_frame.pop(_DIAGNOSIS_SERVED_KEY, None)
            return dict(served_frame)
        evidence = served_frame.get(_CAPTURE_EVIDENCE_KEY)
        image: dict[str, Any] | None = None
        if isinstance(evidence, Evidence) and evidence.usable():
            summary = evidence.public().get("png")
            if isinstance(summary, dict):
                image = {"sha256": summary.get("sha256")}
        return {
            **served_frame,
            _DIAGNOSIS_SERVED_KEY: {**request, "image": image},
        }

    def bind_diagnosis_observer(self, observer: Any) -> None:
        """Register a best-effort callback fired once per diagnosis request."""
        self._diagnosis_observer = observer

    def _diagnosis_pending_current(
        self,
        request: Mapping[str, Any] | None,
        frame: Mapping[str, Any] | None,
    ) -> bool:
        """Whether *request* still names the one unanswered pending handoff."""
        return (
            request is not None
            and frame is not None
            and self._diagnosis_request is request
            and self._frame is frame
            and frame.get("frame_id") == request.get("frame_id")
            and self._choice is None
            and not self._stale_decision
            and (self._decision_valid is None or self._decision_valid())
        )

    def diagnose(self, body: Any) -> tuple[int, dict[str, Any]]:
        """Accept one advisory-only ``POST /diagnose`` answer for the pending handoff (#620).

        The answer is validated against the private diagnosis request the server issued for this
        exact decision identity, then gated on the client-observed image digest and the bound
        image evidence. The final lock rechecks the same pending request/frame, the absence of a
        choice or stale-decision verdict, and current evidence freshness before recording the one
        accepted answer. It never sets a choice, never touches legality, and never writes game
        state; the agent still chooses through ``/choose``. Rejections are (status, error) tuples.
        """
        try:
            advisory = validate_advisory(body)
        except DiagnosisRejected as exc:
            return exc.status, {"accepted": False, "error": exc.reason}
        with self._condition:
            request = self._diagnosis_request
            frame = self._frame
        if request is None:
            return 409, {"accepted": False, "error": "no diagnosis request is pending"}
        evidence = frame.get(_CAPTURE_EVIDENCE_KEY) if isinstance(frame, Mapping) else None
        try:
            record = assess_advisory(advisory, request=request, evidence=evidence)
        except DiagnosisRejected as exc:
            return exc.status, {"accepted": False, "error": exc.reason}
        with self._condition:
            if not self._diagnosis_pending_current(request, frame):
                return 409, {"accepted": False, "error": "diagnosis request was superseded"}
            if self._diagnosis_advisory is not None:
                return 409, {"accepted": False, "error": "diagnosis request was already answered"}
            # The read/assessment above ran outside the lock. Re-assess the same answer against
            # the evidence that is current under the final lock so an expiry or replacement
            # during the read cannot be recorded as associated.
            current_evidence = frame.get(_CAPTURE_EVIDENCE_KEY)
            try:
                record = assess_advisory(
                    advisory, request=request, evidence=current_evidence
                )
            except DiagnosisRejected as exc:
                return exc.status, {"accepted": False, "error": exc.reason}
            self._diagnosis_advisory = record
            observer = self._diagnosis_observer
        if observer is not None:
            self._notify_diagnosis_completed(observer, record)
        return 200, {"accepted": True, "advisory_only": True, "diagnosis": record}

    @staticmethod
    def _notify_diagnosis_completed(observer: Any, record: Mapping[str, Any]) -> None:
        try:
            observer(dict(record))
        except Exception:
            logging.getLogger(__name__).debug("diagnosis completed observer failed", exc_info=True)

    def choose(self, body: Any) -> dict[str, Any]:
        if isinstance(body, dict) and "press" in body:
            return self._choose_press(body)
        if (
            not isinstance(body, dict)
            or not isinstance(body.get("frame_id"), str)
            or not isinstance(body.get("option_id"), str)
        ):
            raise ValueError("choose requires frame_id and option_id")
        with self._condition:
            # One admitted intent per served frame (#690) coexists with first-wins (#664):
            # an identical retry replays the ack (live or after consumption); a changed
            # intent conflicts when the frame is gone or the frame is owned by a press;
            # a different choose on a still-live frame keeps the first-wins error below.
            accepted = getattr(self, "_accepted_intent", None)
            frame_gone = self._frame is None or body["frame_id"] != self._frame["frame_id"]
            if accepted is not None and accepted["frame_id"] == body["frame_id"]:
                identical = (
                    accepted["kind"] == "choose"
                    and accepted["option_id"] == body["option_id"]
                    and accepted["request"] is None
                )
                if identical:
                    # Idempotent retry of the queued choose (#664) or a post-consumption
                    # replay (#690): the same ack, never a second admission.
                    return dict(accepted["ack"])
                if frame_gone or accepted["kind"] != "choose":
                    raise IntentRefused(
                        "an action was already accepted for this frame; one intent per frame"
                        " is admitted",
                        {
                            "frame_id": accepted["frame_id"],
                            "action": accepted["kind"],
                            "option_id": accepted["option_id"],
                        },
                    )
                # choose vs a different choose on a live frame: first-wins owns the answer.
            if frame_gone:
                raise LookupError("stale frame")
            if self._decision_valid is not None and not self._decision_valid():
                self._stale_decision = True
                self._condition.notify_all()
                raise LookupError("stale frame: observable state changed")
            model_id = body.get("model_id", "")
            if not isinstance(model_id, str):
                raise ValueError("model_id must be a string")
            # First-wins, before any bookkeeping (#664): an armed rejection or an already-queued
            # legal choice owns this frame.  A later submission — legal or an unknown id — must
            # not mutate the rejection counters or supersede it before the waiter consumes it.
            if self._choice_rejection is not None:
                raise LookupError("choice already rejected for this frame")
            if self._choice is not None:
                if body["option_id"] == self._choice:
                    return {
                        "accepted": True,
                        "frame_id": body["frame_id"],
                        "option_id": body["option_id"],
                        "status": "queued",
                    }
                raise LookupError("a choice for this frame is already queued")
            allowed = {option["id"] for option in self._frame["options"]}
            allowed.update(option["id"] for option in self._frame.get("all_options", ()))
            made = None
            if body["option_id"] not in allowed:
                made = fill_form(self._forms, body["option_id"])
            if body["option_id"] not in allowed and not getattr(made, "chooseable", False):
                if body["option_id"] == self._rejected_choice_option:
                    self._rejected_choice_repeats += 1
                else:
                    self._rejected_choice_option = body["option_id"]
                    self._rejected_choice_repeats = 1
                if self._rejected_choice_repeats >= REPEATED_REJECTED_CHOICE_LIMIT:
                    # Wake the waiting decision with a typed failure. The HTTP response stays a
                    # fail-closed rejection (no input), but the runner no longer blocks forever
                    # on an unchanged stale id.
                    self._choice_rejection = RejectedChoiceLimit(
                        body["option_id"], self._rejected_choice_repeats
                    )
                    self._condition.notify_all()
                raise ValueError(
                    made if isinstance(made, str) else "option_id is not in the current frame"
                )
            self._rejected_choice_option = None
            self._rejected_choice_repeats = 0
            self._choice = body["option_id"]
            self._choice_model = model_id.strip()
            self._choice_at = time.monotonic()
            self._direct_request = None
            ack = {
                "accepted": True,
                "frame_id": body["frame_id"],
                "option_id": body["option_id"],
                "status": "queued",
            }
            self._record_intent(
                body["frame_id"], kind="choose", option_id=body["option_id"], ack=ack
            )
            self._condition.notify_all()
            return ack

    def _admit_one_intent(
        self, body: Mapping[str, Any], *, kind: str, option_id: str, request: Any = None
    ) -> dict[str, Any] | None:
        """One accepted intent per served frame (#690 review).

        The frame token is single-consumption: the first accepted action owns it until the
        runner consumes the choice, so a competing ``choose``/``press`` cannot overwrite it and
        the correlated outcome stays attributable. An identical retry replays the same
        acknowledgement without a second admission; anything else is refused before any state
        changes. Caller holds ``self._condition``.
        """
        accepted = getattr(self, "_accepted_intent", None)
        if accepted is None or accepted["frame_id"] != body["frame_id"]:
            return None
        if (
            accepted["kind"] == kind
            and accepted["option_id"] == option_id
            and accepted["request"] == request
        ):
            return dict(accepted["ack"])
        raise IntentRefused(
            "an action was already accepted for this frame; one intent per frame is admitted",
            {
                "frame_id": accepted["frame_id"],
                "action": accepted["kind"],
                "option_id": accepted["option_id"],
            },
        )

    def _record_intent(
        self,
        frame_id: str,
        *,
        kind: str,
        option_id: str,
        ack: Mapping[str, Any],
        request: Any = None,
    ) -> None:
        self._accepted_intent = {
            "frame_id": frame_id,
            "kind": kind,
            "option_id": option_id,
            "request": request,
            "ack": dict(ack),
        }

    def _choose_press(self, body: dict[str, Any]) -> dict[str, Any]:
        """Queue a free-mode ``press(direction, duration)`` without a candidate id (#690).

        Only the request shape is checked here. Whether the input is legal now is decided by
        the runner's executor against fresh RAM, and its outcome comes back as feedback.
        """
        from pokegent.actions.field import direct

        if not self.free_actions:
            raise ValueError("press requires free mode (external.free_actions: true)")
        if not isinstance(body.get("frame_id"), str) or "option_id" in body:
            raise ValueError("press requires frame_id and no option_id")
        extra = sorted(set(body) - {"frame_id", "press", "evidence", "capture"})
        if extra:
            raise ValueError(f"press has unknown fields: {extra}")
        try:
            direction, duration = direct.parse_press(body["press"])
        except direct.PressRequestError as exc:
            raise ValueError(str(exc)) from None
        mode, claim = _press_evidence(body)
        with self._condition:
            option_id = direct.option_id(direction, duration)
            request = {
                "action": "press",
                "direction": direction,
                "duration": duration,
                # The evidence is part of the identity, not decoration: a text press and a
                # vision press of the same walk are different intents, and the claim they read
                # from is what vision asserts. A retry that changes either is a conflict, never
                # a replay of the acknowledgement the other intent earned.
                "evidence": mode,
                "capture": dict(claim) if mode == "vision" else None,
            }
            # Currency is checked on the intent that is new, not on the one already admitted:
            # the record outlives the decision it was served for, so an identical retry still
            # replays the ack after the runner consumed the press and RAM moved on.
            replay = self._admit_one_intent(
                body, kind="press", option_id=option_id, request=request
            )
            if replay is not None:
                return replay  # identical retry: no second input for the same frame
            if self._frame is None or body["frame_id"] != self._frame["frame_id"]:
                raise LookupError("stale frame")
            if self._decision_valid is not None and not self._decision_valid():
                self._stale_decision = True
                self._condition.notify_all()
                raise LookupError("stale frame: observable state changed")
            # The press is bound to the decision it was served for: a token that outlived its
            # capture identity, or a capture bound to another decision, is refused before input.
            identity = self._frame.get(_CAPTURE_IDENTITY_KEY)
            if not isinstance(identity, Mapping) or identity != self._capture_identity:
                raise ValueError("press refused: the served frame carries a stale capture identity")
            evidence = self._frame.get(_CAPTURE_EVIDENCE_KEY)
            if evidence is not None and not (
                _evidence_matches_identity(evidence, identity) and evidence.usable()
            ):
                raise ValueError("press refused: the bound capture does not match this decision")
            if mode == "vision":
                served = {name: identity.get(name) for name in _CAPTURE_CLAIM_FIELDS}
                if claim != served:
                    raise ValueError(
                        "press refused: the capture does not match the served decision"
                    )
                if evidence is None:
                    raise ValueError(
                        "press refused: vision evidence requested but this decision serves "
                        "no usable capture"
                    )
                binding = "bound"
            else:
                binding = "text_only"
            self._choice = option_id
            self._direct_request = {
                **request,
                "evidence": binding,
                "decision_id": identity.get("decision_id"),
                "snapshot_seq": identity.get("snapshot_seq"),
                "restore_epoch": identity.get("restore_epoch"),
            }
            ack = {
                "accepted": True,
                "frame_id": body["frame_id"],
                "option_id": option_id,
                "action": "press",
                "status": "queued",
                "evidence": binding,
                "decision_id": self._direct_request["decision_id"],
                "snapshot_seq": self._direct_request["snapshot_seq"],
                "restore_epoch": self._direct_request["restore_epoch"],
                "proves": _PRESS_PROVES[binding],
            }
            self._record_intent(
                body["frame_id"], kind="press", option_id=option_id, ack=ack, request=request
            )
            self._condition.notify_all()
            return ack

    def take_direct_request(self) -> dict[str, Any] | None:
        """The free-mode request paired with the latest accepted choice, consumed once."""
        with self._condition:
            request, self._direct_request = self._direct_request, None
            return request

    def record_action_result(
        self, _frame: DecisionFrame, result: Any, *, decided_by: str | None = None
    ) -> None:
        with self._condition:
            pending = self._autoplay_pending
            try:
                status = result.status.value
                outcome = {
                    "option_id": result.option_id,
                    "status": status,
                    "outcome": (
                        "applied"
                        if status == "applied"
                        else "interrupted"
                        if status == "interrupted"
                        else "failed"
                    ),
                    "applied": status == "applied",
                    "verified": result.verified_outcome,
                    "reason": result.reason,
                    **(
                        {"movement_outcome": result.movement_outcome}
                        if getattr(result, "movement_outcome", None)
                        else {}
                    ),
                    "agent_choice": self._agent_choice_pending,
                    "decided_by": decided_by
                    or (pending or {}).get("decided_by")
                    or ("agent" if self._agent_choice_pending else "autoplay"),
                    "interrupted": status == "interrupted",
                }
                if result.dialog_text:
                    if dialog_text := self._new_pages(result.dialog_text):
                        outcome["dialog_text"] = dialog_text
                if pending is not None:
                    outcome["why"] = pending["reason"]
                self._outcome = outcome
                self._actions_since_decision.append(outcome)
                self._agent_choice_pending = False
                self._choice = None  # reported: a later withdrawal is not about this choice
                self._condition.notify_all()
            finally:
                self._autoplay_pending = None
                self._interrupt_requested.clear()
                self._macro_running = False

    def _new_pages(self, pages: Sequence[str]) -> list[str]:
        """Drops a page still open from the last action; the same words later are a new message."""
        told = [page for prior in self._actions_since_decision
                for page in prior.get("dialog_text", ())]
        return list(pages[1:] if told and pages[0] == told[-1] else pages)

    def note_text(self, lines: Sequence[str]) -> None:
        """Text the game showed by itself after the last action's result was recorded."""
        if not lines:
            return
        with self._condition:
            if not self._actions_since_decision:
                self._actions_since_decision.append(
                    {"option_id": "game", "outcome": "applied", "decided_by": "game"})
            last = self._actions_since_decision[-1]
            last["dialog_text"] = [*last.get("dialog_text", ()), *lines]

    def mark_autoplay(
        self, _frame: DecisionFrame, option_id: str, reason: str, *, decided_by: str = "autoplay"
    ) -> None:
        with self._condition:
            self._autoplay_pending = {
                "option_id": option_id,
                "reason": reason,
                "decided_by": decided_by,
            }

    def clear_autoplay_pending(self) -> None:
        with self._condition:
            self._autoplay_pending = None

    def interrupt(self) -> dict[str, Any]:
        with self._condition:
            if self._interruptible_wait:
                self._stop_requested.set()
                self._condition.notify_all()
                return {"accepted": True, "status": "interrupt_requested"}
            if not self._macro_running:
                return {"accepted": False, "status": "no_action_running"}
            self._interrupt_requested.set()
            self._condition.notify_all()
            return {"accepted": True, "status": "interrupt_requested"}

    def cancel(self) -> None:
        """Wake a pending choice without changing the supervisor's macro interrupt flag."""
        self._stop_requested.set()
        with self._condition:
            self._condition.notify_all()

    def interrupt_requested(self) -> bool:
        return self._interrupt_requested.is_set()

    def clear_interrupt(self) -> None:
        self._interrupt_requested.clear()

    def macro_started(self) -> None:
        with self._condition:
            self._interrupt_requested.clear()
            self._macro_running = True

    def macro_finished(self) -> None:
        with self._condition:
            # Keep the action live until its result is recorded.  This closes the small race
            # between the final safe boundary and Runner.record_action_result; publishing the
            # next frame (or recording the result) makes the following interrupt a no-op.
            self._interrupt_requested.clear()

    def set_autoplay(self, mode: str) -> None:
        if mode != "off":
            raise ValueError("autoplay=forced was removed: the decider owns action selection")
        with self._condition:
            self._autoplay = mode

    def close(self) -> None:
        self.cancel()
        with self._condition:
            self._status = "stopped"
            self._stop_reason = "run ended"
            self._condition.notify_all()
        self._server.shutdown()
        self._server.server_close()

    def attach_screen_source(self, source: Any) -> None:
        """The read-only emulator view behind ``/screenshot`` and ``/capture``."""
        self._capture_source = source

    def _picture(self) -> Any:
        """The game picture of this moment, or ``None``: an old one would hide a dead emulator."""
        try:
            return self._capture_source.read_screen().image
        except Exception as exc:  # noqa: BLE001 - not attached yet, closed or busy
            logger.debug("the screen could not be read: %s", type(exc).__name__)
            return None


def request(
    port: int, path: str, *, body: dict[str, str] | None = None, timeout: float = 35
) -> Any:
    data = _json_bytes(body) if body is not None else None
    req = Request(f"http://127.0.0.1:{port}{path}", data=data, method="POST" if data else "GET")
    if data:
        req.add_header("Content-Type", "application/json")
    with urlopen(req, timeout=timeout) as response:
        return json.loads(response.read())


def request_bytes(port: int, path: str) -> bytes:
    with urlopen(f"http://127.0.0.1:{port}{path}", timeout=35) as response:
        return response.read()
