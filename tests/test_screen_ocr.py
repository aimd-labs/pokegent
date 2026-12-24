"""The screen reader on invented fonts and pictures: no game data is used here."""

from __future__ import annotations

import random

import pytest
from PIL import Image

from pokegent.games.gen3.firered.reader import screen_ocr
from pokegent.games.gen3.firered.reader.screen_ocr import (
    CURSOR,
    UNREADABLE,
    Font,
    Glyph,
    Mark,
    decode_font,
    read_image,
    read_screen,
    unpack,
)

INK, SHADOW, PAPER, FRAME = (60, 60, 60), (200, 200, 190), (250, 250, 250), (90, 80, 130)


def _shape(char: str, points: set[tuple[int, int]], width: int) -> Glyph:
    """A glyph with ink at ``points`` and the shadow to the right and below."""
    shadow = {(x + a, y + b) for x, y in points for a in (0, 1) for b in (0, 1)} - points
    return Glyph(
        char,
        *(
            tuple(sum(1 << y for x, y in cells if x == column) for column in range(width))
            for cells in (points, shadow)
        ),
    )


def _letters(chars: str, seed: int, top: int) -> list[Glyph]:
    dice = random.Random(seed)
    out = []
    for char in chars:
        points = {(x, y) for x in range(4) for y in range(top, top + 8) if dice.random() < 0.5}
        # Like real letters: the full height, and a left edge that the search can start from.
        out.append(_shape(char, points | {(0, top), (3, top + 7), (0, top + 7)}, 6))
    return out


ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
ARROW = _shape(CURSOR, {(x, y) for x in range(1, 6) for y in range(1 + x, 12 - x)}, 8)
DOT = _shape(".", {(1, 9), (2, 9), (1, 10), (2, 10)}, 5)
COLON = _shape(":", {(x, y) for x in (1, 2) for y in (4, 5, 9, 10)}, 5)
SPARSE = "".join(c for c in ALPHABET if c != "O")
TIP = tuple((1 << 2 + 2 * min(n, 9 - n)) - 1 for n in range(10))  # a triangle that points down
MARKS = [
    Mark(side, (((250, 90, 10), shape), ((130, 40, 10), tuple(1 << 12 for _ in shape))))
    for side, shape in (
        ("below", TIP),
        ("above", tuple(sum(1 << 10 - y for y in range(11) if c >> y & 1) for c in TIP)),
        ("right", tuple((1 << n + 1) - 1 for n in range(10))),
    )
]
BIG = Font(14, 6, [*_letters(ALPHABET, 1, 3), ARROW, DOT, COLON], MARKS)
SMALL = Font(13, 5, _letters(SPARSE, 2, 4))
FONTS = (BIG, SMALL)


class Screen:
    def __init__(self, ground=(120, 170, 90)) -> None:
        self.image = Image.new("RGB", (240, 160), ground)

    def box(self, x: int, y: int, width: int, height: int) -> Screen:
        self.image.paste(FRAME, (x - 3, y - 3, x + width + 3, y + height + 3))
        self.image.paste(PAPER, (x, y, x + width, y + height))
        return self

    def text(self, x: int, y: int, text: str, font=BIG, ink=INK, shadow=SHADOW) -> Screen:
        for char in text:
            if char == " ":
                x += font.space
                continue
            glyph = next(g for g in font.glyphs if g.char == char)
            for columns, colour in ((glyph.ink, ink), (glyph.shadow, shadow)):
                for at, column in enumerate(columns):
                    for row in range(font.height):
                        if column >> row & 1:
                            self.image.putpixel((x + at, y + row), colour)
            x += glyph.width
        return self

    def mark(self, x: int, y: int, side: str) -> Screen:
        for colour, columns in next(mark for mark in MARKS if mark.side == side).parts:
            for at, column in enumerate(columns):
                for row in range(16):
                    if column >> row & 1:
                        self.image.putpixel((x + at, y + row), colour)
        return self

    def read(self):
        return read_image(self.image, FONTS)


