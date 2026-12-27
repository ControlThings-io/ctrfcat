"""A simulated USB bus for the real pyusb, which then needs no libusb.

Discovery and the connection run through pyusb exactly as they do with hardware, down
to the descriptors of RfCat's firmware. Only libusb and the dongles are simulated.
"""

import errno
from array import array
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from itertools import count
from types import SimpleNamespace
from unittest.mock import patch

from usb.backend import IBackend
from usb.core import USBError, USBTimeoutError, find

from ctrfcat.simulator import SimulatedDongle

# Every dongle with the same firmware release has the same serial number.
STRINGS = {1: "Great Scott Gadgets", 2: "YARD Stick One", 3: "009a"}
ENGLISH = 0x0409
GET_DESCRIPTOR = (0x80, 6)
STRING_TYPE = 3


class UsbDongle:
    """One dongle that is plugged in, whose firmware is the simulator.

    refusal is the errno with which the operating system answers an attempt to open
    it. taken means that another program has claimed it, and mute that not even its
    control endpoint answers. handles counts how often it is open, and resets how often
    its port was reset.
    """

    def __init__(self, vendor=0x1D50, product=0x605B, port=1, strings=None):
        """Plug a dongle into a port of the first bus."""
        self.vendor, self.product, self.port = vendor, product, port
        self.strings = STRINGS if strings is None else strings
        self.refusal = 0
        self.taken = self.mute = False
        self.claimed = False
        self.handles = self.resets = 0
        self.address = 0
        self.firmware = SimulatedDongle([])

    @property
    def gone(self) -> bool:
        """Return whether the firmware has restarted or the dongle was unplugged."""
        try:
            self.firmware.claimInterface(0)
        except USBError:
            return True
        return False

    def string(self, index: int) -> bytes:
        """Return a string descriptor, or the list of languages for zero."""
        data = self.strings[index].encode("utf-16-le") if index else b"\x09\x04"
        return bytes([len(data) + 2, STRING_TYPE]) + data


