"""Jobs that receive packets: listen, discover, and scan.

Every packet goes into a capture of the project, also when it is not worth showing.
"""

import re
import textwrap
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

import rflib
from ctui import CommandValidationError

from ctrfcat.bits import (
    find_doubled_sync_words,
    find_pattern,
    find_sync_words,
    shift_left,
)
from ctrfcat.dongle import Checkpoint, Dongle
from ctrfcat.formatting import (
    CARRIER,
    LEVEL_AFTER,
    Column,
    Packet,
    PacketTable,
    bullets,
    decoded,
    plural,
)
from ctrfcat.jobs import POLL, Job
from ctrfcat.options import SYNC_WORDS, LowballLevel, View
from ctrfcat.recording import Session
from ctrfcat.settings import RadioSettings, check_range, rssi_dbm
from ctrfcat.units import format_dbm, format_megahertz, format_seconds

# Seconds between level measurements while a scan waits on a frequency.
LEVEL_INTERVAL = 0.05
KNOWN_SYNC_WORDS = {int(word, 16): use for word, use in SYNC_WORDS}
MAX_HITS = 5
MAX_ROWS = 15
BAR_WIDTH = 30


def signal_level(dongle: Dongle) -> float:
    """Return the level on the channel at this moment, in dBm."""
    return rssi_dbm(dongle.getRSSI()[0])


class ReceiveJob(Job):  # pylint: disable=abstract-method
    """A job with a packet table and a capture of its own."""

    activity = "listen"

    def __init__(
        self,
        app,
        *,
        name: str | None = None,
        view: View | None = None,
        extras: tuple[Column, ...] = (),
        **limits,
    ):
        """Prepare the table; with LEVEL_AFTER, the level is measured as well."""
        super().__init__(app, **limits)
        self.name = name
        self.table = PacketTable(view, app.encoding, app.pane.columns, extras)
        self.session: Session | None = None
        self.total = 0
        self.payloads: set[int] = set()

    @property
    def progress(self) -> str:
        """Return the number of packets for the status bar."""
        return f"{self.title}: {self.total} received"

    def summary(self) -> str:
        """Return packet counts, the time, and where the packets are."""
        parts = [f"{self.total or 'nothing'} received"]
        if self.total > 1:
            parts.append(f"{len(self.payloads)} different")
        parts.append(format_seconds(self.elapsed))
        if self.session and self.session.count:
            parts.append(f"saved as {self.session.name}")
        return ", ".join(parts)

    async def begin(
        self, radio: RadioSettings, action: str, remark: str = "", **details
    ) -> None:
        """Open the capture, and say what is happening where."""
        self.session = await self.app.recorder.begin(
            self.activity, self.name, radio, **details
        )
        self.app.recorder.job = self.session
        lines = [action, f"Recording as {self.session.name}. {self.ending}"]
        if remark:
            lines.append(textwrap.fill(remark, self.app.pane.columns - 1))
        if notes := radio.advice():
            lines.append(bullets(notes, self.app.pane.columns))
        self.app.pane.append("\n".join([*lines, self.table.header]))

    async def restore(self) -> None:
        """Undo what the job changed on the radio."""

    def conclusion(self) -> str:
        """Return the results to show at the end, if any."""
        return ""

    async def finish(self) -> None:
        """Restore the radio, close the capture, and show the results.

        A capture without packets disappears.
        """
        try:
            if self.app.connection.connected:
                await self.restore()
        finally:
            if self.session:
                await self.app.recorder.end(self.session)
            if text := self.conclusion():
                self.app.pane.append(text)

    async def take(self, packet: Packet) -> bool:
        """Record a packet, and return whether its payload is new."""
        if LEVEL_AFTER in self.table.extras:
            level = await self.app.connection.run(signal_level)
            packet.metadata["rssi_after"] = level
        await self.app.record(packet)
        self.total += 1
        key = hash(packet.payload)
        new = key not in self.payloads
        self.payloads.add(key)
        return new

    def row(self, packet: Packet, notes: list[str] | None = None) -> None:
        """Show a packet, followed by what was found in it."""
        radio = self.app.connection.require().settings
        self.table.encoding = self.app.encoding
        lines = [self.table.row(packet, radio.drate)]
        for note in notes or ():
            lines += [
                self.table.indent + line
                for line in textwrap.wrap(note, self.table.room)
            ]
        self.app.pane.append("\n".join(lines))


