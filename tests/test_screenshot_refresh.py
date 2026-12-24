"""The bridge serves the picture of the moment, never an old one."""

from types import SimpleNamespace

import pytest
from PIL import Image

from pokegent.server import ExternalDecider


def ask(bridge, path="/screenshot"):
    """Exercise the real HTTP handler without sockets."""
    replies = []
    handler = bridge._handler()
    request = SimpleNamespace(
        path=path,
        _write_response=lambda code, body, mime: replies.append((code, body, mime)),
        _send=lambda code, value: replies.append((code, value, "application/json")),
    )
    handler.do_GET(request)
    return replies[0]


@pytest.fixture
def bridge():
    bridge = ExternalDecider.__new__(ExternalDecider)
    bridge._capture_source = None
    return bridge


def test_every_request_reads_the_current_screen(bridge):
    source = SimpleNamespace(red=0)
    source.read_screen = lambda: SimpleNamespace(
        frame=source.red, image=Image.new("RGB", (240, 160), (source.red, 0, 0)))
    bridge.attach_screen_source(source)
    first = ask(bridge)
    source.red = 1
    second = ask(bridge)
    assert all((code, mime) == (200, "image/png") for code, _, mime in (first, second))
    assert first[1] != second[1]


def test_an_emulator_that_does_not_answer_is_not_hidden_behind_an_old_picture(bridge):
    assert ask(bridge)[0] == 503  # no emulator yet
    source = SimpleNamespace(
        read_screen=lambda: SimpleNamespace(frame=1, image=Image.new("RGB", (240, 160))))
    bridge.attach_screen_source(source)
    assert ask(bridge)[0] == 200

    def gone():
        raise RuntimeError("the emulator thread is gone")

    source.read_screen = gone
    code, body, _ = ask(bridge)
    assert code == 503 and "cannot be read" in body["error"]


def test_a_picture_that_cannot_be_encoded_is_an_error(bridge):
    bridge.attach_screen_source(
        SimpleNamespace(read_screen=lambda: SimpleNamespace(frame=1, image=object())))
    assert ask(bridge)[0] == 500
