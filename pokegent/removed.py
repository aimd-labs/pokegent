"""What happened to settings that are gone: one sentence instead of an unknown key or flag."""

from __future__ import annotations

import argparse

VIEWER_SECTIONS = ("viewer", "stream", "dashboard")
VIEWER_FLAGS = ("--viewer-port", "--viewer-static", "--viewer-public-only", "--viewer-linger",
                "--stream-port", "--dashboard-port")
VIEWER = (
    "the dashboard and the stream were removed; delete this setting, watch a run through the "
    "agent bridge (docs/contracts.md, section 15) and pace it with --realtime or emulator.realtime"
)


class RemovedFlag(argparse.Action):
    """An old flag, with or without a value, ends in the sentence that says where it went."""

    def __init__(self, option_strings, dest, *, why: str = VIEWER, **kwargs):
        kwargs["help"] = argparse.SUPPRESS
        super().__init__(option_strings, dest, nargs="?", **kwargs)
        self.why = why

    def __call__(self, parser, _namespace, _values, option_string=None):
        parser.exit(2, f"ERROR: {option_string}: {self.why}\n")
