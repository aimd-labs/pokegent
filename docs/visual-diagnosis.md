# Optional visual diagnosis

Visual diagnosis is a default-off, provider-neutral, read-only sidecar for an external agent. It
is not a controller, an action source, or a second input channel. The agent still chooses only
from the frame's offered `option_id`s through `POST /choose`, and the executor's fresh-RAM
legality checks remain the only authority for input.

The feature helps an agent that is already handling an escalated frame answer questions such as
"does this look like a dialog waiting for advance?", "is a menu covering the field?", or "which
semantic action seems missing?". It can also explicitly abstain. Its answer is a hypothesis with
evidence identity, never a proven hidden flag and never permission to act.

## Enable it

Visual diagnosis requires `decider: hybrid` and a configured, enabled System One provider. It does
not change `system1` or `agent` mode.

```yaml
decider: hybrid
system1:
  base_url: http://127.0.0.1:8799
  api_key_env: SYSTEM1_API_KEY
hybrid:
  visual_diagnosis: true
```

The setting defaults to `false`; non-boolean values are rejected, and enabling it without a
configured provider fails configuration validation with the same error path as
`hybrid.shadow`. There is no environment alias.

## When a request is served

A request is attached only to a frame that was already escalated to the agent, and only for a
bounded trigger from the fixed vocabulary `unknown_scene`, `absent_expected_options`,
`bounded_no_progress`, `surprising_outcome`, `disagreement`, `explicit_request`. The hybrid
decider maps its own escalation reasons onto that vocabulary: an unknown-scene handoff becomes
`unknown_scene`, a no-progress or stuck recovery window becomes `bounded_no_progress`, a forced
repeated-option handoff becomes `absent_expected_options`, and a caller-supplied disagreement
signal becomes `disagreement`.

An ordinary System One decision, an ordinary low-confidence escalation, and every text-only or
non-hybrid mode carry no diagnosis request and no additional image traffic. When a trigger is
present, the already-served frame gains one top-level `diagnosis` object:

```json
"diagnosis": {
  "schema": "visual_diagnosis_request/1",
  "decision_id": "dec-...",
  "frame_id": "external-...",
  "scene_id": "scene.unknown",
  "trigger": "unknown_scene",
  "unavailable_options": [],
  "recent_feedback": [],
  "image_evidence": null,
  "screenshot_endpoint": "/screenshot",
  "image": null
}
```

`image_evidence` is the JSON-safe identity of the existing decision-bound capture record (the
same `capture-evidence/1` summary `GET /capture` serves) when the runner attached one for this
exact decision; it is never image bytes. `image` advertises the bound digest only while that
record is actually usable at the serving instant; an expired or missing record reports
`"image": null` instead of claiming an available image. Pixels are only ever available through
the existing `GET /capture` / `GET /screenshot` routes, and a fresh `/screenshot` is only a
request-time observation, not evidence bound to this decision.

## Answering with `POST /diagnose`

The agent answers with one JSON object on the same loopback bridge:

```json
{
  "schema": "visual_diagnosis/1",
  "decision_id": "dec-...",
  "frame_id": "external-...",
  "claims": [
    {"kind": "dialog", "label": "dialog.advance", "confidence": 0.8, "text": null}
  ],
  "follow_ups": [{"kind": "reobserve", "detail": null}],
  "abstained": false,
  "image_sha256": "<64-hex sha256 of the image the agent inspected>"
}
```

`claims` is a bounded list (at most 4) of `scene`, `object`, `dialog` or `menu` labels.
`follow_ups` is a bounded list (at most 2) of `reobserve`, `replan` or `missing_action`; a
`missing_action` follow-up only names a semantic action for a human or planner to consider -- it
never creates an action id, an executor reference, or a chooseable option. `abstained: true` is a
valid answer and cannot carry claims or follow-ups. An answer that carries claims must echo the
exact digest of the image the agent actually inspected in `image_sha256`, copied from the served
`diagnosis.image.sha256` or the matching `capture-evidence/1` record.

The server validates the answer against the private diagnosis request it issued for this exact
decision identity. An answer whose `decision_id` or `frame_id` does not match the pending request,
or that arrives when no request is pending, is refused with `409`. Claims are refused unless the
bound capture record is a fresh `match` at answer time and the client-observed digest matches its
live digest exactly (`409`); a missing digest is refused, and a mismatched or malformed digest is
refused with `409` or `400`. The server accepts at most one answer per pending request and, under
its final lock, rechecks that the same request and frame are current, that no choice or
stale-decision verdict arrived, and that the evidence is still fresh. A replay or a request/frame
race is refused with `409` and records nothing.

An accepted abstention or digest-bound claim set is stored as one JSON-safe, advisory-only record
(`"advisory_only": true`, `"verification": "unverified"` for claims or `"unverifiable"` when the
answer makes no claims, `"evidence_association": "match"` only when the client digest matched the
live bound image, and that evidence digest). The association records which image was inspected; it never
proves a semantic claim. The record is surfaced through the
`decision.diagnosis.requested` / `decision.diagnosis.completed` events.

## What it can never do

The diagnosis is advisory only. It never authorizes a choice, never changes option legality,
never writes RAM or game state, never adds or renames an action id, and never becomes a second
input writer. The agent still chooses from the frame through `POST /choose`, and the executor's
legality checks are unchanged. Stale, conflicting or malformed evidence falls back to the normal
frame and bounded-handoff rules: a refused diagnosis changes nothing about the pending decision.