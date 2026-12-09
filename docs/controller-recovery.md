# Bounded controller recovery for unknown scenes

Design only. Part of #621. The running hybrid path offers observation, B and single direction
taps for unknown scenes under the existing bounded escalation from #133. A and START remain
outside the unknown executor's vocabulary.

## What FireRed can establish

The reader's `text.waiting_for_button` summarizes active printers across all windows. A live
printer in window 0 plus the verified field message task at its printer-running phase gives
specific evidence about a message. The FireRed task advances window 0's printer in that phase.
The ordinary field printer waits consume an A or B edge when auto-scroll is off.
See the pinned [field message task](https://github.com/pret/pokefirered/blob/037335f4c725d7c9aecdac87066f2002b4bd7e14/src/field_message_box.c#L19-L48)
and [text waits](https://github.com/pret/pokefirered/blob/037335f4c725d7c9aecdac87066f2002b4bd7e14/src/text.c#L521-L555).

The existing dialog owner recognizes that ordinary window-0 case as `dialog.advance`. The
ROM-free control exercises that typed option through the Runner and Executor and observes
`dialog.end` after the synthetic printer finishes. It establishes a baseline for comparison.
An otherwise-unrepresentable A-only case with sufficient ownership evidence remains unproven.

## Candidate permission for an isolated experiment

An unclassified snapshot would need positive, profile-specific evidence for all of the following
before an experimental executor could authorize a confirm.

- A verified field callback, known non-battle state and valid main, task, text, script, menu
  and field reads. Field evidence must exclude fade, warp and forced movement.
- Exactly one active printer, waiting in a live window 0. Corroborate that it is the ordinary
  message printer with its verified driving task and phase or an equivalently specific,
  source-backed title contract. Generic bytecode or native script activity is insufficient.
- Evidence that the printer owns the input exclusively. Account for other active tasks, the
  script phase, field input itself, other callbacks and modal UI. An unlocked field flag alone
  gives no such assurance. Withhold A when an unresolved task or an absent or unreadable menu
  block leaves a competing owner possible. A profile can establish exclusion independently
  of an optional symbol if the known callback and task evidence proves it.
- The same snapshot must rule out a competing prompt or selection, including YES/NO,
  multichoice, list, START, party, bag, PC, shop, storage and quest-log playback. Blocked
  prerequisites and irreversible effects stay subject to their existing typed legality and
  objective authorization.

| Interaction | Existing typed path | Unknown-scene path today |
| --- | --- | --- |
| Wait for text or animation | Dialog wait or recovery wait | `wait:30` |
| Advance or finish a message | Dialog advance or close | A withheld |
| Back out or decline | Typed cancel or decline | One B tap when allowed |
| Move the cursor or take a step | Typed cursor or field movement | One direction tap when allowed |
| Answer a prompt, select an item or act in battle | Owning family's typed choices | No confirm |

## Execution and evaluation

Reuse the single actor, executor and Runner. A future option would authorize one 3-frame tap.
Re-perceive usable RAM at execution and revalidate the scene, decision identity, fingerprint,
and offered option and arguments. Reject a changed callback, scene, owner or restored decision
before pressing. Limit the experiment to an admitted FireRed profile whose source evidence has
been reviewed. Keep the existing input, settle-frame and wall-clock budgets and the bounded
recovery window. Invalid RAM, unsupported profiles, timeouts and interruption must fail closed
through the current executor and Runner paths. Frame advancement verifies the primitive only.
Rearm the window only on executor-verified durable progress.

The experiment uses typed single-step input and observation. It excludes macro sequences,
additional writers, arbitrary code execution, RAM or flag writes and savestate shortcuts.

Coordinate with the executor and actor owners before changing input authorization. Run the
isolated vision plus controller reference only in opt-in disposable sessions. It depends on
decision-bound capture and advisory diagnosis. Pixels can suggest what to inspect and RAM still
determines legality. [#619](https://github.com/aimd-labs/pokegent/issues/619),
[#620](https://github.com/aimd-labs/pokegent/issues/620)

Compare against the typed-action baseline under the paired evaluation protocol. Measure
recovery of previously blocked ordinary interactions, verified outcomes, extra decisions,
frames and inputs, SAFE_PAUSE frequency, and any blocked or irreversible effect. Record the
exact ROM profile and session scope. [#623](https://github.com/aimd-labs/pokegent/issues/623)

Keep #621 open for the isolated mode and comparative evidence. Any production permission needs
a separate reviewed contract. This slice has no native-game results or deployment.