class ListenJob(ReceiveJob):
    """Show packets with the current settings, which may change meanwhile."""

    exclusive = False

    def __init__(
        self, app, *, unique: bool = False, silence: float | None = None, **options
    ):
        """unique shows each payload once; silence ends the job without packets."""
        super().__init__(app, **options)
        self.title = "Capture" if self.name else "Listen"
        self.activity = self.title.lower()
        self.unique = unique
        self.silence = silence
        self.was_idle = False

    async def prepare(self) -> None:
        """Receive from now on, also when the radio was idle."""
        self.was_idle = self.app.connection.require().mode == rflib.RFST_SIDLE
        radio = await self.app.connection.run(Dongle.start_receiving)
        await self.begin(radio, f"Listening on {radio.summary}")

    async def work(self) -> None:
        """Show packets until a limit is reached."""
        heard = 0.0
        while not self.expired():
            for packet in await self.app.receive(self._patience(heard)):
                heard = self.elapsed
                new = await self.take(packet)
                if new or not self.unique:
                    self.done += 1
                    self.row(packet)
                if self.expired():
                    return
            if self.silence is not None and self.elapsed - heard >= self.silence:
                self.stop(f"nothing received for {format_seconds(self.silence)}")

    def _patience(self, heard: float) -> float:
        """Return how long to wait for the next packet."""
        limits = [POLL]
        if self.duration is not None:
            limits.append(self.duration - self.elapsed)
        if self.silence is not None:
            limits.append(heard + self.silence - self.elapsed)
        return max(min(limits), 0)

    async def restore(self) -> None:
        """Be silent again if the radio was before."""
        if self.was_idle:
            await self.app.connection.run(Dongle.setModeIDLE)

    def sent(self, packet: Packet) -> bool:
        """Show a transmitted packet in its place between received ones."""
        self.row(packet)
        return True


class RegExp(str):
    """A regular expression for bytes; \\x7e and similar escapes work as usual."""

    label = "expression"

    def __new__(cls, text: str):
        """Compile text, or raise with the reason why that is not possible."""
        try:
            compiled = re.compile(text.encode("latin-1"), re.DOTALL)
        except (re.error, UnicodeEncodeError) as error:
            raise CommandValidationError(
                f"{cls.label} is not valid: {error}"
            ) from error
        instance = super().__new__(cls, text)
        instance.compiled = compiled
        return instance


@dataclass(frozen=True)
class Criteria:
    """What discover looks for. Bits count from the start of a block at zero."""

    sync_words: bool = False
    sensitivity: int = 4
    min_preamble: int = 2
    known: tuple[int, ...] = ()
    pattern: bytes = b""
    regexp: RegExp | None = None

    def __bool__(self) -> bool:
        """Return whether anything is looked for at all."""
        return bool(self.sync_words or self.known or self.pattern or self.regexp)

    @property
    def text(self) -> str:
        """Return the criteria as a sentence."""
        parts = []
        if self.sync_words:
            size = plural(self.min_preamble, "preamble byte")
            parts.append(f"words that follow at least {size}")
        if self.known:
            words = ", ".join(f"{word:04X}" for word in self.known)
            parts.append(f"sync word {words}")
        if self.pattern:
            parts.append(f"bytes {self.pattern.hex()}")
        if self.regexp:
            parts.append(f"matches of {self.regexp}")
        return f"Looking for {'; '.join(parts)}. Other packets are only counted."

    def matches(self, data: bytes) -> list[str]:
        """Return where known words, bytes, or the expression occur in data."""
        notes = []
        for word in self.known:
            if places := find_pattern(data, word.to_bytes(2, "big")):
                notes.append(f"sync word {word:04X} at {_places(places)}")
        if self.pattern and (places := find_pattern(data, self.pattern)):
            notes.append(f"{self.pattern.hex()} at {_places(places)}")
        if self.regexp:
            hits = [
                (8 * match.start() + shift, match.group())
                for shift in range(8)
                for match in self.regexp.compiled.finditer(shift_left(data, shift))
                if match.group()
            ]
            notes += [
                f"match at bit {bit}: {text.hex()}" for bit, text in hits[:MAX_HITS]
            ]
        return notes


