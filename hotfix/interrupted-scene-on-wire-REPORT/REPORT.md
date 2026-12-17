# hotfix/interrupted-scene-on-wire — an interrupted action never said which scene broke it

Live forensics on `live-0753` (`public-live/runs/live-0753/events.jsonl`): 56
`action.interrupted` events, **0** of them carrying a non-null `interrupted_scene`. The
`reason` string says it ("interrupted by 'battle.message'"), and the recovery record that
goes into `_recent_failed` / `_warp_blocks` keeps the token, so the agent's own bookkeeping
was fine — but every emitted event used the shared `base` details dict, which had no such
key. Reading a run back could not distinguish a battle hand-off from a menu swap or a scene
change, and no post-hoc analysis of the #653 interrupt could tell which scene interrupted a
warp approach (all 56 read `None`).

## RED

`tests/test_interrupted_scene_on_wire.py` (drives the real `Runner` through the
`test_field_repeated_failure` synthetic field fixture, then records a real
`ActionStatus.INTERRUPTED` result):

```
FAILED tests/test_interrupted_scene_on_wire.py::test_interrupted_scene_reaches_the_wire
FAILED tests/test_interrupted_scene_on_wire.py::test_other_outcomes_still_carry_the_key
E       AssertionError: assert 'interrupted_scene' in {'option_id': 'strength:1', 'status':
        'interrupted', 'error_code': 'E_WAIT_TIMEOUT_FRAMES', 'reason': 'wait timed out'...
2 failed in 1.79s
```

The second failure is the additive contract: an interruption that is *not* a scene break
must still expose the key, valued `None`, so a reader never has to feature-detect it.

## Fix

One line in `pokegent/loop.py` `_record_result`: `base["interrupted_scene"] =
result.interrupted_scene`. Every action event (`action.verified`, `option.rejected`,
`action.interrupted`, `action.failed`) shares this dict, so all four carry the key now and
none of them gains a new code path. No gate, budget or retry decision reads `details`, so
behaviour is unchanged.

## GREEN

```
pytest -q tests/test_interrupted_scene_on_wire.py            -> 2 passed
pytest -q tests/test_action_outcomes.py tests/test_field_repeated_failure.py \
      tests/test_repeat_without_progress.py \
      tests/test_interrupted_scene_on_wire.py                -> see report footer
ruff check pokegent/loop.py tests/test_interrupted_scene_on_wire.py -> All checks passed!
```

## Not claimed

This does not fix #653. It makes the next occurrence diagnosable: once it is live, an
interrupted warp approach will name the interrupting scene in `events.jsonl` instead of
`null`, which is the evidence the retry gate needs.
