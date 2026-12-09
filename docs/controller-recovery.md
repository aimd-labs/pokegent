# Bounded controller recovery for unknown scenes

Status: synthetic prototype and design, opt-in and off by default. This document does not claim
native or live-game support for any ROM. The only new game-facing input is one A tap in an
otherwise unclassified, text-waiting screen.

## Problem and scope

The hybrid unknown-scene window is deliberately narrow: wait, B and a single direction tap. That
is enough to observe or back out of some screens, but an ordinary dialogue box that only accepts A
cannot be advanced. Vision can describe the box; it cannot make an unoffered input legal. The
result is a correct but unnecessary SAFE_PAUSE.

This slice adds a small **controller recovery vocabulary** for that case. Semantic scene builders
remain the preferred fast path: when a known detector and builder can produce a typed option
(the dialog, menu, field, battle and other family actions), no unknown-recovery option is used.
The profile is also opt-in twice: it is part of the hybrid unknown-scene path, and
`hybrid.controller_recovery: true` must be set explicitly.

## Inventory and reuse

| Ordinary player interaction | Existing typed primitive | Unknown recovery |
| --- | --- | --- |
| Wait for animation, script or text | `dialog.wait_for_text`, `dialog.wait_for_recovery` | `wait:30` |
| Advance or finish a message | typed dialog advance / close macros | `tap:a` (new, conditional) |
| Back out or decline | dialog cancel / B choices | `tap:b` |
| Move a cursor or one step | dialog/list cursor, field walk/turn | one `tap:up/down/left/right` |
| Choose YES/NO, multichoice, list, grid | typed prompt detectors and selector macros | withheld |
| Start menu, party, bag, PC, shop, storage, Fly | owner-family builders | withheld |
| Battle action, switch, item, run | battle family | withheld |
| Warp, scripted movement, whiteout | field/system family | withheld |

The prototype intentionally does not add a generic confirm. It adds one narrow permission whose
preconditions are read from the same UI evidence that already gates the other recovery buttons.

## Vocabulary and eligibility

`hybrid.controller_recovery: false` (default) keeps the existing vocabulary: `wait:30`,
`tap:b`, and one direction tap. With the setting enabled, `tap:a` is added only when **all** of
these are true on the frame's snapshot:

* the scene is `scene.unknown` and the frame's builder is the unknown builder;
* UI evidence is valid, the scene is not busy, and `controls_locked` is exactly `False`
  (missing or `None` does not authorize input);
* the text section is valid and `waiting_for_button` is exactly `True`, and that printer has a
  current owner: the field message task is alive, or a script is running in bytecode/native mode
  (a printer struct that outlived its task/script is residue, not a confirmation);
* the menu section is valid and no prompt or selection is open: no YES/NO window, multichoice,
  `sMenu` window, list menu, visible START menu, active party or bag, summary screen, or quest-log
  playback.

Otherwise A is absent from the option set. B and directions keep their existing, slightly wider
eligibility. No player-facing text, ROM name, flag value or model answer is parsed into a button
or duration.

Each offered option is exactly one executor action:

| Option | Input | Nominal frame budget | Known effect |
| --- | --- | --- | --- |
| `wait:30` | none | 30 frames + settle | observation only |
| `tap:b` / direction | one 3-frame tap | 3 frames + settle | primitive only |
| `tap:a` | one 3-frame A tap | 3 frames + settle | primitive only |

There are no unbounded sequences: the model cannot ask for “hold A until”, a multi-step macro, or
a second action in the same decision. The executor's `max_frames`, `max_inputs`, settle budget and
wall-clock limits are unchanged.

## Ownership and permissions

The existing component boundaries stay authoritative:

* **Detector**: still claims unknown; this profile adds no claim and cannot make an unknown scene
  recognized.
* **Builder**: only the `scene.unknown` builder adds the conditional option. It supplies no
  hidden state, no guessed effect, and no effect-based legality exception.
