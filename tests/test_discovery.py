"""USB discovery, dongle selection, and the connection's lifecycle.

Everything that involves hardware runs through the real pyusb on a simulated bus.
"""

import asyncio
import errno
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import rflib
import usb.core
from ctui import CommandError, CommandValidationError
from support import PATIENCE, AppTestCase, eventually
from usb.core import NoBackendError
from usb_bus import UsbBus, UsbDongle

from ctrfcat import discovery
from ctrfcat.connection import Connection
from ctrfcat.discovery import SIMULATOR, UsbId, choose, find_dongles, recognized
from ctrfcat.dongle import Dongle, DongleLost


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    """Dongles are found, described, and selected."""

    def attach(self, *dongles: UsbDongle) -> UsbBus:
        """Connect exactly these devices to the computer."""
        bus = UsbBus(*dongles)
        self.enterContext(bus.attached())
        return bus

    def test_the_installed_rflib_decides_what_is_a_dongle(self):
        """All of rflib's USB IDs are recognized and a bootloader is harmless."""
        devices = [
            SimpleNamespace(idVendor=vendor, idProduct=product)
            for vendor, product in (
                *discovery.MODELS,
                *discovery.BOOTLOADERS,
                (0x1234, 0x5678),
            )
        ]
        found = recognized(devices)
        self.assertEqual(
            {(item.idVendor, item.idProduct) for item in found}, set(discovery.MODELS)
        )
        self.assertFalse(sys.stdin.closed)

    def test_a_future_dongle_known_to_rflib_appears(self):
        """Support for new hardware arrives with a newer rflib."""

        def newer():
            """Stand in for the search function of a later release."""
            found = []
            for bus in usb.busses():  # pylint: disable=no-member
                found += [item for item in bus.devices if item.idProduct == 0x9999]
            return found

        self.attach(UsbDongle(0x1D50, 0x9999), UsbDongle(0x1234, 0x5678))
        with patch.object(discovery.chipcon_usb, "getRfCatDevices", newer):
            self.assertEqual([item.serial for item in find_dongles()], ["009a"])
        self.assertEqual(find_dongles(), [])
        self.assertEqual(len(find_dongles((0x1D50, 0x9999))), 1)

    def test_known_dongles_do_not_depend_on_rflib(self):
        """A search function that works in another way does not break discovery."""

        def different():
            """Stand in for one that searches with another part of pyusb."""
            return list(usb.core.find(find_all=True))

        self.attach(UsbDongle())
        for function in (different, None):
            with patch.object(discovery.chipcon_usb, "getRfCatDevices", function):
                self.assertEqual(len(find_dongles()), 1)

    def test_order_and_description(self):
        """Dongles are numbered by port, whatever order they were plugged in."""
        self.attach(UsbDongle(port=2), UsbDongle(product=0x6048, port=1))
        found = find_dongles()
        self.assertEqual([item.location for item in found], [(1, 2), (1, 1)])
        self.assertEqual(
            found[1].details,
            "YARD Stick One — Great Scott Gadgets — serial 009a — USB port 1-2",
        )
        self.assertRegex(discovery.describe_dongles(found), r"009a +1d50:605b +1-2 ")

    def test_places(self):
        """Ports behind hubs have several numbers, and some systems tell none."""
        for port, text in (((1, 2), "1-2"), ((3, 4, 1), "3-4.1"), ((1,), "1:7")):
            with self.subTest(port=port):
                found = discovery.Found(0, location=(port[0], 7), port=port)
                self.assertEqual(found.place, text)

    def test_descriptions_are_safe_to_print(self):
        """Control characters in a device's texts do not reach the terminal."""
        self.attach(UsbDongle(strings={2: "Yard\x1b[2J stick\r\n", 3: "\x0742"}))
        found = find_dongles()[0]
        self.assertEqual((found.product, found.serial), ("Yard[2J stick", "42"))

    def test_a_dongle_that_cannot_be_opened(self):
        """The model is still named, with the reason and what to do about it."""
        for code, problem in (
            (errno.EACCES, discovery.NO_ACCESS),
            (errno.ENOSYS, discovery.NO_DRIVER),
        ):
            with self.subTest(problem=problem):
                dongle = UsbDongle()
                dongle.refusal = code
                self.attach(dongle)
                found = find_dongles()
                self.assertEqual(found[0].label, "YARD Stick One")
                self.assertEqual(found[0].problem, problem)
                with self.assertRaises(CommandError) as caught:
                    choose("0", found)
                self.assertEqual(
                    str(caught.exception), f"Cannot start YARD Stick One: {problem}"
                )

    def test_a_dongle_that_does_not_answer(self):
        """It is not mistaken for one without permission, and can be started."""
        dongle = UsbDongle()
        dongle.mute = True
        self.attach(dongle)
        found = find_dongles()
        self.assertEqual((found[0].label, found[0].problem), ("YARD Stick One", ""))
        self.assertIs(choose("0", found), found[0])
        self.assertEqual(dongle.handles, 0)

    def test_bootloader_is_explained(self):
        """A dongle waiting for firmware is listed but cannot be started."""
        self.attach(UsbDongle(product=0x605C))
        with self.assertRaises(CommandError) as caught:
            choose("0", find_dongles())
        self.assertIn("bootloader mode", str(caught.exception))

    def test_the_active_dongle_is_not_opened_again(self):
        """Its description is reused while it is in use."""
        dongle = UsbDongle()
        self.attach(dongle)
        active = find_dongles()[0]
        dongle.refusal = errno.EACCES
        again = find_dongles(active=active)[0]
        self.assertEqual((again.serial, again.problem), ("009a", discovery.IN_USE))

    def test_missing_libusb(self):
        """The error names the package to install."""
        for backend in (None, lambda: None):
            with (
                self.subTest(backend=backend),
                patch("usb.core.find", side_effect=NoBackendError("No backend")),
                patch.object(discovery, "get_libusb1_backend", backend),
                self.assertRaises(CommandError) as caught,
            ):
                find_dongles()
            self.assertIn("apt install libusb", str(caught.exception))

    def test_packaged_libusb(self):
        """libusb-package helps out where the system has no libusb."""
        bus, search = UsbBus(UsbDongle()), usb.core.find

        def find(find_all, backend=None):
            """Search only when a backend is given."""
            if backend is None:
                raise NoBackendError("No backend")
            return search(find_all=find_all, backend=backend)

        with (
            patch("usb.core.find", side_effect=find),
            patch.object(discovery, "get_libusb1_backend", lambda: bus),
        ):
            self.assertEqual(find_dongles()[0].product, "YARD Stick One")

    def test_choose(self):
        """An index wins over a serial number, and mistakes list the options."""
        self.attach(UsbDongle(), UsbDongle(), UsbDongle(strings={3: "0042"}))
        found = find_dongles()
        self.assertIs(choose("sim", []), SIMULATOR)
        self.assertIs(choose("0", found), found[0])
        self.assertIs(choose("009A", found[1:]), found[1])
        self.assertIs(choose("0042", found), found[2])
        for target, dongles, expected in (
            ("0", [], "No RfCat dongle is connected"),
            ("3", found[:1], "Connected: 0 (YARD Stick One 009a)"),
            ("009a", found, "Choose one by its index: 0 or 1"),
        ):
            with self.assertRaises(CommandError) as caught:
                choose(target, dongles)
            self.assertIn(expected, str(caught.exception))

    def test_usb_id(self):
        """IDs are written like lsusb shows them."""
        self.assertEqual(UsbId("1d50:605B"), (0x1D50, 0x605B))
        self.assertEqual(str(UsbId("0451:4715")), "0451:4715")
        for text in ("1d50", "1d50:605b:1", "xyz:1", "12345:1", "-1:1"):
            with self.subTest(text=text), self.assertRaises(CommandValidationError):
                UsbId(text)

    async def test_completion(self):
        """Every suggestion selects one dongle, and says which it is."""

        async def suggested(*serials: str) -> list[str]:
            """Return the suggestions with dongles that have these serial numbers."""
            self.attach(*(UsbDongle(strings={3: serial}) for serial in serials))
            context = SimpleNamespace(arguments={}, app=None)
            items = await discovery.complete_dongles(context)
            self.assertTrue(all(item.help for item in items))
            return [item.value for item in items]

        self.assertEqual(await suggested("0042"), ["0", "sim"])
        self.assertEqual(
            await suggested("0042", "0043"), ["0", "1", "0042", "0043", "sim"]
        )
        # The same firmware release gives every dongle the same serial number.
        self.assertEqual(await suggested("009a", "009a"), ["0", "1", "sim"])
        # Tab takes the first suggestion, so the hint that inserts nothing is last.
        self.assertEqual(await suggested(), ["sim", ""])
        with (
            patch("usb.core.find", side_effect=NoBackendError("No backend")),
            patch.object(discovery, "get_libusb1_backend", None),
        ):
            items = await discovery.complete_dongles(
                SimpleNamespace(arguments={}, app=None)
            )
        self.assertEqual([item.value for item in items], ["sim", ""])
        self.assertIn("libusb", items[1].help)


