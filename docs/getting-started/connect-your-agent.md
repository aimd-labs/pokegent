# Connect your own agent or model

Use Python 3.11 and the installed checkout environment. Emulator runs also require
[local ROM data setup](../local-data.md#explicit-local-setup) and
[native mGBA prerequisites](native-install.md). Keep your ROM, saved state, generated
files and run configuration outside the checkout. Start a fresh game with the
[clean-start recipe](clean-start.md), which records the accepted local result and host limits.

## Agent mode: inspect, choose, verify

Start from your own validated saved state, with a fresh private output directory
and a free loopback port. Review inherited configuration before starting:

```sh
pokegent run --rom "$FIRERED_ROM_PATH" --state /absolute/private/start.state \
  --no-state-fallback --decider agent --autoplay off --external-port 19760 \
  --max-steps 5 --deadline-s 300 --out /absolute/private/agent-demo
```

If the selected state is rejected, stop and report the failure. Do not select an
older checkpoint or start a new game without the user explicitly choosing that
alternative. Preserve the original state and use disposable copies for smoke tests.
For this smoke test, the caller must also enforce its own elapsed-time limit (for
example, 300 seconds for the whole attempt). The step and runner deadline flags
alone cannot interrupt a pending agent choice. On expiry, stop submitting choices,
send one SIGTERM to the owned run, verify that it exits, and record an incomplete
attempt. Do not signal an unrelated or existing live process.

The bridge defaults to `http://127.0.0.1:19760`; `--external-port` selects a port in
19700–19799. Use that same port for every request. It is unauthenticated and binds
only to loopback; keep it local.

From this checkout, in another shell using the same environment:

```sh
python -m examples.choose_inspected_frame --port 19760
```

The example reads `GET /briefing` for planning facts, then `GET /frame?wait=0` for
a pending decision. Read the frame's state, instructions, option criteria and any
feedback before entering an offered `options[].id`. Empty input leaves it pending.
Your own agent can replace the human selection step with its policy.

The example uses the existing `pokegent.server.request` client (35-second HTTP
timeout) and sends exactly the token it inspected:

```json
{"frame_id": "<inspected-frame-token>", "option_id": "<id-from-that-frame>"}
```

`POST /choose` returns HTTP 202 with `accepted: true` and `status: queued`; that
acknowledges delivery, not successful game input. Inspect the next frame's `feedback`
and the run's `events.jsonl` for execution and RAM verification. Repeat inspection
for each decision. `/status` reports `waiting_for_choice` while the runner waits;
a no-frame response is a status object, not an option set. Agent waits are indefinite, even with a runner deadline.
`/frame` normally long-polls for up to 30 seconds; `?wait=0` avoids that wait.

The server refuses stale frame tokens with HTTP 409 and malformed or unknown option
choices with HTTP 400. The example also refuses IDs absent from its inspected set.
On a stale token, inspect again and reconsider the choice; never copy an old choice
onto a new token automatically. Request failures stop the example without retrying.
`pokegent step choose <option-id> --frame-id <inspected-token>` submits that exact
frame id without refetching, so a stale choice cannot rebind to a later frame;
with `--frame-id`, the CLI prints the `/choose` acceptance response, which confirms
the choice is queued but does not verify a game action. Without `--frame-id`, it
still refetches the current frame, binds to it, and prints the subsequent fetched frame.

### Free mode: press a direction without an option id

With `external.free_actions: true` (agent decider only), the agent may also answer a
frame with a bounded D-pad walk instead of an `options[].id`:

```json
{"frame_id": "<inspected-frame-token>", "press": {"direction": "left", "duration": 2},
 "evidence": "text"}
```

`evidence` is required and explicit: `text` proves RAM legality only, while `vision`
additionally binds the press to the served frame and must carry the
`capture: {decision_id, snapshot_seq, restore_epoch}` it acted on. Acceptance only binds:
the runner re-checks that capture against the live frame when it executes the press, and
only `action.direct.outcome` reports what actually happened. `direction` is `up`,
`down`, `left` or `right`; `duration` is a tile count from 1 to 8
(default 1). Each frame in free mode carries a `free_actions` block describing this. The
request runs through the same walk executor and RAM verifier as an offered
`ctl:walk:<D>:<n>` control, so a missing candidate is no reason to refuse it. The
executor refuses it without input when fresh RAM shows a concretely illegal state:
any scene other than the free overworld (dialog, yes/no prompt, menu, battle), a running
script, a lock, forced movement or unreadable evidence. `press` reaches only the D-pad,
so it cannot answer a confirmation prompt.

The walk stops early when a step does not move or when a dialog, battle or map change
starts; control then returns to the agent. The next frame's `feedback` names the
`movement_outcome`: `moved`, `blocked`, `dialog_started`, `battle_started`,
`map_changed`, `interrupted` (another scene took over on the same map), `transition`
(a map load whose destination is not readable yet), `failed` (a typed executor or
endpoint failure, not a wall), `rejected` or `unverified`. A press and a `choose` share
one frame token: the first accepted intent owns it, an identical retry replays its
acknowledgement, and a different one is refused before any input. "Identical" covers the
whole press, the evidence mode and the capture claim: re-asking as `vision` after a
`text` press, or with a capture you re-read, is a different intent and is refused
(`409`, `error: "decision already accepted"`) rather than replaying the first answer.
`events.jsonl` logs
each press in three stages:
`action.direct.requested`, `action.direct.resolved` (accepted, or rejected with its
reason) and `action.direct.outcome` (the verified result).

Offered actions come from RAM-backed legality checks. Before input, the executor
rechecks the scene, state fingerprint and action against fresh RAM, then verifies
the outcome. Unsafe or unknown legality fails closed. Some unknown scenes in hybrid
mode have a bounded conservative primitive window; it does not grant arbitrary input.
See [runtime contracts](../contracts.md) and [bridge details](../server.md).

## Optional visual diagnosis (hybrid agent handoff)

If your agent is handling an escalated hybrid frame and wants an optional visual second opinion,
enable `hybrid.visual_diagnosis: true`. It is default-off and requires `decider: hybrid` plus a
configured System One provider. It is not needed for text-only agent mode and does not change the
offered action set or legality.

On an unknown-scene, bounded no-progress, repeated-option, or disagreement handoff, the served
frame may include a top-level `diagnosis` request with the decision/frame identity, trigger,
compact recent feedback, unavailable-option reasons, and a reference to the existing screenshot
endpoint. Pixels are not sent on ordinary decisions. If a decision-bound image record is
available, the request identifies its digest and binding; a fresh `/screenshot` is only a
request-time observation.

Answer with one `POST /diagnose` object that echoes the served identity, abstains or states
bounded `scene`/`object`/`dialog`/`menu` claims, and optionally asks to reobserve, replan or name a
missing semantic action. A claim-bearing answer must also echo the exact digest of the image it
inspected. The answer is advisory only: it cannot authorize a choice, prove a hidden flag, change
legality, write RAM, or create a new action id. A missing, stale, or mismatched digest, a replay,
or a request/frame race is refused (HTTP 409/400), and the agent still chooses from the frame
normally. See [optional visual diagnosis](../visual-diagnosis.md) for the request and response
schema and the deterministic fallback rules.

## Core field controls

In the field, every frame with a controllable avatar also lists core controls next to the
planner's options: `ctl:walk:<N|S|W|E>:<1|4>` (stops early when blocked or when the game takes
over), `ctl:face:<dir>`, `ctl:press:a`, `ctl:press:b`, `ctl:press:start`, and
`ctl:field_move:<cut|surf|strength|rock_smash|waterfall>` when a party member knows the move
and the badge is owned. The frame state's `controls` block gives the map, position, facing,
the predicted outcome of one step in each direction, and nearby warps and objects. Use them to
explore, talk (face, then A) or enter a door when no planner option fits. Each one is still
revalidated and verified; for a blocked walk the next frame's feedback `reason` ends in
`blocked`. To play from the controls alone, set `field.planner: false` in your run config
([configuration](../configuration.md#core-field-controls-and-the-planner-switch)).

## OpenAI-compatible System One model

Create a private YAML file with this user configuration, replacing the endpoint
and model placeholders with values supported by your chosen server:

```yaml
decider: system1
system1:
  protocol: openai-chat
  base_url: http://127.0.0.1:8000/v1
  request_model: <supported-model-id>
  api_key_env: SYSTEM1_API_KEY
  auth_header: Authorization
  timeouts: {request: 8}
```

Keep the key in `SYSTEM1_API_KEY` in your environment, supplied through your own
secret handling. Omit `api_key_env` for a local endpoint that needs no key.
`Authorization` sends `Bearer <key>`. `request_model` selects the model;
`system1.model` is only an optional expected response identity. Environment
`SYSTEM1_*` settings override the file, so review them before use.

The adapter sends a nonstreaming `POST /v1/chat/completions`, preserving base-path
prefixes without duplicating `/v1`. It supplies a system instruction and a user
message containing state and criteria. A compatible response has exactly one choice:

```json
{"model":"reported-model-id","choices":[{"message":{"role":"assistant","content":"<exact-criterion-id>"},"finish_reason":"stop"}]}
```

Only an offered criterion ID is accepted (surrounding whitespace is allowed).
Malformed JSON, extra prose, unknown IDs, tool calls and incomplete responses are
rejected. Compatibility depends on the server and model; an OpenAI-compatible label
alone does not prove it. Chat supplies no calibrated confidence, so default `hybrid`
escalates these choices to its agent; this configuration selects `system1` explicitly.

The request budget is eight seconds here, including transient retries. Connection
and read limits also apply; malformed replies are not retried. Explicit configuration
HTTP rejections stop for owner review. See [provider bounds and failure behavior](../system-one.md).

Before any provider call, run the bounded offline mock checks:

```sh
pokegent provider check --config /absolute/private/agent-model.yaml --no-stub
```

Without `--live`, this validates configuration and runs in-process mock decisions,
including invalid-choice refusal, with five-second decision budgets and no network.
It does not test the configured model. To deliberately make a real model call, use:

```sh
pokegent provider check --config /absolute/private/agent-model.yaml --live --no-stub
```

The probe checks one logical decision (transient attempts may retry); health and
decision have separate bounds. `--live` opts into those calls. The probe does not
require the run command's `--allow-remote` flag.

For the loopback model endpoint above, start a run with your private inputs:

```sh
pokegent run --config /absolute/private/agent-model.yaml \
  --rom "$FIRERED_ROM_PATH" --state /absolute/private/start.state \
  --max-steps 5 --out /absolute/private/model-demo
```

For a hosted compatible model, set `system1.base_url` to its HTTPS endpoint (for
example, `https://provider.example/v1`) and its supported `request_model`.
Non-loopback model endpoints are refused by `run` unless you explicitly opt in:

```sh
pokegent run --config /absolute/private/agent-model.yaml --allow-remote \
  --rom "$FIRERED_ROM_PATH" --state /absolute/private/start.state \
  --max-steps 5 --out /absolute/private/remote-model-demo
```

`--allow-remote` permits calls to the configured remote model; the agent bridge
still binds to loopback. No real provider or emulator acceptance is claimed by
the offline checks.
