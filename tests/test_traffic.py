"""Sending and receiving: xmit, testtx, recv, dump, listen, and capture."""

import asyncio
import unittest
from unittest.mock import patch

from ctui import CommandError
from support import AppTestCase, busy

from ctrfcat.dongle import Dongle
from ctrfcat.simulator import Sensor

FAST = ("modem set modulation gfsk", "modem set drate 100k", "packet set flen 16")


class TransmitTests(AppTestCase):
    """What leaves the antenna, and what is shown about it."""

    def sent_bytes(self) -> list[bytes]:
        """Return the payload of each transmission, without preamble and sync word."""
        radio = self.app.connection.dongle.settings
        skip = 8 * 2 + 16 if radio.syncmode & 3 else 0
        return [
            int(item.bits[skip:], 2).to_bytes(len(item.bits[skip:]) // 8, "big")
            for item in self.handle.sent
        ]

    async def test_once(self):
        """One command sends one packet and says when and how long."""
        await self.start(*FAST, "modem set syncmode NONE")
        text = await self.run_command("radio xmit 48414c4c4f")
        self.assertRegex(
            text,
            r"^TX \d\d:\d\d:\d\d\.\d{3}  5 bytes in 0\.4 ms  48414c4c4f  \|HALLO\|$",
        )
        self.assertEqual(self.sent_bytes(), [b"HALLO"])

    async def test_notations(self):
        """Hex with separators, text, and bits are all accepted."""
        await self.start(*FAST, "modem set syncmode NONE")
        for text in ("de:ad", "0xdead", "'de ad'", "bits:1101111010101101"):
            await self.run_command(f"radio xmit {text}")
        await self.run_command("radio xmit 'text:de ad'")
        self.assertEqual(self.sent_bytes(), [b"\xde\xad"] * 4 + [b"de ad"])
        for text in ("xyz", "bits:12", "abc"):
            with self.subTest(text=text):
                await self.assert_refused(f"radio xmit {text}", "must be")

    async def test_repeats_without_a_pause(self):
        """Fixed-length repeats form a single transmission."""
        await self.start(*FAST, "modem set syncmode NONE")
        text = await self.run_command("radio xmit aabbcc --repeat 2")
        self.assertIn("2 repeats without a pause", text)
        await self.run_command("radio xmit aabbcc --repeat 2 --offset 1")
        self.assertEqual(
            self.sent_bytes(),
            [bytes.fromhex("aabbcc" * 3), bytes.fromhex("aabbccbbccbbcc")],
        )

    async def test_repeats_with_a_gap(self):
        """With a gap, each repeat is a packet of its own."""
        await self.start(*FAST, "modem set syncmode NONE")
        await self.run_command("radio xmit aabbcc --repeat 3 --offset 1 --gap 20")
        await self.idle()
        self.assertEqual(
            self.sent_bytes(), [b"\xaa\xbb\xcc", b"\xbb\xcc", b"\xbb\xcc", b"\xbb\xcc"]
        )
        self.assertIn("4 separate packets, 20 ms from start to start", self.shown)
        self.assertRegex(self.shown, r"Transmit ended: count reached \(4 packets, ")

    async def test_repeats_of_variable_packets(self):
        """Each repeat needs its own length byte, so they are sent one by one."""
        await self.start(*FAST[:2], "packet set vlen")
        await self.run_command("radio xmit aabb --repeat 1")
        await self.idle()
        self.assertEqual([item[-3:] for item in self.sent_bytes()], [b"\2\xaa\xbb"] * 2)

    async def test_limits(self):
        """What the radio cannot send is refused before anything happens."""
        await self.start(*FAST, "packet set vlen")
        for text, pattern in (
            (f"radio xmit {'00' * 256}", "at most 255 bytes; use packet set flen"),
            ("radio xmit aa --repeat 70000", "0 to 65535"),
            ("radio xmit aa --repeat 1 --offset 1", "--offset must be less"),
            ("radio xmit aa --offset -1", "negative"),
            ("radio xmit", "Missing argument: data"),
        ):
            with self.subTest(command=text[:40]):
                await self.assert_refused(text, pattern)
        await self.run_command("packet set flen")
        await self.assert_refused("radio xmit aabb --repeat 40000", "Use --gap")
        self.assertEqual(self.handle.sent, [])

    async def test_long_frames(self):
        """Fixed-length data may be longer than a packet."""
        await self.start(*FAST, "modem set syncmode NONE")
        data = bytes(range(256)) * 3
        await self.run_command(f"radio xmit {data.hex()}")
        self.assertEqual(self.sent_bytes(), [data])

    async def test_encoder(self):
        """The encoder changes what is sent, not what is shown."""
        await self.start(*FAST, "modem set syncmode NONE")
        await self.run_command("packet set endec manchester")
        self.assertIn("  f0  |.|", await self.run_command("radio xmit f0"))
        self.assertEqual(self.sent_bytes(), [b"\xaa\x55"])
        self.assertIn("endec manchester", self.app.describe_state())

    async def test_endless_repeat(self):
        """65535 asks first, and then goes on until radio stop."""
        await self.start(*FAST)
        await self.assert_refused(
            "radio xmit aa --repeat 65535", "again and again.*--confirm"
        )
        self.assertEqual(self.handle.sent, [])
        await self.run_command("radio xmit aa --repeat 65535 --gap 5 --confirm")
        self.assertRegex(self.app.describe_state(), r"\| Transmit: \d+")
        while len(self.handle.sent) < 5:
            await asyncio.sleep(0.01)
        await self.run_command("radio stop")
        self.assertRegex(self.shown, r"Transmit ended: stopped \(\d+ packets")

    async def test_stopping_a_long_transmission(self):
        """radio stop interrupts a frame that is on the air."""
        await self.start("modem set drate 1200", "packet set flen")
        sending = asyncio.create_task(self.run_command(f"radio xmit {'55' * 255}"))
        while not self.app.sending:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
        self.assertIn("transmitting", self.app.describe_state())
        self.assertEqual(await self.run_command("radio stop"), "")
        self.assertEqual(
            await asyncio.wait_for(sending, 2),
            "Transmission stopped before it was complete",
        )
        self.assertEqual(self.handle.sent, [])
        self.assertIn("Frequency", await self.run_command("radio get freq"))

    async def test_a_reset_does_not_wait_for_a_long_transmission(self):
        """It ends the packet first, as every way to let go of the dongle does."""
        await self.start("modem set drate 1200", "packet set flen")
        sending = asyncio.create_task(self.run_command(f"radio xmit {'55' * 255}"))
        await asyncio.sleep(0.1)
        text = await asyncio.wait_for(self.run_command("dongle reset"), 1)
        self.assertIn("RESET", text)
        self.assertIn("stopped before it was complete", await sending)

    async def test_a_packet_that_cannot_be_interrupted(self):
        """The user learns why it takes longer, and the packet ends by itself."""
        await self.start("modem set drate 1200", "packet set flen")
        sending = asyncio.create_task(self.run_command(f"radio xmit {'55' * 60}"))
        await asyncio.sleep(0.1)
        with patch.object(Dongle, "ep0Poke", side_effect=CommandError("no answer")):
            await self.run_command("radio stop")
        self.assertIn("The packet cannot be interrupted: no answer", self.shown)
        self.assertIn("Transmission stopped", await sending)
        self.assertEqual(len(self.handle.sent), 1)

    async def test_stopping_drops_what_waits(self):
        """A packet that waits for another one to end is not sent after a stop."""
        await self.start("modem set drate 1200", "modem set syncmode NONE")
        await self.run_command("packet set flen")
        sending = asyncio.create_task(self.run_command(f"radio xmit {'55' * 255}"))
        await asyncio.sleep(0.05)
        waiting = asyncio.create_task(self.run_command("radio xmit 02"))
        await self.run_command("radio xmit 03 --repeat 2 --gap 5")
        await asyncio.sleep(0.05)
        self.assertEqual(await self.run_command("radio stop"), "")
        self.assertIn("stopped before it was complete", await sending)
        self.assertIn("stopped before it began", await waiting)
        await self.until(r"Transmit ended: stopped \(0 packets")
        self.assertEqual(self.handle.sent, [])
        await self.run_command("radio xmit 04")
        self.assertEqual(self.sent_bytes(), [b"\4"])

    async def test_testtx(self):
        """The test packet repeats at an interval, and without a count asks."""
        await self.start(*FAST, "modem set syncmode NONE")
        await self.assert_refused("radio testtx", "--confirm")
        await self.run_command("radio testtx --count 3 --interval 10")
        await self.idle()
        self.assertEqual(self.sent_bytes(), [b"XYZABCDEFGHIJKL"] * 3)
        await self.run_command("radio testtx --data 0102 --interval 10 --confirm")
        while len(self.handle.sent) < 5:
            await asyncio.sleep(0.01)
        await self.run_command("radio stop")
        self.assertEqual(self.sent_bytes()[-1], b"\1\2")


class ReceiveTests(AppTestCase):
    """What arrives, and how it is shown."""

    async def test_recv(self):
        """One packet, also an earlier one, or a message after the timeout."""
        await self.start()
        for payload in (b"HALLO", b"\1", b"\2"):
            self.handle.inject(payload)
        await asyncio.sleep(0.05)
        text = await self.run_command("radio recv")
        self.assertRegex(text, r"^RX \S+  5 bytes  48414c4c4f  \|HALLO\|\n")
        self.assertTrue(text.endswith("2 more packets waiting"))
        self.assertIn("1 more packet waiting", await self.run_command("radio recv"))
        self.assertIn("  02  |.|", await self.run_command("radio recv"))
        self.assertEqual(
            await self.run_command("radio recv --timeout 20"), "No packet within 20 ms"
        )

    async def test_recv_with_a_blocksize(self):
        """A larger block is received once, and the setting returns."""
        await self.start("packet set flen 20")
        before = self.app.connection.dongle.blocksize
        await self.run_command("radio recv --blocksize 400 --timeout 20")
        self.assertEqual(self.app.connection.dongle.blocksize, before)
        await self.assert_refused("radio recv --blocksize 600", "1 to 512")

    async def test_a_long_recv_can_be_stopped(self):
        """It counts as a job, and the block size returns in any case."""
        await self.start("packet set flen 20")
        waiting = asyncio.create_task(
            self.run_command("radio recv --timeout 10m --blocksize 400")
        )
        await asyncio.sleep(0.05)
        self.assertTrue(self.app.describe_state().endswith(" | Receive"))
        self.assertEqual(self.app.connection.dongle.blocksize, 400)
        for text in ("radio recv", "radio listen", "radio discover", "dongle recv NIC"):
            with self.subTest(command=text):
                await self.assert_refused(text, "Receive is running; use radio stop")
        self.assertEqual(await self.run_command("radio stop"), "")
        self.assertRegex(await waiting, r"^No packet within [\d.]+ m?s$")
        self.assertEqual(self.app.connection.dongle.blocksize, 0)
        self.assertNotIn("Receive", self.app.describe_state())

    async def test_sending_while_recv_waits(self):
        """The answer to a packet sent meanwhile is what recv returns."""
        await self.start()
        waiting = asyncio.create_task(self.run_command("radio recv --timeout 10s"))
        await asyncio.sleep(0.05)
        self.assertIn("TX", await self.run_command("radio xmit 01"))
        self.handle.inject(b"answer")
        self.assertIn("|answer|", await waiting)

    async def test_recv_explains_when_nothing_can_arrive(self):
        """An idle radio, or a job that shows packets already."""
        await self.start("radio set mode idle")
        await self.assert_refused("radio recv", "idle; use radio set mode rx")
        await self.run_all("radio set mode rx", "radio listen")
        await self.assert_refused("radio recv", "already appear")

    async def test_dump(self):
        """Dump ends when the channel is quiet, or after enough packets."""
        await self.start()
        await self.run_command("radio dump --timeout 100")
        self.handle.inject(b"\1\2")
        await self.idle()
        self.assertIn("nothing received for 0.1 s (1 received", self.shown)
        await self.run_command("radio dump --maxnum 2")
        for number in range(3):
            self.handle.inject(bytes([number]))
        await self.idle()
        self.assertIn("count reached (2 received", self.shown)

    async def test_listen(self):
        """Packets appear in a table and in the project."""
        await self.start("radio set freq 433.92M", "radio listen")
        self.assertIn("Listening on 433.920 MHz", self.shown)
        self.assertIn("Recording as listen-1. radio stop or F8 ends it.", self.shown)
        for number in range(3):
            self.handle.inject(bytes([number, 0x41]))
        await self.until(r"^   3  \S+ +\d+  rx     2  0241  \|\.A\|$")
        self.assertIn("Listen: 3 received", self.app.describe_state())
        self.assertEqual(await self.run_command("radio stop"), "")
        self.assertRegex(
            self.shown,
            r"Listen ended: stopped \(3 received, 3 different, .*saved as listen-1\)",
        )
        self.assertIn("listen-1", await self.run_command("capture list"))

    async def test_listen_limits(self):
        """The job ends by itself after a count or a time."""
        await self.start("radio listen --count 1 --duration 5m")
        self.handle.inject(b"\1")
        await self.idle()
        self.assertIn("Listen ended: count reached (1 received", self.shown)
        await self.run_command("radio listen --duration 0.1")
        await self.idle()
        self.assertIn("Listen ended: time is up (nothing received", self.shown)
        self.assertNotIn("listen-2", await self.run_command("capture list"))

    async def test_unique(self):
        """Repeated payloads are recorded, but shown once."""
        await self.start("radio listen --unique")
        for number in (1, 1, 2, 1):
            self.handle.inject(bytes([number]))
        await self.until("  02  ")
        while "Listen: 4" not in self.app.describe_state():
            await asyncio.sleep(0.01)
        await self.run_command("radio stop")
        self.assertEqual(self.shown.count("  01  |"), 1)
        self.assertIn("(4 received, 2 different", self.shown)

    async def test_views_and_level(self):
        """Other views, and the channel level after each packet."""
        await self.start("modem set drate 1k", "radio listen --view bits --rssi")
        self.assertIn("dBm after", self.shown)
        self.handle.inject(b"\xf0")
        await self.until(r"  -\d+\.\d  11110000")
        await self.run_all("radio stop", "radio listen --view pulses")
        self.handle.inject(b"\xf0")
        await self.until(r"  \+3995 -3995")

    async def test_settings_change_while_listening(self):
        """Tuning during a capture notes the new values with each packet."""
        await self.start("radio set freq 433.92M", "radio capture walk")
        self.handle.inject(b"\1")
        await self.until("  01  ")
        await self.run_command("radio set freq 868.3M")
        self.handle.inject(b"\2")
        await self.until("  02  ")
        await self.run_command("radio stop")
        text = await self.run_command("capture show walk")
        self.assertIn("     MHz", text)
        self.assertRegex(text, r"433\.920  01")
        self.assertRegex(text, r"868\.300  02")

    async def test_sending_while_listening(self):
        """Sent packets take their place in the table, each only once."""
        await self.start(*FAST, "radio listen")
        self.handle.inject(b"\1\1")
        await self.until("0101")
        self.assertEqual(await self.run_command("radio xmit 0202"), "")
        await self.until(r"^   2  \S+ +\d+  tx     2  0202")
        await self.run_command("radio xmit 0303 --repeat 2 --gap 10")
        await self.until("Transmit ended")
        self.assertEqual(self.shown.count("  0303  "), 3)
        await self.assert_refused("radio listen", "Listen is running")
        await self.run_command("radio stop")
        self.assertIn("5", await self.run_command("capture list"))

    async def test_listening_from_idle(self):
        """The radio receives during the job, and is silent again after it."""
        await self.start("radio set mode idle", "radio listen")
        self.assertIn("| rx", self.app.describe_state())
        await self.run_command("radio stop")
        self.assertIn("| idle", self.app.describe_state())

    async def test_capture_names(self):
        """A capture keeps its own name, which must be new and simple."""
        await self.start("radio capture garage-door --count 1")
        self.handle.inject(b"\1")
        await self.idle()
        self.assertIn("Capture ended", self.shown)
        await self.assert_refused("radio capture garage-door", "exists.*delete")
        for name in ("'two words'", "../up", "-x", "a" * 65):
            with self.subTest(name=name):
                await self.assert_refused(f"radio capture {name}", "capture|option")

    async def test_encoded_payloads(self):
        """Listening decodes what is shown, and records what was on the air."""
        await self.start("packet set endec invert", "radio listen --count 1")
        self.handle.inject(b"\x00\xff")
        await self.idle()
        self.assertIn("  ff00  |", self.shown)
        await self.run_command("packet set endec none")
        self.assertIn("  00ff  |", await self.run_command("capture show listen-1"))


class ConversationTests(AppTestCase):
    """A dialog with the simulated sensor, as an analyst would have it."""

    def devices(self):
        """Return the sensor, which reports often."""
        return [busy(Sensor, 0.3)]

    async def test_request_and_answer(self):
        """The request is shown before its answer, and both are recorded."""
        await self.start(
            "radio set freq 915M",
            "modem set modulation gfsk",
            "modem set drate 38.4k",
            "modem set deviatn 20k",
            "modem set syncword D391",
            "modem set syncmode 15_of_16",
            "packet set vlen 60",
            "packet set crc on",
            "radio listen",
        )
        await self.until("  210710")
        for number in range(1, 4):
            await self.run_command("radio xmit a5210701")
            await self.until(f"(?s)(CT-SIM-0042.*){{{number}}}")
        await self.run_command("radio stop")
        rows = [line for line in self.shown.splitlines() if "a5210701" in line]
        self.assertEqual(len(rows), 3)
        text = await self.run_command("capture show listen-1")
        kinds = [
            "request" if "a5210701" in line else "answer"
            for line in text.splitlines()
            if "a5210701" in line or "CT-SIM" in line
        ]
        self.assertEqual(kinds, ["request", "answer"] * 3)


if __name__ == "__main__":
    unittest.main()