class UsbTests(AppTestCase):
    """Commands reach the firmware through pyusb, and leave nothing behind."""

    async def asyncSetUp(self):
        """Plug in two dongles that only their port tells apart."""
        await super().asyncSetUp()
        self.first, self.second = UsbDongle(port=1), UsbDongle(port=2)
        self.bus = UsbBus(self.first, self.second)
        self.enterContext(self.bus.attached())

    async def test_every_kind_of_transfer(self):
        """Commands, control requests, and received packets arrive unchanged."""
        text = await self.run_command("dongle start 1")
        self.assertTrue(text.startswith("Dongle STARTED: YARD Stick One 009a\n"))
        self.assertEqual((self.first.handles, self.second.handles), (0, 1))
        self.assertIn(discovery.IN_USE, await self.run_command("dongle discover"))
        for text, expected in (
            ("radio set freq 433.92M", "433.920044 MHz"),
            ("dongle ping --count 2", "2 of 2 pings"),
            ("dongle ping --count 2 --ep0", "2 of 2 pings"),
            ("dongle codes", "Last error:  0x00  none"),
            ("dongle address", "USB address: 5"),
            ("memory peek 0xdf00 --bytecount 2 --ep0", "0c 4e"),
            ("memory poke 0xdf02 40", ""),
            ("register get PKTLEN", "0x40"),
            ("radio xmit text:HALLO", "|HALLO|"),
            ("packet set flen 500", "500"),
        ):
            with self.subTest(command=text):
                self.assertIn(expected, await self.run_command(text))
        self.second.firmware.inject(bytes(range(250)) * 2)
        self.assertIn("500 bytes", await self.run_command("radio recv"))
        await self.run_command("dongle stop")
        self.assertEqual((self.second.handles, self.second.claimed), (0, False))

    async def test_reset_returns_to_the_same_dongle(self):
        """It has a new address then, and the other one looks just the same."""
        with patch("ctrfcat.connection.RESTART_DELAY", 0.3):
            await self.run_all("dongle start 1", "radio set freq 433.92M")
            await self.run_command("dongle reset")
        found = self.app.connection.found
        self.assertEqual((found.location, found.port), ((1, 3), (1, 2)))
        self.assertEqual((self.first.handles, self.second.handles), (0, 1))
        self.assertIn("902.000 MHz", self.app.describe_state())
        self.assertNotIn("LOST", self.shown)

    async def test_resetting_the_port_revives_a_stuck_dongle(self):
        """It names no serial number before, but it is the same dongle afterwards."""
        self.second.firmware.hung = self.second.mute = True
        with patch("ctrfcat.dongle.PING_TIMEOUT", 20):
            await self.assert_refused("dongle start 1", "--safe.*dongle reset --usb")
        with patch("ctrfcat.connection.RESTART_DELAY", 0.01):
            await self.run_all("dongle start 1 --safe", "dongle reset --usb")
        self.assertEqual((self.first.resets, self.second.resets), (0, 1))
        self.assertIn("1 of 1 ping", await self.run_command("dongle ping --count 1"))

    async def test_an_index_means_the_same_dongle_after_a_reset(self):
        """The first one gets the highest address, but it stays the first."""
        with patch("ctrfcat.connection.RESTART_DELAY", 0.3):
            await self.run_all("dongle start 0", "dongle reset", "dongle stop")
        self.assertGreater(self.first.address, self.second.address)
        await self.run_command("dongle start 0")
        self.assertEqual((self.first.handles, self.second.handles), (1, 0))

    async def test_reset_reports_a_dongle_that_stays_away(self):
        """The user learns why nothing is connected any more."""
        await self.run_command("dongle start 1")
        self.bus.dongles.remove(self.second)
        with (
            patch("ctrfcat.connection.RESTART_DELAY", 0),
            patch("ctrfcat.connection.RESTART_TIMEOUT", 0.1),
        ):
            await self.assert_refused("dongle reset", "did not come back")
        self.assertIn("No dongle", self.app.describe_state())
        self.assertEqual((self.first.handles, self.second.handles), (0, 0))

    async def test_unplugging(self):
        """The loss is noticed at once, and the dongle can be started again."""
        await self.run_all("dongle start 1", "radio listen")
        self.bus.unplug(self.second)
        await self.until("Dongle LOST: The dongle was disconnected")
        self.assertEqual((self.second.handles, self.second.claimed), (0, False))
        await self.assert_refused("dongle start 1", r"Connected: 0 \(YARD Stick One")
        self.bus.plug(UsbDongle(port=2))
        await self.run_command("dongle start 1")

    async def test_another_program_uses_the_dongle(self):
        """The message says so, and the dongle is closed again."""
        self.first.taken = True
        await self.assert_refused("dongle start", "busy.*Close other programs")
        self.assertEqual(self.first.handles, 0)
        self.first.taken = False
        await self.run_command("dongle start")

    async def test_stopping_while_it_starts(self):
        """A dongle that is not wanted any more is closed, and asked nothing else."""
        for end, error in (("stop", DongleLost), ("cancel", asyncio.CancelledError)):
            answer = threading.Event()
            slow = patch.object(
                Dongle, "answers", lambda _, ready=answer: ready.wait(PATIENCE)
            )
            next_question = patch.object(Dongle, "getBuildInfo")
            with self.subTest(end=end), slow, next_question as asked:
                starting = asyncio.create_task(self.run_command("dongle start"))
                await eventually(lambda: self.first.claimed)
                stopping = asyncio.create_task(self.app.release())
                if end == "cancel":
                    starting.cancel()
                await eventually(lambda: not self.app.connection._worker)
                answer.set()
                await stopping
                with self.assertRaises(error):
                    await starting
                asked.assert_not_called()
                self.assertEqual((self.first.handles, self.first.claimed), (0, False))
        self.assertNotIn("LOST", self.shown)

    async def test_stopping_before_the_firmware_is_known(self):
        """A dongle that is already open does not have to answer first."""
        asked = threading.Event()

        def silent(dongle):
            """Wait for an answer that does not come."""
            asked.set()
            return dongle.recv(rflib.APP_SYSTEM, rflib.SYS_CMD_BUILDTYPE, 60000)

        with patch.object(Dongle, "getBuildInfo", silent):
            starting = asyncio.create_task(self.run_command("dongle start"))
            await eventually(asked.is_set)
            await self.app.release()
            with self.assertRaisesRegex(DongleLost, "is being stopped"):
                await starting
        self.assertEqual((self.first.handles, self.first.claimed), (0, False))
        await self.run_command("dongle start")

    async def test_starting_twice(self):
        """The second start neither disturbs the first nor searches again."""
        starting = asyncio.create_task(self.run_command("dongle start 0"))
        await asyncio.sleep(0)
        with self.assertRaisesRegex(CommandError, "already start"):
            await self.app.dispatch("dongle start 1")
        self.assertIn("STARTED", await starting)
        self.first.refusal = errno.EACCES
        await self.assert_refused("dongle start 0", "already started; use dongle stop")
        self.assertIn("CC1111", await self.run_command("dongle status"))


