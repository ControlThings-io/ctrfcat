"""A simulated YARD Stick One with a few radio devices in range.

The simulator replaces only the USB handle, so rflib and everything above it run
unchanged. It models what the RfCat firmware does with each command, and enough
of the CC1111's packet engine that wrong settings fail the way they do on
hardware: another data rate stretches bits, a wrong sync word receives nothing,
and a bad CRC drops the packet. Known firmware defects are included. Packets
arrive all at once. It does not encrypt, hop in time, or model weak signals, and it
proves nothing about a real dongle.
"""

import errno
import random
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass

import rflib
from rflib import const
from usb.core import USBError, USBTimeoutError

from ctrfcat.bits import CRCS, decode, encode, from_bits, to_bits, whiten
from ctrfcat.options import Modulation
from ctrfcat.registers import BASE, SIZE
from ctrfcat.settings import RSSI_OFFSET, RadioSettings

OOK = Modulation("ASK_OOK").value
GFSK = Modulation("GFSK").value
CC11XX_CRC = next(crc for crc in CRCS if crc.name == "CRC-16/CC11xx")
NOISE_FLOOR = -98.0
RFST = rflib.X_RFST
USBADDR = 0xDE00
WATCHDOG = 0xDFC9
STREAM_MODES = (const.ENCCS_MODE_CFB, const.ENCCS_MODE_OFB, const.ENCCS_MODE_CTR)
# Bytes of a long frame that wait in the firmware until they are sent.
LONG_BUFFERS = 2 * rflib.RF_MAX_TX_CHUNK
FLASH_SIZE = 0x8000
MARC_BY_STROBE = {
    const.RFST_SFSTXON: const.MARC_STATE_FSTXON,
    const.RFST_SCAL: const.MARC_STATE_IDLE,
    const.RFST_SRX: const.MARC_STATE_RX,
    const.RFST_STX: const.MARC_STATE_TX,
    const.RFST_SIDLE: const.MARC_STATE_IDLE,
}
HOP_TIMER = 0x10
# Address and format of the hopping state in memory.
HOP_STATE = 0xFC21
HOP_FORMAT = "<BHHHHHHHHBBH"
# Address of the two places for packets that wait for a hop, each with a length byte.
HOP_QUEUE = 0xF800
# Address and format of the variables that packets are sent with. The first is the
# buffer in use, and other than zero after some long frames.
SENDER = 0xFC7C
SENDER_FORMAT = "<BBHHHHHHB"
# What the hop timer counts down from after a packet that lets the dongle join.
JOINING_COUNT = 250
QUEUE_STEP = rflib.RF_MAX_TX_CHUNK + 1
SWEEPING = 0x41
# Seconds from the end of a request to the start of its answer.
TURNAROUND = 0.01
GATE_CODE = 0x5C9A31
SENSOR_ID = b"\x21\x07"


@dataclass(frozen=True)
class Signal:
    """One transmission on the simulated air."""

    freq: float
    modulation: int
    drate: float
    bits: str
    level: float = -47.0

    @property
    def seconds(self) -> float:
        """Return how long the transmission lasts."""
        return len(self.bits) / self.drate


def packet_bits(  # pylint: disable=too-many-arguments
    payload: bytes,
    *,
    sync: str = "",
    preamble: int = 0,
    variable: bool = False,
    crc: bool = False,
    white: bool = False,
    manchester: bool = False,
) -> str:
    """Return the bits a CC111x sends for a payload."""
    body = bytes([len(payload)]) + payload if variable else payload
    if crc:
        body += CC11XX_CRC.compute(body).to_bytes(2, "big")
    if white:
        body = whiten(body)
    bits = "10" * (preamble * 4) + sync + to_bits(body)
    return to_bits(encode(from_bits(bits), "manchester")) if manchester else bits


def transmitted(radio: RadioSettings, payload: bytes) -> Signal:
    """Return what the dongle puts on the air with its current settings."""
    mode = radio.syncmode & 3
    word = f"{radio.syncword:016b}" * (2 if mode == 3 else 1) if mode else ""
    preamble = (2, 3, 4, 6, 8, 12, 16, 24)[radio["MDMCFG1"] >> 4 & 7] if mode else 0
    return Signal(
        radio.carrier,
        radio.modulation,
        radio.drate,
        packet_bits(
            payload,
            sync=word,
            preamble=preamble,
            variable=radio.variable,
            crc=bool(radio.bits("PKTCTRL0", "CRC_EN")),
            white=bool(radio.bits("PKTCTRL0", "WHITE_DATA")),
            manchester=bool(radio.bits("MDMCFG2", "MANCHESTER_EN")),
        ),
    )


