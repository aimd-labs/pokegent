"""One immutable snapshot of the decoder profile input.

``references/rom_profiles.yaml`` is decoder *input*: addresses, table sizes and struct layouts.
Every consumer in this package - ROM identification, the cache manifest, and the extractors that
build the cache - must agree on one reading of it. Reading it three times (once to identify, once
to build, once to label the manifest) is not the same thing as agreeing: an edit between two reads
is invisible to each of them in turn and shows up only as a cache that claims to describe bytes it
was never built from.

``load_profile_input`` therefore reads the document once, parses *those* bytes, re-reads to confirm
no edit landed while it was parsing, and hands back a frozen :class:`ProfileInputSnapshot`. The
snapshot's digest is what the manifest records, and :meth:`ProfileInputSnapshot.assert_unchanged`
is the only way a long-running consumer (a build) may keep using it: the caller retries boundedly
when the document moves underneath it and refuses when it will not settle.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

import yaml

from pokegent.games.gen3.firered.rom.rom_data import (
    ProfileError,
    ProfileSet,
    default_profiles_path,
    parse_profiles,
)

#: How many reads one snapshot may need before the document counts as unsettled.
ATTEMPTS = 3


class ProfileInputChanged(ProfileError):
    """The profile document changed between the read and the use of one snapshot."""


@dataclass(frozen=True)
class ProfileInputSnapshot:
    """The profile document as one immutable reading: path, digest, document and parsed profiles."""

    path: Path
    sha256: str
    document: Mapping[str, Any]
    profiles: ProfileSet

    def current_sha256(self) -> str:
        """Hash the document as it is on disk *now*."""
        try:
            return hashlib.sha256(read_profile_bytes(self.path)).hexdigest()
        except OSError as exc:
            raise ProfileInputChanged(f"cannot re-read {self.path}: {exc}") from exc

    def assert_unchanged(self) -> None:
        """Refuse a use of this snapshot if the document no longer hashes to ``sha256``."""
        current = self.current_sha256()
        if current != self.sha256:
            raise ProfileInputChanged(
                f"{self.path} changed after it was read: {self.sha256} -> {current}"
            )


def read_profile_bytes(path: Path) -> bytes:
    """The one place that touches the document's bytes, so a test can substitute a race."""
    return path.read_bytes()


def _freeze(value: Any) -> Any:
    """Read-only view of a parsed document: one parse is shared by every snapshot of its bytes."""
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


@lru_cache(maxsize=4)
def _parse(raw: bytes, path: Path) -> tuple[Mapping[str, Any], ProfileSet]:
    """Parse one reading of the document, once per content.

    ``existing_cache_path`` takes a snapshot for every path it hands out, several times per field
    frame. The key is the bytes themselves, so an edit is still parsed on the next read, and a
    document that does not parse raises every time (``lru_cache`` keeps no exceptions).
    """
    try:
        document = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ProfileError(f"cannot load ROM profiles from {path}: {exc}") from exc
    if not isinstance(document, dict):
        raise ProfileError(f"{path}: expected a mapping at the top level")
    profiles = parse_profiles(document)
    return _freeze(document), profiles


def load_profile_input(
    path: str | Path | None = None, *, attempts: int = ATTEMPTS
) -> ProfileInputSnapshot:
    """Read the profile document into one snapshot, retrying while it is being edited.

    The digest returned is the digest of the bytes that were parsed: the second read only confirms
    that those bytes are still on disk. After ``attempts`` unsettled reads the document is treated
    as being edited under the decoder and :class:`ProfileInputChanged` is raised - guessing which
    generation a half-written file belongs to is what this module exists to prevent.
    """
    selected = Path(path) if path is not None else default_profiles_path()
    seen: list[str] = []
    for _ in range(max(1, attempts)):
        try:
            raw = read_profile_bytes(selected)
        except OSError as exc:
            raise ProfileError(f"cannot read ROM profiles from {selected}: {exc}") from exc
        digest = hashlib.sha256(raw).hexdigest()
        document, profiles = _parse(raw, selected)
        try:
            settled = hashlib.sha256(read_profile_bytes(selected)).hexdigest() == digest
        except OSError:
            settled = False
        if settled:
            return ProfileInputSnapshot(
                path=selected,
                sha256=digest,
                document=document,
                profiles=profiles,
            )
        seen.append(digest)
    raise ProfileInputChanged(
        f"{selected} kept changing while it was being read ({len(seen)} reads: {seen[-1]})"
    )