def _places(bits: list[int]) -> str:
    """Return bit positions in words, without an endless list."""
    text = ", ".join(map(str, bits[:MAX_HITS]))
    more = ", and more" if len(bits) > MAX_HITS else ""
    return f"bit{'s' if len(bits) > 1 else ''} {text}{more}"


class LowballJob(ReceiveJob):  # pylint: disable=abstract-method
    """A job for which the receiver has no filters until it ends."""

    def __init__(self, app, *, level: LowballLevel, **options):
        """level decides like radio lowball which filters remain."""
        super().__init__(app, **options)
        self.level = level
        self.point: Checkpoint | None = None

    async def enter(self, change: Callable[[Dongle], None]) -> RadioSettings:
        """Remember all settings, change them, and start without old packets."""
        run = self.app.connection.run
        self.point = await run(Dongle.checkpoint)

        def begin(dongle: Dongle) -> RadioSettings:
            """Do both without another command in between."""
            change(dongle)
            return dongle.start_receiving()

        return await run(begin)

    async def restore(self) -> None:
        """Return to the settings from before."""
        if self.point:
            await self.app.connection.run(Dongle.rewind, self.point)


class DiscoverJob(LowballJob):
    """Receive without filters, and look for structure in what arrives."""

    title = "Discover"
    activity = "discover"

    def __init__(self, app, *, length: int, criteria: Criteria, **options):
        """length is the size of the received blocks."""
        super().__init__(app, **options)
        self.length = length
        self.criteria = criteria
        self.words: Counter[int] = Counter()
        self.twice: Counter[int] = Counter()
        self.places: Counter[int] = Counter()

    async def prepare(self) -> None:
        """Remove the receiver's filters, and say what is looked for."""
        radio = await self.enter(
            lambda dongle: dongle.lowball(self.level.value, length=self.length)
        )
        await self.begin(
            radio,
            f"Receiving on {radio.summary} with lowball level {self.level}",
            self.criteria.text if self.criteria else "",
            lowball=self.level.value,
        )

    async def work(self) -> None:
        """Show packets, or only those in which something was found."""
        while not self.expired():
            for packet in await self.app.receive(POLL):
                await self.take(packet)
                notes = self._examine(decoded(self.app.encoding, packet.payload)[0])
                if notes or not self.criteria:
                    self.done += 1
                    self.row(packet, notes)
                if self.expired():
                    return

    def _examine(self, data: bytes) -> list[str]:
        """Return what data contains, and count its possible sync words."""
        notes = []
        if self.criteria.sync_words:
            minimum = self.criteria.min_preamble
            twice = find_doubled_sync_words(data, minimum)
            words = find_sync_words(data, self.criteria.sensitivity, minimum)
            self.twice.update(twice)
            self.words.update({*words, *twice})
            for place, word in enumerate(words):
                self.places[word] += place
            if words:
                words.sort(key=lambda word: word not in KNOWN_SYNC_WORDS)
                names = " ".join(f"{word:04X}" for word in words)
                notes.append(f"possible sync words: {names}")
            if twice:
                names = " ".join(f"{word:04X}" for word in twice)
                notes.append(f"sent twice: {names}")
        return notes + self.criteria.matches(data)

    def ranking(self) -> list[int]:
        """Return possible sync words, the most likely first.

        Words sent twice are nearly certain. The others occur as often as their
        neighbors at other bit offsets, so words that are in wide use go first, and
        then the place in each packet decides.
        """
        return sorted(
            self.words,
            key=lambda word: (
                -self.twice[word],
                -self.words[word],
                word not in KNOWN_SYNC_WORDS,
                self.places[word] / self.words[word],
            ),
        )

    def conclusion(self) -> str:
        """Return a table of possible sync words, and offer them in completion."""
        if not self.words:
            return ""
        ranking = self.ranking()[:MAX_ROWS]
        self.app.sync_words.clear()
        self.app.sync_words.update({word: self.words[word] for word in ranking})
        rows = [
            "Possible sync words, most likely first:",
            "  Word  Packets  Twice  Bits              Known use",
        ]
        rows += [
            f"  {word:04X}  {self.words[word]:>7}  {self.twice[word] or '-':>5}  "
            f"{word:016b}  {KNOWN_SYNC_WORDS.get(word, '')}".rstrip()
            for word in ranking
        ]
        rows.append(
            f"Try them with modem set syncword {ranking[0]:04X} and modem set "
            "syncmode 15_of_16."
        )
        return "\n".join(rows)


