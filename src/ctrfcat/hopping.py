"""Frequency hopping, which RfCat's firmware times by itself.

The firmware has no working command for the length of a hop round or for its queue of
packets, so this changes them in the chip's memory. A dongle that joins a network
only stays with it if its timer stopped at the right moment.
"""

import os
import struct
import time
from collections.abc import Callable
from contextlib import suppress

import rflib
from ctui import CommandError

from ctrfcat.settings import RadioSettings

TIMER_DIVIDERS = (64, 128, 256, 1024)
# The chip's memory for variables, and how much of it one request reads.
RAM = (0xF000, 0xFF00)
PEEK_SIZE = 128
# Offsets in the hopping state: the length of a round, followed by the position, and
# the next free place in the queue, followed by the next packet's place.
ROUND_OFFSET = 7
QUEUE_OFFSET = 17
# The queue has two places. Each has a length byte, which is zero if the place is free.
QUEUE_STEP = rflib.RF_MAX_TX_CHUNK + 1
QUEUE_MARK = 16
# The timer cycle in which a hopping master sends a beacon, and the milliseconds that
# the firmware waits before it sends anything while it hops. It means to wait 25, but
# two dongles took 33.
BEACON_CYCLE = 1
SENDING_DELAY = 33
# The timer counts a cycle down from here. A joining dongle corrects its count by the
# first number, and ctrfcat leaves at least the second, since the count goes on while
# a command is on its way.
CYCLE_TICKS = 256
JOINING_TICKS = 6
SPARE_TICKS = 32
# What the firmware logs after a packet, and the seconds that one may take at most.
SENT = "FHSSxmit done"
# What it logs instead of queueing a third packet.
FULL = "still waiting"
SENDING_MARGIN = 1
# States in which the firmware sends packets queued with FHSSxmit.
SENDING_STATES = (
    rflib.FHSS_STATE_SYNCHED,
    rflib.FHSS_STATE_SYNC_MASTER,
    rflib.FHSS_STATE_SYNCINGMASTER,
)


