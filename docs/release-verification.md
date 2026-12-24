# Release verification

These steps let a reader check a release without trusting the maintainers.
Each section checks one claim and fails closed; keep its output with the release so
another person can repeat the same command at the same source commit.
## 1. Regenerate and diff the public-checks lock
`requirements-public-checks.lock` is generated with uv and records its own command
in the header. Regenerate it in a scratch directory so the repository file changes
only when you accept the diff:

```sh
scratch=$(mktemp -d)
cp requirements-public-checks.lock "$scratch/"
uv pip compile pyproject.toml --extra dev --extra evaluation --python-version 3.11 --universal --generate-hashes --no-emit-package pokegent -o "$scratch/requirements-public-checks.lock"
diff -u requirements-public-checks.lock "$scratch/requirements-public-checks.lock"
```

Only the header line differs (it records the scratch output path); any other hunk is a real dependency change, and a lock that matches elsewhere shows the committed pins still reproduce.
The diff is pin-set evidence; package security stays outside its scope.
## 2. Verify the wheel manifest
`tools/wheel_manifest.py` records SHA-256 and size for a wheel and each member plus
the `dist_info` fields; use it to build a reference, then check a wheel copy:

```sh
python -m tools.wheel_manifest /path/to/pokegent.whl --source-commit REVIEWED_COMMIT > /path/to/wheel-manifest.json
python -m tools.verify_wheel_manifest /path/to/pokegent.whl /path/to/wheel-manifest.json --source-commit REVIEWED_COMMIT
```
It prints `{"matches": true, ...}` and exits 0 when wheel bytes, members,
`dist_info` fields and source commit match (exit 1 on a difference, exit 2 on an
unreadable or invalid wheel, manifest or commit). Byte-for-byte ZIP equality holds
only for one interpreter and zlib; compare member hashes in other environments.
This proves the copy has the recorded bytes; `source_commit_verified` stays false,
so it is not build, provenance or attestation evidence.
## 3. Check required checks at one head
`tools/check_required_checks.py` reads a complete check-runs export for one exact
head: combine every endpoint page into one object with a `check_runs` list and a
`total_count` equal to its length, then run it with the head and each name:

```sh
python -m tools.check_required_checks /path/to/check-runs.json --head HEAD_SHA --required CI_NAME --required SECOND_CI_NAME
```

The tool reads only the file and never calls GitHub. It reports `ready: true` and
exits 0 when each required name has one completed run at `HEAD_SHA` with a
`success` conclusion; anything else is not ready (exit 1); malformed input or
arguments exit 2. It is check evidence for one head, not review, mergeability or
admin policy, and it is not merge authorization.
## 4. Recompute and reference-check compatibility evidence
`tools/capability_baseline.py` derives the failure baseline and capability summary
from the two tracked documents. Add `--check-references` to verify that every
cited source and test path exists in a clean exported copy of the tracked HEAD tree
(`git archive --format=tar HEAD`, extracted without following symlinks) and that a
named `file.py::test_name` is an actual `def`/`async def` in that exported file,
checked with the Python AST rather than a text pattern. Untracked local files,
references that resolve outside the export, symlinked references and test names that
only appear inside a string all fail closed:

```sh
python tools/capability_baseline.py docs/capabilities/failure-scenarios.yaml \
  --capabilities docs/capabilities/compatibility.yaml --check-references
python tools/capability_baseline.py docs/capabilities/failure-scenarios.yaml \
  --capabilities docs/capabilities/compatibility.yaml --format markdown
```

The JSON output is deterministic and includes `reference_checks` counts. A
missing path, an unreadable test file, an undefined test name, an unknown evidence
definition, a reference root that is not a git repository or a malformed document
exits 1; without `--check-references` the tool does not read any other path.
Path presence is not content review, native
verification or proof that a test passes, and a definition check proves a named
function exists in the exported file, not that its body is a meaningful test.
`native_verified` remains independent of implementation status, so a supported
capability is not thereby a native one.
## 5. Check build provenance attestations
A wheel manifest proves recorded bytes, not who built them. If a release publishes a
GitHub artifact attestation for the wheel, verify the signature and signer
independently, then compare the attested source digest with the reviewed commit:

```sh
gh attestation verify /path/to/pokegent.whl --repo aimd-labs/pokegent
```

Treat a missing attestation, an unresolved signer or a different source digest as
not provenance-verified. No checked-in tool can create or substitute for that
signature, and a byte-verified wheel without an attestation is only byte-verified.
## 6. Use OpenSSF Scorecard as an ongoing reference
OpenSSF Scorecard is a periodic public posture check, not release evidence. Its
results are available from the public viewer:

<https://securityscorecards.dev/viewer/?uri=github.com/aimd-labs/pokegent>

Use it to compare project-level practices over time and to follow up on specific
findings. The score is time-varying, can change without a release, and does not
verify wheel bytes, dependency pins, compatibility claims or any artifact above.