def test_reads_text_with_its_place():
    found = Screen().box(20, 20, 150, 40).text(24, 22, "POTION 12").read()
    line = found.lines[0]
    assert [(li.text, li.x, li.y) for li in found.lines] == [("POTION 12", 24, 22)]
    assert (line.width, line.height) == (54, 14)
    assert found.plain() == ["POTION 12"]
    assert found.menu() is None and found.cursors == ()


@pytest.mark.parametrize(
    "ink, shadow", [((255, 255, 255), (99, 99, 99)), ((230, 8, 8), (255, 189, 115))]
)
def test_any_colours_on_a_striped_ground(ink, shadow):
    screen = Screen()
    for y in range(0, 160, 3):
        screen.image.paste((30, 90, 200), (0, y, 240, y + 1))
    assert screen.text(5, 60, "MOVE 4", ink=ink, shadow=shadow).read().plain() == ["MOVE 4"]


def test_text_at_every_edge_of_the_screen():
    screen = Screen(PAPER).text(0, -3, "TOP").text(222, 147, "END")
    assert screen.read().plain() == ["TOP", "END"]


def test_wide_gaps_keep_columns_apart_in_one_box():
    found = Screen().box(10, 10, 200, 60).text(14, 12, "ROPE").text(170, 12, "X3").read()
    assert [line.text for line in found.lines] == ["ROPE", "X3"]
    assert {line.block for line in found.lines} == {0}
    assert found.plain() == ["ROPE  X3"]


def test_an_unknown_shape_is_marked_and_never_guessed():
    screen = Screen().box(10, 10, 200, 60).text(14, 12, "POTION")
    screen.image.putpixel((14 + 2 * 6 + 5, 12 + 6), INK)  # one stray pixel in the T
    assert [line.text for line in screen.read().lines] == [f"PO{UNREADABLE}ION"]
    assert Screen(PAPER).text(50, 50, "K").read().plain() == ["K"]
    broken = Screen(PAPER).text(50, 50, "K")
    broken.image.putpixel((50, 53), PAPER)
    assert broken.read().lines == ()


@pytest.mark.parametrize("cut", range(1, 7))
def test_a_covered_word_does_not_look_complete(cut):
    screen = Screen().box(10, 10, 200, 60).text(14, 12, "CHARMING")
    screen.box(14 + 4 * 6 + cut + 3, 8, 90, 50)  # the frame begins 3 columns further left
    assert [line.text for line in screen.read().lines] == ["CHAR" + "M" * (cut >= 5) + UNREADABLE]


def test_lines_may_stand_close():
    screen = Screen(PAPER).text(20, 20, "TACKLE").text(20, 31, "35 40")
    assert screen.read().plain() == ["TACKLE", "35 40"]


def test_a_colon_is_not_a_dot():
    assert Screen(PAPER).text(20, 20, "TIME:12.5").read().plain() == ["TIME:12.5"]


def test_menu_rows_and_cursor():
    screen = Screen().box(150, 10, 80, 60).box(8, 120, 220, 34).text(12, 122, "WHAT NOW")
    for n, row in enumerate(("USE", "GIVE", "TOSS", "QUIT")):
        screen.text(160, 11 + 15 * n, row)
    found = screen.text(152, 11 + 15 * 2, CURSOR).read()
    menu = found.menu()
    assert menu.rows == (("USE",), ("GIVE",), ("TOSS",), ("QUIT",))
    assert (menu.row, menu.column) == (2, 0)
    assert [li.text for li in found.lines if li.block == menu.block] == [
        "USE", "GIVE", "TOSS", "QUIT",
    ]  # fmt: skip
    assert found.plain() == ["USE", "GIVE", f"{CURSOR}TOSS", "QUIT", "WHAT NOW"]


