"""Commands for the hardware, and what happens when it disappears."""

import asyncio
import time
import unittest
from unittest.mock import patch

from support import AppTestCase

from ctrfcat.discovery import SIMULATOR, Found
from ctrfcat.simulator import SimulatedDongle


class DongleCommandTests(AppTestCase):
    """Starting, inspecting, and stopping a dongle."""

    async def test_start_and_stop(self):
        """The first lines tell what was found, and stopping frees it."""
        text = await self.run_command("dongle start sim")
        self.assertEqual(
            text,
            "Dongle STARTED: Simulated YARD Stick One\n"
            "Firmware: YARDSTICKONE r0000 simulated on a CC1111 with 24 MHz crystal\n"
            "Radio: 902.000 MHz 2FSK 38.361 kBd, receiving",
        )
        self.assertIn("| 902.000 MHz 2FSK 38.361 kBd | rx", self.app.describe_state())
        await self.assert_refused("dongle start sim", "already started")
        self.assertEqual(
            await self.run_command("dongle stop"),
            "Dongle STOPPED: Simulated YARD Stick One",
        )
        self.assertIn("No dongle", self.app.describe_state())
        await self.assert_refused("dongle stop", "No dongle is started")

    async def test_starting_nothing(self):
        """Without hardware the message suggests what to do."""
        with patch("ctrfcat.dongle_commands.find_dongles", return_value=[]):
            await self.assert_refused("dongle start", "No RfCat dongle is connected")
            self.assertIn("dongle start sim", await self.run_command("dongle discover"))

    async def test_discover_shows_the_dongle_in_use(self):
        """The search knows which dongle this session has open."""
        await self.start()
        with patch("ctrfcat.dongle_commands.find_dongles", return_value=[]) as find:
            await self.run_command("dongle discover --usb-id 1234:abcd")
        self.assertEqual(find.call_args.args, ((0x1234, 0xABCD), SIMULATOR))

    async def test_status(self):
        """Hardware and firmware are described in full."""
        await self.start("radio set freq 433.92M")
        text = await self.run_command("dongle status")
        for expected in (
            "Chip             CC1111, 24 MHz crystal",
            "Firmware         YARDSTICKONE r0000 simulated",
            "Compiler         SDCCv370",
            "Bootloader       not installed",
            "Radio            433.920 MHz",
            "Activity         none",
        ):
            self.assertIn(expected, text)
        self.handle.memory[0xDF46:0xDF48] = b"\xf0\x0d"
        await self.run_command("radio listen")
        text = await self.run_command("dongle status")
        self.assertIn("Bootloader       CC-Bootloader", text)
        self.assertIn("Activity         Listen: 0 received", text)

    async def test_settings_from_last_time_are_offered(self):
        """After stopping, the next start knows the previous settings."""
        await self.start("radio set freq 433.92M", "modem set modulation ook")
        await self.run_command("dongle stop")
        text = await self.run_command("dongle start sim")
        self.assertIn("radio config load last", text)
        await self.run_command("radio config load last")
        self.assertIn("433.920 MHz ASK_OOK", self.app.describe_state())
        await self.run_command("dongle reset")
        await self.run_command("dongle stop")
        self.assertNotIn(
            "radio config load", await self.run_command("dongle start sim")
        )

    async def test_ping(self):
        """Echoes are compared and timed over both endpoints."""
        await self.start()
        for text in ("dongle ping --count 3", "dongle ping --count 3 --ep0"):
            with self.subTest(command=text):
                self.assertRegex(
                    await self.run_command(text),
                    r"^3 of 3 pings answered correctly; min \d+\.\d ms, average ",
                )
        with patch.object(SimulatedDongle, "_system", return_value=b"wrong"):
            self.assertEqual(
                await self.run_command("dongle ping --count 2"),
                "0 of 2 pings answered correctly",
            )

    async def test_reset(self):
        """A restart brings the defaults back, and the session goes on."""
        await self.start("radio set freq 433.92M", "radio listen")
        first = self.handle
        self.assertEqual(
            await self.run_command("dongle reset"),
            "Dongle RESET: Simulated YARD Stick One\n"
            "Radio: 902.000 MHz 2FSK 38.361 kBd, receiving",
        )
        self.assertIsNot(self.handle, first)
        self.assertFalse(self.app.jobs.running)
        self.assertIn("CC1111", await self.run_command("dongle status"))
        await self.run_command("dongle reset --ep0")
        self.assertNotIn("LOST", self.shown)

    async def test_reset_waits_for_the_same_dongle(self):
        """The firmware leaves the bus for a moment, and may return elsewhere."""
        device = object()
        first = Found(0, (0x1D50, 0x605B), (1, 5), "YARD Stick One", "GSG", "0042")
        other = Found(0, (0x1D50, 0x605B), (1, 2), "YARD Stick One", "GSG", "0007")
        again = Found(1, (0x1D50, 0x605B), (1, 6), "YARD Stick One", "GSG", "0042")
        busy = Found(1, (0x1D50, 0x605B), (1, 6), "", "", "0042", "not ready")
        first, other, again, busy = (
            Found(**{**vars(item), "device": device})
            for item in (first, other, again, busy)
        )
        searches = [[first], [other], [other, busy], [other, again]]
        opened = []

        def open_dongle(found):
            """Remember which dongle was opened, and simulate it."""
            opened.append(found)
            return SimulatedDongle([])

        with (
            patch.object(Found, "open", open_dongle),
            patch("ctrfcat.dongle_commands.find_dongles", return_value=[first]),
            patch(
                "ctrfcat.connection.find_dongles", side_effect=lambda _: searches.pop(0)
            ),
            patch("ctrfcat.connection.RESTART_DELAY", 0),
        ):
            searches.pop(0)
            await self.run_command("dongle start 0")
            await self.run_command("dongle reset")
        self.assertEqual(opened, [first, again])
        self.assertEqual(self.app.connection.found, again)

    async def test_reset_reports_a_dongle_that_stays_away(self):
        """The user learns why nothing is connected any more."""
        found = Found(0, (0x1D50, 0x605B), (1, 5), "YARD Stick One", device=object())
        with (
            patch.object(Found, "open", lambda _: SimulatedDongle([])),
            patch("ctrfcat.dongle_commands.find_dongles", return_value=[found]),
            patch("ctrfcat.connection.find_dongles", return_value=[]),
            patch("ctrfcat.connection.RESTART_DELAY", 0),
            patch("ctrfcat.connection.RESTART_TIMEOUT", 0.1),
        ):
            await self.run_command("dongle start")
            await self.assert_refused("dongle reset", "did not come back")
        self.assertIn("No dongle", self.app.describe_state())

    async def test_bootloader(self):
        """The switch needs agreement, and the dongle is gone afterwards."""
        await self.start()
        await self.assert_refused("dongle bootloader", "--confirm to approve")
        text = await self.run_command("dongle bootloader --confirm")
        self.assertTrue(text.startswith("Dongle in BOOTLOADER mode"))
        self.assertIn("No dongle", self.app.describe_state())
        self.assertNotIn("LOST", self.shown)

    async def test_led_and_codes(self):
        """Small switches, and codes in words."""
        await self.start()
        self.assertEqual(await self.run_command("dongle led off"), "LED: off")
        self.handle.codes = [0x0C, 0x13]
        self.assertEqual(
            await self.run_command("dongle codes"),
            "Last status: 0x0c  USB command received\n"
            "Last error:  0x13  the radio never started transmitting; the channel may "
            "have been busy",
        )
        self.assertEqual(
            await self.run_command("dongle codes clear"), "Firmware codes cleared"
        )
        self.assertIn("0x00  none", await self.run_command("dongle codes"))

    async def test_firmware_messages(self):
        """Debug text from the firmware is kept with its time."""
        await self.start()
        self.assertIn("no messages", await self.run_command("dongle log"))
        self.handle._debug("something happened")
        await asyncio.sleep(0.05)
        self.assertRegex(
            await self.run_command("dongle log"),
            r"^\d\d:\d\d:\d\d\.\d{3}  something happened$",
        )

    async def test_raw_commands(self):
        """Any firmware command can be sent, by name or number."""
        await self.start()
        for text, expected in (
            (
                "dongle send SYSTEM SYS_CMD_PING text:hello",
                "0xff/0x82 SYS_CMD_PING, 5 bytes: 68656c6c6f  |hello|",
            ),
            (
                "dongle send 0xff 0x82 0102",
                "0xff/0x82 SYS_CMD_PING, 2 bytes: 0102  |..|",
            ),
            (
                "dongle send NIC NIC_GET_AMP_MODE",
                "0x42/0x0b NIC_GET_AMP_MODE, 1 byte: 00  |.|",
            ),
        ):
            with self.subTest(command=text):
                self.assertEqual(await self.run_command(text), expected)
        long = await self.run_command(f"dongle send SYSTEM SYS_CMD_PING {'00' * 40}")
        self.assertEqual(len(long.splitlines()), 3)
        await self.assert_refused(
            "dongle send NIC SYS_CMD_PING", "belongs to SYSTEM, not to NIC"
        )
        await self.assert_refused("dongle send 0x99 1 --wait 50", "answer|time")
        await self.assert_refused("dongle send SYSTEM NOTHING", "name such as")

    async def test_raw_messages(self):
        """Messages that nobody asked for can be read as well."""
        await self.start()
        self.handle.inject(b"\1\2")
        self.assertEqual(
            await self.run_command("dongle recv NIC --cmd NIC_RECV"),
            "0x42/0x01 NIC_RECV, 2 bytes: 0102  |..|",
        )
        self.assertEqual(
            await self.run_command("dongle recv NIC --wait 10"),
            "No message within 10 ms",
        )
        self.assertEqual(
            await self.run_command("dongle recv NIC --all"), "No messages are waiting"
        )
        for number in range(3):
            self.handle.inject(bytes([number]))
        await asyncio.sleep(0.05)
        text = await self.run_command("dongle recv NIC --all")
        self.assertEqual(len(text.splitlines()), 3)

    async def test_safe_mode(self):
        """Firmware that does not answer can still be inspected."""
        text = await self.run_command("dongle start sim --safe")
        self.assertIn("safe mode", text)
        self.assertIn("Simulated YARD Stick One", self.app.describe_state())
        self.assertRegex(
            await self.run_command("dongle ping --ep0 --count 1"), "^1 of 1 ping "
        )
        self.assertIn("Last error", await self.run_command("dongle codes"))
        self.assertIn("RESET", await self.run_command("dongle reset --ep0"))

    async def test_firmware_that_does_not_answer(self):
        """A failed start leaves nothing open and explains itself."""

        class Mute(SimulatedDongle):
            """Firmware that reads commands and never answers."""

            def _command(self, app, cmd, data):
                """Ignore the command."""

        with (
            patch("ctrfcat.discovery.SimulatedDongle", lambda: Mute([])),
            patch("ctrfcat.dongle.PING_TIMEOUT", 20),
        ):
            await self.assert_refused("dongle start sim", "answer|respond|--safe")
        self.assertIn("No dongle", self.app.describe_state())
        await self.start()


