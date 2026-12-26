"""A spectrum display that works in every terminal.

RfCat opens a Qt window for this. The chart here uses block characters instead: bars
for the latest sweep, lines for the highest level so far, and a waterfall for the
seconds before. One shade per level and a list of peaks carry the same information
as color would.
"""

import math
import statistics
import textwrap

import rflib
from ctui import CommandError

from ctrfcat.dongle import Checkpoint, Dongle
from ctrfcat.formatting import plural
from ctrfcat.jobs import POLL, Job
from ctrfcat.settings import RadioSettings, band_text, check_range, rssi_dbm
from ctrfcat.units import format_hertz, format_megahertz, format_seconds

# Seconds without a sweep until the dongle counts as stuck. The longest takes 0.5 s.
SILENCE = 5
DRAW_INTERVAL = 0.1
SLICE_SECONDS = 1
FLOOR, CEILING = -110, -30
BLOCKS = " \u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588"
SHADES = " \u2591\u2592\u2593\u2588"
HOLD = "\u2500"
AXIS_WIDTH = 7
# Columns between two frequency labels, at least.
TICK_DISTANCE = 10
# Heights that give every row a round number of dB, and the lines around the plot.
PLOT_ROWS = (16, 8)
SMALLEST_PLOT = 5
OTHER_ROWS = 7
MIN_SLICES, MAX_SLICES = 3, 12
FINAL_ROWS = 28
# A peak stands out from the median by this many dB.
PEAK_HEIGHT = 10
MAX_PEAKS = 6


class SpectrumChart:
    """Collect sweeps, and draw them at any size."""

    def __init__(self, base: float, step: float, channels: int):
        """Start without data; base is the frequency of the first channel."""
        self.base = base
        self.step = step
        self.channels = channels
        self.sweeps = 0
        self.latest = [float(FLOOR)] * channels
        self.highest = [float("-inf")] * channels
        self.slices: list[tuple[int, list[float]]] = []

    def add(self, levels: list[float], elapsed: float) -> None:
        """Take one sweep in dBm, made elapsed seconds after the start."""
        self.sweeps += 1
        self.latest = levels
        self.highest = list(map(max, self.highest, levels))
        number = int(elapsed / SLICE_SECONDS)
        if self.slices and self.slices[-1][0] == number:
            strongest = list(map(max, self.slices[-1][1], levels))
            self.slices[-1] = number, strongest
        else:
            self.slices = [*self.slices[1 - MAX_SLICES :], (number, levels)]

    def frequency(self, channel: float) -> float:
        """Return the frequency of a channel."""
        return self.base + channel * self.step

    def peaks(self) -> list[tuple[float, float]]:
        """Return frequency and highest level of clear signals, strongest first."""
        if not self.sweeps:
            return []
        limit = statistics.median(self.highest) + PEAK_HEIGHT
        found = []
        start = None
        for channel in range(self.channels + 1):
            above = channel < self.channels and self.highest[channel] >= limit
            if above and start is None:
                start = channel
            elif not above and start is not None:
                # Neighboring channels belong to the same signal.
                best = max(range(start, channel), key=self.highest.__getitem__)
                found.append((self.frequency(best), self.highest[best]))
                start = None
        return sorted(found, key=lambda peak: -peak[1])[:MAX_PEAKS]

    def peak_text(self) -> str:
        """Return the peaks on one line."""
        peaks = self.peaks()
        if not peaks:
            return "Peaks: nothing stands out from the noise"
        return "Peaks: " + ", ".join(
            f"{format_megahertz(freq)} MHz {level:.1f} dBm" for freq, level in peaks
        )

    def render(self, columns: int, rows: int, live: bool = True) -> str:
        """Return the chart with its axes, waterfall, legend, and peaks.

        A live chart keeps room for the seconds to come, so that it does not jump.
        """
        room = max(columns - AXIS_WIDTH - 1, 16)
        group = math.ceil(self.channels / room)
        spare = rows - OTHER_ROWS
        height = next(
            (size for size in PLOT_ROWS if spare - size >= MIN_SLICES), SMALLEST_PLOT
        )
        slices = min(max(spare - height, MIN_SLICES), MAX_SLICES)
        lines = [*self._plot(group, height), *self._frequency_axis(group)]
        for _, levels in reversed(self.slices[-slices:]):
            shades = (_glyph(SHADES, level) for level in _grouped(levels, group))
            lines.append(" " * AXIS_WIDTH + "".join(shades).rstrip())
        if live:
            lines += [""] * (slices - len(self.slices))
        lines.append(
            f"{BLOCKS[-1]} latest sweep  {HOLD} highest so far  below: seconds, newest "
            "first, dark is strong"
        )
        lines += textwrap.wrap(self.peak_text(), max(columns - 1, 40))
        return "\n".join(lines)

    def _plot(self, group: int, height: int) -> list[str]:
        """Return the bars with the level axis, from strong to weak."""
        latest, highest = _grouped(self.latest, group), _grouped(self.highest, group)
        span = (CEILING - FLOOR) / height
        skip = 2 if height > 10 else 1
        lines = [f"{'dBm':>{AXIS_WIDTH - 2}}"]
        for row in reversed(range(height)):
            bottom = FLOOR + row * span
            cells = []
            for now, held in zip(latest, highest):
                fill = min(max((now - bottom) / span, 0), 1)
                cell = BLOCKS[round(fill * (len(BLOCKS) - 1))]
                if cell == " " and bottom <= min(held, CEILING - 1) < bottom + span:
                    cell = HOLD
                cells.append(cell)
            label = f"{bottom + span:.0f}" if (height - 1 - row) % skip == 0 else ""
            lines.append(f"{label:>{AXIS_WIDTH - 2}} \u2502{''.join(cells)}".rstrip())
        return lines

    def _frequency_axis(self, group: int) -> list[str]:
        """Return the horizontal axis with labels at round frequencies."""
        width = math.ceil(self.channels / group)
        column = self.step * group
        distance = _round_up(column * TICK_DISTANCE)
        line = ["\u2500"] * width
        labels = f"{'MHz':>{AXIS_WIDTH - 2}}"
        for number in range(math.ceil(self.base / distance), 10**6):
            place = round((number * distance - self.base) / column)
            if place >= width:
                break
            line[place] = "\u252c"
            labels = f"{labels:<{AXIS_WIDTH + place}}{number * distance / 1e6:g}"
        return [f"{FLOOR:>{AXIS_WIDTH - 2}} \u2514{''.join(line)}", labels]


