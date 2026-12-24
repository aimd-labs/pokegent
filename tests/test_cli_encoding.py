"""What the game says is printed whatever code page the system has."""

import io
import sys

from pokegent import cli


def test_a_pipe_with_a_small_code_page_still_takes_every_name(monkeypatch):
    for name in ("stdout", "stderr"):
        monkeypatch.setattr(sys, name, io.TextIOWrapper(io.BytesIO(), encoding="cp1252"))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO("♀".encode()), encoding="cp1252"))
    cli._speak_utf8()
    print("NIDORAN♂", flush=True)
    assert sys.stdout.buffer.getvalue().decode("utf-8").strip() == "NIDORAN♂"
    assert sys.stdin.read() == "♀"


def test_a_replaced_stream_without_that_ability_is_left_alone(monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    cli._speak_utf8()