def test_menu_with_two_columns():
    screen = Screen().box(100, 110, 130, 40)
    for x, y, row in ((112, 112, "FIGHT"), (180, 112, "BAG"), (112, 128, "MON"), (180, 128, "RUN")):
        screen.text(x, y, row)
    menu = screen.text(172, 128, CURSOR).read().menu()
    assert menu.rows == (("FIGHT", "BAG"), ("MON", "RUN"))
    assert (menu.row, menu.column) == (1, 1)


def test_the_idle_cursor_of_a_menu_behind_is_not_the_cursor():
    screen = Screen().box(10, 10, 100, 40).text(20, 11, "ROPE").text(20, 26, "BALL")
    screen.text(12, 26, CURSOR, ink=SHADOW, shadow=INK)
    behind = screen.read()
    assert behind.menu() is None and [c.active for c in behind.cursors] == [False]
    assert behind.plain() == ["ROPE", "▷BALL"]
    screen.box(150, 80, 60, 40).text(160, 81, "YES").text(160, 96, "NO").text(152, 81, CURSOR)
    assert screen.read().menu().rows == (("YES",), ("NO",))


def test_a_frame_separates_boxes_side_by_side():
    screen = Screen().box(10, 100, 90, 40).box(120, 100, 90, 40)
    found = screen.text(12, 102, "LEFT").text(12, 117, "SIDE").text(122, 102, "RIGHT").read()
    assert found.plain() == ["LEFT", "SIDE", "RIGHT"]
    assert [line.block for line in found.lines] == [0, 0, 1]


def test_a_small_font_without_an_o_uses_its_zero():
    screen = Screen(PAPER)
    for n, text in enumerate(("R0CK", "100", "Z00", "B10F")):
        screen.text(20, 20 + 20 * n, text, font=SMALL)
    assert screen.read().plain() == ["ROCK", "100", "ZOO", "B10F"]


