"""The text on the screen, for any screen: read from the picture with the game's own fonts.

FireRed draws text with fixed bitmap glyphs, each with a shadow in a second colour. A character is
reported only if the picture holds its complete glyph: all ink pixels in one colour, all shadow
pixels in one other colour, and no ink-coloured pixel elsewhere in its cell. A shape inside or
beside a text that is no known glyph, or is partly covered, reads as ``UNREADABLE``. There are two
exceptions, each only without a second candidate: a glyph under a scroll arrow, if its visible
pixels fit no other, and labels that are drawn as pictures in letters close to the small font. The
picture alone is enough, so no screen needs its own rules, and reading never advances the emulator.

The fonts come from the user's own ROM at run time (pret ``src/text.c``). The USA release has two:
the normal one, of which the male and female fonts are exact copies, and the small one.
"""

from __future__ import annotations

import re
import sys
import zlib
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import cached_property, lru_cache, reduce
from itertools import groupby
from operator import or_
from typing import Any

from PIL import Image

from pokegent.games.gen3.firered.rom.text import WESTERN_CHARMAP

WIDTH, HEIGHT = 240, 160
UNREADABLE = "\N{REPLACEMENT CHARACTER}"
CURSOR, IDLE_CURSOR = "▶", "▷"
PROMPT = "▼"  # a message waits for a button
_VALUE = re.compile(rf"(?=.*\d)(?:Lv)?[\d/.:,×¥%{UNREADABLE}-]+")  # partly unreadable, but useful

_GLYPHS = 512
# Address, bytes per glyph, width table address, cell height, CRC-32 of both tables.
_NORMAL = (0x081FF300, 64, 0x08207300, 14, 0xC901ED27)  # sFontNormalLatinGlyphs
_SMALL = (0x081EAF00, 32, 0x081EEF00, 13, 0x02092203)  # sFontSmallLatinGlyphs
# charmap.txt entries beyond the single characters: ligatures, arrows and the 0xF9 symbols
_CHARS = {
    # º and ª are a raised o and a: they would only make a lone letter ambiguous
    **{code: char for code, char in WESTERN_CHARMAP.items() if char not in " ºª"},
    0x2C: "er", 0x34: "Lv", 0x53: "PK", 0x54: "MN", 0x84: "e", 0xA0: "re",
    0x79: "↑", 0x7A: "↓", 0x7B: "←", 0x7C: "→",
    0x106: "PP", 0x107: "ID", 0x108: "No",
    **{0x10A + n: chr(ord("①") + n) for n in range(9)},
    0x113: "(", 0x114: ")", 0x115: "◎", 0x116: "△", 0x117: "×",
}  # fmt: skip

# Signs the game draws among text from 4-bit tiles: address, size, CRC-32
_ICONS = (0x081EA700, 0x800, 0x89F8027C)  # gKeypadIconTiles, 16 tiles a row
_ICON_TILES = {
    "[A]": (0x00, 1), "[B]": (0x01, 1), "[L]": (0x02, 2), "[R]": (0x04, 2), "[START]": (0x06, 3),
    "[SELECT]": (0x09, 3), "[UP]": (0x0C, 1), "[DOWN]": (0x0D, 1), "[LEFT]": (0x0E, 1),
    "[RIGHT]": (0x0F, 1), "[UP/DOWN]": (0x20, 1), "[LEFT/RIGHT]": (0x21, 1), "[DPAD]": (0x22, 1),
}  # fmt: skip
_ARROWS = (0x081EA14C, 0x400, 0xDB8AE457)  # sDownArrowTiles: four phases, two tiles each
_SCROLL = (0x08463308, 0x90, 0xB8854FC5)  # sRedArrowPal, sRedArrowOtherGfx: a left and an up arrow
_BATTLE = (0x08D00000, 0x4D8, 0x83CBEC40)  # gBattleInterface_Textbox_Gfx: tiles 1, 2 are a cursor


@dataclass(frozen=True)
class Line:
    """Text without a wide gap. ``block`` numbers the box it stands in."""

    text: str
    x: int
    y: int
    width: int
    height: int
    block: int


@dataclass(frozen=True)
class Cursor:
    """An arrow, or where it would be beside a row that is chosen by its colours or its frame.

    The game leaves only the arrow's outline (idle) while another menu is in front.
    """

    x: int
    y: int
    active: bool


@dataclass(frozen=True)
class Menu:
    """The visible rows of the chosen row's list. A row has several cells if it has columns."""

    rows: tuple[tuple[str, ...], ...]
    row: int
    column: int
    block: int
    above: bool = False  # scroll marks: the list goes on
    below: bool = False


@dataclass(frozen=True)
class ScreenText:
    lines: tuple[Line, ...]  # box by box, each from top to bottom and left to right
    cursors: tuple[Cursor, ...]
    menus: tuple[Menu, ...]  # one for each active cursor with text beside it
    more: tuple[tuple[str, int], ...] = ()  # scroll marks: "above", "left"... and the block
    records: frozenset[int] = frozenset()  # blocks that are the entries of one list

    def plain(self) -> list[str]:
        """Readable rows, box by box. Two spaces keep columns apart, arrows stay visible.

        A word that is partly unreadable is left out, except in a list and in numbers.
        """
        out = []
        for block, members in groupby(self.lines, key=lambda line: line.block):
            lines = list(members)
            listed = block in self.records or any(
                _points_at(cursor, line) for cursor in self.cursors for line in lines
            )
            rows = _rows(lines)
            shown = [text for row in rows if (text := self._row(row, listed))]
            if block in self.records:
                shown = ["  ".join(shown)]
            sides = [side for side, at in self.more if at == block]
            if len(rows) == 1 and {"above", "below"} <= set(sides):
                shown.append("(up and down change this)")
            else:
                shown[:0] = ["(more above)"] * ("above" in sides)
                shown += ["(more below)"] * ("below" in sides)
            out += shown
        pages = " and ".join(side for side in ("left", "right") if (side, -1) in self.more)
        return out + [f"(more pages: {pages})"] * bool(pages)

    def _row(self, row: list[Line], listed: bool) -> str:
        text, end, seen = "", 0, set()
        for line in row:
            shown = line.text if listed else _without_fragments(line.text)
            if not shown:
                continue
            if text:
                text += " " if 0 <= line.x - end <= _NEAR else "  "
            arrow = next((c for c in self.cursors if _points_at(c, line)), None)
            if arrow and arrow not in seen:  # it may also be near enough to a second text
                seen.add(arrow)
                text += CURSOR if arrow.active else IDLE_CURSOR
            text += shown
            end = line.x + line.width
        return text

    def menu(self) -> Menu | None:
        """The menu that takes the input, or ``None`` if no single active cursor shows it."""
        return self.menus[0] if len(self.menus) == 1 else None


def _without_fragments(text: str) -> str:
    words = [
        UNREADABLE if UNREADABLE in word and not _VALUE.fullmatch(word) else word
        for word in text.split(" ")
    ]
    kept = [word for word, _ in groupby(words)]
    return "" if kept == [UNREADABLE] else " ".join(kept)


