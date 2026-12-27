"""Find RfCat dongles on USB and offer them as suggestions.

Enumeration blocks, so async callers use a worker thread. Results are advice, not
an allowlist: dongle start --usb-id opens hardware that rflib does not know yet.
"""

import asyncio
import errno
import sys
import threading
from collections import Counter
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from types import FunctionType, SimpleNamespace
from typing import Any

import usb
from ctui import CommandError, CommandValidationError, CompletionItem
from rflib import chipcon_usb
from tabulate import tabulate
from usb.backend import libusb1
from usb.legacy import DeviceHandle

from ctrfcat.formatting import printable
from ctrfcat.simulator import SimulatedDongle

try:
    from libusb_package import get_libusb1_backend
except ImportError:
    # A dependency only on Windows and macOS, which have no libusb of their own.
    get_libusb1_backend = None

SIMULATED = "sim"
MODELS = {
    (0x1D50, 0x605B): "YARD Stick One",
    (0x1D50, 0x6047): "Chronos access point",
    (0x1D50, 0x6048): "CC1111EMK (Don's Dongle)",
    (0x1D50, 0xECC1): "SRF-Stick",
    (0x0451, 0x4715): "RfCat dongle with TI's USB ID",
}
BOOTLOADERS = {
    (0x1D50, 0x605C): "YARD Stick One",
    (0x1D50, 0x6049): "Chronos access point",
    (0x1D50, 0x604A): "CC1111EMK (Don's Dongle)",
    (0x1D50, 0xECC0): "SRF-Stick",
}
NO_ACCESS = (
    "no USB permission; see Linux permissions in the README"
    if sys.platform.startswith("linux")
    else "no USB access; another program may be using it"
)
NO_DRIVER = "no WinUSB driver; see Installation in the README"
IN_BOOTLOADER = "in bootloader mode; flash firmware or plug it in again"
IN_USE = "in use by this session"
NO_LIBUSB = (
    "libusb was not found, so USB dongles cannot be used. Install libusb 1.0 (apt "
    "install libusb-1.0-0 on Debian and Ubuntu) or the Python package libusb-package"
)


# Windows opens a dongle only once, so a search for suggestions that is still running
# must not get in the way of the search that starts a dongle.
_searching = threading.Lock()


def _notation(usb_id: tuple[int, int]) -> str:
    """Return a vendor and product ID like lsusb shows them."""
    return f"{usb_id[0]:04x}:{usb_id[1]:04x}"


class UsbId(tuple):
    """A USB vendor and product ID written as 1d50:605b."""

    def __new__(cls, text: str):
        """Parse two hexadecimal numbers separated by a colon."""
        try:
            vendor, product = (int(part, 16) for part in text.split(":"))
        except ValueError:
            vendor = product = -1
        if not (0 <= vendor <= 0xFFFF and 0 <= product <= 0xFFFF):
            raise CommandValidationError(
                "The USB ID must be VENDOR:PRODUCT in hex, such as 1d50:605b"
            )
        return super().__new__(cls, (vendor, product))

    def __str__(self) -> str:
        """Return the usual notation."""
        return _notation(self)


