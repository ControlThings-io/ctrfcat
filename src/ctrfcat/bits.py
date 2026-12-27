"""Bit-level analysis of radio payloads, without a dongle.

These functions cover rflib.bits, which RfCat's shell offers for the same work.
They are written fresh rather than called there because rflib 2.0.1's versions
print while they work and, for some inputs, drop the last byte, fail on Python 3,
or never return. All bit strings are most significant bit first.
"""

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import groupby, pairwise

from ctrfcat.suggestions import Choice, Option

MAX_REPEAT_BITS = 32_768
# A pause between frames has at least this many zeros, and lasts at least this many
# times longer than the next shorter run of zeros.
MIN_GAP = 8
GAP_RATIO = 3
# Lengths that occur less often than this, compared to the pauses, are left out.
USUAL = 0.2
# Fewer pulses than this say little about how bits are encoded.
MIN_PULSES = 8


def to_bits(data: bytes) -> str:
    """Return data as a string of ones and zeros."""
    return "".join(f"{byte:08b}" for byte in data)


def from_bits(bits: str) -> bytes:
    """Return a string of ones and zeros as bytes, zero-padding the last byte."""
    bits += "0" * (-len(bits) % 8)
    return int(bits, 2).to_bytes(len(bits) // 8, "big") if bits else b""


def invert(data: bytes) -> bytes:
    """Return data with every bit flipped."""
    return bytes(byte ^ 0xFF for byte in data)


def reverse_bytes(data: bytes) -> bytes:
    """Return data with the bit order reversed inside each byte."""
    return bytes(int(f"{byte:08b}"[::-1], 2) for byte in data)


def reverse_all(data: bytes) -> bytes:
    """Return data with its entire bit order reversed."""
    return from_bits(to_bits(data)[::-1])


def shift_left(data: bytes, count: int) -> bytes:
    """Return data moved count bits to the left, filling with zeros."""
    bits = to_bits(data)
    count = min(count, len(bits))
    return from_bits(bits[count:] + "0" * count)


def xor(data: bytes, key: bytes) -> bytes:
    """Return data combined with a repeating key."""
    if not key:
        raise ValueError("the XOR key cannot be empty")
    return bytes(byte ^ key[index % len(key)] for index, byte in enumerate(data))


def balance(data: bytes) -> float:
    """Return the balance of ones and zeros, from near 0 (constant) to 1 (even).

    This is the measure rflib calls entropy and uses to ignore idle runs.
    """
    bits = to_bits(data)
    counts = bits.count("0"), bits.count("1")
    return (min(counts) + 1) / (max(counts) + 1)


def section(data: bytes, start: int, end: int) -> bytes:
    """Return the bits from start up to end, realigned to a byte boundary."""
    length = len(data) * 8
    if not 0 <= start < end <= length:
        raise ValueError(f"The data has {length} bits; start must be before end")
    return from_bits(to_bits(data)[start:end])


def find_pattern(data: bytes, pattern: bytes) -> list[int]:
    """Return every bit offset where pattern occurs, at any alignment."""
    bits, wanted = to_bits(data), to_bits(pattern)
    offsets, position = [], bits.find(wanted)
    while position != -1:
        offsets.append(position)
        position = bits.find(wanted, position + 1)
    return offsets


def picture(data: bytes, width: int) -> str:
    """Return the bits as rows of blocks, so a repeating frame lines up.

    Try widths until columns appear; that width is the frame or symbol length.
    """
    bits = to_bits(data).replace("1", "\u2588").replace("0", "\u00b7")
    return "\n".join(
        f"{start:>5}  {bits[start:start + width]}"
        for start in range(0, len(bits), width)
    )


class Whitening(Choice):
    """Pseudo-random sequences used to whiten packets."""

    label = "algorithm"
    options = (
        Option("pn9", "pn9", "TI's 9-bit sequence, used by CC11xx data whitening"),
        Option("pn7-msb", "pn7-msb", "rflib's 7-bit register, high bit first"),
        Option("pn7-lsb", "pn7-lsb", "rflib's 7-bit register, low bit first"),
    )

    @property
    def seed(self) -> int:
        """Return the sequence's usual starting value."""
        return 0x1FF if self == "pn9" else 0x7F


def _whitening_bytes(algorithm: str, seed: int) -> Iterator[int]:
    """Yield the byte sequence for an algorithm."""
    if algorithm == "pn9":
        register = seed & 0x1FF
        while True:
            yield register & 0xFF
            for _ in range(8):
                feedback = (register ^ (register >> 5)) & 1
                register = (register >> 1) | (feedback << 8)
    register = seed & 0x7F
    while True:
        value = 0
        for index in range(8):
            bit = register >> 6
            value |= bit << (index if algorithm == "pn7-lsb" else 7 - index)
            register = ((register << 1) & 0x7F) | (((register >> 3) ^ bit) & 1)
        yield value


def whiten(data: bytes, algorithm: str = "pn9", seed: int = 0x1FF) -> bytes:
    """Return data combined with a whitening sequence; applying it twice undoes it."""
    sequence = _whitening_bytes(algorithm, seed)
    return bytes(byte ^ next(sequence) for byte in data)


class LineCode(Choice):
    """Line codes that this module can encode and decode."""

    label = "line code"
    options = (
        Option("manchester", "manchester", "1 is high-low, 0 is low-high"),
        Option("manchester-ieee", "manchester-ieee", "1 is low-high, 0 is high-low"),
        Option("differential", "differential", "0 changes at the start of a bit"),
        Option("biphase-mark", "biphase-mark", "1 changes in the middle of a bit"),
        Option("pwm", "pwm", "OOK remotes: long high pulse is 1, short is 0"),
    )


@dataclass(frozen=True)
class Decoded:
    """Decoded bits, where decoding started, and how many symbols were invalid."""

    bits: str
    offset: int = 0
    errors: int = 0


def encode(data: bytes, scheme: str) -> bytes:
    """Return data encoded with a line code.

    Every bit becomes two symbols, and three with pwm: 110 for 1, and 100 for 0.
    """
    bits = to_bits(data)
    if scheme == "pwm":
        return from_bits("".join("110" if bit == "1" else "100" for bit in bits))
    if scheme in ("manchester", "manchester-ieee"):
        one = "10" if scheme == "manchester" else "01"
        return from_bits("".join(one if bit == "1" else one[::-1] for bit in bits))
    # Both remaining codes always change at a bit boundary; they differ in which
    # value adds a second change in the middle of the bit.
    level, symbols = "0", []
    for bit in bits:
        if scheme == "biphase-mark" or bit == "0":
            level = _flip(level)
        symbols.append(level)
        if scheme == "differential" or bit == "1":
            level = _flip(level)
        symbols.append(level)
    return from_bits("".join(symbols))


def decode(data: bytes, scheme: str) -> Decoded:
    """Return the best decoding of data, trying both half-bit alignments."""
    symbols = to_bits(data)
    if scheme == "pwm":
        return _decode_pwm(symbols)
    decoder = (
        _decode_transitions
        if scheme in ("differential", "biphase-mark")
        else _decode_manchester
    )
    return min(
        (decoder(symbols, offset, scheme) for offset in (0, 1)),
        key=lambda result: (result.errors, result.offset),
    )


def _flip(level: str) -> str:
    """Return the opposite symbol."""
    return "1" if level == "0" else "0"


def _decode_manchester(symbols: str, offset: int, scheme: str) -> Decoded:
    """Decode mid-bit transitions, marking invalid pairs with a question mark."""
    one = "10" if scheme == "manchester" else "01"
    values = {one: "1", one[::-1]: "0"}
    bits = "".join(
        values.get(symbols[index : index + 2], "?")
        for index in range(offset, len(symbols) - 1, 2)
    )
    return Decoded(bits, offset, bits.count("?"))


def _decode_transitions(symbols: str, offset: int, scheme: str) -> Decoded:
    """Decode codes that carry data in where the level changes.

    The level before the first symbol is unknown and assumed low. That can only
    affect the first differential bit; biphase-mark does not depend on it.
    """
    bits, errors, previous = [], 0, symbols[offset - 1] if offset else ""
    for index in range(offset, len(symbols) - 1, 2):
        first, second = symbols[index], symbols[index + 1]
        if scheme == "biphase-mark":
            errors += first == previous
            bits.append("1" if first != second else "0")
        else:
            errors += first == second
            bits.append("0" if first != (previous or "0") else "1")
        previous = second
    return Decoded("".join(bits), offset, errors)


def run_lengths(bits: str) -> list[tuple[str, int]]:
    """Return consecutive equal bits as (value, count) pairs."""
    return [(value, len(list(group))) for value, group in groupby(bits)]


def _decode_pwm(symbols: str) -> Decoded:
    """Decode pulse widths by splitting high pulses into short and long."""
    pulses = [count for value, count in run_lengths(symbols) if value == "1"]
    if len(set(pulses)) < 2:
        raise ValueError("PWM needs both short and long high pulses")
    threshold = (min(pulses) + max(pulses)) / 2
    return Decoded(
        "".join("1" if count > threshold else "0" for count in pulses),
        symbols.find("1"),
    )


def pulse_text(data: bytes, drate: float) -> str:
    """Return high and low durations in microseconds, such as +625 -208.

    Positive numbers are carrier or the higher tone, as in Flipper Zero and rtl_433
    pulse data. drate is the symbol rate the data was received at.
    """
    symbol = 1e6 / drate
    return " ".join(
        f"{'+' if value == '1' else '-'}{round(count * symbol)}"
        for value, count in run_lengths(to_bits(data))
    )


@dataclass(frozen=True)
class Frame:
    """The symbols between two pauses, and where they start in the payload."""

    start: int
    bits: str


def low_runs(data: bytes) -> Counter[int]:
    """Return how often each number of zeros stands between two ones."""
    bits = to_bits(data).strip("0")
    return Counter(count for value, count in run_lengths(bits) if value == "0")


def find_gap(payloads: Iterable[bytes]) -> int:
    """Return how many zeros separate frames at least, or 0 if no pause stands out.

    Remotes repeat a short frame, with pauses that last much longer than any low
    pulse inside it. In a recording without a sync word these pauses are the only
    way to tell where a frame begins. Rare lengths don't count: they come from noise,
    or are the silence until a button is pressed again.
    """
    runs = sum((low_runs(data) for data in payloads), Counter())
    most = max(
        (count for length, count in runs.items() if length >= MIN_GAP), default=0
    )
    usual = [length for length in sorted(runs) if runs[length] >= most * USUAL]
    gaps = [
        (runs[longer], longer)
        for shorter, longer in pairwise(usual)
        if longer >= MIN_GAP and longer >= GAP_RATIO * shorter
    ]
    if not gaps:
        return 0
    _, gap = max(gaps)
    # Pauses vary a little.
    return min(length for length in runs if length > gap / 2)


def split_frames(data: bytes, gap: int) -> list[Frame]:
    """Return what stands between runs of gap or more zeros."""
    bits = to_bits(data)
    # Expressions only count so far, and a longer gap than the data is no different.
    pattern = rf"1(?:0{{0,{min(gap - 1, len(bits))}}}1)*"
    return [Frame(match.start(), match.group()) for match in re.finditer(pattern, bits)]


def pulse_width_bits(frame: str) -> str:
    """Return the bits of a frame that uses pulse widths, or an empty string.

    Remotes with PT2262, EV1527, and similar chips spend the same time on every bit:
    a short pause follows a long pulse, and a long one follows a short pulse. This
    tells them from other codes, for which pulse widths would give wrong bits.
    """
    runs = [count for _, count in run_lengths(frame)]
    pulses, periods = runs[::2], [sum(pair) for pair in zip(runs[::2], runs[1::2])]
    if (
        len(periods) < MIN_PULSES
        or max(periods) - min(periods) > max(periods) / 4
        or max(pulses) < 2 * min(pulses)
    ):
        return ""
    return _decode_pwm(frame).bits


def find_sync_words(
    data: bytes, sensitivity: int = 4, min_preamble: int = 2
) -> list[int]:
    """Return possible 16-bit sync words that follow a preamble in raw data.

    min_preamble is the number of alternating preamble bytes required. The exact
    end of a preamble is ambiguous when the sync word continues its pattern, so
    the result holds 2 * sensitivity candidates per preamble, most likely first.
    The arguments mean the same as in rflib's findSyncWord.
    """
    words: list[int] = []
    bits = to_bits(data)
    for end in _preamble_ends(bits, min_preamble * 8):
        for back in range(min(2 * sensitivity, 17)):
            start = end - back
            if start >= 0 and start + 16 <= len(bits):
                word = int(bits[start : start + 16], 2)
                if word not in words:
                    words.append(word)
    return words


def find_doubled_sync_words(data: bytes, min_preamble: int = 2) -> list[int]:
    """Return 16-bit words that appear twice in a row right after a preamble.

    Radios in 30-of-32 mode send the sync word twice, which removes the guesswork
    about where it starts.
    """
    words: list[int] = []
    bits = to_bits(data)
    for end in _preamble_ends(bits, min_preamble * 8):
        for start in range(max(end - 16, 0), end + 1):
            word = bits[start : start + 16]
            if (
                len(word) == 16
                and word == bits[start + 16 : start + 32]
                and int(word, 2) not in (0xAAAA, 0x5555, *words)
            ):
                words.append(int(word, 2))
    return words


def _preamble_ends(bits: str, minimum: int) -> Iterator[int]:
    """Yield the position after each run of at least minimum alternating bits."""
    start = 0
    for index in range(1, len(bits) + 1):
        if index < len(bits) and bits[index] != bits[index - 1]:
            continue
        if index - start >= minimum:
            yield index
        start = index


@dataclass(frozen=True)
class Repeat:
    """A bit pattern found at two positions."""

    first: int
    second: int
    length: int
    data: bytes


def find_repeats(
    data: bytes, size: int = 64, min_entropy: float = 0.07
) -> list[Repeat]:
    """Return non-overlapping bit patterns of at least size bits that occur twice.

    min_entropy skips idle runs such as all zeros. Work is quadratic in the worst
    case, so input is limited to MAX_REPEAT_BITS bits.
    """
    bits = to_bits(data)
    if size < 8:
        raise ValueError("the pattern size must be at least 8 bits")
    if len(bits) > MAX_REPEAT_BITS:
        raise ValueError(f"repeat search is limited to {MAX_REPEAT_BITS // 8} bytes")
    results, first = [], 0
    while first + 2 * size <= len(bits):
        second = bits.find(bits[first : first + size], first + size)
        if second == -1:
            first += 1
            continue
        length = size
        while (
            second + length < len(bits)
            and first + length < second
            and bits[first + length] == bits[second + length]
        ):
            length += 1
        found = from_bits(bits[first : first + length])
        if balance(found) > min_entropy:
            results.append(Repeat(first, second, length, found))
            first += length
        else:
            first += 1
    return results


def find_manchester(data: bytes, min_bytes: int = 10) -> list[tuple[int, str]]:
    """Return (bit offset, decoded bits) for each long valid Manchester stretch.

    min_bytes is the encoded length required, which rejects chance matches.
    """
    symbols, results = to_bits(data), []
    for offset in (0, 1):
        start = offset
        for index in range(offset, len(symbols) + 1, 2):
            pair = symbols[index : index + 2]
            if len(pair) == 2 and pair[0] != pair[1]:
                continue
            if index - start >= min_bytes * 8:
                bits = _decode_manchester(symbols[start:index], 0, "manchester").bits
                if len(set(bits)) > 1:
                    results.append((start, bits))
            start = index + 2
    return sorted(results)


@dataclass(frozen=True)
class Crc:
    """A CRC definition in the usual width/poly/init/refin/refout/xorout form."""

    name: str
    width: int
    poly: int
    init: int
    reflected: bool
    xorout: int = 0

    def compute(self, data: bytes) -> int:
        """Return the CRC of data."""
        register, top = self.init, 1 << (self.width - 1)
        mask = (1 << self.width) - 1
        for byte in reverse_bytes(data) if self.reflected else data:
            register ^= byte << (self.width - 8)
            for _ in range(8):
                register = (register << 1) ^ (self.poly if register & top else 0)
            register &= mask
        if self.reflected:
            register = int(f"{register:0{self.width}b}"[::-1], 2)
        return register ^ self.xorout


CRCS = (
    Crc("CRC-8/SMBUS", 8, 0x07, 0x00, False),
    Crc("CRC-8/ITU", 8, 0x07, 0x00, False, 0x55),
    Crc("CRC-8/MAXIM", 8, 0x31, 0x00, True),
    Crc("CRC-8/NRSC-5", 8, 0x31, 0xFF, False),
    Crc("CRC-8/LTE", 8, 0x9B, 0x00, False),
    Crc("CRC-8/SAE-J1850", 8, 0x1D, 0xFF, False, 0xFF),
    Crc("CRC-8/DVB-S2", 8, 0xD5, 0x00, False),
    Crc("CRC-16/CC11xx", 16, 0x8005, 0xFFFF, False),
    Crc("CRC-16/UMTS", 16, 0x8005, 0x0000, False),
    Crc("CRC-16/ARC", 16, 0x8005, 0x0000, True),
    Crc("CRC-16/MODBUS", 16, 0x8005, 0xFFFF, True),
    Crc("CRC-16/XMODEM", 16, 0x1021, 0x0000, False),
    Crc("CRC-16/CCITT-FALSE", 16, 0x1021, 0xFFFF, False),
    Crc("CRC-16/KERMIT", 16, 0x1021, 0x0000, True),
    Crc("CRC-16/X-25", 16, 0x1021, 0xFFFF, True, 0xFFFF),
    Crc("CRC-16/EN-13757", 16, 0x3D65, 0x0000, False, 0xFFFF),
    Crc("CRC-16/DNP", 16, 0x3D65, 0x0000, True, 0xFFFF),
)


@dataclass(frozen=True)
class ChecksumMatch:
    """A checksum that explains the last bytes of a payload."""

    name: str
    start: int
    order: str


def find_checksums(data: bytes, max_skip: int = 3) -> list[ChecksumMatch]:
    """Return checksums whose value equals the payload's final byte or two.

    Protocols often leave a length or address byte out of the calculation, so up
    to max_skip leading bytes are skipped. One-byte matches appear by chance once
    in 256 tries; confirm them against other packets.
    """
    matches = []
    for start in range(max_skip + 1):
        body = data[start:-1]
        if len(body) >= 2:
            total = sum(body) & 0xFF
            simple = {
                "sum of bytes": total,
                "negated sum of bytes": -total & 0xFF,
                "inverted sum of bytes": total ^ 0xFF,
                "XOR of bytes": _xor_all(body),
            }
            matches += [
                ChecksumMatch(name, start, "")
                for name, value in simple.items()
                if value == data[-1]
            ]
        for crc in CRCS:
            size = crc.width // 8
            body, trailer = data[start:-size], data[-size:]
            if len(body) < 2:
                continue
            value = crc.compute(body)
            if value == int.from_bytes(trailer, "big"):
                order = "high byte first" if size == 2 else ""
                matches.append(ChecksumMatch(crc.name, start, order))
            elif size == 2 and value == int.from_bytes(trailer, "little"):
                matches.append(ChecksumMatch(crc.name, start, "low byte first"))
    return matches


def _xor_all(data: bytes) -> int:
    """Return the XOR of every byte."""
    result = 0
    for byte in data:
        result ^= byte
    return result