def read_screen(port: Any) -> ScreenText | None:
    """Read the current picture. ``port`` is an emulator, its actor or a read-only view.

    ``None`` if the ROM is not the known one: without its exact fonts nothing can be read.
    """
    fonts = rom_fonts(port)
    return read_image(port.get_screen(), fonts) if fonts else None


def read_image(image: Image.Image, fonts: tuple[Font, ...]) -> ScreenText:
    if image.size != (WIDTH, HEIGHT):
        raise ValueError(f"expected a {WIDTH}x{HEIGHT} picture, got {image.size}")
    return _read(image.convert("RGB").transpose(Image.Transpose.TRANSPOSE).tobytes(), fonts)


# -- fonts ---------------------------------------------------------------------------------------

_PAD = 16  # blank rows above the picture, so that a cell may reach over its edge
_CAPITALS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
_FULL_HEIGHT = _CAPITALS | set("0123456789")


@dataclass(frozen=True)
class Glyph:
    """One character cell; ``ink`` and ``shadow`` hold one bit mask per column (bit 0 = top)."""

    char: str
    ink: tuple[int, ...]
    shadow: tuple[int, ...]

    @property
    def width(self) -> int:
        return len(self.ink)

    @cached_property
    def size(self) -> int:
        return sum(column.bit_count() for column in self.ink)

    @cached_property
    def rows(self) -> int:
        """The rows with ink or shadow, as a mask."""
        return reduce(or_, (*self.ink, *self.shadow), 0)

    @cached_property
    def mark(self) -> tuple[int, int]:
        """Where the first shadow pixel is."""
        return next((x, _lowest(column)) for x, column in enumerate(self.shadow) if column)


@dataclass(frozen=True)
class Mark:
    """A sign in fixed colours that the game draws over a list: more of it lies ``side``."""

    side: str
    parts: tuple[tuple[tuple[int, int, int], tuple[int, ...]], ...]  # colour, column masks

    @cached_property
    def pixels(self) -> tuple[int, ...]:
        """All opaque pixels, one mask per column."""
        return tuple(reduce(or_, columns) for columns in zip(*(p[1] for p in self.parts)))


class Font:
    """Glyphs, indexed by their first three ink columns. ``marks`` can cover the text."""

    def __init__(
        self, height: int, space: int, glyphs: Iterable[Glyph], marks: Iterable[Mark] = ()
    ) -> None:
        self.height, self.space, self.marks = height, space, tuple(marks)
        unique: dict[tuple[tuple[int, ...], tuple[int, ...]], Glyph] = {}
        for glyph in glyphs:
            if glyph.size and any(glyph.shadow):
                unique.setdefault((glyph.ink, glyph.shadow), glyph)
        self.glyphs = tuple(unique.values())
        # Every glyph is checked in the rows of digits and capitals. Beyond them only accents and
        # descenders have pixels, and there a neighbouring line may reach into the cell.
        self.core = reduce(or_, (g.rows for g in self.glyphs if g.char in _FULL_HEIGHT), 0)
        self.index: dict[tuple[int, int, int], list[tuple[Glyph, int, int]]] = {}
        self.leads: list[tuple[Glyph, int]] = []  # each glyph and its first column in the core
        # The largest first: what looks like a dot may be the lower part of a colon.
        for glyph in sorted(self.glyphs, key=lambda g: (-g.size, -g.width)):
            lead = next((x for x, column in enumerate(glyph.ink) if column & self.core), WIDTH)
            if lead + 3 <= glyph.width:
                key = self.key(glyph.ink, lead, 0)
                self.index.setdefault(key, []).append((glyph, lead, self.core | glyph.rows))
                self.leads.append((glyph, lead))
        # The small font draws the zero and the letter O alike; the characters around it decide.
        self.zero_is_o = not any(glyph.char == "O" for glyph in self.glyphs)
        #: the bare capitals and digits, for labels in a slightly different letter shape
        self.top = _lowest(self.core) if self.core else 0
        self.shapes = tuple(
            ("O" if g.char == "0" else g.char, tuple(c >> self.top for c in g.ink if c))
            for g in self.glyphs
            if g.char in _FULL_HEIGHT and (g.char != "0" or self.zero_is_o)
        )

    def key(self, ink: Any, x: int, y: int) -> tuple[int, int, int]:
        core = self.core
        return ink[x] >> y & core, ink[x + 1] >> y & core, ink[x + 2] >> y & core


def _lowest(bits: int) -> int:
    return (bits & -bits).bit_length() - 1


def _corner(ink: Any, x: int, row: int) -> int:
    """The ink around the topmost pixel (at ``row``) of a glyph's first ink column ``x``."""
    second, third = ink[x + 1] << 1 >> row & 31, ink[x + 2] << 1 >> row & 31
    return ink[x] >> row & 15 | second << 4 | third << 9


@lru_cache(maxsize=4)
def _corners(fonts: tuple[Font, ...]) -> dict[int, list[tuple[Font, int]]]:
    """For each such corner the fonts and the row in the cell where that pixel can be."""
    found: dict[int, list[tuple[Font, int]]] = {}
    for font in fonts:
        for glyph, lead in font.leads:
            top = _lowest(glyph.ink[lead])
            places = found.setdefault(_corner(glyph.ink, lead, top), [])
            if (font, top) not in places:
                places.append((font, top))
    return found


_loaded: tuple[Font, ...] = ()


def rom_fonts(port: Any) -> tuple[Font, ...]:
    """The fonts of the ROM behind ``port``, or nothing for any other ROM or revision.

    The checksums pin the content, so one load serves every port.
    """
    global _loaded
    header = port.read_range(0x080000AC, 17)
    if header[:4] != b"BPRE" or header[-1] != 0:
        return ()
    if not _loaded:
        tables, signs = [], []
        for address, stride, widths, height, checksum in (_NORMAL, _SMALL):
            data = port.read_range(address, stride * _GLYPHS)
            table = port.read_range(widths, _GLYPHS)
            if zlib.crc32(table, zlib.crc32(data)) != checksum:
                return ()
            tables.append((data, table, stride, height))
        for address, size, checksum in (_ICONS, _ARROWS, _BATTLE, _SCROLL):
            signs.append(port.read_range(address, size))
            if zlib.crc32(signs[-1]) != checksum:
                return ()
        icons, arrows, battle, scroll = signs
        normal = [_sign(PROMPT, arrows, 2 * n, 2, 8, 2, ink=4, shadow=2) for n in range(4)]
        normal.append(_sign(CURSOR, unpack(battle, 3 * 32), 1, 1, 16, 1, ink=9, shadow=7))
        small = [_sign(name, icons, n, across, 12, 16) for name, (n, across) in _ICON_TILES.items()]
        marks = _scroll_marks(scroll)
        _loaded = (
            decode_font(*tables[0], extra=normal, marks=marks),
            decode_font(*tables[1], extra=small),
        )
    return _loaded