class UsbBus(IBackend):
    """What pyusb expects of libusb.

    A dongle that restarted is missing from one search and has a new address in the
    next, like after dongle reset. unplug takes one away for good.
    """

    def __init__(self, *dongles: UsbDongle):
        """Connect dongles, which get addresses in this order."""
        self._addresses = count(1)
        self.dongles = []
        for dongle in dongles:
            self.plug(dongle)

    def plug(self, dongle: UsbDongle) -> None:
        """Connect one more dongle."""
        dongle.address = next(self._addresses)
        self.dongles.append(dongle)

    def unplug(self, dongle: UsbDongle) -> None:
        """Take a dongle away while it may be in use."""
        self.dongles.remove(dongle)
        dongle.firmware.unplug()

    @contextmanager
    def attached(self) -> Iterator["UsbBus"]:
        """Let every search of pyusb find this bus."""
        with patch("usb.core.find", partial(find, backend=self)):
            yield self

    # Interface of a pyusb backend --------------------------------------------

    def enumerate_devices(self):
        """Return (dongle, firmware) for all dongles that are present."""
        present = []
        for dongle in self.dongles:
            if dongle.gone:
                dongle.firmware = SimulatedDongle([])
                dongle.address = next(self._addresses)
            else:
                present.append((dongle, dongle.firmware))
        return present

    def get_device_descriptor(self, dev):
        """Return the firmware's device descriptor and the place on the bus."""
        dongle, _ = dev
        first, second, third = (
            index if index in dongle.strings else 0 for index in STRINGS
        )
        return SimpleNamespace(
            bLength=18,
            bDescriptorType=1,
            bcdUSB=0x0200,
            bDeviceClass=0,
            bDeviceSubClass=0,
            bDeviceProtocol=0,
            bMaxPacketSize0=64,
            idVendor=dongle.vendor,
            idProduct=dongle.product,
            bcdDevice=0x0101,
            iManufacturer=first,
            iProduct=second,
            iSerialNumber=third,
            bNumConfigurations=1,
            bus=1,
            address=dongle.address,
            port_number=dongle.port,
            port_numbers=(dongle.port,),
            speed=2,
        )

    def get_configuration_descriptor(self, dev, config):
        """Return the only configuration."""
        return SimpleNamespace(
            bLength=9,
            bDescriptorType=2,
            wTotalLength=32,
            bNumInterfaces=1,
            bConfigurationValue=1,
            iConfiguration=0,
            bmAttributes=0x80,
            bMaxPower=0xFA,
            extra_descriptors=(),
        )

    def get_interface_descriptor(self, dev, intf, alt, config):
        """Return the only interface; pyusb asks for others until this fails."""
        if alt:
            raise IndexError
        return SimpleNamespace(
            bLength=9,
            bDescriptorType=4,
            bInterfaceNumber=0,
            bAlternateSetting=0,
            bNumEndpoints=2,
            bInterfaceClass=0xFF,
            bInterfaceSubClass=0xFF,
            bInterfaceProtocol=0xFF,
            iInterface=0,
            extra_descriptors=(),
        )

    def get_endpoint_descriptor(self, dev, ep, intf, alt, config):
        """Return bulk endpoint 5 in one of its directions."""
        return SimpleNamespace(
            bLength=7,
            bDescriptorType=5,
            bEndpointAddress=(0x85, 0x05)[ep],
            bmAttributes=2,
            wMaxPacketSize=64,
            bInterval=1,
            bRefresh=0,
            bSynchAddress=0,
            extra_descriptors=(),
        )

    def open_device(self, dev):
        """Open a dongle unless the operating system refuses."""
        dongle, firmware = dev
        if dongle.refusal == errno.ENOSYS:
            # pyusb raises this where Windows has no driver for a device.
            raise NotImplementedError("Operation not supported")
        if dongle.refusal:
            raise USBError("Refused", errno=dongle.refusal)
        firmware.claimInterface(0)
        dongle.handles += 1
        return dev

    def reset_device(self, dev_handle):
        """Restart USB, after which stuck firmware listens again."""
        dongle, firmware = dev_handle
        firmware.hung = dongle.mute = False
        dongle.resets += 1

    def close_device(self, dev_handle):
        """Close one handle."""
        dev_handle[0].handles -= 1

    def get_configuration(self, dev_handle):
        """Return the number of the active configuration."""
        return 1

    def claim_interface(self, dev_handle, intf):
        """Claim the interface unless another program has it."""
        dongle, firmware = dev_handle
        firmware.claimInterface(intf)
        if dongle.taken or dongle.claimed:
            raise USBError("Resource busy", errno=errno.EBUSY)
        dongle.claimed = True

    def release_interface(self, dev_handle, intf):
        """Give the interface back."""
        dev_handle[0].claimed = False

    def bulk_write(self, dev_handle, ep, intf, data, timeout):
        """Send one packet to the firmware."""
        return dev_handle[1].bulkWrite(ep, data.tobytes(), timeout)

    def bulk_read(self, dev_handle, ep, intf, buff, timeout):
        """Fill buff with the next message."""
        data = dev_handle[1].bulkRead(ep, len(buff), timeout)
        buff[: len(data)] = array("B", data)
        return len(data)

    def ctrl_transfer(
        self, dev_handle, bmRequestType, bRequest, wValue, wIndex, data, timeout
    ):
        """Return string descriptors, and hand other requests to the firmware."""
        dongle, firmware = dev_handle
        if dongle.mute:
            raise USBTimeoutError("Operation timed out", errno=errno.ETIMEDOUT)
        if not bmRequestType & 0x80:
            content = data.tobytes()
            return firmware.controlMsg(bmRequestType, bRequest, content, wValue, wIndex)
        if (bmRequestType, bRequest) == GET_DESCRIPTOR:
            reply = dongle.string(wValue & 0xFF)
        else:
            size = len(data)
            reply = firmware.controlMsg(bmRequestType, bRequest, size, wValue, wIndex)
        reply = reply[: len(data)]
        data[: len(reply)] = array("B", reply)
        return len(reply)
