# Hotfix guide

For a short-lived coding agent fixing a live blocker with no prior knowledge of the repo. The aim is the
shortest path from a symptom in a run log to the rule that is wrong, a failing synthetic test and a small
diff. Read [the working agreement](working-agreement.md) and [CONTEXT.md](../CONTEXT.md) first.

Check these before you touch code:

- **Does it happen on current `main` in open play?** If not, stop and report that with the commit.
- **Can the agent go on with the buttons (`key:*`) or another choice?** Then it is not a blocker. Report the
  missing option instead of patching it in a hurry.
- **Is this the second fix in the same family?** Then the rule is wrong. Stop and report the rule.

The fix makes something readable or possible. It never refuses a goal or hides a choice, and it never skips
the RAM check of an action.

## Where things live

Scene classification, from the callback name in RAM to a scene id:

- `pokegent/actions/field/evidence.py` classifies the overworld and its transitions from `callback2`, script and fade state.
- `pokegent/actions/menu/system_flow/foreign.py` holds `FOREIGN_MENUS` and `classify`, which map menu callbacks to scenes. `symbols.py` names the callbacks and tasks that family needs, `evidence_endgame.py` covers credits, hall of fame and the postgame, and `builder.py` turns a claimed scene into options.
- `pokegent/state/scenes.py` has `DetectorRegistry`. If no detector claims a snapshot the result is `scene.unknown` with evidence `{"reason": "no_detector_matched"}`.

ROM profiles and symbols: `pokegent/references/rom_profiles.yaml` (profile `firered-us-rev0`, its `symbols:` table
maps addresses to function names) and `pokegent/games/gen3/firered/reader/ui_symbols.py` (RAM offsets and the
roles of callbacks). A callback with no symbol name arrives as `name=None, verified=False` and no detector will claim it.

Decisions: `pokegent/options/models.py` defines the options and frames the decider sees, and
`pokegent/actions/field/builder.py` builds the field options. Runner loop: `pokegent/loop.py` (the
`_diagnostics` method writes the unknown-scene event) and `pokegent/recovery.py`. Executor:
`pokegent/actions/_exec/executor.py`. Supervisor: `pokegent/supervisor.py` and
[docs/live-supervisor.md](live-supervisor.md).

## Reproduce from a run

A live run writes `runs/<id>/events.jsonl` (rotated segments are `events-NNNNNN.jsonl`), `summary.json`
(`stop_reason`, `last_scene`, `unknown_scenes`, `escalations`) and `exit.json` under the data directory that
holds `current.state`, the text file with the absolute path of the savestate in use. Never copy those files
into the repo. Event type names are in `pokegent/events.py`. The ones that matter:

- `scene.unknown`: `details.ui.callback` is the unclaimed callback, `details.evidence.reason` says why, `details.map` is `[map_group, map_num]`, `details.claims` lists detectors that nearly matched and `details.streak` counts repeats.
- `action.verified` and `action.failed`: the last action before the stall, with `details.option_id`.
- `runtime.blocked`, `runtime.paused` and `escalation.requested`: the runner gave up on the scene.

```sh
RUN=/path/to/runs/<id>
jq -c 'select(.type=="scene.unknown") | {n:.details.streak, cb:.details.ui.callback, why:.details.evidence.reason, map:.details.map}' $RUN/events.jsonl | tail -3
jq -r 'select(.type=="scene.unknown") | .details.ui.callback' $RUN/events.jsonl | sort | uniq -c | sort -rn
jq -c 'select(.type|test("^(action\\.(verified|failed)|runtime\\.(blocked|paused)|escalation)")) | {t:.type,s:.scene_id,o:(.details.option_id // .outcome)}' $RUN/events.jsonl | tail -15
```

`jq '.stop_reason, .last_scene, .unknown_scenes' $RUN/summary.json` gives the one-line verdict. If the callback
shows as a raw hex address, the profile lacks a symbol for it (see the stop rule below).

## Environment and commands

The repo does not document a host-specific venv path. CONTRIBUTING.md creates `.venv` in the checkout
(`uv venv --python 3.11 --seed`, then the hashed lock install and `uv pip install --no-deps -e .`). If your
checkout has `.venv`, use `.venv/bin/python`; otherwise use whichever interpreter already imports `pokegent`
from this worktree (`python -c 'import pokegent; print(pokegent.__file__)'` must print a path inside it).

Run only the test files you touched, then ruff on the files you changed. Do not run the whole suite.

```sh
python -m pytest -q tests/test_<yours>.py
python -m ruff check pokegent/<file>.py tests/test_<yours>.py
```