def decode_font(
    data: bytes,
    widths: bytes,
    stride: int,
    height: int,
    chars: Mapping[int, str] = _CHARS,
    extra: Iterable[Glyph] = (),
    marks: Iterable[Mark] = (),
) -> Font:
    """A 2-bit font of 8x8 tiles, one (32 bytes a glyph) or two (64 bytes) across."""
    across = stride // 32

    def pixels(code: int) -> Callable[[int, int], int]:
        def pixel(x: int, y: int) -> int:
            at = code * stride + (y // 8 * across + x // 8) * 16 + y % 8 * 2
            return int.from_bytes(data[at : at + 2], "little") >> 2 * (7 - x % 8) & 3

        return pixel

    glyphs = [_glyph(char, pixels(code), widths[code], height) for code, char in chars.items()]
    return Font(height, widths[0], (*glyphs, *extra), marks)


def _sign(
    char: str,
    data: bytes,
    tile: int,
    across: int,
    height: int,
    stride: int,
    ink: int = 1,
    shadow: int = 2,
) -> Glyph:
    """A sign from 4-bit tiles, ``across`` tiles wide, in a sheet of ``stride`` tiles a row."""

    def pixel(x: int, y: int) -> int:
        at = (tile + x // 8 + y // 8 * stride) * 32 + y % 8 * 4 + x % 8 // 2
        return data[at] >> x % 2 * 4 & 15

    return _glyph(char, pixel, 8 * across, height, ink, shadow)


def _glyph(
    char: str,
    pixel: Callable[[int, int], int],
    width: int,
    height: int,
    ink: int = 1,
    shadow: int = 2,
) -> Glyph:
    def columns(colour: int) -> tuple[int, ...]:
        return tuple(
            sum(1 << y for y in range(height) if pixel(x, y) == colour) for x in range(width)
        )

    return Glyph(char, columns(ink), columns(shadow))


def _scroll_marks(data: bytes) -> list[Mark]:
    """The palette's colours 1 and 2 draw the arrows; the other two directions are mirrored."""

    def colour(n: int) -> tuple[int, int, int]:
        value = int.from_bytes(data[2 * n : 2 * n + 2], "little")
        red, green, blue = (value >> shift & 31 for shift in (0, 5, 10))
        return red << 3 | red >> 2, green << 3 | green >> 2, blue << 3 | blue >> 2

    tiles = unpack(data[32:], 256)
    marks = []
    for side, first in (("left", 0), ("above", 4), ("right", 0), ("below", 4)):
        parts = []
        for n in (1, 2):
            columns = _sign(side, tiles, first, 2, 16, 2, ink=n).ink
            if side == "right":
                columns = columns[::-1]
            elif side == "below":
                columns = tuple(int(f"{column:016b}"[::-1], 2) for column in columns)
            parts.append((colour(n), columns))
        marks.append(Mark(side, tuple(parts)))
    return marks


def unpack(packed: bytes, size: int) -> bytes:
    """The first ``size`` bytes of a GBA BIOS LZ77 stream."""
    out = bytearray()
    at = 4
    while len(out) < size:
        flags = packed[at]
        at += 1
        for bit in range(7, -1, -1):
            if flags >> bit & 1:
                back = (packed[at] & 15) << 8 | packed[at + 1]
                for _ in range((packed[at] >> 4) + 3):
                    out.append(out[-back - 1])
                at += 2
            else:
                out.append(packed[at])
                at += 1
            if len(out) >= size:
                break
    return bytes(out[:size])


# -- glyphs in the picture -----------------------------------------------------------------------

_MIN_CORNERS = 2
_TOUCH = 3  # columns beside a glyph where only its neighbour's ink can be
_MAX_UNKNOWN = 12  # columns of unknown ink that may stand between two glyphs of one text
_NOT_ZERO = re.compile(rb"[^\0]")
_GAP = Glyph(UNREADABLE, (), ())


@dataclass
class _Run:
    """Glyphs in one text row in one pair of colours (ink, shadow); ``cells`` holds (x, glyph)."""

    y: int
    font: Font
    colours: tuple[int, int]
    cells: list[tuple[int, Glyph]]

    @property
    def ink(self) -> int:
        return sum(glyph.size for _, glyph in self.cells)


class _Columns(dict[int, int]):
    """The pixels of one colour: one bit mask per column, made when it is first needed.

    ``_PAD`` empty rows are above the picture, and empty columns behind it.
    """

    def __init__(self, bits: int) -> None:
        super().__init__()
        self._raw = bits.to_bytes(WIDTH * HEIGHT // 8, "little")

    def __missing__(self, x: int) -> int:
        at = x * HEIGHT // 8
        found = self[x] = int.from_bytes(self._raw[at : at + HEIGHT // 8], "little") << _PAD
        return found


def _positions(bits: int) -> Iterator[tuple[int, int]]:
    """The set pixels from left to right as column and row, the row with ``_PAD`` added."""
    raw = bits.to_bytes(WIDTH * HEIGHT // 8, "little")
    for match in _NOT_ZERO.finditer(raw):
        at, byte = match.start(), raw[match.start()]
        while byte:
            x, row = divmod(at * 8 + _lowest(byte), HEIGHT)
            yield x, row + _PAD
            byte &= byte - 1


class _Picture:
    """The screen as colour numbers, stored column by column."""

    def __init__(self, pixels: bytes) -> None:
        image = Image.frombytes("RGB", (HEIGHT, WIDTH), pixels)
        # Text is never in the rarest colours; 255 is never ink.
        colours = [rgb for _, rgb in sorted(image.getcolors(WIDTH * HEIGHT), reverse=True)]
        indexed = None
        if len(colours) <= 100:  # more colours are too close to each other
            palette = Image.new("P", (1, 1))
            palette.putpalette(bytes(n for rgb in colours for n in rgb).ljust(768, b"\0"))
            indexed = image.quantize(palette=palette, dither=Image.Dither.NONE)
        if indexed is not None and indexed.convert("RGB").tobytes() == pixels:
            self.data = indexed.tobytes()
        else:  # Pillow does not tell colours apart that are very close; this is slower
            values = memoryview(image.convert("RGBX").tobytes()).cast("I")
            packed = (int.from_bytes(bytes((*rgb, 255)), sys.byteorder) for rgb in colours)
            numbers = {value: min(n, 255) for n, value in enumerate(packed)}
            self.data = bytes(map(numbers.__getitem__, values))
        self._numbers = {rgb: min(n, 255) for n, rgb in enumerate(colours)}
        self.light = [3 * red + 6 * green + blue for red, green, blue in colours]
        self._reversed = self.data[::-1]
        self._bits: dict[int, int] = {}
        self._columns: dict[int, _Columns] = {}
        self.hidden: dict[int, int] = {}  # what scroll marks cover, as column masks

    def find(self, mark: Mark) -> tuple[int, int] | None:
        """Where the sign is, complete and in its own colours; its pixels become ``hidden``."""
        found = -1
        for colour, columns in mark.parts:
            number = self._numbers.get(colour, 255)
            if number == 255:
                return None
            bits = self.bits(number)
            for x, column in enumerate(columns):
                while column and found:
                    found &= bits >> x * HEIGHT + _lowest(column)
                    column &= column - 1
        if not found:
            return None
        x, y = divmod(_lowest(found), HEIGHT)
        for at, column in enumerate(mark.pixels, x):
            self.hidden[at] = self.hidden.get(at, 0) | column << y + _PAD
        return x, y

    def inks(self) -> dict[int, list[int]]:
        """Colours that can be text, each with its shadow colours.

        Nearly every glyph has a pixel with shadow to its right, below and in between, so any text
        of a few characters has several.
        """
        data = self.data
        squares = bytearray(4 * len(data))
        for n, step in enumerate((0, HEIGHT, 1, HEIGHT + 1)):
            squares[n::4] = data[step:] + bytes(step)
        found: dict[int, list[int]] = {}
        for value, count in Counter(memoryview(squares).cast("I")).items():
            ink, around = value & 255, value >> 8
            if count >= _MIN_CORNERS and around % 0x010101 == 0 and around != ink * 0x010101:
                found.setdefault(ink, []).append(around & 255)
        found.pop(255, None)
        return found

    def bits(self, colour: int) -> int:
        """All pixels in this colour; bit ``x * HEIGHT + y``."""
        if colour not in self._bits:
            table = bytearray(b"0" * 256)
            table[colour] = ord("1")
            self._bits[colour] = int(self._reversed.translate(table), 2)
        return self._bits[colour]

    def columns(self, colour: int) -> _Columns:
        if colour not in self._columns:
            self._columns[colour] = _Columns(self.bits(colour))
        return self._columns[colour]

    def starts(self, colour: int, shadows: list[int]) -> Iterator[tuple[int, int]]:
        """Pixels that can be the top of a glyph's first ink column, from left to right.

        Such a pixel has ink or shadow to its right and below it, and no ink to its left. Some
        accented capitals do not, so a word is not found from them on, but the USA release never
        begins a word with one.
        """
        ink = both = self.bits(colour)
        for shadow in shadows:
            both |= self.bits(shadow)
        left = ink << HEIGHT - 3  # the column to the left, in this row and the next three
        left |= left << 1
        left |= left << 2
        found = ink & both >> HEIGHT & both >> 1 & ~(ink << 1 | left)
        return _positions(found)

    def is_hidden(self, columns: range, y: int, font: Font) -> bool:
        hidden = self.hidden
        return bool(hidden) and any(hidden.get(at, 0) >> y & font.core for at in columns)

    def shadow_of(self, x: int, y: int, glyph: Glyph) -> int:
        """The colour of the glyph's first shadow pixel, if the glyph stands at ``(x, y)``."""
        at, row = glyph.mark
        return self.data[(x + at) * HEIGHT + y + row]

    def column(self, x: int, top: int, bottom: int) -> bytes:
        return self.data[x * HEIGHT + max(top, 0) : x * HEIGHT + min(bottom, HEIGHT)]

    def row(self, y: int, left: int, right: int) -> bytes:
        return self.data[left * HEIGHT + y : right * HEIGHT : HEIGHT]


def _match(
    picture: _Picture, font: Font, ink: _Columns, x: int, y: int, left: int
) -> tuple[int, Glyph] | None:
    """The glyph with its first ink in column ``x``, its cell from row ``y`` and ``left`` on."""
    if picture.is_hidden(range(x - 2, x + 8), y, font):
        return None
    for glyph, lead, rows in font.index.get(font.key(ink, x, y), ()):
        start = x - lead
        if start < left or start + glyph.width > WIDTH:
            continue
        if any(ink[at] >> y & rows != want for at, want in enumerate(glyph.ink, start)):
            continue
        if not 0 <= y - _PAD + glyph.mark[1] < HEIGHT:
            continue
        shadow = picture.columns(picture.shadow_of(start, y - _PAD, glyph))
        if all(shadow[at] >> y & want == want for at, want in enumerate(glyph.shadow, start)):
            return start, glyph
    return None


def _beneath(
    picture: _Picture, font: Font, colours: tuple[int, int], y: int, left: int
) -> tuple[int, Glyph] | None:
    """The only glyph that fits what a scroll mark leaves visible of the cell behind ``left``."""
    ink, shadow = (picture.columns(colour) for colour in colours)
    for start in (left, left + font.space):
        fits: dict[str, tuple[int, Glyph]] = {}
        for glyph in font.glyphs:
            if start + glyph.width > WIDTH:
                continue
            seen = 0
            for at, (want, shade) in enumerate(zip(glyph.ink, glyph.shadow), start):
                free = (font.core | glyph.rows) & ~(picture.hidden.get(at, 0) >> y)
                if (ink[at] >> y ^ want) & free or shade & free & ~(shadow[at] >> y):
                    break
                seen += (want & free).bit_count()
            else:
                if seen:
                    fits[glyph.char] = (seen, glyph)
        if fits:
            seen, glyph = next(iter(fits.values()))
            return (start, glyph) if len(fits) == 1 and 2 * seen >= glyph.size else None
    return None


def _runs(
    picture: _Picture, fonts: tuple[Font, ...], colour: int, shadows: list[int]
) -> list[_Run]:
    ink, corners = picture.columns(colour), _corners(fonts)
    runs: list[_Run] = []
    done = [0] * (WIDTH + _PAD)
    for x, row in picture.starts(colour, shadows):
        places = corners.get(_corner(ink, x, row))
        if places is None or done[x] >> row & 1:
            continue
        best = None  # a high and a low mark can look alike; the longer text decides
        for font, top in places:
            hit = _match(picture, font, ink, x, row - top, 0)
            if hit is not None:
                run = _follow(picture, font, colour, row - top, hit)
                if best is None or run.ink > best.ink:
                    best = run
        if best is not None:
            runs.append(best)
            for start, glyph in best.cells:
                for at, column in enumerate(glyph.ink, start):
                    done[at] |= column << best.y + _PAD
    return runs


def _follow(
    picture: _Picture, font: Font, colour: int, y: int, hit: tuple[int, Glyph] | None
) -> _Run:
    """``hit`` and the glyphs behind it in its text row, in the same two colours."""
    assert hit is not None
    ink, core, start = picture.columns(colour), font.core, hit[0]
    shadow = picture.shadow_of(start, y - _PAD, hit[1])
    run = _Run(y - _PAD, font, (colour, shadow), [])
    before = range(max(start - _TOUCH, 0), start)
    if any(ink[at] >> y & core for at in before) or picture.is_hidden(before, y, font):
        run.cells.append((start, _GAP))
    at = end = start
    while at < WIDTH:
        if hit is not None:
            run.cells.append(hit)
            at = end = hit[0] + hit[1].width
        else:
            if run.cells[-1][1] is not _GAP:
                if at - end > font.space:  # not part of this text
                    break
                run.cells.append((at, _GAP))
            elif at - end > _MAX_UNKNOWN:
                break
            at += 1
        while at < WIDTH and not ink[at] >> y & core:
            at += 1
        hit = _match(picture, font, ink, at, y, end) if at < WIDTH else None
        if hit is not None and picture.shadow_of(hit[0], y - _PAD, hit[1]) != shadow:
            hit = None
        if hit is None and picture.is_hidden(range(end, end + font.space + 8), y, font):
            hit = _beneath(picture, font, run.colours, y, end)
            known = run.cells[-1][1] is not _GAP
            if hit is None and known and picture.is_hidden(range(end + 1, end + 2), y, font):
                at = min(at, end)  # something unknown stands right here
    return run


def _find_runs(picture: _Picture, fonts: tuple[Font, ...]) -> list[_Run]:
    """All text runs; where two readings overlap, the one that explains more ink wins."""
    found = [run for ink in picture.inks().items() for run in _runs(picture, fonts, *ink)]
    found.sort(key=lambda run: -run.ink)
    taken = [0] * (WIDTH + _PAD)
    kept: list[_Run] = []
    for run in found:
        # Lines may stand so close that their cells overlap, but never their pixels.
        pixels = _pixels(run)
        if not any(taken[at] & column for at, column in pixels):
            for at, column in pixels:
                taken[at] |= column
            kept.append(run)
    for run in kept:
        _drop_known_edges(picture, run, taken)
    for label in _labels(picture, fonts, kept):
        place = dict(_pixels(label))
        rivals = [
            run for run in kept
            if _is_unsure(run, label) or any(place.get(at, 0) & c for at, c in _pixels(run))
        ]  # fmt: skip
        if all(run.ink < label.ink or _is_unsure(run, label) for run in rivals):
            kept = [run for run in kept if run not in rivals]
            kept += [part for run in rivals for part in _around(label, run)]
            kept.append(label)
    return _texts(picture, kept)


def _pixels(run: _Run) -> list[tuple[int, int]]:
    return [
        (at, (ink | shadow) << run.y + _PAD)
        for x, glyph in run.cells
        for at, (ink, shadow) in enumerate(zip(glyph.ink, glyph.shadow), x)
    ]


def _around(label: _Run, run: _Run) -> Iterator[_Run]:
    """What ``run`` reads before and behind ``label``."""
    start, end = label.cells[0][0], label.cells[-1][0] + label.cells[-1][1].width
    middles = [(x + glyph.width // 2, (x, glyph)) for x, glyph in run.cells]
    for cells in (
        [cell for middle, cell in middles if middle < start],
        [cell for middle, cell in middles if middle >= end],
    ):
        if any(glyph is not _GAP for _, glyph in cells):
            yield _Run(run.y, run.font, run.colours, cells)


def _is_unsure(run: _Run, label: _Run) -> bool:
    """Whether ``run`` has unknown characters and is the text that ``label`` reads."""
    return (
        run.colours[0] == label.colours[0]
        and run.y <= label.y + label.font.top < run.y + run.font.height
        and any(glyph is _GAP for _, glyph in run.cells)
        and run.cells[0][0] <= label.cells[-1][0]
        and run.cells[-1][0] >= label.cells[0][0]
    )


def _labels(picture: _Picture, fonts: tuple[Font, ...], runs: list[_Run]) -> list[_Run]:
    """Words that are drawn as pictures, in capitals much like those of the smallest font.

    They are looked for only in the colours of texts that have unknown characters. A word counts
    if it stands on plain ground and every letter of it is clearly nearest to one capital.
    """
    font = fonts[-1]
    if not font.shapes:
        return []
    height = font.core.bit_length() - font.top - 1  # without the shadow
    styles: dict[int, set[int]] = {}
    for run in runs:
        known = [cell for cell in run.cells if cell[1] is not _GAP]
        if len(known) < len(run.cells):
            ground = styles.setdefault(run.colours[0], {run.colours[1]})
            ground |= _ground(picture, run, known) | {run.colours[1]}
    return [run for style in styles.items() for run in _words(picture, fonts, *style, height)]


def _words(
    picture: _Picture, fonts: tuple[Font, ...], colour: int, ground: set[int], height: int
) -> list[_Run]:
    ink, plain = picture.bits(colour), reduce(or_, map(picture.bits, ground))
    # An area of the ink's colour around the label is not ink: letters are thin lines.
    area = ink & ink >> 1 & ink << 1
    area &= area >> HEIGHT & area << HEIGHT
    for _ in range(4 if area else 0):
        area |= (area << 1 | area >> 1 | area << HEIGHT | area >> HEIGHT) & ink
    plain |= area
    ink &= ~area
    row = ink  # pixels with ink in one of the ``height`` rows from there on
    for _ in range(height - 1):
        row = ink | row >> 1
    starts = row & ~(row << HEIGHT | row << 2 * HEIGHT) & ~(ink << 1 | ink >> height)
    inks, plains, full = _Columns(ink), _Columns(plain | ink), (1 << height) - 1
    inner = full >> 2 << 1  # the ground may end right at the letters
    font, runs = fonts[-1], []
    done: dict[int, int] = {}  # row: where the last word ends
    for x, y in _positions(starts & (1 << WIDTH * HEIGHT) - 1):
        if x < done.get(y, 0):
            continue
        letters: list[tuple[int, list[int]]] = []
        at, blank = x, 1
        while at < WIDTH and blank < 3 and plains[at] >> y & inner == inner:
            column = inks[at] >> y & full
            if column and inks[at] >> y - 1 & (1 | 2 << height):
                break
            if column and blank:
                letters.append((at, []))
            if column:
                letters[-1][1].append(column)
            blank = 0 if column else blank + 1
            at += 1
        if blank < 2 or len(letters) < 2:  # it runs into something that may cover the rest
            continue
        done[y] = at
        chars = _spell(fonts, tuple(tuple(shape) for _, shape in letters), height)
        if chars:
            cells = [
                (at, Glyph(char, (*(c << font.top for c in shape), 0), (0,) * (len(shape) + 1)))
                for char, (at, shape) in zip(chars, letters)
            ]
            beside = b"".join(
                picture.column(at + n + 1, y - _PAD + 1, y - _PAD + height + 1)
                for at, shape in letters
                for n in range(len(shape))
            )
            shadow = max(ground, key=beside.count)
            runs.append(_Run(y - _PAD - font.top, font, (colour, shadow), cells))
    return runs


@lru_cache(maxsize=512)
def _spell(
    fonts: tuple[Font, ...], shapes: tuple[tuple[int, ...], ...], height: int
) -> list[str] | None:
    chars, doubts = [], 0
    for shape in shapes:
        filled = reduce(or_, shape)
        if filled >> height - 2 << height - 2 == filled and len(shape) <= 2:
            chars.append(".")
            continue
        if len(shape) > 6 or not filled & 1 or not filled >> height - 1:
            return None
        (cost, char), (second, _) = _nearest(fonts, shape, height)
        if not char.isalpha() or second < cost + 2:
            return None
        doubts += cost > 4 or second < 2 * cost
        if cost > 8:
            return None
        chars.append(char)
    letters = len(chars) - chars.count(".")
    return chars if letters >= 2 and doubts <= (letters > 3) else None


@lru_cache(maxsize=1024)
def _nearest(fonts: tuple[Font, ...], shape: tuple[int, ...], height: int) -> list[tuple[int, str]]:
    """The two characters most like this shape, with their distances."""
    found: dict[str, int] = {}
    for char, other in fonts[-1].shapes:
        found[char] = _distance(shape, other)
    # The larger fonts have the same strokes, only longer ones.
    for font in fonts[:-1]:
        for char, other in font.shapes:
            if len(other) == len(shape):
                rows = max(column.bit_length() for column in other)
                cost = _distance(_turned(shape, height), _turned(other, rows))
                found[char] = min(cost, found.get(char, cost))
    return sorted((cost, char) for char, cost in found.items())[:2]


def _turned(shape: tuple[int, ...], height: int) -> list[int]:
    return [sum((c >> y & 1) << x for x, c in enumerate(shape)) for y in range(height)]


def _distance(shape: Iterable[int], other: Iterable[int]) -> int:
    """Twice the pixels that differ, if columns may also be drawn out for one more each."""
    shape, other = list(shape), list(other)
    row = [0] + [999] * len(other)
    for column in shape:
        new = [999]
        for n, wanted in enumerate(other):
            steps = min(row[n], row[n + 1] + 1, new[n] + 1)
            new.append(steps + 2 * (column ^ wanted).bit_count())
        row = new
    return row[-1] - abs(len(shape) - len(other))


def _drop_known_edges(picture: _Picture, run: _Run, taken: list[int]) -> None:
    """Ink beside a text is not unknown if it belongs to another one, such as a cursor arrow."""
    ink, y, font = picture.columns(run.colours[0]), run.y + _PAD, run.font

    def unknown(columns: range) -> bool:  # ink from top to bottom is a frame, not a character
        left = ((ink[at] & ~taken[at]) >> y & font.core for at in columns)
        return any(column and column != font.core for column in left)

    (start, first), (last, glyph) = run.cells[0], run.cells[-1]
    if first is _GAP and not unknown(range(max(start - _TOUCH, 0), start)):
        del run.cells[0]
    if glyph is _GAP and not unknown(range(last, last + _TOUCH)):
        del run.cells[-1]


def _texts(picture: _Picture, runs: list[_Run]) -> list[_Run]:
    """Drop what scenery can show by chance: a dot, a dash, a lone sign amid unknown ink.

    Such a small text still counts if a clear one has the same font and colours, and "…" if it is
    all a message box says.
    """
    kept, unsure, styles = [], [], set()
    for run in runs:
        known = [glyph for _, glyph in run.cells if glyph is not _GAP]
        unknown = len(run.cells) - len(known)
        word = any(glyph.char.isalnum() for glyph in known)
        if word:
            clear = run.ink >= 12 and (len(known) > max(1, unknown) or not unknown)
        else:
            clear = not unknown and (
                any(glyph.size >= 12 for glyph in known)
                or known[0].char == "…"
                and _stands_alone(picture, run)
            )
        if clear:
            kept.append(run)
            styles.add((run.colours, run.font))
        elif word or not unknown:
            unsure.append(run)
    return kept + [run for run in unsure if (run.colours, run.font) in styles]


def _stands_alone(picture: _Picture, run: _Run) -> bool:
    """Whether a wide stretch of the plain ground follows the text."""
    ground = _ground(picture, run, run.cells)
    end = run.cells[-1][0] + run.cells[-1][1].width
    if len(ground) != 1 or end + 60 > WIDTH:
        return False
    columns = (picture.column(x, run.y, run.y + run.font.height) for x in range(end + 16, end + 60))
    return all(set(column) == ground for column in columns)  # a prompt arrow may come first


# -- lines, boxes and menus ----------------------------------------------------------------------

_NEAR = 12  # columns between two texts that read as one, such as a name and its gender sign
_MAX_GAP = 16  # rows, or columns, between two lines of one box
_ICON = 24  # columns a picture may take between a cursor and its text


@dataclass
class _Piece:
    """A stretch of one run without a wide gap; it becomes one ``Line``."""

    text: str
    left: int
    right: int
    top: int
    bottom: int
    ground: set[int]  # colours behind the text
    style: tuple[tuple[int, int], Font]
    block: int = -1


@lru_cache(maxsize=4)  # the same picture is often read again while nothing moves
def _read(pixels: bytes, fonts: tuple[Font, ...]) -> ScreenText:
    picture = _Picture(pixels)
    marks = [(mark.side, at) for font in fonts for mark in font.marks if (at := picture.find(mark))]
    runs = _find_runs(picture, fonts)
    pieces: list[_Piece] = []
    cursors: list[Cursor] = []
    for run in runs:
        for cells in _split(run):
            if cells[0][1].char == CURSOR:
                cursors.append(Cursor(cells[0][0], run.y, _is_filled(picture, run, cells)))
            else:
                pieces.append(_piece(picture, run, cells))
    pieces.sort(key=_place)
    _number_blocks(picture, pieces)
    records, chosen = _records(picture, pieces, any(cursor.active for cursor in cursors))
    if not cursors and not records:
        chosen = _bright_row(picture, pieces)
    if chosen is not None:
        cursors.append(Cursor(chosen.left - 8, chosen.top, True))
    order = _reading_order(pieces, records)
    for piece in pieces:
        piece.block = order[piece.block]
    records = {order[block] for block in records}
    pieces.sort(key=lambda piece: (piece.block, *_place(piece)))
    lines = tuple(
        Line(p.text, p.left, p.top, p.right - p.left, p.bottom - p.top, p.block) for p in pieces
    )
    cursors.sort(key=lambda cursor: (cursor.y, cursor.x))
    active = [cursor for cursor in cursors if cursor.active]
    more = _attach(marks, lines, active)
    menus = (_menu(lines, cursor, more, records) for cursor in active)
    return ScreenText(
        lines, tuple(cursors), tuple(menu for menu in menus if menu), more, frozenset(records)
    )


def _place(piece: _Piece) -> tuple[int, int]:
    return piece.top, piece.left


def _split(run: _Run) -> Iterator[list[tuple[int, Glyph]]]:
    """Cut a run at wide gaps and around cursor arrows."""
    part: list[tuple[int, Glyph]] = []
    for x, glyph in run.cells:
        if part and (
            CURSOR in (glyph.char, part[-1][1].char)
            or x - part[-1][0] - part[-1][1].width > 2 * run.font.space
        ):
            yield part
            part = []
        part.append((x, glyph))
    yield part


def _piece(picture: _Picture, run: _Run, cells: list[tuple[int, Glyph]]) -> _Piece:
    font = run.font
    words: list[list[str]] = [[]]
    colon = next((g.width for g in font.glyphs if g.char == ":" and g.width != font.space), -1)
    end = cells[0][0]
    for x, glyph in cells:
        if x - end == colon and words[-1][-1].isdigit() and glyph.char.isdigit():
            words[-1].append(":")  # the clock's colon blinks; a space is wider
        elif x - end > font.space // 2 and words[-1][-1] != UNREADABLE:
            words.append([])
        words[-1].append(glyph.char)
        end = x + glyph.width
    ground = _ground(picture, run, cells)
    if words[-1][-1].isalnum() and _is_cut(picture, run, cells[0][0], end):
        words[-1].append(UNREADABLE)
    text = " ".join(_word(word, font) for word in words)
    style = run.colours, font
    return _Piece(text, cells[0][0], end, run.y, run.y + font.height, ground, style)


def _ground(picture: _Picture, run: _Run, cells: list[tuple[int, Glyph]]) -> set[int]:
    """The colours behind the glyphs."""
    top, bottom = run.y + _lowest(run.font.core), run.y + run.font.core.bit_length()
    found: set[int] = set()
    left, right = cells[0][0], cells[-1][0] + cells[-1][1].width
    if right - left == sum(glyph.width for _, glyph in cells):  # the usual case, but faster
        rows = range(max(top, 0), min(bottom, HEIGHT))
        return found.union(*(picture.row(y, left, right) for y in rows)).difference(run.colours)
    for x, glyph in cells:
        for at in range(x, x + glyph.width):
            found.update(picture.column(at, top, bottom))
    return found.difference(run.colours)


def _is_cut(picture: _Picture, run: _Run, start: int, end: int) -> bool:
    """Whether a frame begins right behind the text or in its last, empty column.

    It may cover the rest of a word.
    """
    top, bottom = run.y + _lowest(run.font.core), run.y + run.font.core.bit_length()
    sides = [set(picture.column(x, top, bottom)) for x in (end - 1, end)]
    if min(map(len, sides)) > 1:
        return False
    rows = range(max(top, 0), min(bottom, HEIGHT))
    text = set().union(*(picture.row(y, start, end - 1) for y in rows))
    # A frame is a thin line. A wide area is only what the text's own ground, a button, stands on;
    # so is a line that is as close to the text on its left side.
    beyond = set(picture.row(top, end, min(end + 5, WIDTH)))
    left = [set(picture.column(x, top, bottom)) for x in (max(start - 1, 0), max(start - 2, 0))]
    return any(
        len(side) == 1 and not side & text and side != beyond and side != other
        for side, other in zip(sides, left)
    )


def _is_filled(picture: _Picture, run: _Run, cells: list[tuple[int, Glyph]]) -> bool:
    """Whether the ink stands out from the ground more than the shadow does."""
    lights = [picture.light[colour] for colour in _ground(picture, run, cells)]
    ink, shadow = (picture.light[colour] for colour in run.colours)
    ground = sum(lights) / len(lights) if lights else shadow
    return abs(ink - ground) > abs(shadow - ground)


def _word(chars: list[str], font: Font) -> str:
    """Join characters. Where the font has no letter O of its own, zeros beside a letter and no
    other digit are meant as one."""
    if not font.zero_is_o:
        return "".join(chars)
    out = list(chars)
    for n, char in enumerate(chars):
        if char == "0":
            before = next((c for c in reversed(chars[:n]) if c != "0"), "")
            after = next((c for c in chars[n:] if c != "0"), "")
            digit = before.isdigit() or after.isdigit()
            letter = any(len(c) == 1 and c.isalpha() for c in (before, after))
            out[n] = "O" if letter and not digit else "0"
    return "".join(out)


def _number_blocks(picture: _Picture, pieces: list[_Piece]) -> None:
    """Pieces belong to one box if no frame line runs between them. Expects reading order."""
    parent = list(range(len(pieces)))

    def root(n: int) -> int:
        while parent[n] != n:
            parent[n] = n = parent[parent[n]]
        return n

    for n, piece in enumerate(pieces):
        for m in range(n + 1, len(pieces)):
            other = pieces[m]
            if other.top - piece.bottom > _MAX_GAP:
                break
            a, b = root(n), root(m)
            if a != b and _together(picture, piece, other):
                parent[max(a, b)] = min(a, b)
    numbers: dict[int, int] = {}
    for n, piece in enumerate(pieces):
        piece.block = numbers.setdefault(root(n), len(numbers))


def _together(picture: _Picture, a: _Piece, b: _Piece) -> bool:
    """Whether the space between the two (``a`` is the upper one) holds no frame line.

    A frame line is one colour from end to end that is not behind either text.
    """
    left, right = sorted((a, b), key=lambda piece: piece.left)
    # Columns shared by both, or else the columns between them and a little of each.
    start, end = right.left, min(a.right, b.right)
    beside = end - start < 4
    if beside:
        start, end = left.right, right.left
    strips: list[bytes] = []
    if min(a.bottom, b.bottom) - b.top < 6 and not a.ground & b.ground:
        return False  # one below the other on different grounds, such as a title bar and a list
    if min(a.bottom, b.bottom) - b.top >= 6:
        top, bottom = b.top, min(a.bottom, b.bottom)
        strips += (picture.column(x, top, bottom) for x in range(start, end))
        ground = a.ground | b.ground
        # Two panels side by side reach further up or down than a button beside its text.
        if beside and len(a.ground) == len(b.ground) == 1 and a.ground != b.ground:
            for rows in ((top - 8, bottom - 2), (top + 2, bottom + 8)):
                sides = [set(picture.column(x, *rows)) for x in range(start, end)]
                if any(c <= left.ground for c in sides) and any(c <= right.ground for c in sides):
                    return False
        if beside and len(set().union(*strips) - ground) > 7:
            return False  # a picture in between, which may cover a frame line
    else:
        if beside:
            if end - start > _MAX_GAP:
                return False
            strips += (picture.column(x, a.top, b.bottom) for x in range(start, end))
            start, end = max(start - 4, 0), min(end + 4, WIDTH)
        strips += (picture.row(y, start, end) for y in range(a.bottom, b.top))
    ground = a.ground | b.ground
    return not any(s[0] not in ground and s.count(s[0]) == len(s) for s in strips)


_REACH = 24  # rows between a text and the frame of its box


def _frames(picture: _Picture, pieces: list[_Piece]) -> dict[int, tuple[int, int, int, int]]:
    """The thin lines that run both above and below a box's text: colour -> the lines' area."""
    left, right = min(p.left for p in pieces), max(p.right for p in pieces)
    text = {colour for p in pieces for colour in p.style[0]}
    top = min(p.top + _lowest(p.style[1].core) for p in pieces)
    bottom = max(p.top + p.style[1].core.bit_length() for p in pieces)

    def lines(rows: range) -> dict[int, int]:
        found: dict[int, int] = {}
        colour, first = -1, 0
        for y in rows:
            strip = set(picture.row(y, left, right)) - text  # the text may touch the frame
            now = strip.pop() if len(strip) == 1 else -1
            if now != colour:
                if colour >= 0 and abs(y - first) <= 3:
                    found.setdefault(colour, first)
                colour, first = now, y
        return found

    above = lines(range(top + 5, max(top - _REACH, -1), -1))
    below = lines(range(bottom - 6, min(bottom + _REACH, HEIGHT)))
    found = {}
    for colour in above.keys() & below.keys():
        start, end = left, right
        while start > 0 and picture.row(above[colour], start - 1, start)[0] == colour:
            start -= 1
        while end < WIDTH and picture.row(above[colour], end, end + 1)[0] == colour:
            end += 1
        found[colour] = start, above[colour], end, below[colour]
    return found


def _is_tall(box: list[_Piece]) -> bool:
    return box[-1].top > box[0].top + 4


def _within(box: list[_Piece], area: tuple[int, int, int, int]) -> bool:
    left, top, right, bottom = area
    return (
        left <= min(p.left for p in box) and max(p.right for p in box) <= right
        and top < box[0].top + 3 and box[0].bottom - 3 < bottom
    )  # fmt: skip


def _common(frames: dict[int, Any], blocks: set[int]) -> set[int]:
    colours = [set(frames[block]) for block in blocks]
    return colours[0].intersection(*colours[1:]) if colours else set()


def _records(
    picture: _Picture, pieces: list[_Piece], cursor: bool
) -> tuple[set[int], _Piece | None]:
    """Boxes that are the entries of one list, such as the party, and the chosen one.

    They begin with text in the same style, and most have more rows. The chosen one is the only
    box in a frame of its own colour, while all others share theirs.
    """
    boxes: dict[int, list[_Piece]] = {}
    for piece in pieces:
        boxes.setdefault(piece.block, []).append(piece)
    groups: dict[Any, list[list[_Piece]]] = {}
    for box in boxes.values():
        groups.setdefault(box[0].style, []).append(box)
    for group in groups.values():
        if len(group) < 3 or not any(_is_tall(box) for box in group):
            continue
        frames = {box[0].block: _frames(picture, box) for box in group}
        for box in group:  # a frame around two entries is not theirs
            frame = frames[box[0].block]
            for colour in [
                colour for colour, area in frame.items()
                if any(o is not box and _is_tall(o) and _within(o[:1], area) for o in group)
            ]:  # fmt: skip
                del frame[colour]
        for box in boxes.values():  # a single row within the frame of an entry belongs to that
            block = box[0].block
            for owner in group:
                if owner[0].top < box[0].top and not _is_tall(box) and block != owner[0].block:
                    if any(_within(box, area) for area in frames[owner[0].block].values()):
                        frames.pop(block, None)
                        for piece in box:
                            piece.block = owner[0].block
                        break
        entries = {
            block for block in frames
            if _is_tall(sorted((p for p in pieces if p.block == block), key=_place))
        }  # fmt: skip
        if len(entries) < 2:
            continue
        tall = set(entries)
        common = _common(frames, tall)
        entries |= {block for block, frame in frames.items() if common & frame.keys()}
        shared = Counter(colour for frame in frames.values() for colour in frame)
        alone = [block for block in entries if any(shared[c] == 1 for c in frames[block])]
        own = [block for block in alone if block in tall] or alone
        if len(own) > 1:  # other states have colours of their own, too, but in the usual frame
            own = [b for b in own if _common(frames, entries - {b}) - frames[b].keys()]
        if len(own) == 1 and not cursor and _common(frames, entries - {own[0]}):
            return entries, next(p for p in pieces if p.block == own[0])
        lefts = [min(p.left for p in pieces if p.block == block) for block in tall]
        if max(sum(abs(a - b) <= 8 for a in lefts) for b in lefts) >= 3:
            return entries, None
    return set(), None


def _bright_row(picture: _Picture, pieces: list[_Piece]) -> _Piece | None:
    """The first text of the only row of a list that is not dimmed. The list becomes one block."""
    columns: dict[tuple[int, Font], list[_Piece]] = {}
    for piece in pieces:
        columns.setdefault((piece.left, piece.style[1]), []).append(piece)
    for rows in columns.values():
        steps = [b.top - a.top for a, b in zip(rows, rows[1:])]
        for step, group in groupby(enumerate(steps), key=lambda item: item[1]):
            at = [n for n, _ in group]
            listed = rows[at[0] : at[-1] + 2]
            grounds = Counter(frozenset(piece.ground) for piece in listed)
            if step > 24 or len(listed) < 4 or sorted(grounds.values()) != [1, len(listed) - 1]:
                continue
            if frozenset() in grounds:  # a shadow in the colour of the ground hides it
                continue
            rest, bright = (max(ground, key=picture.light.__getitem__)
                            for ground, _ in grounds.most_common())  # fmt: skip
            inks = Counter(piece.style[0][0] for piece in listed)
            if picture.light[bright] <= picture.light[rest] or 1 not in inks.values():
                continue
            blocks = {piece.block for piece in listed}
            for piece in pieces:
                if piece.block in blocks:
                    piece.block = listed[0].block
            return next(piece for piece in listed if grounds[frozenset(piece.ground)] == 1)
    return None


def _reading_order(pieces: list[_Piece], records: set[int]) -> dict[int, int]:
    """New numbers for the blocks: from top to bottom, but what stands on the left comes first.

    The entries of one list stay together.
    """

    def order(units: dict[int, list[_Piece]], anywhere: bool = False) -> list[int]:
        areas = {
            key: (
                min(p.top for p in unit), min(p.left for p in unit),
                max(p.bottom for p in unit), max(p.right for p in unit),
            )
            for key, unit in units.items()
        }  # fmt: skip
        out: list[int] = []
        rest = sorted(areas, key=areas.__getitem__)
        while rest:
            for key in rest:
                top, left, bottom, _ = areas[key]
                if not any(
                    areas[k][3] <= left
                    and (anywhere or areas[k][2] > top + 4 and areas[k][0] < bottom - 4)
                    for k in rest
                ):
                    break
            rest.remove(key)
            out.append(key)
        return out

    units: dict[int, list[_Piece]] = {}
    entries: dict[int, list[_Piece]] = {}
    for piece in pieces:
        units.setdefault(-1 if piece.block in records else piece.block, []).append(piece)
        if piece.block in records:
            entries.setdefault(piece.block, []).append(piece)
    blocks = [b for key in order(units) for b in (order(entries, True) if key == -1 else [key])]
    return {block: n for n, block in enumerate(blocks)}


def _attach(
    marks: list[tuple[str, tuple[int, int]]], lines: tuple[Line, ...], active: list[Cursor]
) -> tuple[tuple[str, int], ...]:
    """Which block each scroll mark belongs to; marks to the sides turn pages (block -1)."""
    chosen = {line.block for line in lines for cursor in active if _points_at(cursor, line)}
    found = []
    for side, (x, y) in marks:
        if side in ("left", "right"):
            found.append((side, -1))
            continue
        near = [
            (line.block not in chosen, abs(line.y - y), line.block)
            for line in lines
            if line.block in chosen or line.x < x + 16 and x < line.x + line.width
        ]
        if near:
            found.append((side, min(near)[2]))
    return tuple(found)


def _rows(lines: Iterable[Line]) -> list[list[Line]]:
    rows: list[list[Line]] = []
    for line in sorted(lines, key=lambda line: (line.y, line.x)):
        if rows and line.y - rows[-1][0].y <= 4:
            rows[-1].append(line)
        else:
            rows.append([line])
    return [sorted(row, key=lambda line: line.x) for row in rows]


def _points_at(cursor: Cursor, line: Line) -> bool:
    return abs(cursor.y - line.y) <= 4 and _beside(cursor, line)


def _beside(cursor: Cursor, line: Line) -> bool:
    return -2 <= line.x - cursor.x - 8 <= _ICON


def _menu(
    lines: tuple[Line, ...],
    cursor: Cursor,
    more: tuple[tuple[str, int], ...],
    records: set[int],
) -> Menu | None:
    """The rows of the cursor's box that have text in the column beside it."""
    target = next((line for line in lines if _points_at(cursor, line)), None)
    if target is None:
        return None
    if target.block in records:
        rows = [
            [line for row in _rows(members) for line in row]
            for block, members in groupby(lines, key=lambda line: line.block)
            if block in records
        ]
    else:
        rows = [
            row
            for row in _rows(line for line in lines if line.block == target.block)
            if any(_beside(cursor, line) for line in row)
        ]
    at = next(n for n, row in enumerate(rows) if target in row)
    cells = tuple(tuple(line.text for line in row) for row in rows)
    column = rows[at].index(target)
    above, below = ((side, target.block) in more for side in ("above", "below"))
    return Menu(cells, at, column, target.block, above, below)
