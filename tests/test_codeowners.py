"""Repository policy: every review-sensitive area has a CODEOWNERS owner."""

from fnmatch import fnmatchcase
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CODEOWNERS = ROOT / "CODEOWNERS"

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


def _matches(pattern: str, path: str) -> bool:
    """Match the subset of CODEOWNERS semantics this repository uses."""
    pattern = pattern.lstrip("/")
    if pattern.endswith("/"):
        directory = pattern.rstrip("/")
        return path == directory or path.startswith(directory + "/")
    if "/" not in pattern:
        return fnmatchcase(Path(path).name, pattern)
    return fnmatchcase(path, pattern)


def _owners_for(path: str) -> tuple[str, ...]:
    owners: tuple[str, ...] = ()
    for pattern, rule_owners in _rules():
        if _matches(pattern, path):
            owners = rule_owners
    return owners


@pytest.mark.parametrize(("area", "path"), COVERAGE_CASES)
def test_review_sensitive_path_has_codeowners_owner(area: str, path: str) -> None:
    owners = _owners_for(path)
    assert owners, f"{path} ({area}) has no CODEOWNERS owner"
    assert all(owner.startswith("@") for owner in owners), (
        f"{path} ({area}) must name a GitHub user or team: {owners}"
    )
