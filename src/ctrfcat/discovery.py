"""Find RfCat dongles on USB and offer them as suggestions.

Enumeration blocks, so async callers use a worker thread. Results are advice, not
an allowlist: dongle start --usb-id opens hardware that rflib does not know yet.
"""

import asyncio
import errno
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from types import FunctionType, SimpleNamespace
from typing import Any

import usb
from ctui import CommandError, CommandValidationError, CompletionItem
from rflib import chipcon_usb
from tabulate import tabulate
from usb.legacy import DeviceHandle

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
UDEV_HELP = "no USB permission; see Linux permissions in the README"
BOOTLOADER_HELP = "in bootloader mode; flash firmware or plug it in again"
NO_LIBUSB = (
    "libusb was not found, so USB dongles cannot be used. Install libusb 1.0 (apt "
    "install libusb-1.0-0 on Debian and Ubuntu) or the Python package libusb-package"
)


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
        return f"{self[0]:04x}:{self[1]:04x}"


@dataclass(frozen=True)
class Found:
    """One dongle that is connected now, or the simulated one.

    problem says why it cannot be started, and is empty when it can.
    """

    index: int
    usb_id: tuple[int, int] = (0, 0)
    location: tuple[int, int] = (0, 0)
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
    def usb_name(self) -> str:
        """Return vendor and product ID in the usual notation."""
        return f"{self.usb_id[0]:04x}:{self.usb_id[1]:04x}"

    @property
    def label(self) -> str:
        """Return the product name with its serial number."""
        return self.product + (f" {self.serial}" if self.serial else "")

    @property
    def details(self) -> str:
        """Return one line that tells this dongle apart from others."""
        if self.simulated:
            return "Simulated YARD Stick One with a gate remote and a sensor nearby"
        parts = [self.product, self.maker]
        if self.serial:
            parts.append(f"serial {self.serial}")
        parts += [f"USB {self.location[0]}:{self.location[1]}", self.problem]
        return " — ".join(part for part in parts if part)

    def open(self) -> Any:
        """Return an unclaimed USB handle, or a freshly booted simulator."""
        return SimulatedDongle() if self.simulated else DeviceHandle(self.device)


SIMULATOR = Found(-1, product="Simulated YARD Stick One")


def recognized(devices: list) -> list:
    """Return the USB devices that the installed rflib supports.

    A newer rflib thereby brings its new hardware along. rflib's function searches
    USB itself and, on finding a bootloader, prints a message and exits Python. This
    runs a copy of it that searches the given list and can do neither.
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
    return FunctionType(function.__code__, names)()


def _texts(device: Any) -> tuple[list[str], str]:
    """Return maker, product, and serial number, and why they are unreadable."""
    texts, problem = ["", "", ""], ""
    try:
        for position, index in enumerate(
            (device.iManufacturer, device.iProduct, device.iSerialNumber)
        ):
            if index:
                texts[position] = (usb.util.get_string(device, index) or "").strip()
    except (usb.USBError, NotImplementedError, ValueError) as error:
        # pyusb raises ValueError when it may not read the language list.
        if getattr(error, "errno", errno.EACCES) == errno.EACCES:
            problem = UDEV_HELP
    finally:
        with suppress(usb.USBError, NotImplementedError):
            usb.util.dispose_resources(device)
    return texts, problem


def _usb_devices() -> list:
    """Return all USB devices, with the system's libusb or the one we depend on."""
    try:
        return list(usb.core.find(find_all=True))
    except usb.core.NoBackendError as error:
        backend = get_libusb1_backend and get_libusb1_backend()
        if not backend:
            raise CommandError(NO_LIBUSB) from error
        return list(usb.core.find(find_all=True, backend=backend))


def find_dongles(
    usb_id: tuple[int, int] | None = None, active: Found | None = None
) -> list[Found]:
    """Return connected dongles ordered by USB bus and address.

    usb_id adds one more vendor and product ID. active is the dongle in use now; its
    description is reused, because some systems refuse to open a dongle twice.
    """
    try:
        devices = _usb_devices()
    except usb.USBError as error:
        raise CommandError(f"Cannot search USB: {error}") from error
    known = {id(device) for device in recognized(devices)}
    results: list[Found] = []
    for device in sorted(devices, key=lambda item: (item.bus, item.address)):
        ids = (device.idVendor, device.idProduct)
        location = (device.bus, device.address)
        if ids in BOOTLOADERS:
            name, problem = BOOTLOADERS[ids], BOOTLOADER_HELP
            texts = ["", name, ""]
        elif id(device) in known or ids in MODELS or ids == usb_id:
            if active and active.location == location and active.usb_id == ids:
                texts = [active.maker, active.product, active.serial]
                problem = "in use by this session"
            else:
                texts, problem = _texts(device)
        else:
            continue
        maker, product, serial = texts
        product = product or MODELS.get(ids, f"USB device {ids[0]:04x}:{ids[1]:04x}")
        results.append(
            Found(len(results), ids, location, product, maker, serial, problem, device)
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
                raise CommandError(f"{match[0].label} is {match[0].problem}")
            return match[0]
        if match:
            raise CommandError(f"Several dongles have serial number {target}")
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
        items += [
            CompletionItem(
                item.serial, f"{item.product} by serial number; survives replugging"
            )
            for item in dongles
            if item.serial and not item.problem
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
            f"{item.location[0]}:{item.location[1]}",
            item.problem or "ready",
        ]
        for item in dongles
    ]
    headers = ["Device", "Product", "Manufacturer", "Serial", "USB ID", "Bus", "State"]
    table = tabulate(rows, headers=headers, disable_numparse=True)
    return f"Connected dongles\n\n{table}\n\nStart one with dongle start DEVICE."
