"""Check ctrfcat with two real dongles that can hear each other.

    uv run python tests/hardware_test.py [--reset]

The dongles need antennas or a cable with an attenuator between them, and nothing else
may use them. The tests transmit short packets at about -30 to -10 dBm on 433.92 MHz;
set CTRFCAT_FREQ, for example to 915M, for another frequency. --reset also restarts a
dongle, which sometimes needs to be plugged in again afterwards.

The unit tests do not run this file. A failure on a busy frequency may only mean that
a packet was lost. Where a computer makes noise around 433 MHz, try CTRFCAT_FREQ=915M.
"""

import asyncio
import os
import sys
import unittest
from unittest.mock import patch

import rflib
from ctui import CommandError
from support import AppTestCase, eventually
from usb.backend.libusb1 import get_backend

FREQUENCY = os.environ.get("CTRFCAT_FREQ", "433.92M")
# The filter is wide enough to lose no packets. Two sync words alone let noise start a
# packet every few minutes, since two of their bits may be wrong, and a real packet that
# arrives then is lost. So the preamble is checked too.
LINK = (
    "hop stop",
    "radio config load fsk-868",
    f"radio set freq {FREQUENCY}",
    "radio set power 0x34",
    "radio set cca 0",
    "radio set fsoffset 0",
    "radio set channel 0",
    "modem set chanbw 200k",
    "modem set syncmode 30_of_32",
    "packet set crc off",
    "packet set pqt 2",
)
SLOW = ("modem set drate 1200", "packet set flen 250")
CODE = "11101000111011101000100011101000111010001000100011101110"
RESET = "--reset" in sys.argv


class Rig:
    """One application with one dongle."""

    def __init__(self, case: AppTestCase, app, index: int):
        """Use an open application of a test."""
        self.case, self.app, self.index = case, app, index

    async def __call__(self, *commands: str) -> str:
        """Run commands, and return the result of the last one."""
        result = None
        for text in commands:
            result = await self.app.dispatch(text)
            self.case.assertTrue(result.accepted, text)
        return result.output or ""

    @property
    def dongle(self):
        """Return the open dongle."""
        return self.app.connection.dongle

    @property
    def shown(self) -> str:
        """Return the text that arrived in the background so far."""
        self.app.pane.flush()
        return self.app.output_text

    async def settings(self) -> str:
        """Return all registers, except for the results of calibration."""
        return (await self("radio config raw"))[:56]

    async def heard(self, wait: float = 0.15) -> list[bytes]:
        """Return and forget the packets that arrived, also those on their way."""
        await asyncio.sleep(wait)
        address = rflib.APP_NIC, rflib.NIC_RECV
        return [payload for payload, _ in self.dongle.recvAll(*address)]