@dataclass(frozen=True)
class Found:
    """One dongle that is connected now, or the simulated one.

    location is its bus and address, and the address changes whenever it restarts.
    port is where it is plugged in: the bus, then the port of every hub on the way.
    problem says why it cannot be started, and is empty when it can.
    """

    index: int
    usb_id: tuple[int, int] = (0, 0)
    location: tuple[int, int] = (0, 0)
    port: tuple[int, ...] = ()
    product: str = ""
    maker: str = ""
    serial: str = ""
    problem: str = ""
    device: Any = field(default=None, compare=False, repr=False)

    @property
    def simulated(self) -> bool:
        """Return whether this is the built-in simulator."""
        return self.device is None

    @property
    def target(self) -> str:
        """Return the shortest word that selects this dongle."""
        return SIMULATED if self.simulated else str(self.index)

    @property
    def place(self) -> str:
        """Return the USB port like Linux names it, or bus and address without one."""
        bus, address = self.location
        ports = ".".join(str(number) for number in self.port[1:])
        return f"{bus}-{ports}" if ports else f"{bus}:{address}"

    @property
    def usb_name(self) -> str:
        """Return vendor and product ID in the usual notation."""
        return _notation(self.usb_id)

    @property
    def label(self) -> str:
        """Return the product name with its serial number."""
        return self.product + (f" {self.serial}" if self.serial else "")

    def same(self, other: "Found") -> bool:
        """Return whether other is this dongle, perhaps after a restart.

        Dongles with the same firmware release share their serial number, so only
        the port tells them apart. One that does not answer has no serial number.
        """
        serials = {self.serial, other.serial} - {""}
        return len(serials) < 2 and (self.usb_id, self.port) == (
            other.usb_id,
            other.port,
        )

    @property
    def details(self) -> str:
        """Return one line that tells this dongle apart from others."""
        if self.simulated:
            return "Simulated YARD Stick One with a gate remote and a sensor nearby"
        parts = [self.product, self.maker]
        if self.serial:
            parts.append(f"serial {self.serial}")
        parts += [f"USB port {self.place}", self.problem]
        return " — ".join(part for part in parts if part)

    def open(self) -> Any:
        """Return an unclaimed USB handle, or a freshly booted simulator."""
        return SimulatedDongle() if self.simulated else DeviceHandle(self.device)

    def reset(self) -> None:
        """Reset the USB port, which the dongle has to be closed for."""
        if self.simulated:
            return
        try:
            self.device.reset()
        except usb.USBError as error:
            # Some systems report the dongle as gone, although it comes back.
            if error.errno not in (errno.ENODEV, errno.ENOENT):
                raise CommandError(f"Cannot reset the USB port: {error}") from error
        finally:
            usb.util.dispose_resources(self.device)


SIMULATOR = Found(-1, product="Simulated YARD Stick One")


def recognized(devices: list) -> list:
    """Return the USB devices that the installed rflib supports.

    A newer rflib thereby brings its new hardware along. rflib's function searches
    USB itself and, on finding a bootloader, prints a message and exits Python. This
    runs a copy of it that searches the given list and can do neither. Should a later
    function need more than that, only the dongles in MODELS are recognized.
    """
    function = getattr(chipcon_usb, "getRfCatDevices", None)
    if function is None:
        return []
    names = {
        **vars(chipcon_usb),
        "usb": SimpleNamespace(busses=lambda: [SimpleNamespace(devices=devices)]),
        "print": lambda *_args, **_kwargs: None,
        "exit": lambda *_args: None,
    }
    try:
        return FunctionType(function.__code__, names)()
    except Exception:  # pylint: disable=broad-exception-caught
        return []


def _inspect(device: Any) -> tuple[list[str], str]:
    """Return maker, product, and serial number, and why it cannot be started.

    A dongle that does not even answer this can still be started with --safe.
    """
    texts, problem = ["", "", ""], ""
    try:
        # This opens the device. pyusb would hide the reason if get_string failed to.
        device.get_active_configuration()
        for position, index in enumerate(
            (device.iManufacturer, device.iProduct, device.iSerialNumber)
        ):
            if index:
                texts[position] = printable(usb.util.get_string(device, index))
    except NotImplementedError:
        problem = NO_DRIVER
    except (usb.USBError, ValueError) as error:
        # pyusb raises ValueError when it cannot read the list of languages.
        if getattr(error, "errno", None) == errno.EACCES:
            problem = NO_ACCESS
    finally:
        with suppress(usb.USBError, NotImplementedError):
            usb.util.dispose_resources(device)
    return texts, problem


def _usb_devices() -> list:
    """Return all USB devices, with the system's libusb or the one we depend on.

    pyusb alone would also take the outdated libusb 0.1. Other programs install it on
    Windows, where it finds no dongle that uses the WinUSB driver.
    """
    backend = libusb1.get_backend()
    if not backend and get_libusb1_backend:
        backend = get_libusb1_backend()
    if not backend:
        raise CommandError(NO_LIBUSB)
    return list(usb.core.find(find_all=True, backend=backend))


def find_dongles(
    usb_id: tuple[int, int] | None = None, active: Found | None = None
) -> list[Found]:
    """Return connected dongles in the order of their USB ports.

    The order by address would change whenever a dongle restarts, and a user who
    starts dongle 0 again could get another one that looks the same.

    usb_id adds one more vendor and product ID. active is the dongle in use now; its
    description is reused, because some systems refuse to open a dongle twice.
    """
    with _searching:
        try:
            devices = _usb_devices()
        except usb.USBError as error:
            raise CommandError(f"Cannot search USB: {error}") from error
        return _describe(devices, usb_id, active)


