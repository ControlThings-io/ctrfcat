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

import rflib
import usb
from ctui import CommandError

from ctrfcat.options import power_levels
from ctrfcat.payloads import ascii_view
from ctrfcat.settings import RadioSettings, check_range

DEFAULT_MHZ = 24
PACKET_SIZE = 64
# A multiple of the packet size. rflib asks for 500 bytes, which overflows when a
# large received block fills eight packets.
READ_SIZE = 512
READ_TIMEOUT = 100
PING_TIMEOUT = 500
# Seconds until aborting a packet gives up, and between two attempts.
ABORT_TIMEOUT = 1
ABORT_INTERVAL = 0.02
MAX_ERRORS = 10
# The firmware never sends more in one message, so a larger length means that the
# stream lost its place.
MAX_MESSAGE = 1024
MAX_COMMAND = 512
QUEUE_LIMIT = 5000
TRANSMIT_ERRORS = {
    0xEC: "the data did not reach the radio in time",
    0xED: "the radio reported a transmit error",
    0xEE: "the block size does not fit the current mode",
    0xEF: "the radio is in a hopping mode; use hop stop first",
    0xFE: "the firmware's transmit buffer stayed full",
    0xFF: "the data does not fit into the firmware's transmit buffer",
}
# Debug code left behind when the radio never entered transmit mode.
NEVER_TRANSMITTED = 0x13
TIMER_DIVIDERS = (64, 128, 256, 1024)
# Hopping states in which the firmware sends packets queued with FHSSxmit.
SENDING_STATES = (
    rflib.FHSS_STATE_SYNCHED,
    rflib.FHSS_STATE_SYNC_MASTER,
    rflib.FHSS_STATE_SYNCINGMASTER,
)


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


