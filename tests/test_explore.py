"""Searching for signals: discover, scan, and spectrum."""

import asyncio
import unittest
from unittest.mock import patch

from ctui import CommandError, CommandValidationError
from support import AppTestCase, busy, eventually, simulated

from ctrfcat.bits import from_bits
from ctrfcat.dongle import Dongle
from ctrfcat.receiving import Criteria, RegExp
from ctrfcat.simulator import Gate, Sensor
from ctrfcat.spectrum import SpectrumChart, SpectrumJob

SETTINGS = 0xDF00, 0xDF32


class ExploreTestCase(AppTestCase):
    """Check that a search leaves the radio as it was."""

    @property
    def registers(self) -> bytes:
        """Return the settings of the simulated chip."""
        first, end = SETTINGS
        return bytes(self.handle.memory[first:end])


class DiscoverTests(ExploreTestCase):
    """Receiving without filters."""

    def devices(self):
        """Return a sensor that transmits often."""
        return [busy(Sensor, 0.1)]

    async def test_finding_the_sensors_sync_word(self):
        """An analyst who knows frequency and rate learns the sync word."""
        await self.start(
            "radio set freq 915M", "modem set modulation gfsk", "modem set drate 38.4k"
        )
        before = self.registers
        await self.run_command("radio discover --syncwords --count 6")
        self.assertIn("with lowball level 1", self.shown)
        self.assertIn("Looking for words that follow at least 2 preamble", self.shown)
        await self.idle()
        self.assertIn("possible sync words: D391", self.shown)
        table = self.shown.partition("Possible sync words, most likely first:")[2]
        first = table.splitlines()[2]
        self.assertRegex(first, r"^  D391 +6 +- +1101001110010001  TI's default")
        self.assertIn("Try them with modem set syncword D391", self.shown)
        self.assertEqual(self.registers, before)
        found = await self.complete("modem set syncword ")
        self.assertEqual(next(iter(found)), "D391")
        self.assertEqual(found["D391"], "Seen in 6 packets by radio discover")

    async def test_looking_for_something_known(self):
        """Only packets with a hit are shown, with the place of each."""
        await self.start("radio set freq 868M")
        await self.run_command(
            "radio discover --match 2DD4 --search beef --regexp 'H.L' --count 3"
        )
        self.assertIn(
            "Looking for sync word 2DD4; bytes beef; matches of H.L.", self.shown
        )
        for payload in ("00000000", "aaaa2dd4", "16ea", "48414c"):
            self.handle.inject(bytes.fromhex(payload))
        self.handle.inject(from_bits("0" + f"{0xBEEF:016b}" + "0000000"))
        await self.idle()
        self.assertNotIn("00000000  |", self.shown)
        self.assertIn("sync word 2DD4 at bit 16", self.shown)
        self.assertIn("match at bit 0: 48414c", self.shown)
        self.assertIn("(5 received, 5 different", self.shown)

    async def test_without_criteria_everything_is_shown(self):
        """Then discover is lowball with a recording, noise included."""
        await self.start("radio lowball 3")
        await self.run_command("radio discover --lowball 0 --length 20 --count 1")
        self.assertIn("with lowball level 0", self.shown)
        self.assertNotIn("Looking for", self.shown)
        await self.idle()
        self.assertRegex(self.shown, r"  rx    20  [0-9a-f]{40}  \|")
        self.assertIn("| lowball", self.app.describe_state())
        await self.run_command("radio lowball restore")
        self.assertIn("discover-1", await self.run_command("capture list"))

    async def test_the_radio_belongs_to_the_search(self):
        """Commands that would change the radio wait for the end."""
        await self.start("radio discover")
        for text in (
            "radio set freq 433.92M",
            "radio xmit aa",
            "radio listen",
            "radio scan",
            "radio get freq",
            "radio set mode idle",
            "dongle recv NIC",
            "capture replay x",
        ):
            with self.subTest(command=text):
                await self.assert_refused(text, "Discover is running; use radio stop")
        await self.run_command("packet set endec invert")
        await self.run_command("radio stop")
        self.assertIn("Discover ended: stopped", self.shown)

    async def test_problems_at_the_end(self):
        """Results are shown even if the radio or the project does not cooperate."""
        await self.start("radio set freq 868M")
        before = self.registers
        search = "radio discover --syncwords"
        packet = bytes.fromhex("aaaaaaaa2dd40102")
        records = self.app.backend.records
        with patch.object(records, "end_session", side_effect=OSError("disk full")):
            await self.run_command(search)
            self.handle.inject(packet)
            await self.until("possible sync words: 2DD4")
            await self.run_command("radio stop")
        self.assertIn("Capture discover-1 was not completed: disk full", self.shown)
        self.assertEqual(self.registers, before)
        self.assertEqual(self.shown.count("Try them with"), 1)
        with patch.object(Dongle, "rewind", side_effect=CommandError("no answer")):
            await self.run_command(search)
            self.handle.inject(packet)
            await self.until("(?s)Recording as discover-2.*sync words: 2DD4")
            await self.run_command("radio stop")
        self.assertIn("stopped, but cleaning up failed: no answer", self.shown)
        self.assertEqual(self.shown.count("Try them with"), 2)
        self.assertIsNone(self.app.recorder.job)

    async def test_expressions(self):
        """Mistakes in a regular expression are explained."""
        with self.assertRaisesRegex(CommandValidationError, "expression is not valid"):
            RegExp("[")
        with self.assertRaisesRegex(CommandValidationError, "expression is not valid"):
            RegExp("\u2603")
        self.assertEqual(
            Criteria(regexp=RegExp(r"\x7e.\x7e")).matches(b"\0\x7e\n\x7e"),
            ["match at bit 8: 7e0a7e"],
        )
        self.assertFalse(Criteria())

    async def test_many_hits_stay_short(self):
        """A pattern that is everywhere does not flood the window."""
        self.assertEqual(
            Criteria(pattern=b"\xaa").matches(b"\xaa" * 20),
            ["aa at bits 0, 2, 4, 6, 8, and more"],
        )