def demodulate(signal: Signal, radio: RadioSettings, noise: random.Random) -> str:
    """Return the symbols the receiver sees while signal is on the air."""
    if (signal.modulation == OOK) != (radio.modulation == OOK):
        # A constant envelope is one long pulse; keyed carriers are FSK noise.
        return "".join(
            "1" if radio.modulation == OOK else noise.choice("01") for _ in signal.bits
        )
    ratio = signal.drate / radio.drate
    if abs(ratio - 1) < 0.03:
        return signal.bits
    count = int(len(signal.bits) / ratio)
    return "".join(signal.bits[int(index * ratio)] for index in range(count))


def received(
    signal: Signal, radio: RadioSettings, noise: random.Random
) -> bytes | None:
    """Return the payload the firmware reports for a signal, or None."""
    if abs(signal.freq - radio.carrier) > radio.chanbw / 2:
        return None
    bits = demodulate(signal, radio, noise)
    qualifier = radio.syncmode & 3
    if qualifier:
        word = f"{radio.syncword:016b}" * (2 if qualifier == 3 else 1)
        allowed = {1: 1, 2: 0, 3: 2}[qualifier]
        found = next(
            (
                index
                for index in range(len(bits) - len(word) + 1)
                if sum(a != b for a, b in zip(bits[index:], word)) <= allowed
            ),
            None,
        )
        if found is None:
            return None
        bits = bits[found + len(word) :]
    elif quality := radio.bits("PKTCTRL1", "PQT"):
        # Without a sync word, the preamble alone starts a packet.
        _, preamble, bits = bits.partition("10" * (2 * quality))
        if not preamble:
            return None
    else:
        # Carrier sense and gain control take a few symbols to react.
        bits = bits[noise.randrange(4, 14) :]
    size = radio.length
    crc = bool(radio.bits("PKTCTRL0", "CRC_EN"))
    needed = (size + 3) * 8 * (1 + radio.bits("MDMCFG2", "MANCHESTER_EN"))
    # After an OOK signal the receiver sees no carrier; after FSK it sees noise.
    quiet = "0" if radio.modulation == OOK else "01"
    bits += "".join(noise.choice(quiet) for _ in range(needed - len(bits)))
    data = from_bits(bits[:needed])
    if radio.bits("MDMCFG2", "MANCHESTER_EN"):
        data = from_bits(decode(data, "manchester").bits.replace("?", "0"))
    if radio.bits("PKTCTRL0", "WHITE_DATA"):
        data = whiten(data)
    if radio.variable:
        if data[0] > size:
            return None
        size = data[0] + 1
    if crc and data[size : size + 2] != CC11XX_CRC.compute(data[:size]).to_bytes(
        2, "big"
    ):
        return None
    return data[1:size] if radio.variable else data[:size]


class Gate:
    """A fixed-code OOK gate remote and its receiver.

    The button is pressed every few seconds. Each press repeats a 24-bit code six
    times as pulse widths, with no preamble, sync word, or CRC, like PT2262 and
    EV1527 remotes. Sending the same code opens the gate.
    """

    freq, drate = 433.92e6, 2400.0

    def __init__(self):
        """Start with the gate closed."""
        code = "".join(
            "1110" if GATE_CODE >> bit & 1 else "1000" for bit in range(23, -1, -1)
        )
        self.frame = code + "1" + "0" * 31
        self.period = 4.0

    def signals(self, _now: float) -> list[Signal]:
        """Return one button press."""
        return [Signal(self.freq, OOK, self.drate, self.frame * 6)]

    def hears(self, signal: Signal) -> tuple[str, list[Signal]]:
        """Open when a transmission contains the code at the right rate."""
        if (
            signal.modulation == OOK
            and abs(signal.freq - self.freq) < 200e3
            and abs(signal.drate / self.drate - 1) < 0.1
            and self.frame[:96] in signal.bits
        ):
            return "simulated gate: opened", []
        return "", []