def _port(device: Any) -> tuple[int, ...]:
    """Return a device's bus and the port numbers on the way to it."""
    return (device.bus, *(device.port_numbers or ()))


def _describe(
    devices: list, usb_id: tuple[int, int] | None, active: Found | None
) -> list[Found]:
    """Return the dongles among all USB devices."""
    known = {id(device) for device in recognized(devices)}
    results: list[Found] = []
    for device in sorted(devices, key=lambda item: (_port(item), item.address)):
        ids = (device.idVendor, device.idProduct)
        location = (device.bus, device.address)
        if ids in BOOTLOADERS:
            texts, problem = ["", BOOTLOADERS[ids], ""], IN_BOOTLOADER
        elif id(device) in known or ids in MODELS or ids == usb_id:
            if active and active.location == location and active.usb_id == ids:
                texts = [active.maker, active.product, active.serial]
                problem = IN_USE
            else:
                texts, problem = _inspect(device)
        else:
            continue
        maker, product, serial = texts
        results.append(
            Found(
                index=len(results),
                usb_id=ids,
                location=location,
                port=_port(device),
                product=product or MODELS.get(ids, f"USB device {_notation(ids)}"),
                maker=maker,
                serial=serial,
                problem=problem,
                device=device,
            )
        )
    return results


def choose(target: str, dongles: Iterable[Found]) -> Found:
    """Return the dongle that target names by index or serial number."""
    if target.lower() == SIMULATED:
        return SIMULATOR
    dongles = list(dongles)
    for match in (
        [item for item in dongles if str(item.index) == target],
        [item for item in dongles if item.serial.lower() == target.lower()],
    ):
        if len(match) == 1:
            if match[0].problem:
                raise CommandError(f"Cannot start {match[0].label}: {match[0].problem}")
            return match[0]
        if match:
            indexes = " or ".join(str(item.index) for item in match)
            raise CommandError(
                f"Several dongles have serial number {target}. Choose one by its "
                f"index: {indexes}"
            )
    if not dongles:
        raise CommandError(
            "No RfCat dongle is connected. Plug one in, or practice with dongle "
            "start sim"
        )
    choices = ", ".join(f"{item.index} ({item.label})" for item in dongles)
    raise CommandError(f"No dongle {target}. Connected: {choices}")


async def complete_dongles(context) -> list[CompletionItem]:
    """Suggest each connected dongle by index and serial number, then sim."""
    usb_id = context.arguments.get("usb_id")
    active = context.app.connection.found if context.app else None
    simulated = CompletionItem(SIMULATED, SIMULATOR.details)
    try:
        dongles = await asyncio.to_thread(find_dongles, usb_id, active)
    except CommandError as error:
        # The hint inserts nothing, so Tab would stay on it if it came first.
        return [simulated, CompletionItem("", str(error), "<no USB access>")]
    items = [CompletionItem(item.target, item.details) for item in dongles]
    if len(dongles) > 1:
        serials = Counter(item.serial.lower() for item in dongles)
        items += [
            CompletionItem(
                item.serial, f"{item.product} by serial number; survives replugging"
            )
            for item in dongles
            if item.serial and serials[item.serial.lower()] == 1 and not item.problem
        ]
    items.append(simulated)
    if not dongles:
        items.append(CompletionItem("", "No dongle is connected", "<none found>"))
    return items


def describe_dongles(dongles: list[Found]) -> str:
    """Return a table of connected dongles and how to start one."""
    if not dongles:
        return (
            "No RfCat dongle is connected.\n\n"
            "Plug in a YARD Stick One or another dongle with RfCat firmware and try "
            "again, or\npractice without hardware: dongle start sim"
        )
    rows = [
        [
            item.target,
            item.product,
            item.maker,
            item.serial,
            item.usb_name,
            item.place,
            item.problem or "ready",
        ]
        for item in dongles
    ]
    headers = ["Device", "Product", "Manufacturer", "Serial", "USB ID", "Port", "State"]
    table = tabulate(rows, headers=headers, disable_numparse=True)
    return f"Connected dongles\n\n{table}\n\nStart one with dongle start DEVICE."
