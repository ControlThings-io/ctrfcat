"""The USB transport and the corrected rflib methods, on a simulated dongle."""

import errno
import struct
import threading
import time
import unittest
from contextlib import suppress
from dataclasses import replace
from unittest.mock import patch

import rflib
import usb
from ctui import CommandError
from support import simulated, wait_until
from usb.core import USBError, USBTimeoutError

from ctrfcat.bits import from_bits
from ctrfcat.dongle import (
    Dongle,
    DongleLost,
    DongleTimeout,
    OffsetMeter,
    TransmissionStopped,
)
from ctrfcat.options import Modulation, SyncMode
from ctrfcat.simulator import Gate, Sensor, SimulatedDongle, transmitted


class ScriptedHandle(SimulatedDongle):
    """A simulator whose next reads return prepared data or raise errors."""

    def __init__(self):
        """Start without prepared reads."""
        super().__init__([])
        self.script = []

    def bulkRead(self, endpoint, size, timeout=100):
        """Return or raise the next prepared item, then behave normally."""
        if self.script:
            item = self.script.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        return super().bulkRead(endpoint, size, timeout)


class TransportTests(unittest.TestCase):
    """Sending, receiving, closing, and failing."""

    def test_open_identifies_the_chip(self):
        """Opening reads the part number and leaves the radio receiving."""
        with simulated() as (dongle, _):
            self.assertEqual((dongle.chipstr, dongle.mhz), ("CC1111", 24))
            self.assertEqual(dongle.getMARCSTATE()[1], rflib.MARC_STATE_RX)
            self.assertIn(b"YARDSTICKONE", dongle.getBuildInfo())

    def test_packets_that_nobody_read(self):
        """A program that was killed leaves them, and they are read first (F31)."""
        handle = SimulatedDongle([])
        handle.abandon(b"first", b"second")
        dongle = Dongle(handle)
        self.addCleanup(dongle.close)
        self.assertEqual(dongle.ping(1)[:2], (1, 0))

    def test_close_leaves_no_threads(self):
        """Each open and close returns to the same number of threads."""
        before = threading.active_count()
        for _ in range(3):
            with simulated():
                self.assertGreater(threading.active_count(), before)
        self.assertEqual(threading.active_count(), before)

    def test_close_silences_the_radio_once(self):
        """The radio is idle after closing, and closing again does nothing."""
        with simulated() as (dongle, handle):
            dongle.close()
            self.assertEqual(handle.radio["MARCSTATE"], rflib.MARC_STATE_IDLE)
            dongle.close()

    def test_safe_mode_sends_nothing(self):
        """Safe mode opens dongles whose firmware cannot be trusted to answer."""
        handle = SimulatedDongle([])
        with patch.object(handle, "bulkWrite") as write:
            dongle = Dongle(handle, safemode=True)
            dongle.close()
        write.assert_not_called()

    def test_claim_failure_is_explained(self):
        """A dongle in use elsewhere gives advice and releases the handle."""
        handle = SimulatedDongle([])
        error = USBError("Resource busy", errno=errno.EBUSY)
        before = threading.active_count()
        with (
            patch.object(handle, "claimInterface", side_effect=error),
            patch.object(handle, "finalize") as finalize,
            self.assertRaises(CommandError) as caught,
        ):
            Dongle(handle)
        self.assertIn("Close other programs", str(caught.exception))
        finalize.assert_called_once()
        self.assertEqual(threading.active_count(), before)

    def test_silent_firmware_is_reported(self):
        """A dongle that never answers fails in seconds instead of forever."""
        handle = SimulatedDongle([])
        with (
            patch.object(handle, "bulkWrite", return_value=64),
            patch("ctrfcat.dongle.PING_TIMEOUT", 10),
            self.assertRaises(CommandError) as caught,
        ):
            Dongle(handle)
        self.assertIn("does not answer", str(caught.exception))

    def test_timeout_is_an_rflib_timeout(self):
        """rflib's own handlers catch our exception, and users see our text."""
        with simulated() as (dongle, _):
            with self.assertRaises(rflib.ChipconUsbTimeoutException) as caught:
                dongle.recv(rflib.APP_NIC, rflib.NIC_RECV, 5)
            self.assertIsInstance(caught.exception, CommandError)
            self.assertIn("did not answer", str(caught.exception))

    def test_late_replies_are_not_mistaken_for_answers(self):
        """An answer that arrives after its timeout is discarded."""
        with simulated() as (dongle, handle):
            handle._reply(0xFF, rflib.SYS_CMD_PEEK, b"stale")
            handle._debug("sent after it")
            wait_until(lambda: dongle.log)
            self.assertEqual(dongle.peek(rflib.PKTLEN), b"\xff")

    def test_unplugging_wakes_waiting_callers(self):
        """A waiting call fails at once and the loss is reported once."""
        lost = []
        with simulated(on_lost=lost.append) as (dongle, handle):
            threading.Timer(0.05, handle.unplug).start()
            started = time.monotonic()
            with self.assertRaises(DongleLost):
                dongle.recv(rflib.APP_NIC, rflib.NIC_RECV, 5000)
            self.assertLess(time.monotonic() - started, 2)
            with self.assertRaises(CommandError):
                dongle.ping(1, silent=True)
        self.assertEqual(len(lost), 1)

    def test_interrupt_ends_a_wait(self):
        """Closing does not wait for a command that is still in progress."""
        with simulated() as (dongle, _):
            threading.Timer(0.05, dongle.interrupt).start()
            with self.assertRaises(CommandError):
                dongle.recv(rflib.APP_NIC, rflib.NIC_RECV, 5000)

    def test_messages_split_and_joined_by_usb(self):
        """Messages are rebuilt from any packet boundaries, after any garbage."""
        first = struct.pack("<cBBH", b"@", 0x42, 0x77, 3) + b"one"
        second = struct.pack("<cBBH", b"@", 0x42, 0x77, 3) + b"two"
        broken = struct.pack("<cBBH", b"@", 0x42, 0x77, 0xFFFF)
        handle = ScriptedHandle()
        dongle = Dongle(handle)
        try:
            handle.script = [b"junk" + broken + first[:4], first[4:] + second]
            replies = [dongle.recv(0x42, 0x77, 1000)[0] for _ in range(2)]
            self.assertEqual(replies, [b"one", b"two"])
        finally:
            dongle.close()

    def test_a_few_usb_errors_are_tolerated(self):
        """Isolated errors do not end the session, but a series does."""
        handle = ScriptedHandle()
        dongle = Dongle(handle)
        try:
            handle.script = [USBError("Overflow", errno=errno.EOVERFLOW)] * 3
            self.assertTrue(dongle.answers())
            handle.script = [USBError("Overflow", errno=errno.EOVERFLOW)] * 20
            wait_until(lambda: dongle.lost)
        finally:
            dongle.close()

    def test_write_errors(self):
        """A full endpoint times out, and other errors keep their text."""
        with simulated() as (dongle, handle):
            for error, expected in (
                (USBTimeoutError("t", errno=errno.ETIMEDOUT), DongleTimeout),
                (USBError("Pipe error", errno=errno.EPIPE), CommandError),
            ):
                with (
                    patch.object(handle, "bulkWrite", side_effect=error),
                    self.assertRaises(expected),
                ):
                    dongle.getPartNum()
            with self.assertRaises(CommandError):
                dongle.send(0x42, 0x02, bytes(600))

    def test_debug_messages_are_kept(self):
        """Firmware messages end up in the log with their number formats."""
        with simulated() as (dongle, handle):
            handle._debug("hello")
            handle._reply(rflib.APP_DEBUG, rflib.DEBUG_CMD_HEX16, b"\x34\x12")
            wait_until(lambda: len(dongle.log) == 2)
            self.assertEqual([text for _, text in dongle.log], ["hello", "0x1234"])

    def test_timeouts_from_any_backend(self):
        """OpenUSB and libusb0 report a timeout only through errno."""
        with simulated() as (dongle, handle):
            error = usb.USBError("timed out", errno=errno.ETIMEDOUT)
            with (
                patch.object(handle, "bulkWrite", side_effect=error),
                self.assertRaises(DongleTimeout),
            ):
                dongle.getPartNum()


