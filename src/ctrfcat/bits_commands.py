"""Commands that work on payloads without the radio."""

import time

from ctui import Argument, CommandError, CommandResult, CompletionItem, command

from ctrfcat.analysis import checksum_text, common_checksums
from ctrfcat.bits import (
    LineCode,
    Whitening,
    decode,
    encode,
    find_checksums,
    find_doubled_sync_words,
    find_gap,
    find_manchester,
    find_repeats,
    find_sync_words,
    from_bits,
    invert,
    low_runs,
    picture,
    pulse_text,
    pulse_width_bits,
    reverse_all,
    reverse_bytes,
    section,
    shift_left,
    split_frames,
    whiten,
    xor,
)
from ctrfcat.core import RadioApp, complete_payloads
from ctrfcat.explore_commands import Sensitivity
from ctrfcat.formatting import Packet, aligned, plural
from ctrfcat.options import DATA_RATES
from ctrfcat.payloads import Payload, bit_text, hex_lines
from ctrfcat.receiving import KNOWN_SYNC_WORDS
from ctrfcat.suggestions import Suggestions, measured
from ctrfcat.units import Baud, Count, Integer, format_baud

MAX_FINDINGS = 20
MAX_GAPS = 8
DATA = Argument("Bytes as hex, text:..., or bits:...", completer=complete_payloads)
WIDTHS = (
    ("8", "One byte per line"),
    ("16", "Two bytes per line; Manchester bits form pairs of columns"),
    ("24", "Three symbols per bit, as many OOK remotes use"),
    ("64", "Long frames"),
)


class BitPosition(Integer):
    """A bit offset in a payload, starting at zero."""

    label = "position"
    minimum = 0


class Width(Integer):
    """Bits per line in a picture."""

    label = "width"
    minimum, maximum = 1, 512


class Seed(Integer):
    """The starting value of a whitening sequence."""

    label = "seed"
    minimum, maximum = 1, 0x1FF


def _count_bits(value: int) -> str:
    """Return a width in words."""
    return f"{value} bits per line"


def _suggest_ends(context) -> list[CompletionItem]:
    """Suggest the end of the payload that was entered before."""
    data = context.arguments.get("data")
    if data is None:
        return []
    return [CompletionItem(str(8 * len(data)), "End of the payload")]


def _suggest_gaps(context) -> list[CompletionItem]:
    """Suggest the longest runs of zeros in the payload that was entered before."""
    data = context.arguments.get("data")
    if data is None:
        return []
    runs = sorted(low_runs(data).items(), reverse=True)
    return [
        CompletionItem(str(length), f"This many zeros occur {plural(count, 'time')}")
        for length, count in runs[:MAX_GAPS]
    ]


