## Behavior change

Describe the problem, the resulting behavior, and any limitations.

- Which general rule was wrong?
- Reproduced on which `main` commit?
- What does this change make unnecessary?
- Is `tests/test_open_play_rules.py` green and unchanged? Only Falk takes a promise out.
- Does it refuse a goal or hide a choice? Then it is not a fix
  ([working agreement](https://github.com/aimd-labs/pokegent/blob/main/docs/working-agreement.md)).

## Verification

List exact commands and results. Include focused regression tests for behavior changes.
Do not include ROMs, extracted game data, credentials or private run artifacts.

## Review

See the [merge policy](https://github.com/aimd-labs/pokegent/blob/main/CONTRIBUTING.md#review-and-merge-policy). Contributors never merge; Coach and the maintainers do.