class CorrectionTests(unittest.TestCase):
    """rflib defects that ctrfcat works around; see docs/DECISIONS.md."""

    def test_frequency_does_not_drift(self):
        """Setting a frequency that was read back changes nothing."""
        with simulated() as (dongle, _):
            for freq in (315e6, 433.92e6, 868.3e6, 902e6, 915e6):
                dongle.setFreq(freq)
                first = dongle.getFreq()[0]
                self.assertLessEqual(abs(first - freq), 24e6 / 2**17)
                for _ in range(3):
                    dongle.setFreq(dongle.getFreq()[0])
                self.assertEqual(dongle.getFreq()[0], first)

    def test_wide_filters_use_the_wide_front_end(self):
        """The front end follows the filter width in both directions."""
        with simulated() as (dongle, _):
            for width, expected in (
                (500e3, (0xB6, 0x88, 0x31)),
                (200e3, (0xB6, 0x81, 0x35)),
                (60e3, (0x56, 0x81, 0x35)),
            ):
                dongle.setMdmChanBW(width)
                radio = dongle.snapshot()
                actual = radio["FREND1"], radio["TEST2"], radio["TEST1"]
                self.assertEqual(actual, expected, width)

    def test_dc_filter_on_means_on(self):
        """The disable bit is clear while the filter is enabled."""
        with simulated() as (dongle, _):
            dongle.setEnableMdmDCFilter(True)
            self.assertEqual(dongle.snapshot()["MDMCFG2"] & 0x80, 0)
            self.assertEqual(dongle.getEnableMdmDCFilter(), 1)
            dongle.setEnableMdmDCFilter(False)
            self.assertEqual(dongle.snapshot()["MDMCFG2"] & 0x80, 0x80)

    def test_frequency_offset_in_hertz(self):
        """Negative offsets work, and adjusting adds the measured error."""
        with simulated() as (dongle, handle):
            dongle.setFsOffset(-10e3)
            self.assertAlmostEqual(dongle.snapshot().fsoffset, -10e3, delta=800)
            dongle.adjustFreqOffset(error=-2930)
            self.assertAlmostEqual(dongle.snapshot().fsoffset, -12.9e3, delta=800)

    def test_the_offset_is_measured_during_a_packet(self):
        """What the receiver estimates before and after it is noise."""
        with simulated() as (dongle, handle):
            # Slow, so that a computer that stands still for a moment misses nothing.
            dongle.setMdmDRate(1200)
            signal = transmitted(dongle.snapshot(), bytes(60))
            meter = OffsetMeter(dongle)
            handle.inject(b"noise")
            self.assertIsNone(meter.measure(dongle, 0.1))
            for error in (12e3, -8e3):
                off = replace(signal, freq=signal.freq + error)
                threading.Timer(0.05, handle.air, (off,)).start()
                self.assertAlmostEqual(meter.measure(dongle, 5), error, delta=800)
                # The simulator delivers a packet while its signal is still there.
                wait_until(lambda: not handle._on_air)
            self.assertEqual(dongle.waiting, 3)

    def test_deviation_and_filter_calculation(self):
        """Calculated values follow TI's recommendations at every rate."""
        with simulated() as (dongle, _):
            for rate, low, high in (
                (1200, 5e3, 5.3e3),
                (2500, 5e3, 5.5e3),
                (38400, 19e3, 21e3),
                (40000, 19e3, 22e3),
                (250e3, 125e3, 130e3),
            ):
                dongle.setMdmDRate(rate)
                dongle.calculateMdmDeviatn()
                self.assertTrue(low <= dongle.getMdmDeviatn() <= high, rate)
                dongle.calculatePktChanBW()
                radio = dongle.snapshot()
                self.assertGreaterEqual(radio.chanbw, radio.signal_bandwidth)

    def test_lowball_restores_everything(self):
        """Repeated lowball calls keep the original configuration."""
        with simulated() as (dongle, _):
            dongle.makePktVLEN(40)
            before = dongle.snapshot().configuration
            dongle.lowball(1)
            dongle.lowball(0, length=120)
            self.assertNotEqual(dongle.snapshot().configuration, before)
            dongle.lowballRestore()
            self.assertEqual(dongle.snapshot().configuration.hex(), before.hex())
            with self.assertRaises(CommandError):
                dongle.lowballRestore()

    def test_blocks_over_255_bytes(self):
        """Large blocks use the firmware's special mode and leave it again."""
        with simulated() as (dongle, handle):
            dongle.makePktFLEN(400)
            self.assertEqual((handle.blocksize, dongle.snapshot().length), (400, 400))
            dongle.makePktFLEN(60)
            self.assertEqual((handle.blocksize, dongle.snapshot().length), (0, 60))
            self.assertEqual(dongle.getMARCSTATE()[1], rflib.MARC_STATE_RX)

    def test_changing_a_setting_restarts_reception(self):
        """A packet that is cut off does not end up in front of the next one."""
        with simulated() as (dongle, handle):
            modes = []
            command = handle._command

            def spy(app, cmd, data):
                """Note modes that are set."""
                if (app, cmd) == (rflib.APP_SYSTEM, rflib.SYS_CMD_RFMODE):
                    modes.append(data[0])
                command(app, cmd, data)

            handle._command = spy
            both = [rflib.RFST_SIDLE, rflib.RFST_SRX]
            dongle.setRFRegister(rflib.MCSM1, 0x0C)
            self.assertEqual(modes, both)
            self.assertEqual(handle.memory[rflib.MCSM1], 0x0C)
            modes.clear()
            dongle.transmit(b"one")
            self.assertEqual(modes, [])
            handle.memory[rflib.PKTSTATUS] |= 0x08
            dongle.transmit(b"two")
            self.assertEqual(modes, both)
            modes.clear()
            dongle.setModeIDLE()
            dongle.setRFRegister(rflib.MCSM1, 0x0C)
            self.assertNotIn(rflib.RFST_SRX, modes)

    def test_hop_timing(self):
        """The time per channel is as close as the timer allows."""
        with simulated() as (dongle, _):
            for period, tolerance in ((10, 0.2), (50, 0.05), (150, 0.02), (400, 0.02)):
                dongle.setMACperiod(period)
                actual = dongle.hop_period()
                self.assertAlmostEqual(actual / period, 1, delta=tolerance)

    def test_a_round_is_as_long_as_the_hop_list(self):
        """The firmware's round of 83 hops is changed in its memory."""
        with simulated() as (dongle, handle):
            for channels in ([5, 9, 12], list(range(100)), [7]):
                self.assertEqual(dongle.load_channels(channels), len(channels))
                self.assertEqual(handle.mac[3:6], [len(channels)] * 2 + [0])
                self.assertEqual(list(dongle.getChannels()[0]), channels)

    def test_short_hop_lists_fill_the_table(self):
        """Without the round's address, no old channel remains behind a short list."""
        with simulated() as (dongle, handle):
            with patch.object(dongle, "_hop_memory", return_value=None):
                self.assertEqual(dongle.load_channels([5, 9, 12]), 83)
            self.assertEqual(set(handle.channels[:83]), {5, 9, 12})

    def test_memory_is_only_changed_in_a_certain_place(self):
        """Two places that could be the hopping state are as bad as none."""
        with simulated() as (dongle, handle):
            state = dongle.send(rflib.APP_NIC, rflib.FHSS_GET_MAC_DATA, b"")[0]
            self.assertEqual(dongle._hop_memory(), 0xFC21)
            handle.memory[0xF100 : 0xF100 + len(state)] = state
            self.assertIsNone(dongle._hop_memory())