class HardwareTests(AppTestCase):
    """Two dongles talk to each other in one process."""

    async def asyncSetUp(self):
        """Start both dongles with settings that connect them reliably."""
        await super().asyncSetUp()
        self.enterContext(patch("usb.backend.libusb1.get_backend", get_backend))
        self.enterContext(patch("ctrfcat.dongle.READ_TIMEOUT", 100))
        self.first = Rig(self, self.app, 0)
        self.second = Rig(self, await self.open_app(), 1)
        for rig in (self.first, self.second):
            await rig(f"dongle start {rig.index}")
        await self.both(*LINK)

    async def both(self, *commands: str) -> None:
        """Run commands on both dongles."""
        for rig in (self.first, self.second):
            await rig(*commands)

    async def assert_link(self, size: int = 20, count: int = 3) -> None:
        """Check that packets arrive complete in both directions."""
        for sender, receiver in ((self.first, self.second), (self.second, self.first)):
            await receiver.heard(0)
            sent = [os.urandom(size) for _ in range(count)]
            for payload in sent:
                await sender(f"radio xmit {payload.hex()}")
            heard = await receiver.heard()
            found = [payload in heard for payload in sent]
            others = [payload.hex() for payload in heard if payload not in sent]
            self.assertEqual((found, others), ([True] * count, []))

    async def test_packet_lengths(self):
        """Every length arrives, with a fixed and with a variable format."""
        for size in (1, 60, 61, 64, 65, 250, 255):
            for kind in ("vlen", "flen"):
                with self.subTest(size=size, kind=kind):
                    await self.both(f"packet set {kind} {size}")
                    await self.assert_link(size)

    async def test_modulations_and_formats(self):
        """Settings mean the same on both sides."""
        for commands in (
            ("modem set modulation GFSK",),
            ("modem set modulation MSK", "modem set drate 100k"),
            ("modem set modulation ASK_OOK", "modem set drate 4.8k"),
            ("modem set drate 1200", "modem set deviatn 5k", "modem set chanbw 60k"),
            ("modem set manchester on",),
            ("modem set fec on",),
            ("packet set datawhitening on",),
            ("packet set crc on",),
            ("modem set syncword 2DD4",),
            ("modem set numpreamble 12", "packet set pqt 4"),
        ):
            with self.subTest(commands=commands):
                await self.both(*LINK, "packet set flen 20", *commands)
                await self.assert_link()

    async def test_long_frames(self):
        """More than 255 bytes arrive in one frame and leave the settings alone."""
        for size in (256, 480, 512, 300):
            with self.subTest(size=size):
                await self.both(f"packet set flen {size}")
                before = await self.first.settings()
                await self.assert_link(size, 1)
                self.assertEqual(await self.first.settings(), before)
                # The firmware would send something else after some sizes (F30).
                await self.both("packet set flen 20")
                await self.assert_link()

    async def test_pieces_of_long_frames(self):
        """The firmware mixes up some pieces, more of them at a fast rate (F32)."""
        settings = "modem set drate 100k", "modem set deviatn 50k"
        await self.both(*settings, "modem set chanbw 600k", "packet set flen 512")
        await self.assert_link(512, 20)

    async def test_repeats(self):
        """Repeats without a pause are one frame, and a gap is kept."""
        await self.both("packet set flen 5")
        self.assertIn("a pause", await self.first("radio xmit text:HALLO --repeat 9"))
        await self.second.heard()
        await self.second("radio listen")
        await self.first("radio xmit text:HALLO --repeat 9 --gap 50")
        await eventually(lambda: "Transmit ended" in self.first.shown)
        await asyncio.sleep(0.15)
        await self.second("radio stop")
        self.assertRegex(self.second.shown, r"10 received, 1 different, 0\.[4-9] s")

    async def test_stopping_during_a_packet(self):
        """The packet ends by itself, and the dongle goes on working."""
        for text in ("radio stop", "dongle stop"):
            with self.subTest(command=text):
                await self.both(*SLOW)
                await self.second.heard(0)
                sending = asyncio.create_task(self.first(f"radio xmit {'5a' * 250}"))
                await asyncio.sleep(0.6)
                await self.first(text)
                await sending
                self.assertIn("The packet on the air ends in", self.first.shown)
                self.assertEqual(await self.second.heard(), [b"Z" * 250])
                if text == "dongle stop":
                    await self.first("dongle start 0")
                await self.both(*LINK)
                await self.assert_link()

    async def test_stopping_a_long_frame(self):
        """It ends early, and the settings are the same as before."""
        await self.both(*SLOW)
        before = await self.first.settings()
        sending = asyncio.create_task(self.first(f"radio xmit {'5a' * 2000}"))
        await asyncio.sleep(1)
        await self.first("radio stop")
        text = await asyncio.wait_for(sending, 4)
        self.assertIn("before it was complete", text)
        self.assertEqual(await self.first.settings(), before)
        await self.both(*LINK)
        await self.assert_link()

    async def test_interrupting_a_reception(self):
        """The next packet arrives complete, and nothing remains of the first."""
        await self.both(*SLOW, "packet set flen 100")
        for text in ("radio set power 0x34", "radio xmit 00"):
            with self.subTest(command=text):
                sending = asyncio.create_task(self.first(f"radio xmit {'5a' * 100}"))
                await asyncio.sleep(0.35)
                await self.second(text)
                await sending
                await self.assert_link(100, 1)

    async def test_endless_transmission(self):
        """radio stop ends it within a moment."""
        await self.first("radio xmit text:HALLO --repeat 65535 --confirm")
        await asyncio.sleep(1)
        await asyncio.wait_for(self.first("radio stop"), 1)
        self.assertGreater(len(await self.second.heard()), 50)
        self.assertEqual(await self.second.heard(), [])
        await self.assert_link()

    async def test_carrier_and_power(self):
        """The level follows the power, and nothing remains after a stop."""

        async def level() -> float:
            """Return the signal strength at the other dongle in dBm.

            It is the highest of a few, since the receiver measures nothing for a
            moment after each of the packets that transmit mode consists of.
            """
            await asyncio.sleep(0.1)
            texts = [await self.second("radio get rssi") for _ in range(5)]
            return max(float(text.split()[2]) for text in texts)

        levels = []
        for power in ("0x12", "0x34", "0x60"):
            await self.first(f"radio set power {power}", "radio set mode tx --confirm")
            levels.append(await level())
            await self.first("radio stop")
        self.assertEqual(levels, sorted(levels))
        # The firmware ignores transmit mode after a packet (F29).
        for _ in range(5):
            await self.first("radio xmit 01", "radio set mode tx --confirm")
            self.assertGreater(await level(), levels[1])
            await self.first("radio stop")
        self.assertGreater(levels[-1] - levels[0], 15)
        self.assertLess(await level(), levels[0] - 10)

    async def test_busy_channel(self):
        """Clear-channel checks keep a packet back, and that is an error."""
        await self.first("radio set cca 3 --absthresh 7")
        await self.second("radio set power 0x60", "radio set mode tx --confirm")
        await asyncio.sleep(0.1)

        async def refused(tries: int) -> int:
            """Return how many packets are kept back."""
            count = 0
            for _ in range(tries):
                try:
                    await self.first("radio xmit 01")
                except CommandError as error:
                    self.assertIn("channel was busy", str(error))
                    count += 1
            return count

        # The receiver measures nothing for a moment after each packet that it hears.
        self.assertGreater(await refused(5), 2)
        await self.second("radio stop")
        await asyncio.sleep(0.1)
        # Another device nearby may transmit at the same time.
        self.assertLess(await refused(20), 5)

    async def test_adjusting_the_offset(self):
        """The error is measured while a packet arrives."""
        base = float((await self.first("radio get freq")).split()[1]) * 1e6
        results = []
        for shift in (-15000, 15000):
            await self.first(f"radio set freq {base + shift:.0f}")
            await self.second("radio set fsoffset 0")
            adjusting = asyncio.create_task(self.second("radio adjust fsoffset"))
            # A packet of a few milliseconds can pass between two measurements.
            while not adjusting.done():
                await asyncio.sleep(0.1)
                await self.first("radio xmit text:HALLO")
            await adjusting
            results.append(self.second.dongle.settings.fsoffset)
        self.assertAlmostEqual(results[1] - results[0], 30000, delta=5000)

    async def test_remote_without_a_sync_word(self):
        """The template for OOK remotes catches their pulses."""
        template = ("radio config load ook-433", f"radio set freq {FREQUENCY}")
        await self.both(*template, "modem set drate 2400", "radio set power 0x34")
        await self.first("modem set syncmode NONE")
        await self.second("radio capture remote")
        for _ in range(3):
            await self.first(f"radio xmit bits:{CODE}1{'0' * 39} --repeat 9")
            await asyncio.sleep(0.4)
        await self.second("radio stop")
        text = await self.second("capture stats remote")
        self.assertIn("pulse widths: 10110010100011", text)

    async def test_searching(self):
        """Spectrum, scan, and discover find a signal and put all settings back."""
        before = await self.second.settings()
        await self.first("radio xmit text:HALLO --repeat 65535 --gap 20 --confirm")
        for text, expected in (
            (f"radio specan --centfreq {FREQUENCY} --count 60 --duration 2", "Peaks: "),
            (f"radio scan --basefreq {FREQUENCY} --count 1 --passes 1", "Scan ended"),
            ("radio discover --syncwords --count 5 --duration 10", "D391 .*TI's"),
            ("radio discover --search text:HALLO --count 2 --duration 10", "at bit"),
        ):
            with self.subTest(command=text):
                await self.second(text)
                await eventually(lambda: not self.second.app.jobs.running)
                self.assertRegex(self.second.shown, expected)
                self.assertNotIn("stands out from the noise", self.second.shown)
                self.assertEqual(await self.second.settings(), before)

    async def test_encryption(self):
        """One dongle reads what the other encrypts."""
        await self.both("packet set flen 32", "aes set key", "aes set iv")
        for _ in range(2):
            with self.subTest():
                await self.both("aes set key " + "5a" * 16, "aes set iv")
                await self.both("aes set mode CBC")
                await self.assert_link(32)
                await self.second("aes off")
                await self.first(f"radio xmit {'00' * 32}")
                self.assertNotIn(bytes(32), await self.second.heard())
        await self.both("aes off")

    async def test_hopping(self):
        """A dongle joins a master, and packets arrive in both directions."""
        await self.both("packet set flen 28", "hop set channels 1,5,9,13")
        await self.both("hop set period 300")
        await self.second("hop sync")
        for _ in range(3):
            # The master sends one beacon on each channel, which may be lost.
            await self.first("hop set state SYNCINGMASTER")
            await asyncio.sleep(1.5)
            state = await self.second("hop get state")
            if "SYNCHED" in state:
                break
        self.assertRegex(state, "State +SYNCHED")
        for sender, receiver in ((self.first, self.second), (self.second, self.first)):
            await receiver.heard()
            sent = [bytes([number]) * 28 for number in range(20)]
            channels = set()
            for payload in sent:
                await sender(f"hop xmit {payload.hex()}")
                channels.add(sender.dongle.peek(rflib.CHANNR)[0])
                await asyncio.sleep(0.05)
            heard = await receiver.heard(0.5)
            with self.subTest(sender=sender.index):
                self.assertEqual(channels, {1, 5, 9, 13})
                self.assertGreater(sum(payload in heard for payload in sent), 17)
        await self.both("hop stop")
        await self.both(*LINK)
        await self.assert_link()

    async def test_resetting_the_port(self):
        """It keeps the registers, and the dongle answers."""
        before = await self.first.settings()
        await self.first("dongle reset --usb")
        self.assertEqual(await self.first.settings(), before)
        await self.assert_link()

    @unittest.skipUnless(RESET, "needs --reset")
    async def test_zz_reset(self):
        """The chip restarts with its power-on settings."""
        self.assertIn("902.000 MHz", await self.first("dongle reset"))
        await self.both(*LINK)
        await self.assert_link()


if __name__ == "__main__":
    unittest.main(argv=[item for item in sys.argv if item != "--reset"], verbosity=2)