class Sensor:
    """A two-way GFSK temperature sensor with an ordinary CC11xx packet format.

    It reports every few seconds: ID, message type, counter, temperature, and the sum
    of all these bytes. A request made of A5, its ID, and 01 is answered with its
    serial number. There is no authentication.
    """

    freq, drate = 915e6, 38400.0
    framing = {
        "sync": f"{0xD391:016b}",
        "preamble": 4,
        "variable": True,
        "crc": True,
    }

    def __init__(self):
        """Start counting reports at zero."""
        self.count = 0
        self.period = 2.5

    def _signal(self, payload: bytes) -> Signal:
        """Return a framed transmission."""
        bits = packet_bits(payload, **self.framing)
        return Signal(self.freq, GFSK, self.drate, bits, -61.0)

    def signals(self, now: float) -> list[Signal]:
        """Return the next temperature report."""
        self.count = self.count + 1 & 0xFFFF
        temperature = 2150 + int(now) % 40
        report = SENSOR_ID + struct.pack(">BHh", 0x10, self.count, temperature)
        return [self._signal(report + bytes([sum(report) & 0xFF]))]

    def hears(self, signal: Signal) -> tuple[str, list[Signal]]:
        """Answer a correctly framed request."""
        request = packet_bits(b"\xa5" + SENSOR_ID + b"\x01", **self.framing)
        if (
            signal.modulation in (0x00, GFSK)
            and abs(signal.freq - self.freq) < 60e3
            and abs(signal.drate / self.drate - 1) < 0.03
            and request in signal.bits
        ):
            return "simulated sensor: answered a request", [
                self._signal(SENSOR_ID + b"\x81CT-SIM-0042")
            ]
        return "", []


