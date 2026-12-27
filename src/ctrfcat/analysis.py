"""Statistics that help to understand a protocol from captured packets."""

import statistics
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from ctrfcat.bits import (
    ChecksumMatch,
    find_checksums,
    find_gap,
    from_bits,
    pulse_width_bits,
    split_frames,
)
from ctrfcat.formatting import Packet, plural
from ctrfcat.payloads import ascii_view
from ctrfcat.units import format_milliseconds, format_seconds

MAX_PAYLOADS = 10
MAX_LENGTHS = 6
MAX_COLUMNS = 32
MAX_FRAMES = 6
# Shorter frames than this repeat by chance.
MIN_FRAME_BITS = 16
# Fewer packets than this say little about which bytes change.
ENOUGH = 3
# A one-byte checksum fits two different payloads by chance once in 65536 tries.
MIN_CHECKED = 2


@dataclass(frozen=True)
class ByteColumn:
    """How one byte position behaves in packets of the same length."""

    position: int
    values: tuple[int, ...]

    @property
    def constant(self) -> bool:
        """Return whether every packet has the same value here."""
        return len(set(self.values)) == 1

    @property
    def counting(self) -> bool:
        """Return whether the value goes up by the same small step each time."""
        steps = {(b - a) & 0xFF for a, b in zip(self.values, self.values[1:])}
        return len(steps) == 1 and 0 < min(steps) < 16

    @property
    def text(self) -> str:
        """Return the behavior in words."""
        if self.constant:
            return "constant"
        if self.counting:
            return "counts up"
        different = set(self.values)
        if len(different) <= 4:
            return f"one of {' '.join(f'{value:02x}' for value in sorted(different))}"
        return f"{len(different)} values"


def byte_columns(payloads: list[bytes]) -> list[ByteColumn]:
    """Compare payloads of equal length position by position, in order."""
    return [
        ByteColumn(position, tuple(values))
        for position, values in enumerate(zip(*payloads))
    ]


def common_checksums(payloads: Iterable[bytes]) -> list[ChecksumMatch]:
    """Return checksums that explain the end of every different payload.

    A checksum that fits a single payload is often a coincidence. Different payloads
    rule that out quickly.
    """
    different = list(dict.fromkeys(payloads))
    if len(different) < MIN_CHECKED:
        return []
    matches = find_checksums(different[0])
    for payload in different[1:]:
        if not matches:
            break
        found = find_checksums(payload)
        matches = [match for match in matches if match in found]
    return matches


def checksum_text(match: ChecksumMatch) -> str:
    """Return a checksum with what it covers."""
    text = match.name
    if match.order:
        text += f", {match.order}"
    if match.start:
        text += f", without the first {plural(match.start, 'byte')}"
    return text


def interval_text(packets: list[Packet]) -> str:
    """Return the times between packets, which reveal polling and repetition."""
    gaps = [
        (later.timestamp - earlier.timestamp) * 1000
        for earlier, later in zip(packets, packets[1:])
    ]
    if not gaps:
        return "-"
    values = min(gaps), statistics.median(gaps), max(gaps)
    shortest, median, longest = (format_milliseconds(round(gap, 1)) for gap in values)
    return f"shortest {shortest}, median {median}, longest {longest}"


def statistics_rows(packets: list[Packet]) -> list[tuple[str, str]]:
    """Return label and text for counts, sizes, and timing."""
    directions = Counter(packet.direction for packet in packets)
    sizes = Counter(len(packet.payload) for packet in packets)
    common = ", ".join(
        f"{size} ({count}x)" for size, count in sizes.most_common(MAX_LENGTHS)
    )
    more = len(sizes) - MAX_LENGTHS
    payloads = {packet.payload for packet in packets}
    return [
        (
            "Packets",
            ", ".join(f"{count} {name}" for name, count in directions.most_common()),
        ),
        (
            "Duration",
            format_seconds(packets[-1].timestamp - packets[0].timestamp),
        ),
        ("Intervals", interval_text(packets)),
        ("Lengths", common + (f", and {more} others" if more > 0 else "")),
        ("Different payloads", str(len(payloads))),
    ]


def payload_table(payloads: list[bytes]) -> str:
    """Return the most frequent payloads with how often each occurred."""
    counts = Counter(payloads)
    lines = ["Most frequent payloads"]
    for payload, count in counts.most_common(MAX_PAYLOADS):
        text = f"{payload[:MAX_COLUMNS].hex()}  |{ascii_view(payload[:MAX_COLUMNS])}|"
        if len(payload) > MAX_COLUMNS:
            text += f" and {plural(len(payload) - MAX_COLUMNS, 'more byte')}"
        lines.append(f"  {count:>5}x  {text}")
    if len(counts) > MAX_PAYLOADS:
        lines.append(f"  and {len(counts) - MAX_PAYLOADS} others")
    return "\n".join(lines)


def frame_table(payloads: list[bytes]) -> str:
    """Return frames that occur repeatedly between pauses, or an empty string.

    Without a sync word, the packets of an OOK remote begin anywhere in a frame. They
    all differ, and only their frames show that the same code was sent.
    """
    gap = find_gap(payloads)
    if not gap:
        return ""
    counts = Counter(
        frame.bits
        for payload in payloads
        for frame in split_frames(payload, gap)
        if len(frame.bits) >= MIN_FRAME_BITS
    )
    lines = [f"Repeated frames, with pauses of {gap} or more zeros between them"]
    for bits, count in counts.most_common(MAX_FRAMES):
        if count > 1:
            lines.append(f"  {count:>5}x  {len(bits)} bits: {from_bits(bits).hex()}")
            if code := pulse_width_bits(bits):
                lines.append(f"{'':>9} pulse widths: {code}")
    return "\n".join(lines) if len(lines) > 1 else ""


def structure_table(payloads: list[bytes]) -> str:
    """Return which bytes change, for the most common length.

    Protocols show their fields this way: constant bytes are sync words, addresses,
    or lengths, and changing ones are counters, data, or checksums.
    """
    sizes = Counter(map(len, payloads))
    size, count = sizes.most_common(1)[0]
    same = [payload for payload in payloads if len(payload) == size]
    if count < ENOUGH or len(set(same)) < 2 or not size:
        return ""
    columns = byte_columns(same)
    lines = [f"Bytes of the {count} packets with {plural(size, 'byte')}"]
    start = 0
    while start < size:
        text = columns[start].text
        end = start
        while text == "constant" and end + 1 < size and columns[end + 1].constant:
            end += 1
        place = str(start) if start == end else f"{start}-{end}"
        if text == "constant":
            text += f"  {same[0][start : end + 1][:MAX_COLUMNS].hex()}"
        lines.append(f"  {place:>7}  {text}")
        start = end + 1
    if len(lines) > MAX_COLUMNS + 1:
        lines = [*lines[: MAX_COLUMNS + 1], "  and more"]
    return "\n".join(lines)


def checksum_lines(payloads: list[bytes]) -> str:
    """Return checksums that fit all payloads, or an empty string."""
    matches = common_checksums(payloads)
    if not matches:
        return ""
    return "\n".join(
        [
            "Possible checksum, the same for every payload",
            *(f"  {checksum_text(match)}" for match in matches[:MAX_LENGTHS]),
        ]
    )