class TransmitTests(unittest.TestCase):
    """What reaches the air, and what is reported when nothing does."""

    def test_packets_after_a_long_frame(self):
        """They would consist of what is in memory behind them (F30)."""
        with simulated() as (dongle, handle):
            dongle.setMdmSyncMode(0)
            dongle.setEnablePktCRC(False)
            dongle.makePktFLEN(4)

            def arrives() -> bool:
                """Return whether a packet is sent as it is."""
                dongle.transmit(b"test")
                return from_bits(handle.sent[-1].bits) == b"test"

            with patch.object(dongle, "_reset_buffers"):
                dongle.transmit(bytes(300))
                self.assertFalse(arrives())
            # As at the start, after another program.
            dongle._reset_buffers()
            self.assertTrue(arrives())
            for size in (256, 300, 480, 481, 721):
                dongle.transmit(bytes(size))
                self.assertTrue(arrives(), size)
            self.assertEqual(dongle._sender, 0xFC7C)

    def test_unclear_variables_are_left_alone(self):
        """Two places that could be the firmware's variables are as bad as none."""
        with simulated() as (dongle, handle):
            dongle._reset_buffers()
            self.assertIsNone(dongle._sender)
            with patch.object(dongle, "_reset_buffers"):
                dongle.transmit(bytes(300))
            found = handle.memory[0xFC7C:0xFC8B]
            self.assertEqual(found[0], 1)
            handle.memory[0xF100:0xF10F] = found
            dongle._reset_buffers()
            self.assertIsNone(dongle._sender)
            self.assertEqual(handle.memory[0xFC7C], 1)

    def test_short_and_long_frames(self):
        """Frames of any size are sent whole, without changing packet settings."""
        with simulated() as (dongle, handle):
            dongle.setMdmSyncMode(0)
            dongle.setEnablePktCRC(False)
            for size in (1, 255, 256, 1000):
                dongle.makePktFLEN(33)
                before = dongle.snapshot().configuration
                data = bytes(index % 251 for index in range(size))
                dongle.transmit(data)
                self.assertEqual(len(handle.sent[-1].bits), size * 8)
                self.assertEqual(dongle.snapshot().configuration, before)

    def test_pieces_of_a_long_frame_are_corrected(self):
        """The firmware copies something else now and then (F32)."""
        frame = bytes(index % 251 for index in range(1000))
        with simulated() as (dongle, handle):
            dongle.setMdmSyncMode(0)
            dongle.setEnablePktCRC(False)
            handle.slips = 1
            with patch.object(dongle, "_correct_piece"):
                dongle.transmit(frame)
            sent = from_bits(handle.sent[-1].bits)
            self.assertEqual(sent[:480], frame[:480])
            self.assertNotEqual(sent, frame)
            dongle.transmit(frame)
            self.assertEqual(from_bits(handle.sent[-1].bits), frame)

    def test_a_piece_is_corrected_too_late(self):
        """The frame ends with an error, because wrong data may have been sent."""
        with simulated() as (dongle, handle):
            before = dongle.snapshot().configuration
            handle.slips = 1
            poke = dongle.poke

            def late(address, data):
                """Write when the other buffer has been sent already."""
                result = poke(address, data)
                if len(data) > 100:
                    dongle.free_queue()
                return result

            with (
                patch.object(dongle, "poke", late),
                self.assertRaisesRegex(CommandError, "too late"),
            ):
                dongle.transmit(bytes(1000))
            self.assertEqual(handle.sent, [])
            self.assertEqual(dongle.snapshot().configuration, before)
            dongle.transmit(bytes(1000))
            self.assertEqual(len(handle.sent), 1)

    def test_long_frame_can_be_stopped(self):
        """Stopping ends a long frame and leaves the radio usable."""
        with simulated() as (dongle, handle):
            dongle.setMdmSyncMode(0)
            before = dongle.snapshot().configuration
            dongle.stop_sending.set()
            with self.assertRaises(CommandError) as caught:
                dongle.transmit(bytes(5000))
            self.assertIn("stopped before", str(caught.exception))
            self.assertEqual(handle.sent, [])
            self.assertEqual(dongle.snapshot().configuration, before)
            dongle.stop_sending.clear()
            dongle.transmit(bytes(5000))
            self.assertEqual(len(handle.sent[0].bits), 5000 * 8)

    def _slow(self, dongle):
        """Set a rate at which 250 bytes take two seconds."""
        dongle.setMdmDRate(1000)
        dongle.makePktFLEN(250)
        dongle.snapshot()

    def _during_a_packet(self, handle, action):
        """Call action from another thread as soon as a packet is on the air."""

        def act():
            """Wait for the packet."""
            wait_until(lambda: handle.transmitting)
            action()

        threading.Thread(target=act).start()

    def test_a_packet_on_the_air_is_left_alone(self):
        """Nothing can end it, and a command would crash the firmware."""
        with simulated() as (dongle, handle):
            self._slow(dongle)
            left = []
            self._during_a_packet(handle, lambda: left.append(dongle.abort()))
            dongle.transmit(bytes(250))
            self.assertTrue(1 < left[0] < 3, left)
            self.assertEqual((len(handle.sent), handle.hung), (1, False))
            self.assertEqual(dongle.abort(), 0)
            with self.assertRaisesRegex(TransmissionStopped, "before it began"):
                dongle.transmit(bytes(250))

    def test_commands_wait_for_a_packet_that_nobody_waits_for(self):
        """A raw command may time out while its packet is still on the air."""
        with simulated() as (dongle, handle):
            self._slow(dongle)
            frame = b"\x64\0\0\0\0\0" + bytes(100)
            with self.assertRaises(DongleTimeout):
                dongle.send(rflib.APP_NIC, rflib.NIC_XMIT, frame, 50)
            self.assertTrue(handle.transmitting)
            self.assertEqual(dongle.getPartNum(), 0x11)
            self.assertEqual((len(handle.sent), handle.hung), (1, False))
            self.assertEqual(dongle.patience, 0)

    def test_a_long_frame_is_cut_short(self):
        """Between its pieces the firmware accepts commands."""
        with simulated() as (dongle, handle):
            dongle.setMdmDRate(4800)
            dongle.makePktFLEN(250)
            before = dongle.snapshot().configuration
            threading.Timer(0.2, dongle.abort).start()
            started = time.monotonic()
            with self.assertRaisesRegex(TransmissionStopped, "before it was complete"):
                dongle.transmit(bytes(5000))
            self.assertLess(time.monotonic() - started, 4)
            self.assertEqual((handle.sent, handle.hung), ([], False))
            self.assertEqual(dongle.getMARCSTATE()[1], rflib.MARC_STATE_RX)
            self.assertEqual(dongle.snapshot().configuration, before)

    def _delay_commands(self, handle, seconds):
        """Return a patch that delivers commands late."""
        write = handle.bulkWrite

        def late(*args):
            """Deliver a command after a moment."""
            time.sleep(seconds)
            return write(*args)

        return patch.object(handle, "bulkWrite", late)

    def test_stopping_while_a_packet_starts(self):
        """The request may come just before the packet reaches the firmware."""
        with simulated() as (dongle, handle):
            self._slow(dongle)
            with self._delay_commands(handle, 0.05):
                threading.Timer(0.02, dongle.abort).start()
                with suppress(TransmissionStopped):
                    dongle.transmit(bytes(250))
            self.assertFalse(handle.hung)

    def test_closing_during_a_packet_is_safe(self):
        """Closing waits for its end, so the firmware keeps answering."""
        for early in (False, True):
            with self.subTest(early=early):
                handle = SimulatedDongle([])
                dongle = Dongle(handle)
                self._slow(dongle)
                with self._delay_commands(handle, 0.05 if early else 0):
                    if early:
                        threading.Timer(0.02, dongle.interrupt).start()
                    else:
                        self._during_a_packet(handle, dongle.interrupt)
                    # Which of them depends on who notices first.
                    with self.assertRaises((DongleLost, TransmissionStopped)):
                        dongle.transmit(bytes(250))
                    dongle.close()
                self.assertFalse(handle.hung or handle.transmitting)
                self.assertEqual(handle.mode, rflib.RFST_SIDLE)

    def test_continuous_mode_after_a_packet(self):
        """The firmware takes a finished packet for transmit mode (F29)."""
        with simulated() as (dongle, handle):
            dongle.makePktFLEN(4)
            state = rflib.MARCSTATE
            dongle.transmit(b"test")
            rflib.RfCat.setRfMode(dongle, rflib.RFST_STX)
            self.assertEqual(handle.memory[state], rflib.MARC_STATE_RX)
            for _ in range(2):
                dongle.setModeRX()
                dongle.transmit(b"test")
                dongle.setModeTX()
                self.assertEqual(handle.memory[state], rflib.MARC_STATE_TX)

    def test_continuous_mode_is_guarded(self):
        """Neither a busy channel nor a packet can hang the firmware in TX mode."""
        with simulated() as (dongle, handle):
            dongle.setEnableCCA()
            with self.assertRaisesRegex(CommandError, "cca 0"):
                dongle.setModeTX()
            dongle.setEnableCCA(0)
            dongle.setModeTX()
            with self.assertRaisesRegex(CommandError, "continuously"):
                dongle.transmit(b"test")
            self.assertFalse(handle.hung)

    def test_busy_channel_is_an_error(self):
        """The firmware claims success although nothing was transmitted."""
        with simulated() as (dongle, handle):
            dongle.setEnableCCA()
            dongle.snapshot()
            with patch.object(handle, "_transmit") as blocked:
                blocked.side_effect = lambda _data: handle.codes.__setitem__(1, 0x13)
                with self.assertRaises(CommandError) as caught:
                    dongle.transmit(b"test")
            self.assertIn("channel was busy", str(caught.exception))

    def test_hopping_mode_is_explained(self):
        """Normal transmission during hopping points to the hop commands."""
        with simulated() as (dongle, _):
            dongle.setFHSSstate(rflib.FHSS_STATE_SYNCHED)
            with (
                patch("ctrfcat.settings.RadioSettings.airtime", return_value=-1.2),
                self.assertRaises(CommandError) as caught,
            ):
                dongle.transmit(b"test")
            self.assertIn("hop xmit", str(caught.exception))