class LostDongleTests(AppTestCase):
    """A dongle that is unplugged while it is in use."""

    async def test_unplugging_while_idle(self):
        """The loss is reported without a command, and settings are kept."""
        await self.start("radio set freq 433.92M")
        self.handle.unplug()
        await self.until("Dongle LOST: .*Use dongle start to reconnect")
        self.assertIn("radio config load last", self.shown)
        self.assertIn("No dongle", self.app.describe_state())
        await self.assert_refused("radio get freq", "No dongle is started")
        self.assertIn("radio config load last", await self.start())

    async def test_unplugging_while_listening(self):
        """The recording survives the loss."""
        await self.start("radio listen")
        self.handle.inject(b"\1\2\3")
        await self.until("010203")
        self.handle.unplug()
        await self.until("Dongle LOST")
        self.assertRegex(
            self.shown, r"Listen ended: the dongle was lost \(1 received.*listen-1\)"
        )
        self.assertEqual(self.shown.count("LOST"), 1)
        self.assertIn(
            "010203", await self.run_command("capture show listen-1 --view hex")
        )

    async def test_unplugging_during_a_transmission(self):
        """The command fails with a message instead of waiting."""
        await self.start("modem set drate 1200", "packet set flen 255")
        sending = asyncio.create_task(self.run_command(f"radio xmit {'55' * 250}"))
        await asyncio.sleep(0.1)
        started = time.monotonic()
        self.handle.unplug()
        with self.assertRaisesRegex(Exception, "dongle|USB"):
            await sending
        self.assertLess(time.monotonic() - started, 2)
        await self.until("Dongle LOST")

    async def test_unplugging_during_a_spectrum(self):
        """The window returns to text although the radio cannot be restored."""
        await self.start("radio specan")
        await asyncio.sleep(0.2)
        self.handle.unplug()
        await self.until("Spectrum ended: the dongle was lost")
        await self.until("Dongle LOST")

    async def test_closing_after_a_loss(self):
        """The application ends normally right after the dongle is gone."""
        await self.start("radio listen")
        self.handle.unplug()
        await self.close_app(self.app)
        self.assertIsNone(self.app.connection.dongle)

    async def test_starting_again_before_the_loss_is_handled(self):
        """dongle start works at once after replugging."""
        await self.start()
        dongle = self.app.connection.dongle
        self.handle.unplug()
        while not dongle.lost:
            await asyncio.sleep(0)
        text = await self.start()
        self.assertIn("Dongle STARTED", text)
        await asyncio.sleep(0.05)
        self.assertTrue(self.app.connection.connected)


if __name__ == "__main__":
    unittest.main()