@dataclass
class Activity:
    """What a scan found on one frequency."""

    packets: int = 0
    level: float | None = None

    def measure(self, level: float) -> None:
        """Keep the highest level."""
        self.level = level if self.level is None else max(self.level, level)


class ScanJob(LowballJob):
    """Listen on one frequency after the other, and report where packets arrive."""

    title = "Scan"
    activity = "scan"

    def __init__(
        self,
        app,
        *,
        freqs: list[float],
        dwell: float,
        drate: float,
        **options,
    ):
        """dwell is the time per frequency in seconds; done counts passes."""
        super().__init__(app, extras=(CARRIER,), **options)
        # Blocks are long, and what counts here is where they arrive.
        self.table.brief = True
        self.freqs = freqs
        self.dwell = dwell
        self.drate = drate
        self.freq = freqs[0]
        self.found: dict[float, Activity] = {}

    @property
    def progress(self) -> str:
        """Return the frequency and pass for the status bar."""
        return (
            f"Scan: pass {self.done + 1}, {format_megahertz(self.freq)} MHz, "
            f"{plural(self.total, 'packet')}"
        )

    async def prepare(self) -> None:
        """Remove the receiver's filters, and say what is scanned."""

        def change(dongle: Dongle) -> None:
            """Enter lowball with the data rate that a scan assumes."""
            check_range("freq", self.freqs[-1], dongle.mhz)
            drate = check_range("drate", self.drate, dongle.mhz)
            dongle.lowball(self.level.value)
            dongle.setMdmDRate(drate, dongle.mhz)
            dongle.setFreq(self.freq, dongle.mhz)

        radio = await self.enter(change)
        await self.begin(
            radio,
            f"Scanning {format_megahertz(self.freqs[0])} to "
            f"{format_megahertz(self.freqs[-1])} MHz in "
            f"{plural(len(self.freqs), 'step')} of {format_seconds(self.dwell)}",
            lowball=self.level.value,
        )

    async def work(self) -> None:
        """Go through all frequencies until a limit is reached."""
        while not self.expired():
            for self.freq in self.freqs:
                await self.app.connection.run(self._tune, self.freq)
                self.app.pane.refresh()
                await self._dwell(self.found.setdefault(self.freq, Activity()))
                if self.expired():
                    return
            self.done += 1
            self.app.pane.append(f"Pass {self.done} complete.\n{self.report()}")

    @staticmethod
    def _tune(dongle: Dongle, freq: float) -> None:
        """Change the frequency, and drop what arrived on the last one."""
        dongle.setFreq(freq, dongle.mhz)
        dongle.flush()
        dongle.snapshot()

    async def _dwell(self, activity: Activity) -> None:
        """Receive on one frequency, and measure its highest level at least once."""
        end = self.elapsed + self.dwell
        while not self.expired():
            activity.measure(await self.app.connection.run(signal_level))
            left = max(end - self.elapsed, 0)
            for packet in await self.app.receive(min(LEVEL_INTERVAL, left)):
                packet.metadata["freq"] = round(self.freq)
                await self.take(packet)
                activity.packets += 1
                self.row(packet)
            if self.elapsed >= end:
                return

    def report(self) -> str:
        """Return the most active frequencies as a table with bars."""
        ranking = sorted(
            (item for item in self.found.items() if item[1].level is not None),
            key=lambda item: (-item[1].packets, -item[1].level),
        )
        levels = [activity.level for _, activity in ranking]
        low, high = min(levels), max(levels)
        rows = ["      MHz  Packets  Peak level"]
        for freq, activity in ranking[:MAX_ROWS]:
            share = (activity.level - low) / (high - low) if high > low else 0
            blocks = "\u2588" * round(share * BAR_WIDTH)
            rows.append(
                f"{format_megahertz(freq):>9}  {activity.packets:>7}  "
                f"{format_dbm(activity.level):>10}  {blocks}".rstrip()
            )
        if len(ranking) > MAX_ROWS:
            rows.append(f"and {len(ranking) - MAX_ROWS} quieter frequencies")
        return "\n".join(rows)

    def conclusion(self) -> str:
        """Return the report on a pass that was interrupted."""
        measured = any(item.level is not None for item in self.found.values())
        return self.report() if measured and self.reason != "count reached" else ""