class HoppingTests(unittest.TestCase):
    """Hopping commands do what they say, unlike the firmware's."""

    def test_next_channel_follows_the_list(self):
        """Stepping tunes to the reported channel and starts over at the end."""
        with simulated() as (dongle, handle):
            dongle.load_channels([20, 7, 33])
            seen = []
            for _ in range(84):
                channel = dongle.nextChannel()[0][0]
                self.assertEqual(handle.memory[rflib.CHANNR], channel)
                seen.append(channel)
            self.assertEqual(seen[:4], [7, 33, 20, 7])
            self.assertEqual(seen[-1], 20)

    def test_hopping_begins_on_a_hop_channel(self):
        """The first dwell and the first beacon do not go to another channel."""
        with simulated() as (dongle, handle):
            for start in (
                dongle.startHopping,
                lambda: dongle.setFHSSstate(rflib.FHSS_STATE_SYNCINGMASTER),
            ):
                dongle.load_channels([20, 7, 33])
                dongle.setChannel(0)
                start()
                self.assertEqual(handle.memory[rflib.CHANNR], 20)
                self.assertTrue(dongle.check_hopping())
                dongle.stopHopping()

    def test_hopping_ends_with_the_session(self):
        """A master does not go on sending beacons when nobody watches it."""
        with simulated() as (dongle, handle):
            dongle.setFHSSstate(rflib.FHSS_STATE_SYNC_MASTER)
            self.assertTrue(dongle.check_hopping())
            dongle.close()
            self.assertEqual(handle.mac[0], rflib.FHSS_STATE_NONHOPPING)
            self.assertFalse(handle.memory[rflib.X_T2CTL] & 0x10)

    def test_old_packets_do_not_disturb_hopping(self):
        """What a long frame or an earlier session left is neither sent nor in the way."""
        with simulated() as (dongle, handle):
            dongle.makePktFLEN(4)
            for size in (241, 600, 480, 720):
                dongle.RFxmitLong(bytes(size))
                handle.sent.clear()
                dongle.setFHSSstate(rflib.FHSS_STATE_SYNCHED)
                self.assertEqual(handle.sent, [])
                for payload in (b"one!", b"two!", b"end!"):
                    dongle.FHSSxmit(payload)
                    self.assertEqual(from_bits(handle.sent[-1].bits)[-4:], payload)
                dongle.setFHSSstate(rflib.FHSS_STATE_NONHOPPING)
            for _ in range(2):
                rflib.RfCat.FHSSxmit(dongle, b"old!")
            dongle.setFHSSstate(rflib.FHSS_STATE_SYNCHED)
            self.assertEqual(len(handle.sent), 3)

    def test_packets_while_hopping(self):
        """Only packets that the firmware sends intact are accepted."""
        with simulated() as (dongle, handle):
            dongle.setMdmSyncMode(0)
            dongle.makePktFLEN(4)
            with self.assertRaisesRegex(CommandError, "SYNCHED"):
                dongle.FHSSxmit(b"\x01\x02\x03\x04")
            dongle.setFHSSstate(rflib.FHSS_STATE_SYNCHED)
            self.assertTrue(dongle.check_hopping())
            dongle.FHSSxmit(b"\x01\x02\x03\x04")
            self.assertEqual(from_bits(handle.sent[-1].bits).hex(), "01020304")
            with self.assertRaisesRegex(CommandError, "at most 240"):
                dongle.FHSSxmit(bytes(241))
            dongle.makePktVLEN(20)
            dongle.snapshot()
            with self.assertRaisesRegex(CommandError, "variable-length"):
                dongle.FHSSxmit(b"\x01\x02")

    def test_full_queue_is_reported(self):
        """The firmware's answer is the same for a queued and a dropped packet."""
        with simulated() as (dongle, handle):
            dongle.setFHSSstate(rflib.FHSS_STATE_SYNCHED)
            with (
                patch.object(handle, "_run_timer"),
                patch("ctrfcat.hopping.SENDING_MARGIN", -1),
            ):
                for data in (b"one", b"two"):
                    with self.assertRaisesRegex(CommandError, "still waits"):
                        dongle.FHSSxmit(data)
                with self.assertRaisesRegex(CommandError, "already waiting"):
                    dongle.FHSSxmit(b"three")

    def test_a_lost_answer_does_not_matter(self):
        """The packet's own message is enough, and so is an empty queue."""
        with simulated() as (dongle, handle):
            dongle.makePktFLEN(4)
            dongle.setFHSSstate(rflib.FHSS_STATE_SYNCHED)
            reply = handle._reply

            def lose(app, cmd, payload):
                """Send all messages except one to the host."""
                if lost not in (cmd, payload):
                    reply(app, cmd, payload)

            for lost in (rflib.FHSS_XMIT, b"FHSSxmit done"):
                with (
                    patch.object(handle, "_reply", lose),
                    patch("ctrfcat.hopping.SENDING_MARGIN", 0),
                ):
                    dongle.FHSSxmit(b"test")
                self.assertEqual(from_bits(handle.sent[-1].bits)[-4:], b"test")
            self.assertEqual(len(handle.sent), 2)

    def test_a_full_queue_from_before(self):
        """A long frame's rest is removed, and another program's is reported."""
        with simulated() as (dongle, handle):
            dongle.transmit(bytes(300))
            for place in (0xF800, 0xF800 + 241):
                handle.memory[place] = 240
            handle.sent.clear()
            dongle.setFHSSstate(rflib.FHSS_STATE_SYNCHED)
            self.assertEqual(handle.sent, [])
        with simulated() as (dongle, handle):
            for place in (0xF800, 0xF800 + 241):
                handle.memory[place] = 240
            with self.assertRaisesRegex(CommandError, "dongle reset"):
                dongle.setFHSSstate(rflib.FHSS_STATE_SYNCHED)
            self.assertEqual(handle.sent, [])

    def test_synchronizing_waits_on_a_hop_channel(self):
        """The radio listens where hopping will continue."""
        with simulated() as (dongle, handle):
            dongle.load_channels([20, 7, 33])
            dongle.mac_SyncCell()
            self.assertEqual(handle.memory[rflib.CHANNR], 20)
            self.assertEqual(handle.mac[0], rflib.FHSS_STATE_SYNCHING)
            # The timer stopped in the cycle of a master's beacon.
            self.assertEqual(handle.mac[2], 1)
            self.assertFalse(dongle.check_hopping())
            with self.assertRaises(CommandError):
                dongle.mac_SyncCell(7)

    def test_a_dongle_that_joined_can_send(self):
        """The firmware starts its timer without being asked, and too late."""
        with simulated() as (dongle, handle):
            dongle.setMdmDRate(38400)
            dongle.makePktFLEN(4)
            for period, steps in ((300, 1), (1200, 1), (210, 2)):
                dongle.setMACperiod(period)
                dongle.mac_SyncCell()
                with self.assertRaisesRegex(CommandError, "SYNCHED"):
                    dongle.FHSSxmit(b"wait")
                handle.sent.clear()
                handle.inject(b"beacon")
                moved = []

                def poke(address, data, moved=moved):
                    """Note the change, and let the timer reach its next cycle."""
                    self.assertEqual(address, rflib.X_T2CT)
                    moved.append(handle.memory[address] - data[0])

                with patch.object(dongle, "poke", side_effect=poke):
                    dongle.FHSSxmit(b"sent")
                self.assertEqual(from_bits(handle.sent[0].bits)[-4:], b"sent")
                self.assertEqual(len(moved), steps)
                # The delays are the firmware's wait and the start of the beacon.
                tick = dongle.hop_period() / 6 / 256
                late = 33 + dongle.snapshot().airtime(0) * 1000
                self.assertAlmostEqual((sum(moved) + 6) * tick, late, delta=tick)
                # Once is enough.
                with patch.object(dongle, "poke") as poke:
                    dongle.FHSSxmit(b"next")
                poke.assert_not_called()


