# hotfix: `/frame?when=steady` — stop handing a poll a mid-warp frame

## Symptom (Player report, live-0753)

Warp Six Island Harbor → Six Island left the plugin's poll loop holding `wait` 10/15/20/20/20
with `field.free` never arriving (external-674/682/699/700); the turn was ended by the poll
budget, not by the game.

The engine was not stuck: `/frame?wait=N` returns the **first** frame it has, whatever scene it
carries, and a warp is served as `field.map_transition` (busy, controls withheld by design) for
~1-2 s. Each poll therefore came back instantly with an unusable frame and burned the budget.
The warp itself completed: `warp:3:18:0` verified at seq 8899, `warp:37:2:0` at seq 8905.

## Fix

Opt-in `?when=steady`, additive in the same shape as `?detail=compact`:

* `when=any` (default) — unchanged: newest frame, whatever scene.
* `when=steady` — keeps the poll open while the served scene is one the reader reports for
  "not our turn": `field.map_transition`, `field.scripted_movement`, `field.trainer_vision`,
  `field.moving`, `field.turning`. On timeout it returns the same empty-poller body a timeout
  already returns (no `frame_id`), so a consumer distinguishes "not yet" from a frame.
* anything else → 400 `when must be 'any' or 'steady'`.

No gate, budget or retry decision reads the new field; the default reply is byte-identical.

## Verification

`tests/test_frame_when_steady.py` (synthetic frames, nothing here is native evidence):

* a `field.free` frame is served unchanged under `when=steady`;
* a `field.map_transition` frame is served to the default caller but **held** from `when=steady`,
  which returns the empty-poller body;
* a pending `when=steady` poll wakes the moment a settled frame is offered, and returns it;
* `?when=bogus` → 400; `?wait=0` → still the transition frame.

`tests/test_frame_detail_compact.py` + `tests/test_served_diagnostics.py` still pass (19 together
with the new file); `ruff check` clean.

## For the Player

Adopt `?when=steady` in the frame poll and the 5-poll budget stops mattering: the poll holds
across the load instead of counting loads as failed attempts.