* **Decider**: chooses one id from the frame. Agent escalation is the existing hybrid unknown
  handoff; the controller profile does not start a second actor or bypass System One beyond that
  window.
* **Executor**: remains the only input path. It re-perceives a fresh snapshot and checks usable
  RAM, snapshot age, scene, busy state, fingerprint, option membership, refs and args before any
  press, then verifies the bounded postcondition.
* **Runner**: keeps the single recovery window, counters, escalation and SAFE_PAUSE rules.

Configuration is read at assembly time. `hybrid.controller_recovery` is a boolean; an invalid
value fails configuration loading. The decider carries the permission so a separately assembled
runner cannot silently enable it.

## Identity, freshness, restore and interruption

The decision/scene/snapshot identity is the one already defined by the runtime contract:
`decision_id`, `scene_id`, `snapshot_seq`, `state_fingerprint` and the exact option/ref/args.
The builder's fingerprint includes core, UI, map and battle evidence, so opening a prompt or
changing a menu invalidates a pending A choice. A restore is not a shortcut: a resumed run must
produce a fresh usable snapshot and the normal scene/fingerprint checks; a decision captured
before the restore is stale and is rejected with no input. An interrupted or timed-out action
does not authorize another press; the runner stops or re-observes under its existing rules.

## Progress and terminal behavior

`unknown.observed` verifies only that the executor's bounded primitive ran against healthy RAM
and that the expected frames elapsed. It does **not** verify objective completion, dialogue
meaning, a flag change, an item acquisition or a successful interaction. A verified tap/wait is
therefore not progress and cannot renew the agent window. Only executor-verified durable
progress (`ActionResult.progressed is True`) ends and rearms the window; position-only movement
and monitor signature changes do not.

Unknown-scene recovery shares the no-progress window. After `runner.no_progress_limit`
action-bearing decisions without durable progress, the run reaches SAFE_PAUSE (or the existing
interruption/terminal status). A blocked prerequisite, an illegal or irreversible effect, a
stale/mismatched context, invalid or unsupported ROM state, an unexpected scene, a timeout, and a
restore are all terminal or rejected through the existing fail-closed paths. In particular, a
YES/NO, multichoice, shop, party, bag, PC or storage prompt never receives the new A permission.

## Supported ROM and evidence boundary

The prototype is synthetic and ROM-free. Tests use synthetic snapshots and a synthetic actor, so
they prove routing, eligibility, revalidation and bounded execution; they do not prove a specific
ROM's dialogue behavior, native input timing, audio or frame throughput. The known supported-ROM
set and its profile checks remain the existing admission gate; this profile adds no ROM identity,
no native fallback and no broad production control.

## Evaluation before production

This slice delivers the reviewed design and the synthetic prototype only. The isolated vision +
controller reference mode and the measured comparison below are **not** delivered here: they need
disposable sessions against a known supported ROM and the vision/bridge slices of the same
capability series. Nothing in this document should be read as a measured recovery rate.

Before recommending this for broader production play:

1. Run the isolated vision + controller reference mode in disposable sessions only, with no
   carry-over of state or credentials.
2. Measure, against the semantic-action baseline, the rate of otherwise-unrepresentable ordinary
   A-required screens recovered, extra decisions per screen, extra frames/inputs, SAFE_PAUSE rate,
   and any unexpected irreversible or blocked-prerequisite effects. Report measured values and
   the exact ROM/profile/session scope; do not generalize from synthetic tests.
3. Keep the setting off by default. Broader production control needs a separate reviewed contract
   and an explicit operator opt-in; this slice does not silently loosen fail-closed defaults.

## Explicit non-goals

This design forbids unbounded sequences, a second writer or actor, arbitrary code or RAM writes,
flag edits, savestate shortcuts, hidden-state access, and any bypass of an irreversible action or
blocked prerequisite. It does not infer confirmation legality from a screenshot or model output,
and it does not treat a primitive's frame advance as verified objective completion.
