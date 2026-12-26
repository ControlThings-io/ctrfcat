"""Turn packets and settings into text that is the same in every interface."""

import textwrap
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from ctrfcat.bits import (
    LineCode,
    decode,
    encode,
    from_bits,
    invert,
    pulse_text,
    reverse_bytes,
)
from ctrfcat.options import Encoding, View
from ctrfcat.payloads import bit_text, hex_lines
from ctrfcat.units import format_megahertz, format_milliseconds, format_seconds

DEFAULT_COLUMNS = 160
# Longer lines are hard to read, however wide the window is.
NOTE_COLUMNS = 88
HEX_WIDTHS = (32, 24, 16, 12, 8)
BIT_WIDTHS = (8, 6, 4, 2)
PACKET_COLUMNS = "   #  Time (UTC)       +ms  Dir  Len"


@dataclass
class Packet:
    """A payload as the dongle received or sent it, before any host decoding.

    number is its place in the capture that it belongs to, starting with 1.
    """

    payload: bytes
    timestamp: float
    direction: str = "rx"
    metadata: dict[str, Any] = field(default_factory=dict)
    number: int = 0


def clock(timestamp: float) -> str:
    """Return a UTC time of day with milliseconds."""
    moment = datetime.fromtimestamp(timestamp, timezone.utc)
    return moment.strftime("%H:%M:%S.") + f"{moment.microsecond // 1000:03d}"


def date_and_time(moment: datetime) -> str:
    """Return a UTC date and time for tables and headings."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def plural(count: int, noun: str) -> str:
    """Return a count with its noun in the right form."""
    return f"{count} {noun}" + ("" if count == 1 else "s")


def printable(text: str) -> str:
    """Return text from a device without characters that could upset a terminal."""
    return "".join(character for character in text if character.isprintable()).strip()


def aligned(rows: Iterable[tuple[str, str]], indent: str = "") -> str:
    """Return name and value pairs with the values in one column.

    Further lines of a value begin in that column too.
    """
    rows = list(rows)
    width = max((len(name) for name, _ in rows), default=0)
    margin = "\n" + " " * (len(indent) + width + 2)
    return "\n".join(
        f"{indent}{name:<{width}}  {value}".rstrip().replace("\n", margin)
        for name, value in rows
    )


def bullets(notes: Iterable[str], columns: int = NOTE_COLUMNS) -> str:
    """Return notes as paragraphs that fit into a window with this many columns."""
    # One column belongs to the scrollbar.
    width = min(columns - 1, NOTE_COLUMNS)
    return "\n".join(
        textwrap.fill(f"Note: {note}", width, subsequent_indent=" " * 6)
        for note in notes
    )


def encoded(encoding: Encoding, data: bytes) -> bytes:
    """Apply the host-side encoder to a payload before it is sent."""
    if encoding.value is None:
        return bytes(data)
    if encoding.value == "invert":
        return invert(data)
    if encoding.value == "reverse":
        return reverse_bytes(data)
    return encode(data, LineCode(encoding.value))


def decoded(encoding: Encoding, data: bytes) -> tuple[bytes, str]:
    """Return a received payload without its encoding, and a note about errors."""
    if encoding.value is None:
        return data, ""
    if encoding.value in ("invert", "reverse"):
        return encoded(encoding, data), ""
    result = decode(data, LineCode(encoding.value))
    note = f"  [{plural(result.errors, 'invalid symbol')}]" if result.errors else ""
    return from_bits(result.bits.replace("?", "0")), note


def packet_line(packet: Packet, encoding: Encoding, airtime: float = 0) -> str:
    """Return a single packet with its time; airtime in seconds is for sent ones."""
    data, note = decoded(encoding, packet.payload)
    first, *rest = hex_lines(data)
    lead = (
        f"{packet.direction.upper()} {clock(packet.timestamp)}  "
        f"{plural(len(packet.payload), 'byte')}"
    )
    if airtime:
        lead += f" in {format_milliseconds(round(airtime * 1000, 1))}"
    if not rest:
        return f"{lead}  {first}{note}"
    return "\n".join([lead + note, f"  {first}", *(f"  {line}" for line in rest)])


@dataclass(frozen=True)
class Column:
    """An additional column in a packet table; its title is as wide as its text."""

    title: str
    name: str
    show: Callable[[Any], str]

    def text(self, packet: Packet) -> str:
        """Return the packet's metadata of this name, aligned to the right."""
        value = packet.metadata.get(self.name)
        return f"{'' if value is None else self.show(value):>{len(self.title)}}"


# The firmware does not report the level of the packet itself.
LEVEL_AFTER = Column("dBm after", "rssi_after", lambda level: f"{level:.1f}")
CARRIER = Column("     MHz", "freq", format_megahertz)


class PacketTable:
    """Lay out numbered packets in rows that fit the available width."""

    def __init__(
        self,
        view: View | None = None,
        encoding: Encoding | None = None,
        columns: int = DEFAULT_COLUMNS,
        extras: tuple[Column, ...] = (),
        brief: bool = False,
    ):
        """Choose the columns; view and encoding only affect the display.

        brief shows one line of hex per packet, whatever its length.
        """
        self.brief = brief
        self.view = view or View("hex")
        self.encoding = encoding or Encoding("none")
        self.extras = extras
        titles = [PACKET_COLUMNS, *(column.title for column in extras), ""]
        lead = "  ".join(titles)
        self.header = f"{lead}Data"
        self.indent = " " * len(lead)
        self.previous: float | None = None
        # One column belongs to the scrollbar.
        self.room = max(columns - 1 - len(lead), 28)
        self.hex_width = next(
            (width for width in HEX_WIDTHS if 3 * width + 4 <= self.room), 8
        )
        self.bit_width = next(
            (width for width in BIT_WIDTHS if 9 * width - 1 <= self.room), 2
        )

    def payload(self, data: bytes, drate: float) -> list[str]:
        """Return already decoded data in the chosen view, one item per line."""
        if self.view == "bits":
            return [
                bit_text(data[start : start + self.bit_width])
                for start in range(0, max(len(data), 1), self.bit_width)
            ]
        if self.view == "pulses":
            return textwrap.wrap(pulse_text(data, drate), self.room) or [""]
        return hex_lines(data, self.hex_width)

    def row(self, packet: Packet, drate: float) -> str:
        """Return a packet's row, with the time since the previous one."""
        gap = ""
        if self.previous is not None:
            seconds = packet.timestamp - self.previous
            gap = f"{seconds * 1000:.0f}" if seconds < 1000 else format_seconds(seconds)
        self.previous = packet.timestamp
        data, note = decoded(self.encoding, packet.payload)
        cells = [
            f"{packet.number or '':>4}",
            clock(packet.timestamp),
            f"{gap:>6}",
            f"{packet.direction:<3}",
            f"{len(data):>3}",
            *(column.text(packet) for column in self.extras),
        ]
        if self.brief and len(data) > self.hex_width:
            # The length has its own column, so this only says that more follows.
            data, note = data[: self.hex_width], " \u2026" + note
        first, *rest = self.payload(data, drate)
        lines = ["  ".join([*cells, first]), *(self.indent + line for line in rest)]
        lines[-1] += note
        return "\n".join(lines)