def _round_up(value: float) -> float:
    """Return the next number that starts with 1, 2, or 5 and has only zeros after."""
    power = 10 ** math.floor(math.log10(value))
    return next(digit * power for digit in (1, 2, 5, 10) if digit * power >= value)


def _grouped(levels: list[float], group: int) -> list[float]:
    """Return the strongest level of every group of channels."""
    return [
        max(levels[start : start + group]) for start in range(0, len(levels), group)
    ]


def _glyph(glyphs: str, level: float) -> str:
    """Return the character that stands for a level between floor and ceiling."""
    share = min(max((level - FLOOR) / (CEILING - FLOOR), 0), 1)
    return glyphs[min(int(share * len(glyphs)), len(glyphs) - 1)]


class SpectrumJob(Job):
    """Sweep over a range of frequencies and draw the levels until stopped.

    count limits the number of sweeps.
    """

    title = "Spectrum"

    def __init__(self, app, *, center: float, step: float, channels: int, **limits):
        """center, step, and channels mean the same as in RfCat's specan."""
        super().__init__(app, **limits)
        self.base = center - channels * step / 2
        self.step = step
        self.channels = channels
        self.chart = SpectrumChart(self.base, step, channels)
        self.point: Checkpoint | None = None
        self.notes = ""

    @property
    def progress(self) -> str:
        """Return the number of sweeps for the status bar."""
        return f"Spectrum: {plural(self.done, 'sweep')}"

    def summary(self) -> str:
        """Return the number of sweeps and the time."""
        return f"{plural(self.done, 'sweep')} in {format_seconds(self.elapsed)}"

    async def prepare(self) -> None:
        """Set up the range, and start sweeping."""
        radio = self.app.connection.require().settings
        self._check(radio.bands if radio else ())
        self.point = await self.app.connection.run(Dongle.checkpoint)
        radio = await self.app.connection.run(self._start)
        self.chart = SpectrumChart(radio.freq, radio.chanspc, self.channels)
        if self.app.pane.stream is not None:
            self.app.pane.append(f"{self._heading()}. {self.ending}")

    def _check(self, bands: tuple[tuple[float, float], ...]) -> None:
        """Refuse a range the chip cannot receive, and note one that is too wide."""
        first, last = self.base, self.base + self.channels * self.step
        if not bands or any(low <= first and last <= high for low, high in bands):
            return
        if not any(low <= last and first <= high for low, high in bands):
            raise CommandError(
                f"This chip receives {band_text(bands)}, not {format_megahertz(first)} "
                f"to {format_megahertz(last)} MHz"
            )
        self.notes = f"Note: TI only specifies {band_text(bands)} for this chip.\n"

    def _start(self, dongle: Dongle) -> RadioSettings:
        """Set frequency, spacing, and a filter as wide as one step, then sweep."""
        step = check_range("chanspc", self.step, dongle.mhz)
        dongle.set_blocksize(0)
        dongle.setMdmChanSpc(step, mhz=dongle.mhz)
        widths = [
            dongle.mhz * 1e6 / (8 * (4 + mantissa) * 2**exponent)
            for mantissa in range(4)
            for exponent in range(4)
        ]
        dongle.setMdmChanBW(
            min(widths, key=lambda width: abs(width - self.step)), dongle.mhz
        )
        dongle.setFreq(self.base, dongle.mhz)
        dongle.setChannel(0)
        radio = dongle.snapshot()
        dongle.recvAll(rflib.APP_SPECAN)
        dongle.send(rflib.APP_NIC, rflib.RFCAT_START_SPECAN, bytes([self.channels]))
        return radio

    async def work(self) -> None:
        """Take sweeps, and draw them a few times per second."""
        dongle = self.app.connection.require()
        heard = drawn = 0.0
        while not self.expired():
            address = rflib.APP_SPECAN, 1
            message = await self.app.connection.message(*address, POLL)
            if message is None:
                if self.elapsed - heard > SILENCE:
                    raise CommandError("The dongle sends no spectrum data")
                continue
            heard = self.elapsed
            for payload, _ in (message, *dongle.recvAll(*address)):
                if len(payload) == self.channels and not self.expired():
                    self.chart.add([rssi_dbm(byte) for byte in payload], heard)
                    self.done += 1
            if heard - drawn >= DRAW_INTERVAL:
                drawn = heard
                self.app.pane.draw(self.frame())

    def _heading(self) -> str:
        """Return the range as text."""
        chart = self.chart
        last = chart.frequency(self.channels - 1)
        return (
            f"Spectrum {format_megahertz(chart.base)} to {format_megahertz(last)} MHz, "
            f"{self.channels} x {format_hertz(chart.step)}"
        )

    def frame(self) -> str:
        """Return the live display for the current size of the window."""
        pane = self.app.pane
        chart = self.chart.render(pane.columns, pane.rows - 2)
        return f"{self._heading()}. {self.ending}\n{self.notes}{chart}"

    async def finish(self) -> None:
        """Restore the radio and the window, and keep the last picture."""
        pane = self.app.pane
        try:
            if self.point and self.app.connection.connected:
                await self.app.connection.run(self._stop)
        finally:
            pane.restore()
            if self.done:
                chart = self.chart.render(pane.columns, FINAL_ROWS, live=False)
                pane.append(f"{self._heading()}\n{self.notes}{chart}")

    def _stop(self, dongle: Dongle) -> None:
        """End the sweeps, and return to the settings from before."""
        dongle.send(rflib.APP_NIC, rflib.RFCAT_STOP_SPECAN, b"")
        dongle.recvAll(rflib.APP_SPECAN)
        dongle.rewind(self.point)