class ScanTests(ExploreTestCase):
    """Listening on one frequency after the other."""

    def devices(self):
        """Return a sensor on 915 MHz that transmits often."""
        return [busy(Sensor, 0.05)]

    async def test_finding_the_sensor(self):
        """The busiest frequency comes first in the report."""
        await self.start("modem set modulation gfsk")
        before = self.registers
        await self.run_command(
            "radio scan --basefreq 914M --inc 500k --count 4 --delaysec 0.3 --passes 1"
        )
        self.assertIn("Scanning 914.000 to 915.500 MHz in 4 steps of 0.3 s", self.shown)
        self.assertRegex(
            self.app.describe_state(), r"Scan: pass 1, 914\.000 MHz, 0 packets"
        )
        await self.idle()
        report = self.shown.partition("Pass 1 complete.\n")[2].splitlines()
        self.assertEqual(report[0], "      MHz  Packets  Peak level")
        self.assertRegex(report[1], r"^  915\.000 +[1-9]\d* +-61\.0 dBm  \u2588{30}$")
        self.assertEqual(len(report), 6)
        self.assertIn("     MHz  Data", self.shown)
        self.assertRegex(self.shown, r"915\.000  [0-9a-f]{40}")
        self.assertIn("Scan ended: count reached", self.shown)
        self.assertEqual(self.registers, before)

    async def test_stopping_shows_what_was_found(self):
        """An interrupted pass still has a report."""
        await self.start("radio scan --basefreq 902M --count 3 --delaysec 0.1")
        await asyncio.sleep(0.15)
        await self.run_command("radio stop")
        self.assertIn("  902.000 ", self.shown)
        self.assertRegex(self.shown, r"Scan ended: stopped \(nothing received")

    async def test_a_scan_without_waiting(self):
        """Zero seconds still measure the level once on each frequency."""
        await self.start()
        await self.run_command(
            "radio scan --basefreq 914M --count 5 --delaysec 0 --passes 2"
        )
        await self.idle()
        report = self.shown.partition("Pass 2 complete.\n")[2].splitlines()
        self.assertEqual(len([row for row in report if "dBm" in row]), 5)

    async def test_limits(self):
        """Impossible scans are refused before anything changes."""
        await self.start()
        before = self.registers
        for options, pattern in (
            ("--count 10001", "count must be 1 to 10000"),
            ("--drate 2M", "Data rate must be"),
            ("--basefreq 6G --count 1000", "Frequency must be"),
        ):
            with self.subTest(options=options):
                await self.assert_refused(f"radio scan {options}", pattern)
        self.assertEqual((self.registers, self.app.jobs.running), (before, []))


