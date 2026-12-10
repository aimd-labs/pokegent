"""Provider-neutral System One validation probe (Part of #134; the issue stays open).

Sends ONE representative decision frame per Decider scene through the configured
provider adapter and asserts, per scene:

* **decider-shaped** -- the answer is a valid Choice whose ``option_id`` is one of the
  criteria sent (the provider raises :class:`InvalidResponse` otherwise);
* **identity** -- derived per scene from the evidence that actually arrived: ``verified`` only
  for a nonempty reported id equal to ``expected_model`` exactly, ``observed`` only for a
  nonempty reported id with no expected identity to compare it against, and ``unverified`` for
  a missing id or a mismatch. A self-report confirms nothing: even ``verified`` compares two
  strings and assumes no provider family, model family or weights revision;
* **latency** -- the decision round-trip is within the 1.0 s budget
  (``decision.systemone.requested`` -> ``decision.systemone.completed``), reported as its own
  figure so an identity-matching but slow reply fails on latency and never as a false mismatch.
  The transport abandons a reply that has not arrived by its own deadline, so the decision runs
  under a small arrival allowance (:data:`LATENCY_ARRIVAL_HEADROOM_S`) and the budget stays the
  measured assertion on the round trip that did complete;
* **provider compatibility** -- every request uses the endpoint of the selected protocol
  (``systemone`` or ``openai-chat``); the adapter must not fall back to another path.

This is evidence, not authority. It does not label choices, measure reliability, verified
progress or disagreement, grant Shadow/Guarded/Expanded authority and never treats a probe as
native calibration; those stay open in #134. A scene that is not verified against an expected
identity is reported separately and stays ``ineligible``: fail-closed eligibility is preserved,
so neither a run nor an individual scene is ever marked eligible here. With no ``--live-url``
it runs against an in-process synthetic server (CI-safe, no network); with ``--live-url`` it
probes the given endpoint and exits non-zero on any failed assertion.

Exit codes: 0 every scene passed an assertion (identity may still be observation only),
1 one or more assertions failed, 2 configuration / unreachable.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

from pydantic import SecretStr

from addons.system_one.factory import build_provider
from addons.system_one.policy import SystemOneConfig
from addons.system_one.provider import (
    CircuitOpen,
    ProviderUnavailable,
    SyncDecider,
)
from pokegent.env import get_system1_env
from pokegent.options.models import DecisionFrame, Legality, Option

#: The latency budget: one decision must complete within 1.0 s. This is the measured assertion.
LATENCY_BUDGET_S = 1.0
#: Arrival allowance above the budget. The transport tears down a reply that has not arrived by
#: its own deadline, which would hide exactly the case the probe must report: an identity that
#: matches but is slow. The decision therefore runs under the budget plus this allowance, and the
#: budget stays the figure a completed round trip is judged against. It never widens the budget.
LATENCY_ARRIVAL_HEADROOM_S = 0.5
#: The deadline the provider and the decider actually run under.
DECISION_DEADLINE_S = LATENCY_BUDGET_S + LATENCY_ARRIVAL_HEADROOM_S
#: Per-attempt read timeout: the whole deadline, so one attempt of a slow endpoint can still
#: arrive and be measured instead of being cut off by a shorter default.
READ_TIMEOUT_S = DECISION_DEADLINE_S
#: Endpoint of each supported wire protocol.
SYSTEMONE_PATH = "/v1/systemone"
CHAT_PATH = "/v1/chat/completions"
PROTOCOLS = ("systemone", "openai-chat")
#: The response identity of the synthetic server; never used to assume a live provider.
SYNTHETIC_RESPONSE_MODEL = "synthetic-response-v1"

#: One representative scene per Decider scene type. The probe checks the response shape,
#: reported identity and latency for every scene; it never assumes the external routing or
#: confidence thresholds of a particular deployment.
SCENE_TAXONOMY: list[dict[str, Any]] = [
    {"scene": "field", "scene_id": "field.free",
     "instructions": "Choose the next navigation step.",
     "options": [("walk", "Walk", "Walk forward to the next tile."),
                 ("interact", "Interact", "Interact with the object in front.")]},
    {"scene": "menu", "scene_id": "menu.start",
     "instructions": "Choose a start-menu action.",
     "options": [("bag", "Bag", "Open the bag."), ("party", "Party", "Open the party.")]},
    {"scene": "battle", "scene_id": "battle.action",
     "instructions": "Choose the next battle action.",
     "options": [("attack", "Attack", "Use the first move."),
                 ("run", "Run", "Try to run away.")]},
    {"scene": "dialog", "scene_id": "dialog.message",
     "instructions": "Choose how to continue the dialog.",
     "options": [("advance", "Advance", "Advance the dialog."),
                 ("close", "Close", "Close the dialog.")]},
    {"scene": "pc", "scene_id": "pc.storage",
     "instructions": "Choose a PC storage action.",
     "options": [("deposit", "Deposit", "Deposit a Pokemon."),
                 ("withdraw", "Withdraw", "Withdraw a Pokemon.")]},
    {"scene": "shop", "scene_id": "shop.purchase",
     "instructions": "Choose a shop action.",
     "options": [("buy", "Buy", "Buy the highlighted item."),
                 ("leave", "Leave", "Leave the shop.")]},
]


@dataclass
class SceneResult:
    scene: str
    scene_id: str
    protocol: str
    expected_model: str | None
    status: str  # PASS | OBSERVED | FAIL | ERROR
    choice: str | None = None
    response_model: str | None = None
    latency_ms: float | None = None
    error: str | None = None
    #: The latency problem of this row, kept separate from any identity problem: a reply that
    #: matched its expected identity but arrived over budget is reported here and nowhere else.
    latency_error: str | None = None
    #: ``verified`` only against an exact expected identity; ``observed`` is not confirmation;
    #: ``unverified`` is the default and stays for a missing or mismatched identity
    identity: str = "unverified"


def classify_identity(response_model: str | None, expected_model: str | None) -> str:
    """The identity label of ONE response, from the evidence it actually carries.

    ``verified`` needs a nonempty reported id that equals the expected id exactly; ``observed``
    needs a nonempty reported id and no expectation to compare it against; anything else (a
    missing id, a mismatch) is ``unverified``. The shape of the call never decides this: a failed
    row must not contribute to the verified or observed count.
    """
    if not response_model:
        return "unverified"
    if expected_model is not None:
        return "verified" if response_model == expected_model else "unverified"
    return "observed"


@dataclass
class ProbeOutcome:
    results: list[SceneResult]
    request_paths: list[str] = field(default_factory=list)
    base_url: str = ""
    protocol: str = "systemone"
    request_model: str | None = None
    expected_model: str | None = None
    expected_path: str = SYSTEMONE_PATH
    live: bool = False

    @property
    def verified(self) -> int:
        """Rows whose reported identity matched an expected identity exactly.

        This is the identity-evidence partition over every row, independent of whether the row
        passed its other assertions: a matched-but-slow row still carries exact-match evidence.
        Passing-scene counts are reported separately.
        """
        return sum(1 for r in self.results if r.identity == "verified")

    @property
    def observed(self) -> int:
        """Rows that only reported an identity: observation over every row, never verification."""
        return sum(1 for r in self.results if r.identity == "observed")

    @property
    def unverified(self) -> int:
        """Rows with no usable identity evidence: a missing or mismatched reported id."""
        return sum(1 for r in self.results if r.identity == "unverified")

    @property
    def exit_code(self) -> int:
        if not self.results:
            return 2
        if all(r.status == "ERROR" and (r.error or "").startswith("connection")
               for r in self.results):
            return 2
        return 1 if any(r.status in ("FAIL", "ERROR") for r in self.results) else 0


def build_frame(scene: dict[str, Any]) -> DecisionFrame:
    """ONE representative decision frame for a scene: two chooseable options."""
    options = [
        Option(id=oid, label=label, description=desc, legality=Legality.LEGAL,
               executor_ref="probe.noop")
        for oid, label, desc in scene["options"]
    ]
    return DecisionFrame.from_options(
        options,
        decision_id=f"probe-{scene['scene']}",
        run_id="validation-probe",
        snapshot_seq=1,
        scene_id=scene["scene_id"],
        scene_confidence=1.0,
        state_fingerprint="sha256:" + "0" * 64,
        goal_id=None,
        context={"summary": f"Validation probe: {scene['scene']} scene"},
    )


class _CaptureServer:
    """In-process synthetic server for the selected protocol (loopback, ephemeral port).

    ``hold_seconds`` delays every reply by that long, so a probe test can exercise a slow
    endpoint; it defaults to 0 and is never set by the probe itself.
    """

    hold_seconds: float = 0.0

    def __init__(self, *, protocol: str = "systemone", model: str | None,
                 models: list[str | None] | None = None) -> None:
        self.protocol = protocol
        self.model = model
        #: Optional per-request response identities for a synthetic mixed-outcome test.
        self.models = models
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        captured = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: D102 - silence
                pass

            def _reply(self, code: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                hold = float(captured.hold_seconds or 0.0)
                if hold:
                    time.sleep(hold)  # synthetic slow endpoint, never a live endpoint
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length) if length else b""
                with captured._lock:
                    captured.requests.append(
                        {"path": self.path, "body": json.loads(raw or b"{}")})
                expected = CHAT_PATH if captured.protocol == "openai-chat" else SYSTEMONE_PATH
                if self.path.rstrip("/") != expected:
                    self._reply(404, {"error": f"unexpected path {self.path}"})
                    return
                try:
                    data = json.loads(raw or b"{}")
                    index = len(captured.requests) - 1
                    reply_model = (
                        captured.models[index]
                        if captured.models is not None and index < len(captured.models)
                        else captured.model
                    )
                    if captured.protocol == "openai-chat":
                        content = json.loads(data["messages"][1]["content"])
                        criteria = content["criteria"]
                        choice = next(iter(criteria))
                        reply = {"model": reply_model, "choices": [{
                            "message": {"role": "assistant", "content": choice},
                            "finish_reason": "stop",
                        }]}
                    else:
                        name = next(iter(data["questions"]))
                        criteria = data["questions"][name]["criteria"]
                        choice = next(iter(criteria))
                        reply = {"model": reply_model, "answers": {name: {
                            "type": "choice", "choice": choice,
                            "probabilities": {choice: 1.0}, "confidence": 0.9,
                        }}}
                except (KeyError, IndexError, StopIteration, ValueError, TypeError):
                    self._reply(400, {"error": "malformed question"})
                    return
                self._reply(200, reply)

            def do_GET(self) -> None:  # noqa: N802
                self._reply(200, {"status": "ok", "model": captured.model})

        server = HTTPServer(("127.0.0.1", 0), _Handler)
        self.port = server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._thread.start()
        self._server = server

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


def _probe(base_url: str, *, protocol: str, request_model: str | None,
           expected_model: str | None, api_key: str | None,
           capture: list[dict[str, Any]] | None) -> ProbeOutcome:
    config = SystemOneConfig(
        provider_url=base_url,
        protocol=protocol,
        request_model=request_model,
        api_key=SecretStr(api_key) if api_key else None,
        timeout_seconds=DECISION_DEADLINE_S,
        read_timeout_seconds=READ_TIMEOUT_S,
    )
    provider = build_provider(config)
    # The budget is asserted on the measured round trip; the deadline only carries the arrival
    # allowance above it (see LATENCY_ARRIVAL_HEADROOM_S).
    decider = SyncDecider(provider, timeout_s=DECISION_DEADLINE_S, expose_latency=True)
    expected_path = CHAT_PATH if protocol == "openai-chat" else SYSTEMONE_PATH
    results: list[SceneResult] = []
    try:
        for scene in SCENE_TAXONOMY:
            frame = build_frame(scene)
            legal = {oid for oid, _label, _desc in scene["options"]}
            started = time.monotonic()
            try:
                result = decider.decide(frame)
                latency_ms = round((time.monotonic() - started) * 1000.0, 3)
                response_model = result.model_id or None
                identity_ok = (
                    response_model == expected_model
                    if expected_model is not None else response_model is not None
                )
                # The identity of this row follows from the evidence in this row alone: an exact
                # nonempty match is verification, a nonempty report with nothing expected is
                # observation, and a missing or mismatched id is unverified. A failing row must
                # never add to the verified or observed count.
                identity = classify_identity(response_model, expected_model)
                # The provider raises InvalidResponse for an unknown option, so reaching
                # here already implies a choice; keep the explicit shape assertion.
                shaped = result.option_id in legal
                late = latency_ms > LATENCY_BUDGET_S * 1000.0
                # Latency is its own figure: a reply whose identity matched but which arrived
                # over budget fails on latency and keeps its identity evidence.
                latency_error = (
                    f"latency {latency_ms:.1f} ms over {LATENCY_BUDGET_S * 1000:.0f} ms budget"
                    if late else None)
                ok = shaped and identity_ok and not late
                results.append(SceneResult(
                    scene=scene["scene"], scene_id=scene["scene_id"], protocol=protocol,
                    expected_model=expected_model, identity=identity,
                    status=("PASS" if ok else "FAIL") if expected_model is not None
                    else ("FAIL" if not ok else "OBSERVED"),
                    choice=result.option_id, response_model=response_model,
                    latency_ms=latency_ms, latency_error=latency_error,
                    # error precedence: shape, then identity, then latency. A row with two
                    # problems names the identity one; latency stays a separate figure.
                    error=None if ok else (
                        f"choice {result.option_id!r} not one of {sorted(legal)}"
                        if not shaped else
                        (f"response model {response_model!r} does not match expected identity "
                         f"{expected_model!r}" if expected_model is not None
                         else "response did not report a model identity")
                        if not identity_ok else
                        latency_error
                    ),
                ))
            except Exception as exc:  # noqa: BLE001 - report, never crash the probe
                latency_ms = round((time.monotonic() - started) * 1000.0, 3)
                detail = f"{type(exc).__name__}: {exc}"
                # An unreachable endpoint surfaces as ProviderUnavailable on the first scene
                # and CircuitOpen on later ones (the breaker opens after the retries).
                if isinstance(exc, (ProviderUnavailable, CircuitOpen)):
                    detail = "connection failed: " + detail
                results.append(SceneResult(
                    scene=scene["scene"], scene_id=scene["scene_id"], protocol=protocol,
                    expected_model=expected_model, status="ERROR", latency_ms=latency_ms,
                    error=detail,
                    # an abandoned attempt has measured latency too; no identity is claimed
                    latency_error=(
                        f"latency {latency_ms:.1f} ms over {LATENCY_BUDGET_S * 1000:.0f} ms "
                        "budget" if latency_ms > LATENCY_BUDGET_S * 1000.0 else None),
                ))
    finally:
        decider.close()
        provider.close()
    return ProbeOutcome(
        results=results,
        request_paths=[r["path"] for r in (capture or [])],
        base_url=base_url, protocol=protocol, request_model=request_model,
        expected_model=expected_model, expected_path=expected_path,
        live=capture is None,
    )


def run_probe(*, live_url: str | None = None, protocol: str = "systemone",
              request_model: str | None = None, expected_model: str | None = None,
              api_key: str | None = None) -> ProbeOutcome:
    """Run the probe. With no ``live_url`` it uses an in-process synthetic server.

    ``expected_model`` is optional. When supplied, every scene must report exactly that
    response identity and is ``PASS``; when omitted, a nonempty reported identity is required
    but only ``OBSERVED``: the report stays separate from exact-match verification. A missing or
    mismatched id is ``unverified`` in either mode, adds to no identity count, and fails the row.
    No provider or model family name is assumed, and neither form grants scene
    eligibility.
    """
    if protocol not in PROTOCOLS:
        raise ValueError(f"protocol must be one of {PROTOCOLS}")
    if protocol == "openai-chat" and not request_model:
        raise ValueError("openai-chat requires an explicit request_model")
    if live_url:
        key = api_key if api_key is not None else get_system1_env("SYSTEM1_API_KEY")
        return _probe(live_url, protocol=protocol, request_model=request_model,
                      expected_model=expected_model, api_key=key, capture=None)
    model = expected_model or SYNTHETIC_RESPONSE_MODEL
    server = _CaptureServer(protocol=protocol, model=model)
    try:
        return _probe(server.url, protocol=protocol, request_model=request_model,
                      expected_model=expected_model, api_key=None, capture=server.requests)
    finally:
        server.stop()


def report(outcome: ProbeOutcome) -> str:
    identity = outcome.expected_model or "none supplied (observation only)"
    request_model = outcome.request_model or "(not sent)"
    lines = [
        f"System One validation probe (Part of #134) -- "
        f"{'LIVE ' + outcome.base_url if outcome.live else 'synthetic (in-process)'}",
        f"protocol: {outcome.protocol}  |  request model: {request_model!r}  |  "
        f"expected identity: {identity!r}  |  latency budget: "
        f"{LATENCY_BUDGET_S * 1000:.0f} ms  |  endpoint: POST {outcome.expected_path}",
        "",
        f"{'scene':<8} {'status':<8} {'identity':<10} {'choice':<10} {'model':<24} "
        f"{'latency_ms':>11}  note",
    ]
    for r in outcome.results:
        note = r.error or ""
        lines.append(
            f"{r.scene:<8} {r.status:<8} {r.identity:<10} "
            f"{(r.choice or '-'):<10} {(r.response_model or '-'):<24} "
            f"{(f'{r.latency_ms:.1f}' if r.latency_ms is not None else '-'):>11}  {note}"
        )
    passed = sum(1 for r in outcome.results if r.status == "PASS")
    observed_status = sum(1 for r in outcome.results if r.status == "OBSERVED")
    failed = sum(1 for r in outcome.results if r.status in ("FAIL", "ERROR"))
    late = sum(1 for r in outcome.results if r.latency_error)
    lines.append("")
    lines.append(f"{passed}/{len(outcome.results)} scenes PASS (exact identity match), "
                 f"{observed_status} observation only, {failed} failed  ->  "
                 f"exit {outcome.exit_code}")
    lines.append(
        f"identity evidence (all {len(outcome.results)} scenes): {outcome.verified} verified, "
        f"{outcome.observed} observed, {outcome.unverified} unverified")
    if outcome.observed:
        lines.append(
            "identity: a nonempty reported model with no expected identity is observation only, "
            "not a verified provider identity; report it separately from exact-match PASS"
        )
    if outcome.unverified:
        lines.append(
            "identity: a missing or mismatched reported model is unverified; it adds to neither "
            "the verified nor the observation count"
        )
    if late:
        lines.append(
            f"latency: {late} scene(s) exceeded the {LATENCY_BUDGET_S * 1000:.0f} ms budget; "
            "reported separately from identity, so a matching-but-slow reply is never a "
            "mismatch"
        )
    lines.append("scene eligibility: not_evaluated  |  authority: none  |  "
                 "native calibration: not_run  |  measured reliability, disagreement and "
                 "verified progress: not measured here (#134 stays open)")
    unexpected = [p for p in outcome.request_paths if p.rstrip("/") != outcome.expected_path]
    if unexpected:
        lines.append("REGRESSION: requests used an endpoint outside the selected protocol")
    elif outcome.request_paths:
        lines.append(
            f"no fallback: {len(outcome.request_paths)} request(s), all to "
            f"{outcome.expected_path}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="System One validation probe (Part of #134; #134 stays open)")
    parser.add_argument("--live-url", default=None,
                        help="probe this endpoint (default: in-process synthetic server)")
    parser.add_argument("--protocol", choices=PROTOCOLS, default="systemone",
                        help="wire protocol sent to the endpoint (default: systemone)")
    parser.add_argument("--request-model", default=None,
                        help="request-side model selector (required for openai-chat)")
    parser.add_argument("--expected-model", default=None,
                        help="require this exact response identity; without it a reported "
                             "identity is observation only, never verification")
    parser.add_argument("--api-key", default=None,
                        help="bearer key for the live endpoint (default: $SYSTEM1_API_KEY)")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    args = parser.parse_args(argv)
    try:
        outcome = run_probe(live_url=args.live_url, protocol=args.protocol,
                            request_model=args.request_model,
                            expected_model=args.expected_model, api_key=args.api_key)
    except ValueError as exc:
        print(f"systemone_validation_probe: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({
            "base_url": outcome.base_url, "protocol": outcome.protocol,
            "request_model": outcome.request_model,
            "expected_model": outcome.expected_model,
            "live": outcome.live, "latency_budget_ms": LATENCY_BUDGET_S * 1000.0,
            "endpoint": outcome.expected_path, "request_paths": outcome.request_paths,
            "identity_verified_scenes": outcome.verified,
            "identity_observed_scenes": outcome.observed,
            "identity_unverified_scenes": outcome.unverified,
            "latency_over_budget_scenes": sum(
                1 for r in outcome.results if r.latency_error),
            "scene_eligibility": "not_evaluated", "authority_granted": False,
            "native_calibration": "not_run",
            "results": [r.__dict__ for r in outcome.results],
            "exit_code": outcome.exit_code,
        }, indent=2, sort_keys=True))
    else:
        print(report(outcome))
    return outcome.exit_code


if __name__ == "__main__":
    sys.exit(main())
