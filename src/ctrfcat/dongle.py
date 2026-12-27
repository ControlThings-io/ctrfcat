"""An RfCat dongle that can be closed, reports unplugging, and never prints.

rflib's protocol and register code runs unchanged on top of a different transport.
rflib's own transport uses three threads that never end, waits forever for a
missing dongle, and reconnects behind the user's back. Everything here blocks, so
the application calls it from one worker thread; see connection.py.
"""

import errno
import struct
import threading
import time
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from itertools import dropwhile, takewhile
from statistics import median

import rflib
import usb
from ctui import CommandError

from ctrfcat.hopping import QUEUE_STEP, RAM, Hopping
from ctrfcat.options import power_levels
from ctrfcat.payloads import ascii_view
from ctrfcat.settings import RadioSettings, check_range, rssi_dbm, signed

DEFAULT_MHZ = 24
# A signal is at least this much louder than the channel without it, in dB.
CONTRAST = 10
# Measurements to take after a packet, to see the channel without it.
AFTERWARDS = 10
PACKET_SIZE = 64
# A multiple of the packet size. rflib asks for 500 bytes, which overflows when a
# large received block fills eight packets.
READ_SIZE = 512
READ_TIMEOUT = 100
PING_TIMEOUT = 500
# Seconds to collect the messages that an earlier program did not read.
LEFTOVERS = 0.5
# Seconds that a packet may take beyond twice its calculated time.
AIR_MARGIN = 3
# The largest part of a long frame that waits in the firmware's two buffers.
LONG_BUFFERS = 2 * rflib.RF_MAX_TX_CHUNK
# Length, repeat count, and offset precede the data of a packet.
XMIT_HEADER = 6
# Watchdog control: enabled, resetting the chip in one second.
X_WDCTL, WATCHDOG = 0xDFC9, 0x08
MAX_ERRORS = 10
# The firmware never sends more in one message, so a larger length means that the
# stream lost its place.
MAX_MESSAGE = 1024
MAX_COMMAND = 512
# The variables that the firmware sends with: the current buffer, the number of buffers,
# the position in it, repeats, the end of the buffer, the length and start of what is
# repeated, the bytes left, and whether it goes on from buffer to buffer.
SENDER = struct.Struct("<BBHHHHHHB")
QUEUE_LIMIT = 5000
# The answer to a piece of a long frame when both of the firmware's buffers are full.
BUFFERS_FULL = 0xFE
TRANSMIT_ERRORS = {
    0xEC: "the data did not reach the radio in time",
    0xED: "the radio reported a transmit error",
    0xEE: "the block size does not fit the current mode",
    0xEF: "the radio is in a hopping mode; use hop stop first",
    BUFFERS_FULL: "the firmware's transmit buffer stayed full",
    0xFF: "the data does not fit into the firmware's transmit buffer",
}
# Debug code left behind when the radio never entered transmit mode.
NEVER_TRANSMITTED = 0x13
# AES modes that work on 32 bits at a time, and the bits that turn AES on.
STREAM_MODES = (rflib.ENCCS_MODE_CFB, rflib.ENCCS_MODE_OFB, rflib.ENCCS_MODE_CTR)
AES_MODE, AES_ON, AES_OUT = 0xF0, 0x0A, 0x08
# Bit of PKTSTATUS that is set from the sync word to the end of a packet.
SYNC_FOUND = 0x08


@dataclass(frozen=True)
class Checkpoint:
    """The state of the radio before a temporary change."""

    settings: RadioSettings
    before_lowball: RadioSettings | None
    mode: int


class DongleLost(CommandError):
    """The dongle was unplugged or stopped responding on USB."""


class TransmissionStopped(CommandError):
    """The user ended a transmission before all of it was sent."""


class DongleTimeout(CommandError, rflib.ChipconUsbTimeoutException):
    """The dongle did not answer in time.

    Inheriting from rflib's exception lets rflib's own handlers catch it.
    """

    def __str__(self) -> str:
        """Return the message instead of rflib's fixed text."""
        return str(self.args[0]) if self.args else "The dongle did not answer in time"


def is_timeout(error: Exception) -> bool:
    """Return whether a pyusb error only means that no data arrived."""
    return isinstance(error, usb.core.USBTimeoutError) or (
        getattr(error, "errno", None) == errno.ETIMEDOUT
    )