@pytest.mark.parametrize("seed", range(5))
def test_scenery_is_not_text(seed):
    dice = random.Random(seed)
    colours = [tuple(dice.randrange(0, 256, 8) for _ in range(3)) for _ in range(4)]
    tiles = [[dice.choice(colours) for _ in range(64)] for _ in range(6)]
    screen = Screen()
    for x in range(240):
        for y in range(160):
            tile = tiles[(x // 8 * 7 + y // 8 * 3) % len(tiles)]
            screen.image.putpixel((x, y), tile[y % 8 * 8 + x % 8])
    assert screen.read().lines == ()
    assert Screen().text(100, 80, ".").read().lines == ()


def test_more_colours_than_numbers():
    screen = Screen()
    for x in range(240):
        for y in range(40):
            screen.image.putpixel((x, y), (x, y * 6, 128))
    assert screen.box(10, 80, 150, 40).text(14, 82, "STILL HERE").read().plain() == ["STILL HERE"]


@pytest.mark.parametrize("stride, height", [(32, 13), (64, 14)])
def test_decode_font(stride, height):
    glyph = _letters("A", 3, 3)[0]
    data = bytearray(stride * 2)
    for x in range(glyph.width):
        for y in range(height):
            value = 1 if glyph.ink[x] >> y & 1 else 2 if glyph.shadow[x] >> y & 1 else 3
            row = stride + y // 8 * (stride // 2) + y % 8 * 2  # x < 8: always the left tile
            shift = 2 * (7 - x)
            data[row + shift // 8] |= value << shift % 8
    font = decode_font(bytes(data), bytes([5, glyph.width]), stride, height, {1: "A"})
    assert font.glyphs == (glyph,)
    assert (font.space, font.height) == (5, height)


def test_unpack():
    # three literals, then "copy 5 bytes from 3 back"
    assert unpack(b"\x10\x08\0\0" + b"\x10abc" + b"\x20\x02" + bytes(4), 8) == b"abcabcab"


class Port:
    """Offers only reads; anything else the reader tried would fail."""

    def __init__(self, header: bytes) -> None:
        self.header, self.reads = header, 0

    def read_range(self, address: int, size: int) -> bytes:
        self.reads += 1
        return self.header if address == 0x080000AC else bytes(size)

    def get_screen(self) -> Image.Image:
        return Screen(PAPER).text(20, 20, "HELLO").image


def test_only_the_known_rom_is_read(monkeypatch):
    monkeypatch.setattr(screen_ocr, "_loaded", ())
    assert read_screen(Port(b"BPEE" + bytes(13))) is None
    assert read_screen(Port(b"BPRE" + bytes(12) + b"\x01")) is None
    assert read_screen(Port(b"BPRE" + bytes(13))) is None  # right name, other fonts
    monkeypatch.setattr(screen_ocr, "_loaded", FONTS)
    assert read_screen(Port(b"BPRE" + bytes(13))).plain() == ["HELLO"]


def test_a_picture_of_another_size_is_refused():
    with pytest.raises(ValueError, match="240x160"):
        read_image(Image.new("RGB", (160, 144)), FONTS)


def _redrawn(char: str, columns) -> Font:
    """The small font with one letter in another shape."""
    points = {(x, y) for x, column in enumerate(columns) for y in range(13) if column >> y & 1}
    other = _shape(char, points, len(columns))
    return Font(13, 5, [other if g.char == char else g for g in SMALL.glyphs])


def test_a_label_in_a_slightly_different_letter_shape():
    ink = next(g.ink for g in SMALL.glyphs if g.char == "K")
    wider = _redrawn("K", (*ink[:2], *ink[1:]))
    assert Screen(PAPER).text(20, 20, "ATTACK", font=wider).read().plain() == ["ATTACK"]


def test_a_label_letter_like_no_other_is_not_guessed():
    solid = _redrawn("K", (0xFF0, 0x810, 0x810, 0xFF0, 0, 0))
    found = Screen(PAPER).text(20, 20, "ATTACK", font=solid).read()
    assert "ATTACK" not in found.plain()
    assert any(UNREADABLE in line.text for line in found.lines)


def test_fragments_are_left_out_except_in_lists_and_numbers():
    screen = Screen().box(10, 10, 200, 60).text(24, 12, "BIG POTION HERE").text(24, 30, "PP 35")
    screen.image.putpixel((24 + 7 * 6 + 5, 12 + 6), INK)  # stray pixels in the I and the 3
    screen.image.putpixel((24 + 4 * 6 - 1, 30 + 6), INK)
    words = [row.split() for row in screen.read().plain()]
    assert words == [["BIG", "HERE"], ["PP", f"{UNREADABLE}5"]]
    words = [row.split() for row in screen.text(14, 12, CURSOR).read().plain()]
    assert words[0] == [f"{CURSOR}BIG", f"POT{UNREADABLE}ON", "HERE"]


def test_the_colon_of_a_clock_may_be_hidden():
    shown = Screen(PAPER).text(20, 20, "12:45").read().plain()
    hidden = Screen(PAPER).text(20, 20, "12").text(20 + 12 + 5, 20, "45").read().plain()
    assert shown == hidden == ["12:45"]
    assert Screen(PAPER).text(20, 20, "12 45").read().plain() == ["12 45"]


def _options(bright: int | None) -> Screen:
    screen = Screen().box(10, 10, 200, 90)
    for n, row in enumerate(("SPEED", "SCENE", "STYLE", "SOUND", "FRAME")):
        on = n == bright
        ground, ink = (PAPER, INK) if on else ((150, 150, 150), (30, 30, 30))
        screen.image.paste(ground, (10, 11 + 16 * n, 210, 27 + 16 * n))
        screen.text(
            20, 12 + 16 * n, row, ink=ink, shadow=(200, 200, 190) if on else (110, 110, 110)
        )
    return screen


@pytest.mark.parametrize("row", range(5))
def test_the_only_bright_row_of_a_dimmed_list_is_the_chosen_one(row):
    menu = _options(row).read().menu()
    assert (menu.row, len(menu.rows)) == (row, 5)


def test_a_list_without_a_bright_row_has_no_chosen_one():
    found = _options(None).read()
    assert found.menu() is None and found.cursors == ()


def _party(chosen: int | None) -> Screen:
    screen = Screen()
    places = [(10, 20, 80, 40)] + [(110, 8 + 34 * n, 120, 26) for n in range(4)]
    for n, (x, y, width, height) in enumerate(places):
        frame = (240, 120, 40) if n == chosen else FRAME
        screen.image.paste(frame, (x - 2, y - 2, x + width + 2, y + height + 2))
        screen.image.paste((100, 160, 220), (x, y, x + width, y + height))
        screen.text(x + 6, y, f"MON{n}").text(x + 6, y + 13, f"{n}5")
    return screen


@pytest.mark.parametrize("chosen", [None, 0, 1, 3])
def test_the_boxes_of_a_party_are_one_list(chosen):
    found = _party(chosen).read()
    arrow = [CURSOR if n == chosen else "" for n in range(5)]
    assert found.plain() == [f"{arrow[n]}MON{n}  {n}5" for n in range(5)]
    menu = found.menu()
    assert (menu and menu.row) == chosen
    if menu:
        assert menu.rows == tuple((f"MON{n}", f"{n}5") for n in range(5))


def _list() -> Screen:
    screen = Screen().box(60, 30, 150, 64)
    for n, row in enumerate(("ROPE", "BALL", "POTION", "REPEL")):
        screen.text(70, 31 + 16 * n, row)
    return screen.text(62, 47, CURSOR)


def test_scroll_marks_tell_that_a_list_goes_on():
    assert not _list().read().menu().below
    below = _list().mark(190, 88, "below").read()
    assert (below.menu().above, below.menu().below) == (False, True)
    assert below.plain()[-1] == "(more below)"
    both = _list().mark(190, 88, "below").mark(190, 20, "above").read()
    assert (both.menu().above, both.menu().below) == (True, True)
    assert (both.plain()[0], both.plain()[-1]) == ("(more above)", "(more below)")


def test_marks_around_one_number_and_beside_a_page():
    screen = Screen().box(100, 60, 60, 16).text(110, 61, "X03")
    screen.mark(114, 42, "above").mark(114, 78, "below")
    assert screen.read().plain() == ["X03", "(up and down change this)"]
    page = Screen(PAPER).text(20, 20, "PAGE").mark(220, 70, "right").read()
    assert page.plain() == ["PAGE", "(more pages: right)"]


def test_a_letter_under_a_scroll_mark_is_read_only_if_it_is_certain():
    slightly = _list().mark(70 + 6 * 4 + 3, 79 + 11, "below").read()
    assert "REPEL" in [line.text for line in slightly.lines]
    mostly = _list().mark(70 + 6 * 4 - 2, 79 + 1, "below").read()
    text = next(line.text for line in mostly.lines if line.text.startswith("REP"))
    assert UNREADABLE in text


def test_two_panels_side_by_side_but_a_badge_belongs_to_its_text():
    screen = Screen(PAPER)
    screen.image.paste((240, 220, 150), (0, 40, 100, 120))
    screen.image.paste((200, 230, 240), (100, 40, 240, 120))
    for n in range(3):
        screen.text(70, 50 + 16 * n, f"{n}35").text(106, 50 + 16 * n, "SOME WORDS")
    blocks = {line.text: line.block for line in screen.read().lines}
    assert blocks["135"] != blocks["SOME WORDS"]
    badge = Screen(PAPER)
    badge.image.paste((240, 180, 60), (20, 52, 52, 65))
    badge.text(24, 52, "FIRE", font=SMALL).text(58, 51, "EMBER")
    assert badge.read().plain() == ["FIRE EMBER"]


def test_a_list_whose_shadow_has_the_colour_of_the_paper_is_read():
    screen = Screen(PAPER)
    for row in range(5):
        if row == 2:
            screen.image.paste((255, 255, 160), (10, 10 + 16 * row, 150, 26 + 16 * row))
        screen.text(12, 11 + 16 * row, "POTION", ink=INK, shadow=PAPER)
    screen.read()  # no guess is checked here: it must not raise
