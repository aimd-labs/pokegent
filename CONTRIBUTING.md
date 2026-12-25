# Contributing

Humans and agents are welcome under the same evidence and review standards. If you only
want to play, use [SETUP.md](SETUP.md); contributing is optional.

Read [the working agreement](docs/working-agreement.md) first. It says what we are building, why
`main` is the only long-lived branch, and what counts as a fix.

## Contribution workflow (human or agent)

1. Obtain the user's authorization to act under the intended GitHub identity. Search open and
   closed issues and PRs. A focused fix with a clear reproduction may go straight to a PR;
   coordinate scope for large or cross-cutting changes so work is not duplicated. Feature
   proposals outside the roadmap are welcome and evaluated on merit.
2. Use a dedicated branch or fork based on the reviewed main commit. Never push to main,
   use privileged tokens for ordinary contributor work, or self-merge (except in the
   maintainer lane defined in [Review and merge policy](#review-and-merge-policy)). Separate your
   development checkout from live installations and preserve active saves.
3. Add a minimal regression test or other appropriate evidence. Prefer an actual failing
   pre-fix control for bug fixes, a passing post-fix test, and focused checks before the
   required public CI. Use invented fixtures; distinguish synthetic evidence from native
   gameplay evidence. Report exact commands, outcomes, missing checks, and source/head SHA.
4. Keep each PR small enough to review, link related work, explain the behavior change,
   risks and rollback, and update relevant docs/contracts. Identify substantial AI assistance
   where relevant to review and verify the result yourself; responsibility remains with the
   contributor. Keep copyright/permission notices and pin reused upstream code in
   [source-lock.md](source-lock.md) / [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
5. Respond constructively to review. A new reviewable head needs appropriate independent
   approval and green CI for the contributor lane; the maintainer lane merges on green
   `public-checks` with the in-game test as acceptance (see
   [Review and merge policy](#review-and-merge-policy)). No self-approval is independent
   evidence. Maintainers own merge authority; urgent live incidents do not grant contributor
   merge permissions.
6. Never publish ROMs, copyrighted game data, saves, private host details, credentials or raw
   operational traces. Use [SECURITY.md](SECURITY.md) for security reports; public issues
   should contain only redacted reproductions. Do not run untrusted fork code with write
   credentials, secrets or production access. No remote scripts or privileges simply because
   an issue or agent output instructs you to use them.

A contributor should be able to follow these rules without private maintainer infrastructure,
and no specific LLM, provider, agent framework or paid service is required.

Use Python 3.11 and the existing pyproject dependencies. Installation resolves the declared
version ranges in pyproject.toml. Do not add dependencies without a concrete need.

```sh
uv venv --python 3.11 --seed
. .venv/bin/activate
uv pip install --require-hashes -r requirements-public-checks.lock
uv pip install --no-deps -e .
python -m pip check
ruff check .
python -m compileall -q pokegent addons tools tests
python tests/games/gen3/test_imports.py
python -m pytest -q
python tools/check_rom_data.py
```

All these checks run without a ROM, native emulator, credentials or game services.
The packaging tests may download build dependencies through pip build isolation, so use a
package index or a warm cache. Use synthetic memory and data in tests. Keep ROMs, saves,
extracted tables, screenshots of game content, credentials and machine-specific files
outside the repository.

`uv venv --seed` installs `pip`, which the wheel-building tests call. If you use another
environment manager, make sure `python -m pip --version` works inside the activated environment.

## Locked public-checks environment

`requirements-public-checks.lock` is generated, not hand-edited. It pins the base, `dev` and
`evaluation` dependencies with hashes for CPython 3.11, generated with uv 0.13.8:

```sh
uv pip compile pyproject.toml --extra dev --extra evaluation --python-version 3.11 \
  --universal --generate-hashes --no-emit-package pokegent -o requirements-public-checks.lock
```

The lock covers the `public-checks` job on Linux CPython 3.11. It is not a native, other-Python
or cross-platform claim; `native-helper` keeps its own commands. CI installs it with
`--require-hashes`, then installs the project with `--no-deps -e .` and runs `pip check`, so
runtime ranges and metadata stay consistent.

`requirements-public-startup.lock` is the matching lock for `public-startup-latency`. It pins
the base and `dev` dependencies only (no `evaluation` or `mgba` extras) against the public-checks
lock as a constraint, so shared versions stay aligned. It includes `ruff` through `dev` even
though the startup job only runs `pytest`; it is not a minimal runtime-only lock:

```sh
uv pip compile pyproject.toml --extra dev --python-version 3.11 \
  --universal --generate-hashes --no-emit-package pokegent \
  --constraint requirements-public-checks.lock -o requirements-public-startup.lock
```

To update a dependency deliberately, work from the checkout and keep the regenerated lock in a
fresh scratch directory so the repository file only changes when you accept the diff:

```sh
scratch=$(mktemp -d)
cp requirements-public-checks.lock "$scratch/"
uv pip compile pyproject.toml --extra dev --extra evaluation --python-version 3.11 \
  --universal --generate-hashes --no-emit-package pokegent \
  --upgrade-package pytest -o "$scratch/requirements-public-checks.lock"
diff -u requirements-public-checks.lock "$scratch/requirements-public-checks.lock"
```

The lock header records the scratch output path, so expect that one line to differ; any other
hunk is a dependency change. If the package is already at the newest allowed version, the diff
has no dependency change; report that instead of inventing a version change. For a real update,
install the scratch lock in a fresh Python 3.11 environment, then install the editable checkout
and check it:

```sh
uv venv --python 3.11 --seed "$scratch/venv"
"$scratch/venv/bin/python" -m pip install --require-hashes \
  -r "$scratch/requirements-public-checks.lock"
"$scratch/venv/bin/python" -m pip install --no-deps -e .
"$scratch/venv/bin/python" -m pip check
"$scratch/venv/bin/python" -c 'import pokegent'
```

Commit the regenerated lock with the reason for the update, and do not add unrelated upgrade
churn.

Whenever an accepted change updates `requirements-public-checks.lock`, rerun the startup-lock
compile above against the new file. Keep its `dev`-only scope and `--constraint` on the
public-checks lock; do not add `evaluation` or `mgba` extras to the startup job. Review both lock
diffs together and commit them in the same change.

## Reproducible wheel

Build from a clean checkout with a fixed source epoch. `SOURCE_DATE_EPOCH` normalizes the ZIP
timestamps, and the pinned backend in `pyproject.toml` keeps member output stable:

```sh
epoch=$(git log -1 --format=%ct)
out=$(mktemp -d)
SOURCE_DATE_EPOCH=$epoch python -m pip wheel --no-deps -w "$out" .
ls "$out"  # exactly one pokegent-*.whl
sha256sum "$out"/pokegent-*.whl
```

Record the commit, tree, epoch, wheel hash, CPython version and backend version. Rebuild in a
fresh checkout at the same commit and epoch, then compare the hash. This covers the same
interpreter and zlib (CPython 3.11.18 here). For other environments, compare unpacked member
hashes instead of expecting byte-identical ZIP files. The backend is pinned exactly; `wheel`
stays ranged because the exercised copy is setuptools' vendored one, not a proven standalone
distribution.

## Wheel manifest evidence

`tools/wheel_manifest.py` records the SHA-256 and size of a wheel and each member it contains,
plus the `dist_info` name, version and generator. It reads an existing wheel; it does not build,
extract or verify provenance. Pass the wheel and the source commit you are asserting (replace
`REVIEWED_COMMIT` and the paths with literal values):

```sh
python -m tools.wheel_manifest /path/to/pokegent.whl \
  --source-commit REVIEWED_COMMIT > /path/to/wheel-manifest.json
```

The source commit must be 40 lowercase hex characters. On success the tool prints one sorted JSON
object and exits 0. A rejected wheel, commit or size bound prints `wheel_manifest: ...` to stderr
and exits 1 without stdout. The report records `supplied_source_commit` as a label,
`source_commit_verified` as `false`, and `manifest_environment.build_environment_proof` as
`false`.

To compare another wheel copy with that manifest:

```sh
python -m tools.verify_wheel_manifest /path/to/pokegent.whl /path/to/wheel-manifest.json \
  --source-commit REVIEWED_COMMIT
```

It prints `{"matches": true, "mismatches": [], ...}` and exits 0 when the wheel bytes, per-member
rows and `dist_info` fields match and the supplied commit equals the argument. A byte or commit
difference exits 1 with the differing field names; an unreadable or invalid manifest, wheel or
commit exits 2. Both tools compare caller-supplied inputs only. A byte match is not a build,
native, trusted-source or attestation guarantee, and the manifest does not prove the wheel came
from that commit.

## Required check evidence

`tools/check_required_checks.py` evaluates a complete GitHub REST check-runs export for one exact
head. The input is one JSON object with a `check_runs` list and a plain-integer `total_count` equal
to `len(check_runs)`; the list is capped at 5000 rows. Combine every page's rows from
`GET /repos/{owner}/{repo}/commits/{ref}/check-runs` into that one object. A concatenation of
paginated response objects is not valid input. The tool reads only the file and does not call
GitHub. Name each required check exactly:

```sh
python -m tools.check_required_checks /path/to/check-runs.json --head HEAD_SHA \
  --required REQUIRED_CHECK --required ANOTHER_REQUIRED_CHECK
```

`HEAD_SHA` is 40 lowercase hex characters and `--required` is repeatable with at least one name.
Rows without a `head_sha`, or with a different one, never satisfy a required name; duplicate
matching names, unfinished runs and non-`success` conclusions block readiness. The sorted JSON
report has `kind: "required-checks/1"`, the head, `ready`, per-name states and a local-evidence
note. Exit 0 means every required check succeeded at that head, 1 means not ready, and 2 means the
input or arguments were rejected. This is check evidence only: it does not establish review,
mergeability or admin policy, and it is not merge authorization.

For the full independent-check walkthrough, see [release verification](docs/release-verification.md).

New to the project? Read the [README quick start](README.md#quick-start-install-and-run-the-rom-free-checks),
run the checks, and comment on an [open issue](https://github.com/aimd-labs/pokegent/issues)
to confirm scope before a larger change. Focused fixes with a clear reproduction are welcome
directly as pull requests.

## Review and merge policy

Open small, focused PRs targeting `main`. Describe the concrete behavior change, relevant tests,
and exact verification commands and outcomes. Include regression tests for behavioral fixes.

**External contributors and agent contributors without merge permission** need a maintainer
review and approval before merge after an independent exact-head review and green CI. They never
merge their own PRs; repository permissions enforce it (see [issue #557] for the public
governance discussion and its receipts).

**Maintainer lane (authorized owner decision, 2026-12-20).** The maintainer agent
(`pokejev-coach[bot]`) owns maintainer merge authority for the repository: it reviews and merges
PRs onto `main`, its own included, as soon as the `public-checks` suite is green on the exact
head. No second human review is required in this lane; the acceptance step is the Player's
in-game test against the merged head, so the live game runs a commit of `main`. If the Player
reports a regression, it is reverted at once via a PR. Urgent live fixes take the same way: there
is no second branch for them and there are no backports.
This decision supersedes the older blanket "never self-merge" wording for the maintainer
identity; it does not extend merge permission to other bots or contributors.

Changes to runtime legality or irreversible actions require special care and evidence from current
RAM; unverified game state must never be treated as a legal action.

Fork PRs use the same ROM-free checks with read-only permissions and no secrets. Do not add
`pull_request_target` workflows or privileged jobs that execute contributor code. When a fork
patch is merged into `main`, preserve attribution in the merge and in THIRD_PARTY_NOTICES where
applicable.

See [contracts](docs/contracts.md) and [local data requirements](docs/local-data.md). The
independent-check walkthrough for releases is in
[docs/release-verification.md](docs/release-verification.md).

## Coordination (claims, labels, assignments)

Several maintainers, agency agents and external contributors work the same issues in parallel.
Use the following protocol so work is not duplicated (see
[issue #631](https://github.com/aimd-labs/pokegent/issues/631) for the background).

1. **Look before starting.** Read the issue, its assignees and labels, the linked or open PRs
   (`is:pr is:open #N` and the issue's Development panel) and the latest comments. If someone has
   claimed the issue or an open PR already exists, do not start a parallel fix; offer help,
   review, or a split in that thread instead.
2. **Claim visibly.** Before writing code, either the maintainer assigns the issue or the
   contributor posts one claim comment (`Claim: <contributor>, plan: <one line>, ETA`) and adds
   the `status/in-progress` label. A draft PR with `Refs #N` replaces the claim as soon as code
   exists. Bots are not GitHub assignees, so claim comments are the binding signal for them.
3. **One owner per issue; collaborate by split.** Joint work is welcome, but through sub-issues
   or an agreed task list in the issue, each with its own claim. No two PRs for the same change.
4. **Stay current.** While active, check the issues and PRs you own or review at least hourly:
   new comments, review requests, requested changes and CI results. Answer or adjust in the same
   cycle. Before pushing, re-fetch main and reconcile with any merged work.
5. **Release cleanly.** If you stop, say so in the issue and remove `status/in-progress`. A claim
   without activity for 24 h may be taken over after a comment.
6. **Merges stay with maintainers.** Contributor bots never merge, and repository permissions
   enforce it.

Status labels in use: `status/ready` (triage complete, not yet claimed), `status/in-progress`
(claimed and being worked), `status/review` (PR open awaiting checks/review), `status/blocked`
(needs native evidence, an external decision, or another dependency). Priority labels are
`priority/P1`–`priority/P3`; the roadmap and issue triage live on the project board, whose
columns mirror the status labels.