class Dongle(rflib.RfCat):  # pylint: disable=too-many-public-methods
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
        self.lost = ""
        self.log: deque[tuple[float, str]] = deque(maxlen=200)
        self.stop_sending = threading.Event()
        self._sending = False
        self._on_air = False
        self._hop_index = 0
        self.blocksize = 0
        self.settings: RadioSettings | None = None
        self.before_lowball: RadioSettings | None = None
        self.amplifier: int | None = None
        self.hopping = False
        self._last_radiocfg = b""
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
        if not any(self.answers() for _ in range(3)):
            raise CommandError(
                "The dongle does not answer. Unplug it and plug it in again, or "
                "inspect it with dongle start --safe"
            )
        if self.recvAll(rflib.APP_SPECAN, 1):
            # A previous program ended without stopping the spectrum analyzer.
            self.send(rflib.APP_NIC, rflib.RFCAT_STOP_SPECAN, b"")
        self.chipnum = self.getPartNum()
        self.chipstr = rflib.CHIPS.get(self.chipnum, f"chip {self.chipnum:#04x}")
        self.check_hopping()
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
            self._mail.notify_all()

    def abort(self) -> None:
        """End the transmission in progress; any thread may call this.

        The firmware sends a packet from inside its command handler. An ordinary
        command that arrives meanwhile makes the handler start over, nested, until
        its stack overflows. It handles control requests like this one safely.
        """
        self.stop_sending.set()
        self._end_packet(lambda: not self._on_air)

    def _silence(self) -> None:
        """End a packet that nobody waits for, so that commands are safe again."""
        address = rflib.APP_NIC, rflib.NIC_XMIT
        with suppress(CommandError):
            self._end_packet(lambda: bool(self.recvAll(*address)))

    def _end_packet(self, ended: Callable[[], bool]) -> None:
        """Make the radio leave transmit mode, until ended returns true.

        A request that overtakes the packet has no effect, so one is not enough.
        """
        deadline = time.monotonic() + ABORT_TIMEOUT
        while not ended() and time.monotonic() < deadline:
            self.ep0Poke(rflib.X_RFST, bytes([rflib.RFST_SIDLE]))
            time.sleep(ABORT_INTERVAL)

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

        A late reply to an earlier command that timed out is discarded first; with
        rflib it would be taken for the answer to every following command.
        """
        if self._sending and self.stop_sending.is_set():
            raise TransmissionStopped("Transmission stopped before it was complete")
        if len(buf) > MAX_COMMAND:
            raise CommandError(f"A dongle command holds at most {MAX_COMMAND} bytes")
        self.recvAll(app, cmd)
        message = struct.pack("<BBH", app, cmd, len(buf)) + bytes(buf)
        deadline = time.monotonic() + wait / 1000
        for start in range(0, len(message), PACKET_SIZE):
            timeout = max(1, int((deadline - time.monotonic()) * 1000))
            try:
                self._do.bulkWrite(5, message[start : start + PACKET_SIZE], timeout)
            except usb.USBError as error:
                raise self.explain(error) from error
        return self.recv(app, cmd, wait)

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

        idle leaves the radio silent, as RfCat does on exit. Closing twice, or
        after the dongle was lost, is harmless.
        """
        if self._closed:
            return
        go = getattr(self, "_threadGo", None)
        self._interrupted = False
        if idle and go and go.is_set() and not (self.lost or self._safemode):
            with suppress(CommandError):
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

    def adjustFreqOffset(self, mhz=24, radiocfg=None):
        """Add the last packet's measured error to the current offset.

        rflib adds up measurements from zero and ignores an offset set by hand.
        """
        radio = self.snapshot()
        self.setFsOffset(radio.fsoffset + radio.freqest, mhz)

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
        if len(data) > rflib.RF_MAX_TX_BLOCK:
            self.RFxmitLong(data)
        else:
            self._transmit_packet(data, radio.airtime(len(data)))
        if self.stop_sending.is_set():
            raise TransmissionStopped("Transmission stopped before it was complete")
        if guarded and tuple(self.getDebugCodes())[1:] == (NEVER_TRANSMITTED,):
            raise CommandError(
                "The channel was busy, so the radio did not transmit. Use radio set "
                "cca 0 to transmit regardless"
            )

    def _transmit_packet(self, data: bytes, airtime: float) -> None:
        """Send up to 255 bytes; leave the radio able to take commands on failure."""
        started = time.time()
        frame = struct.pack("<HHH", len(data), 0, 0) + data
        # From here on abort interrupts the packet, so nothing falls between the two.
        self._on_air = True
        try:
            if self.stop_sending.is_set():
                return
            self.send(rflib.APP_NIC, rflib.NIC_XMIT, frame, int(airtime * 2000) + 3000)
        except DongleTimeout as error:
            if self._logged(started, "FHSSxmit"):
                raise CommandError(
                    "The radio is in a hopping mode; use hop xmit, or hop stop"
                ) from error
            self._silence()
            raise
        except DongleLost:
            if not self.lost:
                self._silence()
            raise
        finally:
            self._on_air = False
        if self.stop_sending.is_set():
            self.setRfMode(self._rfmode)

    def RFxmitLong(self, data, doencoding=True):
        """Raise on failure, and restore packet settings that the firmware changes.

        A long transmission leaves the radio in fixed-length mode with a length
        that belongs to its last piece of data. Another thread can set stop_sending
        to end the transmission early; clear it before the next one.
        """
        if len(data) > rflib.RF_MAX_TX_LONG:
            raise CommandError(
                f"One transmission holds at most {rflib.RF_MAX_TX_LONG} bytes"
            )
        before = self.snapshot()
        self._sending = True
        try:
            code = super().RFxmitLong(data, doencoding) & 0xFF
        finally:
            self._sending = False
            if self.stop_sending.is_set():
                # Leave transmit mode, then let the firmware end its long frame.
                self.setRfMode(self._rfmode)
                self.send(rflib.APP_NIC, rflib.NIC_LONG_XMIT_MORE, b"\0")
            self.setRFRegister(rflib.PKTLEN, before["PKTLEN"])
            self.setRFRegister(rflib.PKTCTRL0, before["PKTCTRL0"])
        if code:
            reason = TRANSMIT_ERRORS.get(code, f"code {code:#04x}")
            raise CommandError(f"The transmission failed: {reason}")
        return code

    # Frequency hopping -------------------------------------------------------

    def load_channels(self, channels: list[int]) -> int:
        """Load a hop list, repeated to fill the table; return the table length.

        The firmware always steps through the same number of entries, so rflib's
        setChannels alone would leave old channels behind a shorter list.
        """
        hops = self.getMACdata()[4]
        repeats = -(-hops // len(channels))
        table = (channels * repeats)[: max(hops, len(channels))]
        self.setChannels(table[:255])
        self._hop_index = 0
        return hops

    def check_hopping(self) -> bool:
        """Return whether the hop timer runs, and keep the answer in hopping."""
        self.hopping = bool(self.peek(rflib.X_T2CTL)[0] & 0x10)
        return self.hopping

    def nextChannel(self):
        """Tune to the next channel of the hop list, which is returned.

        The firmware looks up the channel it found as if it were a position, so it
        tunes to another channel than it reports, and it does not stop at the end
        of the list.
        """
        channels, _ = self.getChannels()
        self._hop_index = (self._hop_index + 1) % len(channels)
        return self.changeChannel(channels[self._hop_index])

    def mac_SyncCell(self, CellID=0):
        """Wait on one hop channel, and start hopping when a packet arrives.

        The firmware's own command first searches for a quiet channel, during which
        it does not answer on USB and may never end. It stores CellID without using
        it.
        """
        if CellID:
            raise CommandError("RfCat's firmware does not evaluate cell IDs")
        channels, _ = self.getChannels()
        self.changeChannel(channels[self.getMACdata()[5] % len(channels)])
        return self.setFHSSstate(rflib.FHSS_STATE_SYNCHING)

    def FHSSxmit(self, data):
        """Queue one packet for the next hop, or explain why it cannot be sent.

        The firmware answers every request in the same way, sends nothing unless
        it is hopping in one of three states, and corrupts variable-length packets.
        """
        if len(data) > rflib.RF_MAX_TX_CHUNK:
            raise CommandError(
                f"A packet sent while hopping holds at most {rflib.RF_MAX_TX_CHUNK} "
                "bytes"
            )
        if self.getMACdata()[0] not in SENDING_STATES or not self.check_hopping():
            raise CommandError(
                "The radio is not hopping in a state that transmits. Use hop set "
                "state SYNCHED first"
            )
        if self.snapshot().variable:
            raise CommandError(
                "The firmware corrupts variable-length packets while hopping. Use "
                "packet set flen, and start the data with its length byte"
            )
        started = time.time()
        reply = super().FHSSxmit(data)
        if self._logged(started, "still waiting"):
            raise CommandError("Two packets are already waiting for the next hops")
        return reply

    def hop_period(self) -> float:
        """Return the time spent on each channel, in milliseconds."""
        speed = self.peek(rflib.X_CLKCON)[0] >> 3 & 7
        divider = TIMER_DIVIDERS[self.peek(rflib.X_T2CTL)[0] & 3]
        # The chip reads zero as 256.
        period = self.peek(rflib.X_T2PR)[0] or 256
        ticks = 256 * self.getMACdata()[1] * period * divider
        return ticks * 2**speed / (self.mhz * 1000)

    def setMACperiod(self, dwell_ms, mhz=24):
        """Set the time per channel as closely as the timer allows.

        rflib 2.0.1 turns every whole number below 1536 into about a second, and
        prints its calculation. Short periods are coarse, so read the result with
        hop_period.
        """
        cycles = max(1, self.getMACdata()[1])
        wanted = dwell_ms * mhz * 1000 / (256 * cycles)
        speed, index, period = min(
            (
                (speed, index, period)
                for speed in range(8)
                for index in range(4)
                for period in range(1, 256)
            ),
            key=lambda item: abs(
                item[2] * TIMER_DIVIDERS[item[1]] * 2 ** item[0] - wanted
            ),
        )
        control = self.peek(rflib.X_T2CTL)[0] & 0xFC | index
        clock = self.peek(rflib.X_CLKCON)[0] & 0xC7 | speed << 3
        self.poke(rflib.X_T2PR, bytes([period]))
        self.poke(rflib.X_T2CTL, bytes([control]))
        self.poke(rflib.X_CLKCON, bytes([clock]))