class ConnectionTests(unittest.IsolatedAsyncioTestCase):
    """The worker thread, error translation, and shutdown."""

    def setUp(self):
        """Shorten reads so that closing is quick."""
        self.lost = []
        self.connection = Connection(self.lost.append)
        patcher = patch("ctrfcat.dongle.READ_TIMEOUT", 5)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncTearDown(self):
        """Never leave a worker behind."""
        await self.connection.close()

    async def test_commands_need_a_dongle(self):
        """The error explains how to start one."""
        with self.assertRaises(CommandError) as caught:
            await self.connection.run(lambda dongle: None)
        self.assertIn("dongle start sim", str(caught.exception))

    async def test_open_once(self):
        """A second start is refused and the first stays usable."""
        await self.connection.open(SIMULATOR)
        self.assertIn("YARDSTICKONE", self.connection.firmware)
        with self.assertRaises(CommandError):
            await self.connection.open(SIMULATOR)
        self.assertTrue(self.connection.connected)

    async def test_errors_keep_their_meaning(self):
        """rflib's plain exceptions become messages and defects stay visible."""
        await self.connection.open(SIMULATOR)

        def refuse(_dongle):
            """Fail like rflib's argument checks."""
            raise Exception("Can't set PQT")  # pylint: disable=W0719

        with self.assertRaises(CommandError) as caught:
            await self.connection.run(refuse)
        self.assertIn("Can't set PQT", str(caught.exception))
        with self.assertRaises(ZeroDivisionError):
            await self.connection.run(lambda dongle: 1 / 0)

    async def test_failed_open_releases_everything(self):
        """After a failure another start works and no thread remains."""
        before = threading.active_count()
        with (
            patch("ctrfcat.connection.Dongle", side_effect=CommandError("busy")),
            self.assertRaises(CommandError),
        ):
            await self.connection.open(SIMULATOR)
        await eventually(lambda: threading.active_count() <= before)
        await self.connection.open(SIMULATOR)

    async def test_waiting_for_packets_does_not_block_commands(self):
        """Settings can change while a capture waits."""
        await self.connection.open(SIMULATOR)
        address = rflib.APP_NIC, rflib.NIC_RECV
        waiting = asyncio.create_task(self.connection.message(*address, 60))
        await asyncio.sleep(0)
        await self.connection.run(lambda dongle: dongle.setChannel(3))
        self.assertFalse(waiting.done())
        self.connection.dongle._handle.inject(b"packet")
        self.assertEqual((await waiting)[0], b"packet")
        self.assertIsNone(await self.connection.message(*address, 0.01))

    async def test_unplugging_is_reported_once(self):
        """The event loop learns about a lost dongle, and commands explain it."""
        await self.connection.open(SIMULATOR)
        self.connection.dongle._handle.unplug()
        await eventually(lambda: self.lost)
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.lost), 1)
        self.assertFalse(self.connection.connected)
        with self.assertRaises(CommandError) as caught:
            await self.connection.run(lambda dongle: None)
        self.assertIn("dongle start to reconnect", str(caught.exception))

    async def test_restart_reconnects_without_an_alarm(self):
        """A requested restart returns a fresh dongle and is not a loss."""
        await self.connection.open(SIMULATOR)
        await self.connection.run(lambda dongle: dongle.setChannel(9))
        await self.connection.restart(rflib.RfCat.RESET)
        channel = await self.connection.run(lambda dongle: dongle.getChannel())
        self.assertEqual((channel, self.lost), (0, []))

    async def test_close_interrupts_a_waiting_command(self):
        """Stopping does not wait for a long command to finish."""
        await self.connection.open(SIMULATOR)
        waiting = asyncio.create_task(
            self.connection.run(lambda dongle: dongle.recv(0x42, 0x77, 20000))
        )
        await asyncio.sleep(0.05)
        await asyncio.wait_for(self.connection.close(), 2)
        with self.assertRaises(DongleLost):
            await waiting


if __name__ == "__main__":
    unittest.main()