class Dongle(Hopping):  # pylint: disable=too-many-public-methods
    """One claimed dongle.

    handle is a pyusb legacy DeviceHandle, or a simulator with the same methods.
    on_lost is called once from the reader thread when the dongle disappears.
    Methods named after an rflib method exist to correct a specific defect in it,
    which their docstring names. Signatures follow rflib's, including its case.
    """

    # pylint: disable=invalid-name

    def __init__(
        self,
        handle,
        *,
        safemode: bool = False,
        on_lost: Callable[[str], None] | None = None,
    ):
        """Claim the dongle, then check that its firmware answers.

        safemode opens the USB connection without sending any command. The handle
        is released again if anything fails.
        """
        self._handle = handle
        self._on_lost = on_lost
        self._mail = threading.Condition()
        self._mailbox: dict[tuple[int, int], deque] = {}
        self._closed = False
        self._interrupted = False
        # Set once no message waits to be read.
        self._silent = threading.Event()
        self.lost = ""
        self.log: deque[tuple[float, str]] = deque(maxlen=200)
        self.stop_sending = threading.Event()
        # Milliseconds to wait for each piece while a long frame is being sent.
        self._long_wait = 0
        # When the packet on the air began, and how long it should take.
        self._on_air: tuple[float, float] | None = None
        self.streamed = False
        # Packets that arrived so far.
        self.arrived = 0
        self.blocksize = 0
        self.settings: RadioSettings | None = None
        self.before_lowball: RadioSettings | None = None
        self.amplifier: int | None = None
        self._last_radiocfg = b""
        # Where the firmware keeps the variables that it sends with, once found.
        self._sender: int | None = None
        try:
            super().__init__(safemode=safemode)
        except BaseException:
            self.close()
            raise
        self.mhz = self.mhz or DEFAULT_MHZ

    # Transport ---------------------------------------------------------------

    def run_ctrl(self):
        """Do nothing: a lost dongle stays lost until the user reconnects."""

    def runEP5_send(self):
        """Do nothing: send writes to the endpoint directly."""

    def resetup(self, console=True, copyDongle=None):
        """Claim and identify the dongle once instead of retrying forever."""
        try:
            self._do = self._handle
            self._do.claimInterface(0)
        except usb.USBError as error:
            raise CommandError(
                f"Cannot claim the dongle: {error}. Close other programs that use "
                "it, and check USB permissions (see the README)"
            ) from error
        self._threadGo.set()
        if self._safemode:
            return
        # The firmware hangs if a command comes before it got rid of these (F31).
        self._silent.wait(LEFTOVERS)
        if not any(self.answers() for _ in range(3)):
            raise CommandError(
                "The dongle does not answer. Unplug it and plug it in again, or "
                "use dongle start --safe and dongle reset --usb"
            )
        if self.recvAll(rflib.APP_SPECAN, 1):
            # A previous program ended without stopping the spectrum analyzer.
            self.send(rflib.APP_NIC, rflib.RFCAT_STOP_SPECAN, b"")
        self.chipnum = self.getPartNum()
        self.chipstr = rflib.CHIPS.get(self.chipnum, f"chip {self.chipnum:#04x}")
        self.check_hopping()
        self.streamed = self.getAESmode()[0][0] & AES_MODE in STREAM_MODES
        # A previous program may have left this on, and the firmware cannot tell.
        self.send(rflib.APP_NIC, rflib.NIC_SET_RECV_LARGE, bytes(2))
        self._reset_buffers()
        self.setRfMode(self._rfmode)

    def answers(self) -> bool:
        """Return whether the firmware echoes a ping."""
        try:
            self.send(rflib.APP_SYSTEM, rflib.SYS_CMD_PING, b"ctrfcat", PING_TIMEOUT)
        except DongleTimeout:
            return False
        return True

    def runEP5_recv(self):
        """Read USB messages into the mailbox until the dongle is closed or lost."""
        self._threadGo.wait()
        stream, errors = b"", 0
        while not self._closed:
            try:
                data = bytes(self._do.bulkRead(0x85, READ_SIZE, READ_TIMEOUT))
            except usb.USBError as error:
                if is_timeout(error):
                    # Packets of one message follow each other immediately.
                    stream = b""
                    self._silent.set()
                    continue
                errors += 1
                if errors >= MAX_ERRORS or error.errno in (errno.ENODEV, errno.EIO):
                    self._lose(f"The dongle was disconnected ({error})")
                    return
                continue
            errors = 0
            stream = self._sort(stream + data, time.time())

    def _sort(self, stream: bytes, now: float) -> bytes:
        """Deliver every complete message and return the incomplete rest."""
        while (start := stream.find(b"@")) != -1:
            stream = stream[start:]
            if len(stream) < 5:
                return stream
            app, cmd, length = struct.unpack("<BBH", stream[1:5])
            if length > MAX_MESSAGE:
                stream = stream[1:]
                continue
            if len(stream) < 5 + length:
                return stream
            self._deliver(app, cmd, stream[5 : 5 + length], now)
            stream = stream[5 + length :]
        return b""

    def _deliver(self, app: int, cmd: int, payload: bytes, now: float) -> None:
        """Queue one message for recv, or log a firmware debug message."""
        if app == rflib.APP_DEBUG:
            text = (
                ascii_view(payload)
                if cmd == rflib.DEBUG_CMD_STRING
                else f"{int.from_bytes(payload, 'little'):#x}"
            )
            self.log.append((now, text))
            return
        with self._mail:
            queue = self._mailbox.setdefault((app, cmd), deque(maxlen=QUEUE_LIMIT))
            queue.append((payload, now))
            self.arrived += (app, cmd) == (rflib.APP_NIC, rflib.NIC_RECV)
            self._mail.notify_all()

    # The firmware sends a packet from inside its command handler. A command that
    # arrives meanwhile makes the handler start over, nested, until the chip crashes.
    # It has no request that ends a packet: the one that writes memory over endpoint 0
    # never writes anything. So every command waits until the packet has ended.

    def abort(self) -> float:
        """Send nothing more, and return for how long the radio still transmits.

        Any thread may call this. A long frame ends early, but a packet that is on
        the air cannot be interrupted.
        """
        self.stop_sending.set()
        packet = self._on_air
        return max(sum(packet) - time.monotonic(), 0) if packet else 0

    @property
    def patience(self) -> float:
        """Return the seconds until the packet on the air must have ended."""
        packet = self._on_air
        if not packet:
            return 0
        started, airtime = packet
        return max(started + 2 * airtime + AIR_MARGIN - time.monotonic(), 0)

    def _settle(self) -> None:
        """Wait for the end of a packet whose answer nobody has taken yet."""
        address = rflib.APP_NIC, rflib.NIC_XMIT
        with self._mail:
            while self._on_air:
                if self._mailbox.get(address):
                    self._mailbox[address].popleft()
                    self._on_air = None
                    return
                if self.lost or self._interrupted:
                    raise DongleLost(self.lost or "The dongle is being stopped")
                if not (remaining := self.patience):
                    self._on_air = None
                    return
                self._mail.wait(remaining)

    def interrupt(self) -> None:
        """Make calls that are waiting for the dongle fail now, before close."""
        self.stop_sending.set()
        with self._mail:
            self._interrupted = True
            self._mail.notify_all()

    def _lose(self, reason: str) -> None:
        """Mark the dongle as gone, wake waiting callers, and report it once."""
        with self._mail:
            if self.lost or self._closed:
                return
            self.lost = reason
            self._mail.notify_all()
        if self._on_lost:
            self._on_lost(reason)

    def recv(self, app, cmd=None, wait=rflib.USB_RX_WAIT):
        """Return the oldest (payload, timestamp) for app and cmd."""
        deadline = time.monotonic() + wait / 1000
        with self._mail:
            while True:
                for key, queue in self._mailbox.items():
                    if queue and key[0] == app and cmd in (None, key[1]):
                        return queue.popleft()
                if self.lost or self._interrupted:
                    raise DongleLost(self.lost or "The dongle is being stopped")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DongleTimeout()
                self._mail.wait(remaining)

    def recvAll(self, app, cmd=None):
        """Return and remove every queued (payload, timestamp).

        The result is a list for one command, or a dictionary of lists by command.
        rflib's version fails when nothing was received for that command.
        """
        with self._mail:
            queues = {
                key[1]: list(self._mailbox.pop(key))
                for key in list(self._mailbox)
                if key[0] == app and cmd in (None, key[1])
            }
        return queues if cmd is None else queues.get(cmd, [])

    def send(self, app, cmd, buf, wait=rflib.USB_TX_WAIT):
        """Send one command and return its (reply, timestamp).

        A packet that is still on the air has to end first. A late reply to an
        earlier command that timed out is discarded; with rflib it would be taken for
        the answer to every following command.
        """
        if self._long_wait and self.stop_sending.is_set():
            raise TransmissionStopped("Transmission stopped before it was complete")
        if len(buf) > MAX_COMMAND:
            raise CommandError(f"A dongle command holds at most {MAX_COMMAND} bytes")
        self._guard_aes(app, cmd, bytes(buf))
        self._settle()
        wait = max(wait, self._long_wait)
        airtime = None
        if (app, cmd) == (rflib.APP_NIC, rflib.NIC_XMIT):
            radio = self.settings or self.snapshot()
            airtime = radio.airtime(max(len(buf) - XMIT_HEADER, 0))
        self.recvAll(app, cmd)
        message = struct.pack("<BBH", app, cmd, len(buf)) + bytes(buf)
        deadline = time.monotonic() + wait / 1000
        for start in range(0, len(message), PACKET_SIZE):
            timeout = max(1, int((deadline - time.monotonic()) * 1000))
            try:
                self._do.bulkWrite(5, message[start : start + PACKET_SIZE], timeout)
            except usb.USBError as error:
                raise self.explain(error) from error
        if airtime is None:
            return self.recv(app, cmd, wait)
        self._on_air = time.monotonic(), airtime
        reply = self.recv(app, cmd, wait)
        self._on_air = None
        return reply

    def _guard_aes(self, app: int, cmd: int, data: bytes) -> None:
        """Refuse to load a key or IV when that would stop the firmware.

        It happens after a packet in one of the stream modes, until the chip restarts.
        """
        if app != rflib.APP_NIC:
            return
        if cmd == rflib.NIC_SET_AES_MODE and data and data[0] & AES_ON:
            self.streamed |= data[0] & AES_MODE in STREAM_MODES
        elif cmd in (rflib.NIC_SET_AES_KEY, rflib.NIC_SET_AES_IV) and self.streamed:
            raise CommandError(
                "After CFB, OFB, or CTR was on, loading a key or IV hangs RfCat's "
                "firmware. Use dongle reset, and set key and IV before the mode"
            )

    def explain(self, error: usb.USBError) -> CommandError:
        """Return a user-facing error for a failed USB transfer."""
        if is_timeout(error):
            return DongleTimeout("The dongle is not accepting commands")
        if error.errno in (errno.ENODEV, errno.EIO):
            self._lose(f"The dongle was disconnected ({error})")
            return DongleLost(self.lost or str(error))
        return CommandError(f"USB transfer failed: {error}")

    def _sendEP0(self, *args, **kwargs):
        """Send a control request, reporting USB failures like send does."""
        try:
            return super()._sendEP0(*args, **kwargs)
        except usb.USBError as error:
            raise self.explain(error) from error

    def _recvEP0(self, *args, **kwargs):
        """Read a control reply, reporting USB failures like send does."""
        try:
            return super()._recvEP0(*args, **kwargs)
        except usb.USBError as error:
            raise self.explain(error) from error

    def close(self, idle: bool = True) -> None:
        """Stop the radio and the reader thread, then release the dongle.

        idle leaves the radio silent, as RfCat does on exit, once a packet on the
        air has ended. Closing twice, or after the dongle was lost, is harmless.
        """
        if self._closed:
            return
        go = getattr(self, "_threadGo", None)
        self._interrupted = False
        if idle and go and go.is_set() and not (self.lost or self._safemode):
            with suppress(CommandError):
                if self._long_wait:
                    self._cut_long_frame()
                # A hopping dongle would go on by itself, and a master would transmit.
                alone = struct.pack("<I", rflib.FHSS_STATE_NONHOPPING)
                self.send(rflib.APP_NIC, rflib.FHSS_SET_STATE, alone, 1000)
                mode = bytes([rflib.RFST_SIDLE])
                self.send(rflib.APP_SYSTEM, rflib.SYS_CMD_RFMODE, mode, 1000)
        self._closed = True
        if go:
            go.set()
        reader = getattr(self, "recv_thread", None)
        if reader and reader is not threading.current_thread():
            reader.join(2)
        with suppress(usb.USBError):
            self._handle.releaseInterface()
        self._handle.finalize()

    def RESET(self):
        """Restart the chip with its watchdog.

        The firmware's own command, and the one on endpoint 0, set the watchdog's
        interval but do not enable it, so nothing happens.
        """
        self.poke(X_WDCTL, bytes([WATCHDOG]))

    def getPartNum(self):
        """Return the chip's part number; rflib prints and returns -1 on failure."""
        reply, _ = self.send(rflib.APP_SYSTEM, rflib.SYS_CMD_PARTNUM, b"")
        return reply[0]

    # Settings ----------------------------------------------------------------

    def snapshot(self) -> RadioSettings:
        """Read and decode every radio register, and keep the result in settings."""
        mhz = self.mhz or DEFAULT_MHZ
        self.settings = RadioSettings(self.getRadioConfig(), mhz, self.blocksize)
        return self.settings

    def strobeModeReturn(self, marcstate=None):
        """Return to the current mode, and forget a packet that was cut off.

        The firmware would put its beginning in front of the next packet.
        """
        if self._rfmode == rflib.RFST_SRX:
            self._restart_receiver()
        else:
            super().strobeModeReturn(marcstate)

    def _restart_receiver(self) -> None:
        """Receive with empty buffers, which the firmware does only after idle mode.

        It also changes what happens after a packet, so that is written back.
        """
        after = self.peek(rflib.MCSM1)
        for mode in (rflib.RFST_SIDLE, rflib.RFST_SRX):
            self.send(rflib.APP_SYSTEM, rflib.SYS_CMD_RFMODE, bytes([mode]))
        if after[0] & 0x0F != 0x0F:
            self.poke(rflib.MCSM1, after)

    def flush(self) -> None:
        """Forget received packets that nobody read yet."""
        self.recvAll(rflib.APP_NIC, rflib.NIC_RECV)

    @property
    def waiting(self) -> int:
        """Return how many received packets nobody read yet."""
        with self._mail:
            return len(self._mailbox.get((rflib.APP_NIC, rflib.NIC_RECV), ()))

    @property
    def mode(self) -> int:
        """Return the RFST_* state the radio goes back to after each operation."""
        return self._rfmode

    def start_receiving(self) -> RadioSettings:
        """Receive from now on, ignoring packets that arrived before."""
        if self.mode != rflib.RFST_SRX:
            self.setModeRX()
        self.flush()
        return self.snapshot()

    def checkpoint(self) -> Checkpoint:
        """Remember everything that a temporary use of the radio may change."""
        return Checkpoint(self.snapshot(), self.before_lowball, self.mode)

    def rewind(self, point: Checkpoint) -> None:
        """Return to a checkpoint, but never into continuous transmission."""
        self.restore(point.settings)
        self.before_lowball = point.before_lowball
        idle = point.mode == rflib.RFST_SIDLE
        self.setRfMode(rflib.RFST_SIDLE if idle else rflib.RFST_SRX)
        self.flush()
        self.snapshot()

    def setFreq(self, freq=902000000, mhz=24, radiocfg=None, applyConfig=True):
        """Round to the nearest frequency step; rflib always rounds down."""
        freq = check_range("freq", freq, mhz)
        super().setFreq(freq + mhz * 1e6 / 2**17, mhz, radiocfg, applyConfig)

    def setMaxPower(self, radiocfg=None, invert=False):
        """Use TI's highest setting for this chip and its crystal.

        rflib assumes a 24 MHz crystal and has no values for 2.4 GHz chips, where
        its choice means about -20 dBm.
        """
        levels = power_levels(self.snapshot().freq)
        self.setPower(levels[max(levels)], invert=invert)

    def setMdmChanBW(self, bw, mhz=24, radiocfg=None):
        """Also set the receiver front end for the filter width.

        rflib 2.0.1 compares kHz with Hz here, so wide filters keep narrowband
        front end settings and lose sensitivity.
        """
        super().setMdmChanBW(bw, mhz, radiocfg)
        actual = self.snapshot().chanbw
        self.setRFRegister(rflib.FREND1, 0xB6 if actual > 102e3 else 0x56)
        self.setRFRegister(rflib.TEST2, 0x88 if actual > 325e3 else 0x81)
        self.setRFRegister(rflib.TEST1, 0x31 if actual > 325e3 else 0x35)

    def setEnableMdmDCFilter(self, enable=True, radiocfg=None):
        """Turn the filter on when enable is true; rflib does the opposite."""
        super().setEnableMdmDCFilter(not enable, radiocfg)

    def getEnableMdmDCFilter(self, radiocfg=None):
        """Return 1 when the filter is on; rflib returns the disable bit."""
        return 1 - super().getEnableMdmDCFilter(radiocfg)

    def setEnableCCA(self, mode=3, absthresh=0, relthresh=1, magn=3, radiocfg=None):
        """Apply all four values; rflib 2.0.1 always clears relthresh."""
        registers = self.snapshot()
        self.setRFRegister(rflib.MCSM1, registers["MCSM1"] & 0x0F | mode << 4)
        self.setRFRegister(
            rflib.AGCCTRL1,
            registers["AGCCTRL1"] & 0x40 | relthresh << 4 | absthresh & 0x0F,
        )
        self.setRFRegister(rflib.AGCCTRL2, registers["AGCCTRL2"] & 0xF8 | magn)

    def setFsOffset(self, if_off, mhz=24, radiocfg=None):
        """Set the offset in Hz; rflib expects the raw, unsigned register value."""
        steps = max(-128, min(127, round(if_off * 2**14 / (mhz * 1e6))))
        super().setFsOffset(steps & 0xFF, mhz, radiocfg)

    def adjustFreqOffset(self, mhz=24, radiocfg=None, error=0):
        """Add an error in Hz that an OffsetMeter measured to the current offset.

        rflib reads the error itself, but when a packet has arrived, the receiver
        already measures noise again. It also adds up its values from zero and
        ignores an offset set by hand.
        """
        self.setFsOffset(self.snapshot().fsoffset + error, mhz)

    def getAmpMode(self):
        """Return the amplifier mode, and remember it for saved settings."""
        self.amplifier = super().getAmpMode()
        return self.amplifier

    def setAmpMode(self, ampmode=0):
        """Set the amplifier mode, and remember it for saved settings."""
        super().setAmpMode(ampmode)
        self.amplifier = ampmode

    def setPktAddrCheck(self, check: int) -> None:
        """Set the address filter, for which rflib has no method."""
        value = self.snapshot()["PKTCTRL1"] & 0xFC | check
        self.setRFRegister(rflib.PKTCTRL1, value)

    def makePktVLEN(self, maxlen=rflib.RF_MAX_TX_BLOCK, radiocfg=None):
        """Leave large-block mode, then use variable-length packets."""
        self.set_blocksize(0)
        super().makePktVLEN(maxlen, radiocfg)

    def makePktFLEN(self, flen=rflib.RF_MAX_TX_BLOCK, radiocfg=None):
        """Set the length and, above 255 bytes, the firmware's large-block mode."""
        self.set_blocksize(0)
        super().makePktFLEN(flen, radiocfg)
        if flen > rflib.RF_MAX_TX_BLOCK:
            self.set_blocksize(flen)

    def set_blocksize(self, size: int) -> None:
        """Receive fixed blocks longer than 255 bytes, or stop with size zero."""
        if size == self.blocksize:
            return
        data = struct.pack("<H", size)
        self.send(rflib.APP_NIC, rflib.NIC_SET_RECV_LARGE, data)
        self.blocksize = size
        if not size:
            # The firmware stays idle after leaving large-block mode.
            self.setRfMode(self._rfmode)

    def calculateMdmDeviatn(self, mhz=24, radiocfg=None):
        """Interpolate between TI's recommended deviations.

        rflib leaves out the starting value of each range, so just above 2.4 and
        38.4 kBd it calculates almost no deviation.
        """
        rate = self.snapshot().drate
        points = ((2400, 5100), (38400, 20000), (250000, 129000))
        value = points[0][1] if rate <= points[0][0] else points[-1][1]
        for (low, start), (high, end) in zip(points, points[1:]):
            if low < rate <= high:
                value = start + (end - start) * (rate - low) / (high - low)
        self.setMdmDeviatn(value, mhz)

    def calculatePktChanBW(self, mhz=24, radiocfg=None):
        """Choose the narrowest filter that fits the signal and crystal errors.

        rflib ignores the deviation, which makes filters too narrow for wide FSK.
        """
        clock = mhz * 1e6
        filters = sorted(
            clock / (8 * (4 + mantissa) * 2**exponent)
            for mantissa in range(4)
            for exponent in range(4)
        )
        needed = self.snapshot().needed_bandwidth
        width = next((item for item in filters if item >= needed), filters[-1])
        self.setMdmChanBW(width, mhz)

    def restore(self, settings: RadioSettings) -> None:
        """Write a complete configuration back, including large-block mode."""
        self.set_blocksize(0)
        self.setRadioConfig(settings.configuration)
        self.set_blocksize(settings.blocksize)

    def lowball(
        self,
        level=1,
        sync=0xAAAA,
        length=250,
        pqt=0,
        crc=False,
        fec=False,
        datawhite=False,
    ):
        """Remember the configuration once, then remove the receiver's filters."""
        if self.before_lowball is None:
            self.before_lowball = self.snapshot()
        # rflib prints a note unless it can save the configuration itself as well.
        self._last_radiocfg = b""
        super().lowball(level, sync, length, pqt, crc, fec, datawhite)

    def lowballRestore(self):
        """Return to the configuration from before the first lowball.

        rflib ignores a second call without saying so.
        """
        if self.before_lowball is None:
            raise CommandError("Lowball is not active, so there is nothing to restore")
        self.restore(self.before_lowball)
        self.before_lowball = None

    # Radio traffic -----------------------------------------------------------

    def setRfMode(self, rfmode, parms=b""):
        """Set the mode, and leave the last one first if the radio is to transmit.

        The firmware remembers a finished packet as transmit mode, so it would take
        this for the mode that it is in, and send nothing.
        """
        if rfmode == rflib.RFST_STX:
            idle = bytes([rflib.RFST_SIDLE])
            self.send(rflib.APP_SYSTEM, rflib.SYS_CMD_RFMODE, idle)
        return super().setRfMode(rfmode, parms)

    def setModeTX(self):
        """Transmit until another mode is set.

        While a busy channel blocks the transmitter, the firmware waits without
        answering on USB, so clear-channel checks must be off.
        """
        if self.snapshot().cca["mode"]:
            raise CommandError(
                "A busy channel would hang the dongle here. Use radio set cca 0 first"
            )
        super().setModeTX()

    def end_carrier(self) -> bool:
        """Receive again if the radio transmits continuously; return whether it did."""
        if (
            self._rfmode != rflib.RFST_STX
            and self.snapshot()["MARCSTATE"] & 0x1F != rflib.MARC_STATE_TX
        ):
            return False
        self.setModeRX()
        return True

    def _logged(self, since: float, words: str) -> bool:
        """Return whether the firmware logged a message with these words."""
        return any(at >= since and words in text for at, text in list(self.log))

    def transmit(self, data: bytes) -> None:
        """Send one packet, or one long frame, and wait until it is complete.

        rflib allows ten seconds per packet, which is too short below 250 baud.
        It also ignores that the firmware reports success when a busy channel kept
        the radio from transmitting at all.
        """
        radio = self.settings or self.snapshot()
        if self._rfmode == rflib.RFST_STX:
            raise CommandError(
                "The radio is transmitting continuously. Use radio set mode rx "
                "first; radio xmit turns the transmitter on by itself"
            )
        guarded = radio.cca["mode"] != 0
        if guarded:
            self.clearDebugCodes()
        elif self.mode == rflib.RFST_SRX and self.peek(rflib.PKTSTATUS)[0] & SYNC_FOUND:
            # This cuts off a packet that is arriving; the next one is the answer.
            self._restart_receiver()
        if len(data) > rflib.RF_MAX_TX_BLOCK:
            self.RFxmitLong(data)
        else:
            self._transmit_packet(data, radio.airtime(len(data)))
        if guarded and tuple(self.getDebugCodes())[1:] == (NEVER_TRANSMITTED,):
            raise CommandError(
                "The channel was busy, so the radio did not transmit. Use radio set "
                "cca 0 to transmit regardless"
            )

    def _transmit_packet(self, data: bytes, airtime: float) -> None:
        """Send up to 255 bytes, and wait until they are on the air completely."""
        if self.stop_sending.is_set():
            raise TransmissionStopped("Transmission stopped before it began")
        started = time.time()
        frame = struct.pack("<HHH", len(data), 0, 0) + data
        wait = int((2 * airtime + AIR_MARGIN) * 1000)
        try:
            self.send(rflib.APP_NIC, rflib.NIC_XMIT, frame, wait)
        except DongleTimeout as error:
            if self._logged(started, "use FHSSxmit"):
                self._on_air = None
                raise CommandError(
                    "The radio is in a hopping mode; use hop xmit, or hop stop"
                ) from error
            raise

    def RFxmitLong(self, data, doencoding=True):
        """Raise on failure, and restore packet settings that the firmware changes.

        A long transmission leaves the radio in fixed-length mode with a length
        that belongs to its last piece of data. Another thread can set stop_sending
        to end the transmission early; clear it before the next one.
        """
        if self.endec is not None and doencoding:
            data = self.endec.encode(data)
        if len(data) > rflib.RF_MAX_TX_LONG:
            raise CommandError(
                f"One transmission holds at most {rflib.RF_MAX_TX_LONG} bytes"
            )
        before = self.snapshot()
        if self.getMACdata()[0] == rflib.FHSS_STATE_NONHOPPING:
            self.find_queue()
        # The firmware encrypts the data where it would be compared.
        check = self._queue and not self.getAESmode()[0][0] & AES_OUT
        airtime = before.airtime(LONG_BUFFERS)
        self._long_wait = int((2 * airtime + AIR_MARGIN) * 1000)
        try:
            code = self._send_pieces(data, bool(check))
        except TransmissionStopped:
            self._cut_long_frame()
            raise
        finally:
            # After interrupt, close ends the frame instead.
            if not self._interrupted:
                self._long_wait = 0
                self._reset_buffers()
                self.setRFRegister(rflib.PKTLEN, before["PKTLEN"])
                self.setRFRegister(rflib.PKTCTRL0, before["PKTCTRL0"])
        if code:
            reason = TRANSMIT_ERRORS.get(code, f"code {code:#04x}")
            raise CommandError(f"The transmission failed: {reason}")
        return code

    def _send_pieces(self, data: bytes, check: bool) -> int:
        """Hand a long frame to the firmware as it is sent, and return its answer."""
        size = rflib.RF_MAX_TX_CHUNK
        frame = struct.pack("<HB", len(data), 1) + data[:size]
        code = self.send(rflib.APP_NIC, rflib.NIC_LONG_XMIT, frame)[0][0]
        for number, start in enumerate(range(size, len(data), size), 1):
            if code:
                return code
            piece = data[start : start + size]
            code = BUFFERS_FULL
            while code == BUFFERS_FULL:
                more = bytes([len(piece)]) + piece
                code = self.send(rflib.APP_NIC, rflib.NIC_LONG_XMIT_MORE, more)[0][0]
            if check and not code:
                self._correct_piece(number, piece)
        return code or self.send(rflib.APP_NIC, rflib.NIC_LONG_XMIT_MORE, b"\0")[0][0]

    def _correct_piece(self, number: int, piece: bytes) -> None:
        """Write a piece again if the firmware copied something else (F32).

        There is time for it while the piece before is on the air, which is in the
        other buffer. The firmware marks that as free at its end.
        """
        current, previous = (
            self._queue + place % 2 * QUEUE_STEP for place in (number, number - 1)
        )
        while self.peek(current + 1, len(piece)) != piece:
            self.poke(current + 1, piece)
            if not self.peek(previous)[0]:
                self._cut_long_frame()
                raise CommandError(
                    "The transmission was stopped, because RfCat's firmware mixed up "
                    "its data and it was too late to correct that. Try again, or use a "
                    "lower data rate"
                )

    def _cut_long_frame(self) -> None:
        """Leave transmit mode, then let the firmware clean up after its frame.

        Commands are safe between the pieces of a long frame. Setting the mode is
        not enough, because the firmware does nothing if it has that mode already.
        """
        wait, self._long_wait = self._long_wait, 0
        idle = struct.pack("<HB", rflib.X_RFST, rflib.RFST_SIDLE)
        self.send(rflib.APP_SYSTEM, rflib.SYS_CMD_POKE, idle, wait)
        self.send(rflib.APP_NIC, rflib.NIC_LONG_XMIT_MORE, b"\0", wait)
        self._reset_buffers()

    def _reset_buffers(self) -> None:
        """Let packets be sent from their beginning again after a long frame.

        The firmware sends a long frame from two buffers in turn, and all packets that
        follow from the one that was the last. If that is the second, they consist of
        what is in memory behind them. The frame also remains in the hop queue.
        """
        self.free_queue()
        if self._sender is None:
            memory = self.memory()
            places = [
                offset
                for offset in range(len(memory) - SENDER.size)
                if _is_sender(*SENDER.unpack_from(memory, offset))
            ]
            if len(places) != 1:
                # Nothing was sent in this way since the chip started, or it is unclear.
                return
            self._sender = RAM[0] + places[0]
        for offset in (0, SENDER.size - 1):
            self.poke(self._sender + offset, b"\0")