Line length is 100. Some tests read private data and skip when it is missing: set `POKEGENT_LOCAL_DATA_DIR`
and `FIRERED_ROM_PATH` (see [local-data.md](local-data.md)) only if you must run one, and expect skips otherwise.
A hotfix test must not need either.

## RED test template

Synthetic, no ROM. It follows `tests/test_field_bag_detector.py`: build a `UiEvidence` and a `StateSnapshot`,
ask the real registries to classify it. Put the callback name from `details.ui.callback` in the call. This
skeleton passes for `CB2_Overworld` (`field.free`); with an unclaimed name it fails with `scene.unknown`,
which is the RED you want. Replace the expected scene with the one the fix should produce.

```python
from pokegent.actions import Registries, register_all
from pokegent.games.gen3.firered.reader.schemas import (
    FlagSet, Health, Player, StateSnapshot, VarTable)
from pokegent.games.gen3.firered.reader.ui_schemas import (
    FieldEvidence, FnRef, MainEvidence, MenuEvidence, ScriptEvidence, TaskEvidence,
    TextEvidence, UiEvidence)


def snapshot_with_callback(name):
    cb = FnRef(ptr=0x08100001, name=name, verified=True, thumb_rom=True)
    ui = UiEvidence(
        valid=True, callback_id=name,
        main=MainEvidence(valid=True, confidence=1.0, callback2=cb, in_battle=False),
        tasks=TaskEvidence(valid=True, confidence=1.0, active=(), signatures=(), count=0),
        text=TextEvidence(valid=True, confidence=1.0),
        script=ScriptEvidence(valid=True, confidence=1.0, running=False),
        menu=MenuEvidence(valid=True, confidence=1.0),
        field=FieldEvidence(valid=True, confidence=1.0, fade_active=False),
        confidence={"main": 1.0, "tasks": 1.0, "menu": 1.0, "field": 1.0})
    return StateSnapshot.create(
        rom_profile="firered-us-rev0", snapshot_seq=1, health=Health(valid=True),
        player=Player(name="Test", gender="male", tid=0, sid=0, map_group=0, map_num=0,
                      map_layout_id=0, x=0, y=0, money=0, coins=0),
        flags=FlagSet(), vars=VarTable(), ui=ui)


def test_live_callback_is_claimed_not_unknown():
    regs = Registries.new()
    register_all(regs)
    scene = regs.detectors.detect(snapshot_with_callback("CB2_FromTheLog"))
    assert scene.scene_id == "field.free"  # the scene the fix should claim
```

If the symptom is about options or execution rather than classification, model the test on
`tests/test_credits_reset.py`: a fake source, `Perceiver`, `Executor` and `Runner` with `MemoryEventLog`,
asserting on `events.of_type(EventType.RUNTIME_BLOCKED)` and the action counters.

## Deliverable

A diff and the exact pytest output twice: RED on the unmodified code, green after the fix. Paste both into the
PR. Name the branch `fix/<issue>-<slug>` and cut it from current `main`; the PR goes to `main`. After the merge
the live game moves to that commit. Never restart the live process yourself, and follow [live-ops.md](live-ops.md). Open the PR as `aimd-freelancer` with the RED test
included. Never push to main and never merge; maintainers merge after review (CONTRIBUTING.md).

## Coach brief template

Hand the child one of these. Fill every field; the child has no other context.

```text
Reproduced on main: <commit, and what happened there in open play>
Symptom: <one line, e.g. runner stuck on scene.unknown for N steps at map [g, n]>
Evidence: <absolute path to events.jsonl and summary.json; the jq line that shows it>
Hypothesis: <which general rule is wrong, not which place needs an exception>
Files: <2-4 paths from docs/hotfix-guide.md that apply>
Box: 15 minutes, 80 iterations. Report at minute 12 even if unfinished.
Role: diagnosis child | implement child
```

Split the work. The diagnosis child is read-only: it reads the events and the listed files and writes a
DIAG file (symptom, callback, where it falls through, proposed one-line change, open questions) outside the
repo. The implement child receives that file, writes the RED test first, shows it failing, then makes the
smallest change and shows it green.

Stop rule: if the fix needs reverse-engineering the ROM beyond the symbols already in `rom_profiles.yaml`
(an unnamed callback, a task layout you would have to infer from disassembly), stop and report the open
question with the callback address and the evidence line. Do not explore. Open-ended ROM reading has cost a
child more than 20 minutes without a patch. A question handed back at minute 5 is a better result than a
guess at minute 15. Names for most callbacks are in the pret pokefirered symbol map the profile cites; look
the address up there before anything else.
