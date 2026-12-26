"""USB discovery, dongle selection, and the connection's lifecycle."""

import asyncio
import errno
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import rflib
from ctui import CommandError, CommandValidationError
from usb.core import NoBackendError, USBError

from ctrfcat import discovery
from ctrfcat.connection import Connection
from ctrfcat.discovery import SIMULATOR, UsbId, choose, find_dongles, recognized
from ctrfcat.dongle import DongleLost


def usb_device(vendor, product, address=1, bus=1):
    """Return the attributes of a pyusb device that discovery reads."""
    return SimpleNamespace(
        idVendor=vendor,
        idProduct=product,
        bus=bus,
        address=address,
        iManufacturer=1,
        iProduct=2,
        iSerialNumber=3,
    )


STRINGS = {1: "Great Scott Gadgets", 2: "YARD Stick One", 3: "009a"}


class UsbCase(unittest.IsolatedAsyncioTestCase):
    """Replace the USB bus and its string descriptors."""

    def attach(self, *devices, error=None):
        """Pretend that exactly these devices are connected."""

        def text(_device, index):
            """Return a string descriptor or fail like a missing permission."""
            if error:
                raise error
            return STRINGS[index]

        for target, value in (
            ("usb.core.find", lambda find_all: iter(devices)),
            ("usb.util.get_string", text),
            ("usb.util.dispose_resources", lambda _device: None),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class DiscoveryTests(UsbCase):
    """Dongles are found, described, and selected."""

    def test_the_installed_rflib_decides_what_is_a_dongle(self):
        """All of rflib's USB IDs are recognized and a bootloader is harmless."""
        devices = [usb_device(*ids) for ids in discovery.MODELS]
        devices += [usb_device(*ids) for ids in discovery.BOOTLOADERS]
        devices.append(usb_device(0x1234, 0x5678))
        found = recognized(devices)
        self.assertEqual(
            {(item.idVendor, item.idProduct) for item in found}, set(discovery.MODELS)
        )
        self.assertFalse(sys.stdin.closed)

    def test_a_future_dongle_known_to_rflib_appears(self):
        """Support for new hardware arrives with a newer rflib."""
        future = usb_device(0x1D50, 0x9999)

        def newer():
            """Stand in for the search function of a later release."""
            found = []
            for bus in usb.busses():  # noqa: F821  pylint: disable=E0602
                found += [item for item in bus.devices if item.idProduct == 0x9999]
            return found

        self.attach(future)
        with patch.object(discovery.chipcon_usb, "getRfCatDevices", newer):
            self.assertEqual(find_dongles()[0].serial, "009a")
        self.assertEqual(find_dongles(), [])
        self.assertEqual(len(find_dongles((0x1D50, 0x9999))), 1)

    def test_order_and_description(self):
        """Dongles are numbered by position, with their USB identity."""
        self.attach(usb_device(0x1D50, 0x605B, 7), usb_device(0x1D50, 0x6048, 2))
        found = find_dongles()
        self.assertEqual([item.location for item in found], [(1, 2), (1, 7)])
        self.assertEqual(
            found[1].details,
            "YARD Stick One — Great Scott Gadgets — serial 009a — USB 1:7",
        )
        self.assertIn("009a", discovery.describe_dongles(found))

    def test_missing_permission(self):
        """Without access the model is still named and the fix is stated."""
        self.attach(
            usb_device(0x1D50, 0x605B),
            error=USBError("Access denied", errno=errno.EACCES),
        )
        found = find_dongles()
        self.assertEqual(found[0].product, "YARD Stick One")
        self.assertIn("permission", found[0].problem)
        with self.assertRaises(CommandError) as caught:
            choose("0", found)
        self.assertIn("README", str(caught.exception))

    def test_bootloader_is_explained(self):
        """A dongle waiting for firmware is listed but cannot be started."""
        self.attach(usb_device(0x1D50, 0x605C))
        with self.assertRaises(CommandError) as caught:
            choose("0", find_dongles())
        self.assertIn("bootloader mode", str(caught.exception))

    def test_the_active_dongle_is_not_opened_again(self):
        """Its description is reused while it is in use."""
        self.attach(usb_device(0x1D50, 0x605B))
        active = find_dongles()[0]
        with patch("usb.util.get_string", side_effect=AssertionError):
            again = find_dongles(active=active)[0]
        self.assertEqual(
            (again.serial, again.problem), ("009a", "in use by this session")
        )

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
        backend, device = object(), usb_device(0x1D50, 0x605B)

        def find(find_all, backend=None):
            """Return the device only when a backend is given."""
            self.assertTrue(find_all)
            if backend is None:
                raise NoBackendError("No backend")
            return iter([device])

        self.attach(device)
        with (
            patch("usb.core.find", side_effect=find) as called,
            patch.object(discovery, "get_libusb1_backend", lambda: backend),
        ):
            self.assertEqual(find_dongles()[0].product, "YARD Stick One")
        self.assertIs(called.call_args.kwargs["backend"], backend)

    def test_choose(self):
        """An index wins over a serial number, and mistakes list the options."""
        self.attach(usb_device(0x1D50, 0x605B, 1))
        found = find_dongles()
        self.assertIs(choose("sim", []), SIMULATOR)
        self.assertIs(choose("0", found), found[0])
        self.assertIs(choose("009A", found), found[0])
        for target, dongles, expected in (
            ("0", [], "No RfCat dongle is connected"),
            ("3", found, "Connected: 0 (YARD Stick One 009a)"),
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
        """Every suggestion says which device it is, and sim is always there."""
        context = SimpleNamespace(arguments={}, app=None)
        self.attach(usb_device(0x1D50, 0x605B, 1), usb_device(0x1D50, 0x605B, 2))
        items = await discovery.complete_dongles(context)
        self.assertEqual(
            [item.value for item in items], ["0", "1", "009a", "009a", "sim"]
        )
        self.assertTrue(all(item.help for item in items))
        self.attach()
        items = await discovery.complete_dongles(context)
        # Tab takes the first suggestion, so the hint that inserts nothing is last.
        self.assertEqual([item.value for item in items], ["sim", ""])
        with (
            patch("usb.core.find", side_effect=NoBackendError("No backend")),
            patch.object(discovery, "get_libusb1_backend", None),
        ):
            items = await discovery.complete_dongles(context)
        self.assertEqual([item.value for item in items], ["sim", ""])
        self.assertIn("libusb", items[1].help)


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
        await asyncio.sleep(0.05)
        self.assertLessEqual(threading.active_count(), before)
        await self.connection.open(SIMULATOR)

    async def test_waiting_for_packets_does_not_block_commands(self):
        """Settings can change while a capture waits."""
        await self.connection.open(SIMULATOR)
        nic = rflib.APP_NIC
        waiting = asyncio.create_task(self.connection.message(nic, 0x77, 0.5))
        await asyncio.sleep(0.05)
        await asyncio.wait_for(self.connection.run(lambda d: d.setChannel(3)), 0.3)
        self.assertFalse(waiting.done())
        self.assertIsNone(await waiting)

    async def test_unplugging_is_reported_once(self):
        """The event loop learns about a lost dongle, and commands explain it."""
        await self.connection.open(SIMULATOR)
        self.connection.dongle._handle.unplug()
        await asyncio.sleep(0.2)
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