class SimulatorTests(unittest.TestCase):
    """The practice devices respond to correct settings and only to those."""

    @staticmethod
    def _tune_sensor(dongle):
        """Apply the sensor's documented settings."""
        dongle.setFreq(915e6)
        dongle.setMdmModulation(Modulation("GFSK").value)
        dongle.setMdmDRate(38400)
        dongle.setMdmSyncWord(0xD391)
        dongle.setMdmSyncMode(SyncMode("16_of_16").value)
        dongle.makePktVLEN(60)
        dongle.setEnablePktCRC(True)

    def test_sensor_reports_and_answers(self):
        """Correct settings receive reports, and a request is answered."""
        with simulated([Sensor()]) as (dongle, _):
            self._tune_sensor(dongle)
            report = dongle.recv(rflib.APP_NIC, rflib.NIC_RECV, 4000)[0]
            self.assertEqual(report[:3].hex(), "210710")
            dongle.snapshot()
            dongle.transmit(bytes.fromhex("a5210701"))
            answer = dongle.recv(rflib.APP_NIC, rflib.NIC_RECV, 1000)[0]
            self.assertIn(b"CT-SIM-0042", answer)

    def test_wrong_settings_receive_nothing(self):
        """Another sync word, rate, or frequency finds no packets."""
        for change in (
            lambda dongle: dongle.setMdmSyncWord(0x1234),
            lambda dongle: dongle.setMdmDRate(9600),
            lambda dongle: dongle.setFreq(916e6),
        ):
            sensor = Sensor()
            sensor.period = 0.05
            with simulated([sensor]) as (dongle, _):
                self._tune_sensor(dongle)
                change(dongle)
                with self.assertRaises(DongleTimeout):
                    dongle.recv(rflib.APP_NIC, rflib.NIC_RECV, 500)

    def test_starting_ends_large_block_mode(self):
        """Another program may have left it on, and nothing shows that."""
        with simulated() as (dongle, handle):
            handle.blocksize = 300
            dongle.close()
            again = Dongle(handle)
            self.assertEqual((handle.blocksize, again.getMARCSTATE()[1]), (0, 13))
            again.close()

    def test_the_preamble_check_replaces_the_sync_word(self):
        """Only what begins with a preamble arrives, and noise does not."""
        with simulated() as (dongle, handle):
            dongle.makePktFLEN(20)
            sent = transmitted(dongle.snapshot(), bytes(20))
            dongle.setMdmSyncMode(0)
            dongle.setPktPQT(2)
            handle.air(replace(sent, bits=sent.bits.lstrip("10")))
            with self.assertRaises(DongleTimeout):
                dongle.recv(rflib.APP_NIC, rflib.NIC_RECV, 100)
            handle.air(sent)
            packet = dongle.recv(rflib.APP_NIC, rflib.NIC_RECV, 2000)[0]
            self.assertIn(b"\x0c\x4e", packet)

    def test_gate_opens_after_a_replay(self):
        """A captured button press, sent again, opens the gate."""
        gate = Gate()
        gate.period = 60
        with simulated([gate]) as (dongle, _):
            dongle.setFreq(433.92e6)
            dongle.setMdmModulation(Modulation("ASK_OOK").value)
            dongle.setMdmDRate(2400)
            dongle.setMdmSyncMode(SyncMode("CARRIER").value)
            dongle.setEnablePktCRC(False)
            dongle.setPktPQT(0)
            dongle.makePktFLEN(90)
            capture = dongle.recv(rflib.APP_NIC, rflib.NIC_RECV, 2000)[0]
            dongle.setMdmSyncMode(0)
            dongle.snapshot()
            dongle.transmit(capture)
            wait_until(lambda: dongle.log)
            self.assertIn("simulated gate: opened", [text for _, text in dongle.log])


if __name__ == "__main__":
    unittest.main()