class BitsCommands(RadioApp):
    """The bits command group."""

    def _result(self, data: bytes, note: str = "") -> CommandResult:
        """Show resulting bytes, and offer them for the next command."""
        self.remember(Packet(data, time.time(), "bits"))
        lines = hex_lines(data)
        return CommandResult.append("\n".join([*lines, *filter(None, [note])]))

    @command(name="bits show", arguments={"data": DATA})
    def bits_show(self, data: Payload):
        """Show bytes in every notation, also inverted and reversed."""
        rows = [
            ("Length", f"{plural(len(data), 'byte')}, {8 * len(data)} bits"),
            ("Hex", "\n".join(hex_lines(data))),
            ("Bits", bit_text(data)),
            ("Inverted", invert(data).hex()),
            ("Bits reversed", reverse_bytes(data).hex()),
            ("All reversed", reverse_all(data).hex()),
        ]
        width = max(len(name) for name, _ in rows) + 2
        return CommandResult.append(
            aligned((name, _wrapped(text, width)) for name, text in rows)
        )

    @command(name="bits invert", arguments={"data": DATA})
    def bits_invert(self, data: Payload):
        """Flip every bit."""
        return self._result(invert(data))

    @command(
        name="bits reverse",
        arguments={
            "data": DATA,
            "all": Argument(
                "Reverse the order of all bits, not only inside each byte",
                flags=("--all",),
            ),
        },
    )
    def bits_reverse(self, data: Payload, all: bool = False):
        """Reverse the bit order, for devices that send the low bit first."""
        # pylint: disable=redefined-builtin
        return self._result(reverse_all(data) if all else reverse_bytes(data))

    @command(
        name="bits shift",
        arguments={"data": DATA, "count": Argument("Bits to drop from the start")},
    )
    def bits_shift(self, data: Payload, count: Count = Count(1)):
        """Move data to the left, to correct where the bytes begin."""
        return self._result(shift_left(data, count))

    @command(
        name="bits xor",
        arguments={
            "data": DATA,
            "key": Argument(
                "Bytes that repeat over the data", completer=complete_payloads
            ),
        },
    )
    def bits_xor(self, data: Payload, key: Payload):
        """Combine data with a repeating key, or compare two payloads."""
        return self._result(xor(data, key))

    @command(
        name="bits whiten",
        arguments={
            "data": DATA,
            "algorithm": Whitening.argument("Whitening sequence", ("--algorithm",)),
            "seed": Argument("Starting value; all ones if omitted", flags=("--seed",)),
        },
    )
    def bits_whiten(
        self,
        data: Payload,
        algorithm: Whitening = Whitening("pn9"),
        seed: Seed | None = None,
    ):
        """Add or remove data whitening; both are the same operation."""
        return self._result(whiten(data, algorithm, seed or algorithm.seed))

    @command(
        name="bits encode",
        arguments={"data": DATA, "code": LineCode.argument("Line code")},
    )
    def bits_encode(self, data: Payload, code: LineCode = LineCode("manchester")):
        """Turn every bit into two symbols, or three with pwm.

        pwm makes 110 of a one, and 100 of a zero. Enter other timings symbol by
        symbol with bits:....
        """
        return self._result(encode(data, code))

    @command(
        name="bits decode",
        arguments={"data": DATA, "code": LineCode.argument("Line code")},
    )
    def bits_decode(self, data: Payload, code: LineCode = LineCode("manchester")):
        """Turn symbols back into bits; the better of both alignments is used."""
        try:
            result = decode(data, code)
        except ValueError as error:
            raise CommandError(str(error)) from error
        note = f"Starting at bit {result.offset}, {len(result.bits)} bits"
        if result.errors:
            note += f", {plural(result.errors, 'invalid symbol')} read as 0"
        if len(result.bits) % 8:
            note += f", {-len(result.bits) % 8} added at the end"
        decoded = from_bits(result.bits.replace("?", "0"))
        return self._result(decoded, f"{result.bits}\n{note}")

    @command(
        name="bits syncwords",
        arguments={
            "data": DATA,
            "sensitivity": Argument(
                "Candidates per preamble, in steps of two", flags=("--sensitivity",)
            ),
            "minpreamble": Argument(
                "Preamble bytes required", flags=("--minpreamble",)
            ),
        },
    )
    def bits_syncwords(
        self,
        data: Payload,
        sensitivity: Sensitivity = Sensitivity(4),
        minpreamble: Count = Count(2),
    ):
        """Find words that may be the sync word after a preamble."""
        twice = find_doubled_sync_words(data, minpreamble)
        words = find_sync_words(data, sensitivity, minpreamble)
        if not words and not twice:
            return CommandResult.append(
                f"No preamble of {plural(minpreamble, 'byte')} followed by a word"
            )
        # Sorting is stable, so other words stay in the order they were found.
        words = sorted(set(words) - set(twice), key=words.index)
        words = sorted(words, key=lambda word: word not in KNOWN_SYNC_WORDS)
        lines = [f"{word:04X}  sent twice, nearly certain" for word in twice]
        lines += [
            f"{word:04X}  {KNOWN_SYNC_WORDS.get(word, '')}".rstrip() for word in words
        ]
        return CommandResult.append(
            "\n".join(["Possible sync words, most likely first:", *lines])
        )

    @command(
        name="bits repeats",
        arguments={
            "data": DATA,
            "size": Argument("Shortest pattern in bits", flags=("--size",)),
        },
    )
    def bits_repeats(self, data: Payload, size: Count = Count(64)):
        """Find bit patterns that occur twice, at any alignment."""
        try:
            found = find_repeats(data, size)
        except ValueError as error:
            raise CommandError(str(error)) from error
        if not found:
            return CommandResult.append(f"No pattern of {size} bits occurs twice")
        lines = [
            f"bits {item.first} and {item.second}, {item.length} long, "
            f"{item.second - item.first} apart: {item.data.hex()}"
            for item in found[:MAX_FINDINGS]
        ]
        if len(found) > MAX_FINDINGS:
            lines.append(f"and {len(found) - MAX_FINDINGS} more")
        return CommandResult.append("\n".join(lines))

    @command(
        name="bits frames",
        arguments={
            "data": DATA,
            "gap": Argument(
                "Zeros that separate frames; found in the data if omitted",
                completer=Suggestions(_suggest_gaps),
                flags=("--gap",),
            ),
        },
    )
    def bits_frames(self, data: Payload, gap: Count | None = None):
        """Split what an OOK remote sent into frames, at the pauses between them."""
        pause = gap or find_gap([data])
        if not pause:
            raise CommandError(
                "No pause is much longer than the others; use --gap to say how many "
                "zeros separate frames"
            )
        frames = split_frames(data, pause)
        if not frames:
            raise CommandError("The data is all zeros")
        lines = [f"Frames with {pause} or more zeros between them:"]
        shown = set()
        for frame in frames:
            payload = from_bits(frame.bits)
            lines.append(
                f"From bit {frame.start}, {len(frame.bits)} bits: {payload.hex()}"
            )
            code = "" if frame.bits in shown else pulse_width_bits(frame.bits)
            if code:
                lines.append(f"  pulse widths: {code}")
            shown.add(frame.bits)
            self.remember(Packet(payload, time.time(), "bits"))
        return CommandResult.append("\n".join(lines))

    @command(
        name="bits manchester",
        arguments={
            "data": DATA,
            "minbytes": Argument(
                "Shortest encoded stretch in bytes", flags=("--minbytes",)
            ),
        },
    )
    def bits_manchester(self, data: Payload, minbytes: Count = Count(10)):
        """Find stretches of valid Manchester code at any alignment."""
        found = find_manchester(data, minbytes)
        if not found:
            return CommandResult.append(
                f"No Manchester code of {plural(minbytes, 'byte')}; try --minbytes "
                "with a smaller number"
            )
        lines = []
        for start, bits in found[:MAX_FINDINGS]:
            lines += [
                f"From bit {start}, {len(bits)} bits: {bits}",
                f"  {hex_lines(from_bits(bits))[0]}",
            ]
        return CommandResult.append("\n".join(lines))

    @command(
        name="bits section",
        arguments={
            "data": DATA,
            "start": Argument("First bit, starting at 0"),
            "end": Argument(
                "Bit after the last one", completer=Suggestions(_suggest_ends)
            ),
        },
    )
    def bits_section(self, data: Payload, start: BitPosition, end: BitPosition):
        """Cut out some bits, and move them to the start of a byte."""
        try:
            return self._result(section(data, start, end))
        except ValueError as error:
            raise CommandError(str(error)) from error

    @command(
        name="bits picture",
        arguments={
            "data": DATA,
            "width": Argument(
                "Bits per line",
                completer=measured(Width, _count_bits, WIDTHS),
                flags=("--width",),
            ),
        },
    )
    def bits_picture(self, data: Payload, width: Width = Width(32)):
        """Draw bits as blocks; columns line up when the width fits the data."""
        return CommandResult.append(picture(data, width))

    @command(
        name="bits pulses",
        arguments={
            "data": DATA,
            "drate": Argument(
                "Data rate the bytes were received with; the current one if omitted",
                completer=measured(Baud, format_baud, DATA_RATES),
                flags=("--drate",),
            ),
        },
    )
    def bits_pulses(self, data: Payload, drate: Baud | None = None):
        """Show how long the signal is high and low, in microseconds."""
        radio = self.connection.dongle and self.connection.dongle.settings
        if drate is None and not radio:
            raise CommandError("Without a dongle, use --drate to give the data rate")
        rate = drate or radio.drate
        return CommandResult.append(
            f"{pulse_text(data, rate)}\nPositive is high; at {format_baud(rate)}"
        )

    @command(
        name="bits checksum",
        arguments={
            "data": Argument(
                "One payload, or several separated by commas",
                completer=complete_payloads,
            )
        },
    )
    def bits_checksum(self, data: list[Payload]):
        """Find a sum or CRC that explains the last bytes.

        Give several different payloads to rule out coincidences. A match for one
        payload alone is often one.
        """
        several = len(set(data)) > 1
        matches = common_checksums(data) if several else find_checksums(data[0])
        if not matches:
            return CommandResult.append("No known checksum fits")
        lines = [checksum_text(match) for match in matches]
        if not several:
            lines.append("Confirm this with other payloads, separated by commas")
        return CommandResult.append("\n".join(lines))


def _wrapped(text: str, indent: int) -> str:
    """Return text whose further lines are indented like the first."""
    return text.replace("\n", "\n" + " " * indent)