class SimulatedDongle:
    """The methods of a pyusb DeviceHandle that rflib uses.

    devices are the radio devices in range; pass an empty list for silence. sent
    collects every transmission for inspection. All methods are thread-safe.
    """

    # pylint: disable=invalid-name

    def __init__(self, devices: list | None = None, seed: int = 1):
        """Boot the firmware and switch the devices on."""
        self.devices = [Gate(), Sensor()] if devices is None else devices
        self.noise = random.Random(seed)
        self.sent: list[Signal] = []
        self.serial = b"SIMULATED"
        self._lock = threading.Condition()
        self._gone = float("inf")
        self._input = bytearray()
        self._output: deque[bytes] = deque()
        self._on_air: list[tuple[Signal, float]] = []
        self._answers: list[tuple[float, Signal]] = []
        now = time.monotonic()
        self._due = [now + 0.3 + index for index in range(len(self.devices))]
        self._next_noise = self._next_sweep = 0.0
        self.boot()

    def boot(self) -> None:
        """Set every register and firmware variable to its power-on value."""
        self.memory = bytearray(0x10000)
        self.memory[BASE : BASE + SIZE] = const.FAKE_MEM_DF00[:SIZE]
        self.memory[BASE + 0x36] = 0x11
        self.memory[USBADDR] = 5
        self.memory[rflib.X_T2PR] = 0xDC
        self.memory[SENDER + 1] = 1
        self.mode = const.RFST_SRX
        # What the firmware remembers as the radio's state, also after a packet.
        self._status = const.RFST_SRX
        self.codes = [0, 0]
        self.aes = 0
        self.streamed = False
        self.amplifier = 0
        self.blocksize = 0
        self.sweep = 0
        self.pending = b""
        self.pending_length = 0
        # Where the last piece begins in the frame, and in memory.
        self._piece = 0, 0
        # The share of later pieces that get wrong content, as at 100 kBd.
        self.slips = 0.1
        self._long_began = 0.0
        self.channels = bytes(range(83)) + bytes(797)
        self.mac = [0, 6, 0, 83, 83, 0, 0, 0, 0, 0, 0, 0]
        self.hung = self._abandoned = False
        self._packet: tuple[Signal, float] | None = None
        self._late: tuple[float, bytes] | None = None
        self._strobe(self.mode)

    # DeviceHandle interface --------------------------------------------------

    def claimInterface(self, _interface: int) -> None:
        """Accept the claim unless the dongle is gone."""
        self._check()

    def releaseInterface(self) -> None:
        """Accept the release."""

    def finalize(self) -> None:
        """Release nothing; pyusb frees the operating system's handle here."""

    def bulkWrite(self, _endpoint: int, data: bytes, _timeout: int = 100) -> int:
        """Collect packets into a command and run it when it is complete."""
        with self._lock:
            self._check()
            self.hung = self.hung or self._abandoned
            self._input += data
            while len(self._input) >= 4:
                app, cmd, length = struct.unpack("<BBH", self._input[:4])
                if len(self._input) < 4 + length:
                    break
                body = bytes(self._input[4 : 4 + length])
                del self._input[: 4 + length]
                self._command(app, cmd, body)
            self._lock.notify_all()
        return len(data)

    def bulkRead(self, _endpoint: int, size: int, timeout: int = 100) -> bytes:
        """Return the next message, waiting for replies and radio traffic."""
        deadline = time.monotonic() + timeout / 1000
        waiting = False
        with self._lock:
            while True:
                self._check(waiting)
                waiting = True
                self._advance(time.monotonic())
                if self._output:
                    message = self._output.popleft()
                    self._abandoned = bool(self._output)
                    if len(message) > size:
                        self._output.appendleft(message[size:])
                    return message[:size]
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise USBTimeoutError(
                        "Operation timed out", error_code=-7, errno=errno.ETIMEDOUT
                    )
                self._lock.wait(min(remaining, 0.01))

    def controlMsg(self, kind, request, data, value=0, index=0, timeout=100):
        """Answer the firmware's endpoint 0 requests."""
        # pylint: disable=unused-argument
        with self._lock:
            self._check()
            if not kind & 0x80:
                # The firmware handles these before their data arrives, so its
                # request for writing memory writes nothing.
                return len(data)
            if request == const.EP0_CMD_GET_DEBUG_CODES:
                return list(self.codes)
            if request == const.EP0_CMD_GET_ADDRESS:
                # The firmware takes the register's value for a pointer.
                address = self.memory[USBADDR]
                return list(self.memory[address : address + 40])
            if request == const.EP0_CMD_PEEKX:
                return list(self.memory[value : value + data])
            if request == const.EP0_CMD_PING0:
                # The firmware echoes the request itself.
                return list(struct.pack("<BBHHH", kind, request, value, index, data))
            # EP0_CMD_RESET, among others: neither an answer nor an effect.
            raise USBTimeoutError(
                "Operation timed out", error_code=-7, errno=errno.ETIMEDOUT
            )

    # Test and training helpers -----------------------------------------------

    def unplug(self) -> None:
        """Make every further transfer fail like a removed USB device."""
        with self._lock:
            self._gone = 0
            self._lock.notify_all()

    def abandon(self, *payloads: bytes) -> None:
        """Hold received packets that nobody read, as after a program was killed.

        The firmware waits for the computer to read them, and does not survive a
        command meanwhile.
        """
        with self._lock:
            for payload in payloads:
                self._deliver(payload)
            self._abandoned = True

    def air(self, signal: Signal) -> None:
        """Put a signal on the air now."""
        with self._lock:
            self._hear(signal)
            self._lock.notify_all()

    def inject(self, payload: bytes) -> None:
        """Deliver a received packet regardless of the radio settings."""
        with self._lock:
            self._deliver(payload)
            self._lock.notify_all()

    @property
    def radio(self) -> RadioSettings:
        """Return the current register settings."""
        return RadioSettings(self.memory[BASE : BASE + SIZE], 24, self.blocksize)

    # Firmware ----------------------------------------------------------------

    def _check(self, waiting: bool = False) -> None:
        """Raise pyusb's error for a missing device.

        On Linux and macOS, a transfer that waits while a dongle is unplugged fails
        differently from the ones that come later. Windows has one error for both.
        """
        if time.monotonic() >= self._gone:
            if waiting:
                raise USBError("Input/Output Error", error_code=-1, errno=errno.EIO)
            raise USBError(
                "No such device (it may have been disconnected)",
                error_code=-4,
                errno=errno.ENODEV,
            )

    def _reply(self, app: int, cmd: int, payload: bytes) -> None:
        """Queue one message to the host."""
        self._output.append(
            struct.pack("<cBBH", b"@", app, cmd, len(payload)) + payload
        )

    def _debug(self, text: str) -> None:
        """Queue one firmware debug message."""
        self._reply(const.APP_DEBUG, const.DEBUG_CMD_STRING, text.encode())

    def _poke(self, address: int, data: bytes) -> None:
        """Write memory, except for flash and read-only registers."""
        struct.pack_into(HOP_FORMAT, self.memory, HOP_STATE, *self.mac)
        for offset, value in enumerate(data, start=address):
            if offset == RFST:
                self._strobe(value)
            elif offset == WATCHDOG:
                if value & 8:
                    self._gone = time.monotonic() + 0.2
            elif offset >= FLASH_SIZE and not BASE + 0x36 <= offset < BASE + SIZE:
                self.memory[offset & 0xFFFF] = value
        self.mac = list(struct.unpack_from(HOP_FORMAT, self.memory, HOP_STATE))

    def _strobe(self, strobe: int) -> None:
        """Change the radio state."""
        if strobe in MARC_BY_STROBE:
            self.memory[BASE + 0x3B] = MARC_BY_STROBE[strobe]

    @property
    def transmitting(self) -> bool:
        """Return whether a packet from this dongle is on the air."""
        return self._packet is not None

    @property
    def _receiving(self) -> bool:
        """Return whether the radio is listening."""
        return self.memory[BASE + 0x3B] == const.MARC_STATE_RX

    def _command(self, app: int, cmd: int, data: bytes) -> None:
        """Run one command and queue its reply.

        A command that arrives during a packet makes the firmware start the packet
        over from inside its own handler until its stack is exhausted.
        """
        self.hung = self.hung or self._packet is not None
        if self.hung:
            return
        if app == const.APP_SYSTEM:
            reply = self._system(cmd, data)
        elif app == const.APP_NIC:
            reply = self._network(cmd, data)
        else:
            reply = None
        if reply is not None:
            self._reply(app, cmd, reply)

    # pylint: disable=too-many-return-statements

    def _system(self, cmd: int, data: bytes) -> bytes | None:
        """Answer a system command."""
        if cmd == const.SYS_CMD_PEEK:
            self._measure()
            struct.pack_into(HOP_FORMAT, self.memory, HOP_STATE, *self.mac)
            count, address = struct.unpack("<HH", data[:4])
            return bytes(self.memory[address : address + count])
        if cmd == const.SYS_CMD_POKE:
            self._poke(int.from_bytes(data[:2], "little"), data[2:])
            return b"\0\0"
        if cmd == const.SYS_CMD_RFMODE:
            if data[0] == self._status == const.RFST_STX:
                # The firmware believes that it transmits already.
                return data
            self.mode = self._status = data[0]
            self._strobe(self.mode)
        elif cmd == const.SYS_CMD_CLEAR_CODES:
            self.codes = [0, 0]
        elif cmd == const.SYS_CMD_BOOTLOADER:
            # The firmware answers first and disappears shortly afterwards.
            self._gone = time.monotonic() + 0.2
        fixed = {
            const.SYS_CMD_STATUS: b"UNIMPLEMENTED",
            const.SYS_CMD_POKE_REG: b"\0\0",
            const.SYS_CMD_GET_CLOCK: struct.pack("<I", int(time.monotonic() * 1000)),
            const.SYS_CMD_BUILDTYPE: b"YARDSTICKONE r0000 simulated\0",
            const.SYS_CMD_COMPILER: b"SDCCv370",
            const.SYS_CMD_PARTNUM: b"\x11",
            const.SYS_CMD_DEVICE_SERIAL_NUMBER: self.serial,
        }
        return fixed.get(cmd, data)

    def _network(self, cmd: int, data: bytes) -> bytes | None:
        """Answer a radio, encryption, spectrum, or hopping command."""
        if cmd == const.NIC_XMIT:
            if self.mac[0] != const.FHSS_STATE_NONHOPPING:
                self._debug("crap, please use FHSSxmit() instead!")
                return None
            if self.mode == const.RFST_STX:
                self.hung = True
                return None
            length = int.from_bytes(data[:2], "little")
            packet = data[6 : 6 + length]
            signal = transmitted(self.radio, self._buffered(packet))
            self.streamed |= bool(self.aes & 8) and self.aes & 0xF0 in STREAM_MODES
            self._strobe(const.RFST_STX)
            self._packet = (signal, time.monotonic() + signal.seconds)
            return None
        if cmd in (const.NIC_LONG_XMIT, const.NIC_LONG_XMIT_MORE):
            return self._transmit_long(cmd, data)
        if cmd == const.NIC_SET_RECV_LARGE:
            self.blocksize = int.from_bytes(data[:2], "little")
            self._strobe(const.RFST_SRX if self.blocksize else const.RFST_SIDLE)
            return data[:1]
        if cmd == const.NIC_SET_AES_MODE:
            self.aes = data[0]
        elif cmd in (const.NIC_SET_AES_KEY, const.NIC_SET_AES_IV) and self.streamed:
            # The coprocessor and its memory transfers wait for each other forever.
            self.hung = True
            return None
        elif cmd == const.NIC_GET_AES_MODE:
            return bytes([self.aes])
        elif cmd == const.NIC_SET_AMP_MODE:
            self.amplifier = data[0] & 1
        elif cmd == const.NIC_GET_AMP_MODE:
            return bytes([self.amplifier])
        elif cmd in (rflib.RFCAT_START_SPECAN, rflib.RFCAT_STOP_SPECAN):
            self._start_sweeps(data[0] if cmd == rflib.RFCAT_START_SPECAN else 0)
        elif cmd >= const.FHSS_SET_CHANNELS:
            return self._hopping(cmd, data)
        return data

    def _buffered(self, packet: bytes) -> bytes:
        """Return what is sent for a packet, and note its size as the firmware does."""
        if self.memory[SENDER]:
            # The other buffer begins behind the packet.
            packet = self.noise.randbytes(len(packet))
        size = len(packet)
        sizes = size, 0, size, size, 0, 0, 0
        struct.pack_into("<HHHHHHB", self.memory, SENDER + 2, *sizes)
        return packet

    def _transmit(self, signal: Signal) -> None:
        """Finish a transmission and let the devices react."""
        self.sent.append(signal)
        for device in self.devices:
            message, answers = device.hears(signal)
            if message:
                self._debug(message)
            for answer in answers:
                due = time.monotonic() + TURNAROUND + answer.seconds
                self._answers.append((due, answer))

    def _transmit_long(self, cmd: int, data: bytes) -> bytes | None:
        """Collect the pieces of a long frame, no faster than they are sent.

        The frame is lost when the radio leaves transmit mode before its end.
        """
        now = time.monotonic()
        cut = self.memory[BASE + 0x3B] != const.MARC_STATE_TX
        if cmd == const.NIC_LONG_XMIT:
            if self.mac[0] != const.FHSS_STATE_NONHOPPING:
                return b"\xef"
            self.pending_length = int.from_bytes(data[:2], "little")
            self.pending = data[3:]
            self._buffer(0, self.pending)
            # The firmware changes these and does not change them back.
            self.memory[rflib.PKTCTRL0] &= 0xFC
            self.memory[rflib.PKTLEN] = self.pending_length & 0xFF
            self._long_began = now
            self._strobe(const.RFST_STX)
            return b"\0"
        self._take_piece()
        if data[0]:
            gone = (now - self._long_began) * self.radio.drate / 8
            if len(self.pending) + data[0] - gone > LONG_BUFFERS:
                return b"\xfe"
            piece = data[1 : 1 + data[0]]
            self._buffer(len(self.pending), piece)
            self.pending += piece
        else:
            # An end marker without a frame in progress only resets the firmware.
            frame, length = self.pending, self.pending_length
            self.pending, self.pending_length = b"", 0
            if length:
                self._strobe(self.mode)
            if length:
                last = (len(frame) - 1) // rflib.RF_MAX_TX_CHUNK % 2
                variables = last, 2, 1, 0, QUEUE_STEP, 0, 0, 0, 1
                struct.pack_into(SENDER_FORMAT, self.memory, SENDER, *variables)
            if len(frame) < length or (length and cut):
                for place in (0, QUEUE_STEP):
                    self.memory[HOP_QUEUE + place] = rflib.RF_MAX_TX_CHUNK
                return b"\xec"
            if length:
                signal = transmitted(self.radio, frame[:length])
                self._late = (max(now, self._long_began + signal.seconds), b"\0")
                self._transmit(signal)
                self._leave_in_queue(length)
                return None
        return b"\0"

    def _buffer(self, start: int, piece: bytes) -> None:
        """Copy a piece of a long frame to one of the two buffers that it is sent from.

        While bytes are being sent, the firmware copies something else now and then.
        """
        number = start // rflib.RF_MAX_TX_CHUNK
        if number > 1 and self.noise.random() < self.slips:
            piece = self.noise.randbytes(len(piece))
        place = HOP_QUEUE + number % 2 * QUEUE_STEP
        self.memory[place : place + 1 + len(piece)] = bytes([len(piece)]) + piece
        self._piece = start, place + 1

    def _take_piece(self) -> None:
        """Send the last piece as it is in its buffer now."""
        start, place = self._piece
        size = len(self.pending) - start
        if size > 0:
            piece = bytes(self.memory[place : place + size])
            self.pending = self.pending[:start] + piece

    def _leave_in_queue(self, length: int) -> None:
        """Do to the hop queue what a long frame does, which uses the same memory."""
        pieces, rest = divmod(length, rflib.RF_MAX_TX_CHUNK)
        self.memory[HOP_QUEUE] = self.memory[HOP_QUEUE + QUEUE_STEP] = 0
        if rest:
            self.memory[HOP_QUEUE + pieces % 2 * QUEUE_STEP] = rest
        self.mac[9:11] = [(pieces + bool(rest)) % 2, 0]

    def _hopping(self, cmd: int, data: bytes) -> bytes:
        """Answer a frequency hopping command; nothing hops in real time."""
        number = int.from_bytes(data[:4], "little")
        if cmd == const.FHSS_SET_CHANNELS:
            count = data[0]
            self.channels = data[2 : 2 + count] + self.channels[count:]
            self.mac[3] = count
            return struct.pack("<H", count)
        if cmd == const.FHSS_GET_CHANNELS:
            return self.channels[: self.mac[3]]
        if cmd == const.FHSS_NEXT_CHANNEL:
            # The firmware uses the channel it found as the position of another.
            self.mac[5] = (self.mac[5] + 1) % len(self.channels)
            channel = self.channels[self.mac[5]]
            self.memory[rflib.CHANNR] = self.channels[channel]
            return bytes([channel])
        if cmd == const.FHSS_CHANGE_CHANNEL:
            self.memory[rflib.CHANNR] = data[0]
            self._strobe(const.RFST_SRX)
        elif cmd == const.FHSS_XMIT:
            self._queue(data[1 : 1 + data[0]])
            return data[:1]
        elif cmd in (const.FHSS_START_HOPPING, const.FHSS_STOP_HOPPING):
            self._run_timer(cmd == const.FHSS_START_HOPPING)
        elif cmd == const.FHSS_SET_MAC_THRESHOLD:
            self.mac[1] = data[0]
        elif cmd == const.FHSS_GET_MAC_THRESHOLD:
            return struct.pack("<HH", self.mac[1], self.mac[2])
        elif cmd == const.FHSS_GET_MAC_DATA:
            # Time passes in cycles, one for each look at it.
            running = bool(self.memory[rflib.X_T2CTL] & HOP_TIMER)
            self.mac[2] = (self.mac[2] + running) % max(1, self.mac[1])
            return struct.pack(HOP_FORMAT, *self.mac)
        elif cmd == const.FHSS_SET_STATE:
            self.mac[0] = number
            self._run_timer(number >= const.FHSS_STATE_SYNCHED)
        elif cmd == const.FHSS_GET_STATE:
            return bytes([self.mac[0]])
        elif cmd == const.FHSS_START_SYNC:
            self.mac[0] = const.FHSS_STATE_SYNCHING
        return data[:1] or b"\0"

    def _run_timer(self, running: bool) -> None:
        """Start or stop the hop timer, which also sends queued packets."""
        control = self.memory[rflib.X_T2CTL] & ~HOP_TIMER
        self.memory[rflib.X_T2CTL] = control | (HOP_TIMER if running else 0)
        while self.mac[0] >= const.FHSS_STATE_SYNCHED and running:
            place = HOP_QUEUE + self.mac[10] * QUEUE_STEP
            count = self.memory[place]
            if not count:
                break
            payload = bytes(self.memory[place + 1 : place + 1 + count])
            if self.radio.variable:
                # The length byte is sent twice, and the last byte is lost.
                payload = bytes([count]) + payload[:-1]
            self._transmit(transmitted(self.radio, payload))
            self._debug("FHSSxmit done")
            self.memory[place] = 0
            self.mac[10] ^= 1

    def _queue(self, payload: bytes) -> None:
        """Queue a packet for the next hop, answering alike in every case."""
        place = HOP_QUEUE + self.mac[9] * QUEUE_STEP
        if self.memory[place]:
            self._debug("still waiting on the last packet")
            return
        self.memory[place : place + 1 + len(payload)] = bytes([len(payload)]) + payload
        self.mac[9] ^= 1
        self._run_timer(bool(self.memory[rflib.X_T2CTL] & HOP_TIMER))

    def _start_sweeps(self, count: int) -> None:
        """Start or stop spectrum sweeps, changing registers like the firmware."""
        self.sweep = count
        self.mac[0] = SWEEPING if count else const.FHSS_STATE_NONHOPPING
        if count:
            for register, value in (
                (rflib.PKTCTRL1, 0xE5),
                (rflib.PKTCTRL0, 0x04),
                (rflib.FSCTRL1, 0x12),
                (rflib.FSCTRL0, 0x00),
                (rflib.MCSM0, 0x10),
            ):
                self.memory[register] = value
            self.memory[rflib.AGCCTRL2] |= 0xC0

    # Radio environment -------------------------------------------------------

    def _advance(self, now: float) -> None:
        """Let time pass: transmissions start and end, and sweeps complete."""
        self._on_air = [item for item in self._on_air if item[1] > now]
        if self._packet and now >= self._packet[1]:
            signal, self._packet = self._packet[0], None
            self._strobe(self.mode)
            self._status = const.RFST_STX
            self._reply(const.APP_NIC, const.NIC_XMIT, b"\x01")
            self._transmit(signal)
        if self._late and now >= self._late[0]:
            self._reply(const.APP_NIC, const.NIC_LONG_XMIT_MORE, self._late[1])
            self._late = None
        for answer in [item for item in self._answers if now >= item[0]]:
            self._answers.remove(answer)
            self._hear(answer[1])
        for index, device in enumerate(self.devices):
            if now >= self._due[index]:
                self._due[index] = now + device.period * self.noise.uniform(0.8, 1.2)
                for signal in device.signals(now):
                    self._hear(signal)
        radio = self.radio
        if self.sweep:
            if now >= self._next_sweep:
                self._next_sweep = now + self.sweep * 0.002
                levels = (
                    self._level(radio.freq + index * radio.chanspc, radio.chanspc)
                    for index in range(self.sweep)
                )
                self._reply(const.APP_SPECAN, 1, bytes(map(_rssi_byte, levels)))
        elif self._receiving and radio.unqualified and now >= self._next_noise:
            # Without any qualifier the receiver turns noise into packets.
            self._next_noise = now + radio.airtime(radio.length)
            self._reply(
                const.APP_NIC, const.NIC_RECV, self.noise.randbytes(radio.length)
            )

    def _hear(self, signal: Signal) -> None:
        """Deliver a signal if the receiver is on and its settings fit."""
        self._on_air.append((signal, time.monotonic() + signal.seconds))
        if self._receiving and not self.sweep:
            payload = received(signal, self.radio, self.noise)
            if payload is not None:
                self._deliver(payload)

    def _deliver(self, payload: bytes) -> None:
        """Pass a packet to the host, and join the network that it came from."""
        if self.mac[0] == const.FHSS_STATE_SYNCHING:
            self.mac[0] = const.FHSS_STATE_SYNCHED
            self.memory[rflib.X_T2CT] = JOINING_COUNT
            self._debug("network packet(sync)")
            self._run_timer(True)
        self._status = const.RFST_SRX
        self._reply(const.APP_NIC, const.NIC_RECV, payload)

    def _level(self, freq: float, width: float) -> float:
        """Return the signal strength around a frequency, in dBm."""
        level = NOISE_FLOOR + self.noise.gauss(0, 1.5)
        for signal, _ in self._on_air:
            distance = abs(signal.freq - freq) / max(width, 50e3)
            level = max(level, signal.level - 30 * max(0.0, distance - 0.5))
        return level

    def _measure(self) -> None:
        """Update what the receiver measures before the host reads it.

        The frequency error is that of a signal on the channel, or else random.
        """
        radio = self.radio
        level = self._level(radio.carrier, radio.chanbw) if self._receiving else -120
        self.memory[rflib.RSSI] = _rssi_byte(level)
        errors = [signal.freq - radio.carrier for signal, _ in self._on_air]
        limit = radio.chanbw / 2
        error = next(
            (error for error in errors if abs(error) < limit),
            self.noise.uniform(-limit, limit) / 2,
        )
        steps = round(error * 2**14 / radio.clock)
        self.memory[rflib.FREQEST] = max(-128, min(127, steps)) & 0xFF


def _rssi_byte(level: float) -> int:
    """Return a level in dBm as an RSSI register value."""
    return int(max(-128, min(127, (level + RSSI_OFFSET) * 2))) & 0xFF