class SpectrumTests(ExploreTestCase):
    """The spectrum display."""

    def devices(self):
        """Return a gate remote whose button is held down."""
        return [busy(Gate, 0.2)]

    async def test_a_live_spectrum(self):
        """The chart shows the remote, and the radio returns to its settings."""
        await self.start("radio set freq 433.92M", "modem set chanbw 100k")
        before = self.registers
        await self.run_command("radio specan --inc 100k --count 60 --duration 1.5")
        self.assertRegex(self.app.describe_state(), r"Spectrum: \d+ sweeps?")
        await self.assert_refused("radio set freq 868M", "Spectrum is running")
        await self.idle()
        self.assertIn("Spectrum 430.920 to 436.8", self.shown)
        self.assertRegex(self.shown, r"Peaks: 433\.\d+ MHz -47\.0 dBm")
        self.assertRegex(
            self.shown, r"Spectrum ended: time is up \(\d+ sweeps in 1\.\d s"
        )
        self.assertEqual(self.registers, before)
        self.assertIn("| rx", self.app.describe_state())

    async def test_ranges(self):
        """Impossible ranges are refused, and unusual ones get a note."""
        await self.start()
        await self.assert_refused("radio specan --centfreq 2.4G", "This chip receives")
        await self.assert_refused("radio specan --count 256", "count must be 2 to 255")
        await self.assert_refused("radio specan --count 1", "count must be 2 to 255")
        await self.assert_refused("radio specan --inc 1M", "spacing must be")
        self.assertFalse(self.app.jobs.running)
        self.assertIn("Frequency", await self.run_command("radio get freq"))
        await self.run_command("radio specan --centfreq 390M --duration 0.3")
        await self.idle()
        self.assertIn("Note: TI only specifies 300-348, 391-464", self.shown)

    async def test_a_silent_dongle(self):
        """A dongle that stops sending does not keep the job forever."""
        await self.start()
        with patch("ctrfcat.spectrum.SILENCE", 0.3):
            await self.run_command("radio specan")
            self.handle.sweep = 0
            await self.idle()
        self.assertIn("Spectrum ended: The dongle sends no spectrum data", self.shown)

    async def test_the_window_returns_in_any_case(self):
        """The text comes back even if the radio cannot be restored."""
        await self.start("radio specan")
        (job,) = self.app.jobs.running
        await eventually(lambda: job.done)
        with (
            patch.object(SpectrumJob, "_stop", side_effect=CommandError("no answer")),
            patch.object(self.app.pane, "restore") as restore,
        ):
            await self.run_command("radio stop")
        restore.assert_called_once()
        self.assertIn("Peaks: ", self.shown)
        self.assertIn("cleaning up failed: no answer", self.shown)


class ChartTests(unittest.TestCase):
    """Drawing levels with characters."""

    def chart(self, channels=100, base=430e6, step=100e3):
        """Return a chart with noise and one strong signal at channel 40."""
        chart = SpectrumChart(base, step, channels)
        for second in range(4):
            levels = [-98.0] * channels
            levels[min(40, channels - 1)] = -40.0
            chart.add(levels, second)
        return chart

    def test_every_size(self):
        """The chart fits any window and never loses the signal."""
        for channels in (2, 50, 104, 255):
            for columns in (40, 80, 110, 200):
                for rows in (10, 24, 50):
                    with self.subTest(size=(channels, columns, rows)):
                        chart = self.chart(channels)
                        lines = chart.render(columns, rows).splitlines()
                        plot = [line for line in lines if "\u2502" in line]
                        self.assertLess(max(map(len, plot)), columns)
                        self.assertIn("\u2588", plot[2])
                        self.assertIn("Peaks: ", "\n".join(lines))
                        if rows > 14:
                            self.assertLessEqual(len(lines), rows)

    def test_axis_labels_are_round(self):
        """Frequencies on the axis are easy to read and in the right place."""
        lines = self.chart().render(120, 30).splitlines()
        axis = next(line for line in lines if "\u2514" in line)
        labels = lines[lines.index(axis) + 1]
        self.assertEqual(
            labels.split()[1:],
            ["430", "431", "432", "433", "434"] + ["435", "436", "437", "438", "439"],
        )
        self.assertEqual(axis[labels.index("434")], "\u252c")

    def test_peaks(self):
        """Neighboring channels are one peak, and noise is none."""
        chart = SpectrumChart(430e6, 100e3, 10)
        self.assertEqual(chart.peaks(), [])
        chart.add([-98, -50, -45, -52, -98, -98, -97, -70, -98, -98], 0)
        self.assertEqual(chart.peaks(), [(430.2e6, -45), (430.7e6, -70)])
        quiet = SpectrumChart(430e6, 100e3, 4)
        quiet.add([-98, -97, -99, -98], 0)
        self.assertIn("nothing stands out", quiet.peak_text())

    def test_the_highest_level_stays(self):
        """A short signal remains visible as a line."""
        chart = SpectrumChart(430e6, 100e3, 20)
        chart.add([-98.0] * 10 + [-60.0] + [-98.0] * 9, 0)
        chart.add([-98.0] * 20, 0.1)
        self.assertIn("\u2500", chart.render(80, 30).split("\u2514")[0])


class SimulatorTests(unittest.TestCase):
    """The practice devices that the overview pages describe."""

    def test_the_gate_can_be_opened(self):
        """Sending the remote's code reaches the gate."""
        gate = Gate()
        with simulated([gate]) as (dongle, handle):
            dongle.setFreq(433.92e6)
            dongle.setMdmModulation(0x30)
            dongle.setMdmDRate(2400)
            dongle.setMdmSyncMode(0)
            dongle.makePktFLEN(16)
            dongle.transmit(from_bits(gate.frame))
            self.assertEqual(len(handle.sent), 1)
            self.assertIn("simulated gate: opened", str(list(dongle.log)))


if __name__ == "__main__":
    unittest.main()
