"""Repository policy: review-sensitive paths name a verified write-capable owner."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CODEOWNERS = ROOT / "CODEOWNERS"

# The repository maintainer with write access (public merge history). CODEOWNERS
# entries must be GitHub users or teams with write access; contributor and agency
# bot handles are not eligible, even though they may be collaborators.
VERIFIED_OWNER = "@artguerilla"

# Representative paths for each area named by issue #140. Keep these synthetic
# repository paths only; the test never reads game data or starts an emulator.
COVERAGE_CASES = [
    ("CI", ".github/workflows/ci.yml"),
    ("CI", ".github/PULL_REQUEST_TEMPLATE.md"),
    ("runtime", "pokegent/app.py"),
    ("runtime", "pokegent/loop.py"),
    ("runtime", "pokegent/emulator.py"),
    ("runtime", "pokegent/recovery.py"),
    ("runtime", "pokegent/sdk_events.py"),
    ("providers", "pokegent/options/registry.py"),
    ("providers", "addons/system_one/provider.py"),
    ("providers", "addons/system_one/hybrid.py"),
    ("providers", "addons/system_one/http_provider.py"),
    ("memory readers", "pokegent/memory/reader.py"),
    ("memory readers", "pokegent/games/gen3/firered/reader/adapter.py"),
]


def _rules() -> list[tuple[str, tuple[str, ...]]]:
    rules = []
    for raw in CODEOWNERS.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        pattern, *owners = line.split()
        rules.append((pattern, tuple(owners)))
    return rules


def _glob_regex(pattern: str) -> str:
    """Translate the CODEOWNERS/gitignore glob subset used here."""
    translated = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            translated.append("(?:.*/)?")
            index += 3
        elif pattern[index] == "*":
            translated.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            translated.append("[^/]")
            index += 1
        else:
            translated.append(re.escape(pattern[index]))
            index += 1
    return "".join(translated)


def _matches(pattern: str, path: str) -> bool:
    """Match CODEOWNERS paths: rooted patterns, directory suffix and gitignore globs."""
    anchored = pattern.startswith("/")
    directory = pattern.endswith("/")
    body = pattern.strip("/")
    if not body:
        return False
    regex = _glob_regex(body)
    if directory:
        regex += "(?:/.*)?"
    if not anchored and "/" not in body:
        regex = "(?:.*/)?" + regex
    return re.fullmatch(regex, path) is not None


def _owners_for(
    path: str, rules: list[tuple[str, tuple[str, ...]]] | None = None
) -> tuple[str, ...]:
    owners: tuple[str, ...] = ()
    for pattern, rule_owners in rules if rules is not None else _rules():
        if _matches(pattern, path):
            owners = rule_owners
    return owners


@pytest.mark.parametrize(("area", "path"), COVERAGE_CASES)
def test_review_sensitive_path_has_codeowners_owner(area: str, path: str) -> None:
    owners = _owners_for(path)
    assert owners, f"{path} ({area}) has no CODEOWNERS owner"
    assert owners == (VERIFIED_OWNER,), (
        f"{path} ({area}) must name the verified owner {VERIFIED_OWNER}: {owners}"
    )


@pytest.mark.parametrize(("pattern", "owners"), _rules())
def test_codeowners_rule_names_verified_write_capable_owner(
    pattern: str, owners: tuple[str, ...]
) -> None:
    assert owners == (VERIFIED_OWNER,), (
        f"{pattern} names an unverified or non-write-capable owner: {owners}"
    )


@pytest.mark.parametrize("pattern", [pattern for pattern, _ in _rules()])
def test_codeowners_rule_names_exact_known_path(pattern: str) -> None:
    assert not set(pattern) & set("*?[]!"), (
        f"{pattern} introduces glob/negation semantics; use an exact known path"
    )
    target = pattern.strip("/")
    assert (ROOT / target).exists(), f"{pattern} does not name an existing repository path"
    assert _owners_for(target) == (VERIFIED_OWNER,)


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("/docs/", "docs/readme.md", True),
        ("/docs/", "nested/docs/readme.md", False),
        ("docs/", "nested/docs/readme.md", True),
        ("docs/*", "docs/readme.md", True),
        ("docs/*", "docs/nested/readme.md", False),
        ("*.py", "pokegent/app.py", True),
        ("*.py", "pokegent/app.pyc", False),
        ("pokegent/app.py", "pokegent/app.py", True),
        ("pokegent/app.py", "nested/pokegent/app.py", False),
        ("/CODEOWNERS", "CODEOWNERS", True),
    ],
)
def test_codeowners_pattern_semantics(pattern: str, path: str, expected: bool) -> None:
    assert _matches(pattern, path) is expected


def test_codeowners_last_matching_rule_wins() -> None:
    rules = [("*", ("@broad",)), ("*.py", ("@specific",))]
    assert _owners_for("pokegent/app.py", rules) == ("@specific",)
    assert _owners_for("README.md", rules) == ("@broad",)


def test_codeowners_file_is_routed_by_the_real_rules() -> None:
    """Positive control: the actual rule set owns changes to CODEOWNERS itself."""
    assert _owners_for("CODEOWNERS") == (VERIFIED_OWNER,)


def test_codeowners_file_owner_comes_from_its_own_rule() -> None:
    """Negative control: drop that rule and the positive control above breaks."""
    rules = _rules()
    without = [
        (pattern, owners)
        for pattern, owners in rules
        if not _matches(pattern, "CODEOWNERS")
    ]
    assert len(without) == len(rules) - 1, "CODEOWNERS must be routed by exactly one rule"
    assert _owners_for("CODEOWNERS", without) == ()