# The arguments are the firmware's variables in their order.
def _is_sender(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    buffer: int,
    buffers: int,
    position: int,
    repeats: int,
    end: int,
    repeated: int,
    offset: int,
    _left: int,
    endless: int,
) -> bool:
    """Return whether these can be the variables that the firmware sends with.

    The buffer has the size of a queue place after a long frame, and of the packet after
    a packet. Before the first long frame there is one buffer, and nothing to correct.
    """
    return (
        max(buffer, endless) < buffers == 2
        and repeats == offset == 0
        and position <= end
        and (end == QUEUE_STEP or 0 < end == repeated)
    )


class OffsetMeter:  # pylint: disable=too-few-public-methods
    """Measures by how much the frequency of received packets is off.

    The receiver's estimate is only right while it receives a signal. So this keeps
    reading it, and chooses what belongs to a packet once that has arrived.
    """

    def __init__(self, dongle: Dongle):
        """Wait for packets that arrive from now on."""
        self.arrived = dongle.arrived
        self.samples: deque[tuple[float, int]] = deque(maxlen=5000)

    def _sample(self, dongle: Dongle) -> None:
        """Read the level and the estimate at the same moment."""
        estimate, _, level = dongle.peek(rflib.FREQEST, 3)
        self.samples.append((rssi_dbm(level), signed(estimate)))

    def measure(self, dongle: Dongle, seconds: float) -> float | None:
        """Return the error of a packet in Hz, or None if there was none in time.

        Packets that are not louder than the channel without them are noise.
        """
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self._sample(dongle)
            if dongle.arrived == self.arrived:
                continue
            for _ in range(AFTERWARDS):
                self._sample(dongle)
            self.arrived = dongle.arrived
            if packet := self._packet():
                return median(packet) * dongle.mhz * 1e6 / 2**14
        return None

    def _packet(self) -> list[int]:
        """Return the estimates from the last signal; nothing if all is noise."""
        levels = [level for level, _ in self.samples]
        loud = min(median(levels), median(levels[-AFTERWARDS:])) + CONTRAST
        latest = dropwhile(lambda sample: sample[0] < loud, reversed(self.samples))
        return [value for _, value in takewhile(lambda item: item[0] >= loud, latest)]
