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

The setting defaults to `false`; non-boolean values are rejected. The opt-in is checked with the
same configuration path as the rest of the hybrid settings. There is no environment alias.

## When a request is served

A request is attached only to a frame that was already escalated to the agent, and only for a
bounded trigger:

- an unknown scene or no-builder fallback;
- bounded no-progress or a repeated option;
- a surprising/failed observation, such as a failed shadow provider call;
- an empty expected option set;
- a caller-supplied disagreement signal; or
- an explicit request from the caller of the same trigger helper.

An ordinary System One decision, an ordinary low-confidence escalation, and every text-only or
non-hybrid mode carry no diagnosis request and no additional image traffic. When a trigger is
present, the already-served frame gains one top-level `diagnosis` object:

```json
"diagnosis": {
  "schema_version": "visual_diagnosis_request/1",
  "decision_id": "dec-...",
  "frame_id": "external-...",
  "run_id": "run-...",
  "snapshot_seq": 123,
  "state_fingerprint": "sha256:...",
  "scene_id": "scene.unknown",
  "goal_id": "objective-...",
  "goal_revision": 4,
  "triggers": ["unknown_scene"],
  "chooseable_count": 6,
  "image": null,
  "screenshot": {"endpoint": "/screenshot", "scale": 1, "binding": "request_time"},
  "unavailable": [{"legality": "UNKNOWN", "reason": "no builder"}],
  "recent_actions": [],
  "known_facts": [],
  "response": {
    "endpoint": "/diagnose",
    "method": "POST",
    "schema_version": "visual_diagnosis/1",
    "authority": "advisory_only"
  }
}
```

`image` is present only when the same read-only capture seam as `GET /capture` proves a coherent pair
for this exact decision, snapshot, state fingerprint, objective revision and run, and only when the
observation states its restore epoch: an unknown epoch cannot be proven for the image, so the
request stays text-only instead of matching a `frame + epoch` sum that another restore could share.
The record names the image digest, dimensions, emulator frame, restore epoch and binding. A stale
capture, a changed
snapshot, a re-scoped objective or
restore epoch, an unsupported backend or a missing pair leaves `image` as `null`; the request then
stays text-only. The normal `/screenshot` endpoint remains a request-time observation: a fresh
screenshot by itself is not decision-bound evidence and cannot be echoed as one.

When `image` is present, `GET /capture?png=1` serves those same bound bytes rather than taking a
second capture that could belong to a later instant, after re-checking that record against the
current published identity, its age at the serving instant, and whether the decision is still
pending: the observation can be chosen, re-scoped or withdrawn while the read-only capture is in
flight, and a superseded one is served with `409` and no pixels. The requested enlargement runs
before those final checks and identity, age and pending state are revalidated after it, so a
record that expires or changes while it is being scaled is refused with `409` and no pixels, and
an enlargement that cannot be produced is refused with `encode_failed` instead of falling back to
the original-size image. `GET /frame` reports the served request truthfully at the serving
instant: once the bound record passes its freshness bound, the request is reported text-only
(`image: null`) with its identity and advisory-only semantics unchanged. The existing
`?decision=` and scale rules are unchanged.

`recent_actions` contains at most six compact action/outcome rows from the existing feedback.
`unavailable` is the same bounded read-only diagnostics view as `GET /frame?diagnostics=1`.
`known_facts` contains at most eight short, already-admitted story facts when the frame supplies
them. The request respects the existing frame and provider text budgets; it adds no raw RAM,
hidden pointers, private paths or model/provider details.

## Answer with an advisory

Post one object to `/diagnose` on the same loopback bridge. This endpoint never sets a choice and
is available only while the request is current.

```json
{
  "frame_id": "external-...",
  "evidence": {
    "decision_id": "dec-...",
    "snapshot_seq": 123,
    "state_fingerprint": "sha256:...",
    "image_sha256": "sha256:..."
  },
  "abstain": false,
  "confidence": "low",
  "claims": [
    {"kind": "dialog", "statement": "A text box appears to be waiting for an advance press."}
  ],
  "follow_up": {"kind": "diagnose_missing_action", "target": "advance the visible dialog box"}
}
```

The shape is strict and bounded. `abstain: true` must have no claims. A non-abstaining answer
needs one to eight claims of kind `scene`, `object`, `dialog` or `menu`; only a `scene` claim may
carry a `scene_id`. `confidence` is descriptive (`low`, `medium`, `high`) and is not calibrated.
`follow_up.kind` is one of `reobserve`, `replan` or `diagnose_missing_action`; the last names a
semantic target, not an option or action id. There is no field for authorizing a choice, changing
legality, writing RAM, or claiming durable success.

The `frame_id` must match the current served token. `evidence` must match the decision id,
snapshot sequence, state fingerprint and, when present, the decision-bound image digest. A stale
token returns HTTP 409; a malformed, unsupported or mismatched advisory returns HTTP 400. Validation
errors are constant and never echo submitted values. Neither response changes the pending choice
or offers an alternate action. Exactly one advisory is recorded per request.

`POST /diagnose` and `POST /choose` accept at most 16 KiB of JSON with an
`application/json` content type. The request body limit is checked from `Content-Length` before
the body is read; an oversized request returns HTTP 413 and no part of it is parsed.

## Deterministic fallback

Vision is optional and always fails open. A missing request, malformed answer, absent image
support, stale evidence, timeout, or unavailable provider leaves the normal frame and choice path
untouched. The agent may still choose an offered option, or let the existing bounded handoff
expire, which records `decision.agent.expired` and pauses safely. There is no retry ladder, no
new action id, and no fallback input.

Only a `scene` claim can be compared with fresh RAM. The result is recorded as `agree`,
`conflict`, one of the abstained/unverified statuses, and a bounded `usefulness` value. A
conflict is evidence that the image is misleading or stale, not a legality change. Object, dialog
and menu claims remain explicitly unverified even when they are useful to the agent. The accepted
advisory records `latency_ms` from request delivery to receipt for later evaluation; it never
turns an image into a durable success claim.

The runtime emits `diagnosis.requested` and `diagnosis.completed` for observability. Their
`authority` is `advisory_only`, and no run-loop state is derived from them.