class Hopping(rflib.RfCat):
    """The part of Dongle that is about hopping."""

    settings: RadioSettings | None
    snapshot: Callable[[], RadioSettings]
    _logged: Callable[[float, str], bool]
    # Whether the hop timer runs, as far as known.
    hopping = False
    # Whether the firmware may have started the timer by itself, which is then late.
    _joining = False
    _hop_index = 0
    _queue = 0
    # The last known time per channel, in milliseconds.
    _period = 0.0

    def load_channels(self, channels: list[int]) -> int:
        """Load a hop list and start at its beginning; return the hops per round.

        The firmware never changes the length of a round, which it only keeps in
        memory. If its place cannot be found, the list is repeated to fill the
        firmware's usual round.
        """
        self._hop_index = 0
        address = self._hop_memory()
        if address is None:
            hops = self.getMACdata()[4]
            repeats = -(-hops // len(channels))
            self.setChannels((channels * repeats)[: max(hops, len(channels))][:255])
            return hops
        self.setChannels(channels)
        self.poke(address + ROUND_OFFSET, struct.pack("<HH", len(channels), 0))
        return len(channels)

    def _hop_memory(self) -> int | None:
        """Return where the firmware keeps its hopping state, or None if unsure.

        The address depends on the firmware's build, so this looks for the only
        place whose contents are what the firmware reports.
        """
        for _ in range(3):
            # The state changes now and then while the timer runs.
            state = self.send(rflib.APP_NIC, rflib.FHSS_GET_MAC_DATA, b"")[0]
            if address := self._find(state):
                return address
        return None

    def memory(self) -> bytes:
        """Return the chip's memory for variables, which begins at RAM[0]."""
        return b"".join(
            self.peek(address, PEEK_SIZE) for address in range(*RAM, PEEK_SIZE)
        )

    def _find(self, data: bytes) -> int | None:
        """Return the only address of some bytes in the chip's memory, or None."""
        memory = self.memory()
        return RAM[0] + memory.index(data) if memory.count(data) == 1 else None

    def find_queue(self) -> int | None:
        """Look for the queue once, and return the address of the hopping state.

        Nothing may hop yet. A packet that nothing sends shows where the queue is, if
        one of the two places is free.
        """
        state = self._hop_memory()
        if state is None or self._queue:
            return state
        for place in (0, 1):
            self.poke(state + QUEUE_OFFSET, bytes(2 * [place]))
            packet = bytes([QUEUE_MARK]) + os.urandom(QUEUE_MARK)
            super().FHSSxmit(packet[1:])
            if found := self._find(packet):
                self._queue = found - place * QUEUE_STEP
                self.free_queue()
                break
        return state

    def free_queue(self) -> None:
        """Mark both places of the queue as free, if it was found."""
        if self._queue:
            for place in (0, 1):
                self.poke(self._queue + place * QUEUE_STEP, b"\0")

    def _empty_queue(self) -> None:
        """Forget packets that wait for a hop, before the timer starts.

        Those from before the last stop would be sent now, and another dongle would
        take them for a beacon. A long frame uses the same memory.
        """
        started = time.time()
        state = self.find_queue()
        if state is None:
            return
        if not self._queue and self._logged(started, FULL):
            raise CommandError(
                "Another program left packets in the dongle's hop queue. Use dongle "
                "reset to clear it"
            )
        self.free_queue()
        self.poke(state + QUEUE_OFFSET, bytes(2))

    def _waiting(self) -> bool:
        """Return whether a packet waits for a hop, or whether that is unknown."""
        return not self._queue or any(
            self.peek(self._queue + place * QUEUE_STEP)[0] for place in (0, 1)
        )

    def hop_cycle(self) -> tuple[float, float]:
        """Return the milliseconds of a timer cycle, and of sending a packet."""
        radio = self.snapshot()
        cycle = self.hop_period() / max(1, self.getMACdata()[1])
        return cycle, SENDING_DELAY + radio.airtime(radio.length) * 1000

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
        self.setFHSSstate(rflib.FHSS_STATE_NONHOPPING)
        self._align_timer()
        self._empty_queue()
        self._tune_to_position()
        reply = self.setFHSSstate(rflib.FHSS_STATE_SYNCHING)
        self._joining = True
        return reply

    def startHopping(self):
        """Start the hop timer on the channel where the list goes on."""
        self._tune_to_position()
        reply = super().startHopping()
        self.hopping, self._joining = True, False
        return reply

    def stopHopping(self):
        """Stop the hop timer."""
        reply = super().stopHopping()
        self.hopping = False
        return reply

    def setFHSSstate(self, state):
        """Set the state; those that start the timer begin with an empty queue.

        They also begin on a hop channel. Otherwise a master spends the first of its
        beacons on another one. Nothing is sent to the dongle after the change, because
        it may stop answering if it handles a command when the timer sends a packet.
        """
        starts = state in SENDING_STATES
        if starts and not self.check_hopping():
            self.hop_period()
            self._empty_queue()
            self._tune_to_position()
        reply = super().setFHSSstate(state)
        self.hopping, self._joining = starts, False
        return reply

    def _tune_to_position(self) -> None:
        """Tune to the current channel of the hop list."""
        channels, _ = self.getChannels()
        self.changeChannel(channels[self.getMACdata()[5] % len(channels)])

    def _align_timer(self) -> None:
        """Stop the hop timer in the cycle in which a master sends its beacons.

        A joining dongle goes on from where its timer stopped, so otherwise it would
        change channels at another time than the master. This is a best effort when
        cycles are only a few milliseconds long.
        """
        deadline = time.monotonic() + 3 * self.hop_period() / 1000
        while time.monotonic() < deadline:
            self.startHopping()
            while self.getMACdata()[2] != BEACON_CYCLE:
                if time.monotonic() > deadline:
                    break
            self.stopHopping()
            if self.getMACdata()[2] == BEACON_CYCLE:
                return

    def _catch_up(self) -> None:
        """Correct the timer of a dongle that has joined, before it sends.

        The firmware starts it as if the master sent its beacon at the beginning of a
        cycle. So it runs late by the time that passes before a beacon is on the air,
        and packets in the last cycle would miss the master, which has moved on.
        """
        cycle, _ = self.hop_cycle()
        delay = SENDING_DELAY + self.snapshot().airtime(0) * 1000
        late = delay * CYCLE_TICKS / cycle - JOINING_TICKS
        deadline = time.monotonic() + self._period / 1000 + SENDING_MARGIN
        while late >= 1 and time.monotonic() < deadline:
            count = self.peek(rflib.X_T2CT)[0]
            step = min(round(late), count - SPARE_TICKS)
            if step > 0:
                self.poke(rflib.X_T2CT, bytes([count - step]))
                late -= step

    def FHSSxmit(self, data):
        """Send one packet while hopping, or explain why it cannot be sent.

        The firmware answers every request in the same way, sends nothing unless
        it is hopping in one of three states, and corrupts variable-length packets.
        """
        if len(data) > rflib.RF_MAX_TX_CHUNK:
            raise CommandError(
                f"A packet sent while hopping holds at most {rflib.RF_MAX_TX_CHUNK} "
                "bytes"
            )
        if self._joining and self.check_hopping():
            self._catch_up()
            self._joining = False
        # As few commands as possible, for the reason in setFHSSstate.
        if not self.hopping or self.getMACdata()[0] not in SENDING_STATES:
            raise CommandError(
                "The radio is not hopping in a state that transmits. Use hop set "
                "state SYNCHED first"
            )
        if (self.settings or self.snapshot()).variable:
            raise CommandError(
                "The firmware corrupts variable-length packets while hopping. Use "
                "packet set flen, and start the data with its length byte"
            )
        started = time.time()
        deadline = time.monotonic() + self._period / 1000 + SENDING_MARGIN
        # A packet that is sent at once can take the place of the answer (F20).
        with suppress(rflib.ChipconUsbTimeoutException):
            wait = max(1, int(self._period + SENDING_MARGIN * 1000))
            message = bytes([len(data)]) + data
            self.send(rflib.APP_NIC, rflib.FHSS_XMIT, message, wait)
        if self._logged(started, FULL):
            raise CommandError("Two packets are already waiting for the next hops")
        # A command that arrives while the timer sends can stop the chip for good, so
        # wait for the end. There are at least three cycles in a period.
        while not self._logged(started, SENT):
            if time.monotonic() > deadline:
                if not self._waiting():
                    # Only the firmware's message was lost.
                    break
                raise CommandError(
                    "The packet still waits for its turn, because the hop timer does "
                    "not run as expected. Use hop stop to forget it"
                )
            time.sleep(0.002)
        return bytes([len(data)]), time.time()

    def hop_period(self) -> float:
        """Return the time spent on each channel, in milliseconds."""
        speed = self.peek(rflib.X_CLKCON)[0] >> 3 & 7
        divider = TIMER_DIVIDERS[self.peek(rflib.X_T2CTL)[0] & 3]
        # The chip reads zero as 256.
        period = self.peek(rflib.X_T2PR)[0] or 256
        ticks = 256 * self.getMACdata()[1] * period * divider
        self._period = ticks * 2**speed / (self.mhz * 1000)
        return self._period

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
