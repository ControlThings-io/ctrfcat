"""Demonstrate the rflib defects that ctrfcat works around.

Every test runs rflib as installed, without ctrfcat's corrections, and passes while
the defect exists. If one fails after an update of rfcat, that defect is fixed and
its workaround may be obsolete. docs/RFCAT_ISSUES.md explains each number.

Firmware defects are missing here: the simulator only repeats what its author read
in the firmware's source, so it cannot prove them.
"""

import os
import struct
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import rflib
from rflib import bits, chipcon_usb
from usb.core import USBError

from ctrfcat.settings import RadioSettings
from ctrfcat.simulator import SimulatedDongle

USB = "rflib.chipcon_usb"


def usb_device(handle, devnum=1):
    """Return what rflib's device search finds for a simulated dongle."""
    endpoints = [
        SimpleNamespace(address=address, maxPacketSize=64) for address in (0x85, 5)
    ]
    interface = SimpleNamespace(endpoints=endpoints)
    handle.getDescriptor = lambda *_: bytes(50)
    return SimpleNamespace(
        devnum=devnum,
        open=lambda: handle,
        configurations=[SimpleNamespace(interfaces=[[interface]])],
    )


@contextmanager
def stock(handle=None):
    """Yield an unmodified RfCat and its simulator; its printed text is dropped."""
    handle = handle or SimulatedDongle([])
    with (
        redirect_stdout(StringIO()) as output,
        redirect_stderr(StringIO()),
        patch(f"{USB}.getRfCatDevices", return_value=[usb_device(handle)]),
    ):
        radio = rflib.RfCat()
        radio.printed = output
        try:
            yield radio, handle
        finally:
            # rflib has no way to end its threads, so only park them (L03).
            radio._threadGo.clear()


class ConnectionIssues(unittest.TestCase):
    """Finding, opening, and talking to a dongle."""

    def _attempts(self, devices):
        """Return the errors rflib prints before the third retry."""
        output = StringIO()
        with (
            redirect_stdout(output),
            redirect_stderr(output),
            patch(f"{USB}.getRfCatDevices", side_effect=devices),
            patch(f"{USB}.time.sleep", side_effect=[None, None, KeyboardInterrupt]),
            self.assertRaises(KeyboardInterrupt),
        ):
            rflib.RfCat()
        return output.getvalue()

    def test_l01_missing_dongle_blocks_forever(self):
        """The constructor retries every second instead of raising."""
        self.assertEqual(self._attempts(lambda: []).count("No Dongle Found"), 3)

    def test_l02_claim_failure_is_ignored(self):
        """A dongle that another program uses is opened anyway."""
        handle = SimulatedDongle([])
        with patch.object(handle, "claimInterface", side_effect=USBError("busy")):
            with stock(handle) as (radio, _):
                self.assertEqual(radio.chipnum, 0x11)

    def test_l04_bootloader_ends_python(self):
        """Looking for dongles exits when one is in bootloader mode."""
        device = SimpleNamespace(idVendor=0x1D50, idProduct=0x604A)
        bus = SimpleNamespace(devices=[device])
        with (
            redirect_stdout(StringIO()),
            patch(f"{USB}.usb.busses", return_value=[bus]),
            self.assertRaises(SystemExit),
        ):
            chipcon_usb.getRfCatDevices()

    def test_l05_equal_addresses_on_two_buses(self):
        """Two dongles with the same USB address make sorting fail, forever."""
        devices = [usb_device(SimulatedDongle([])) for _ in range(2)]
        self.assertIn("not supported between", self._attempts(lambda: devices))

    def test_l06_known_chip_is_called_unrecognized(self):
        """A CC1111 is recognized and then overwritten with an error text."""
        with stock() as (radio, _):
            self.assertEqual(rflib.CHIPS[radio.chipnum], "CC1111")
            self.assertEqual(radio.chipstr, "unrecognized dongle: 17")

    def test_l07_crystal_is_detected_but_not_used(self):
        """A 26 MHz dongle is tuned 36 MHz too high unless told every time."""
        handle = SimulatedDongle([])
        answer = handle._system
        handle._system = lambda cmd, data: (
            b"\x01" if cmd == rflib.SYS_CMD_PARTNUM else answer(cmd, data)
        )
        with stock(handle) as (radio, _):
            self.assertEqual(radio.mhz, 26)
            radio.setFreq(433.92e6)
            actual = RadioSettings(radio.getRadioConfig(), 26).freq
            self.assertAlmostEqual(actual / 1e6, 470.08, places=2)

    def test_l08_late_reply_answers_the_next_command(self):
        """After one timeout every reply belongs to an earlier command."""
        with stock() as (radio, _):
            ping = (rflib.APP_SYSTEM, rflib.SYS_CMD_PING)
            with self.assertRaises(rflib.ChipconUsbTimeoutException):
                radio.send(*ping, b"first", wait=0)
            # On a busy computer, rflib's own pings at the start may be late as well.
            for data in (b"second", b"third"):
                self.assertNotEqual(radio.send(*ping, data)[0], data)

    def test_l09_failed_packet_is_sent_out_of_order(self):
        """After an error the rest of a message goes out before the lost part."""
        with stock() as (radio, handle):
            sent = []

            def write(_endpoint, data, _timeout):
                """Fail once, on the second packet."""
                if data[:1] == b"B" and not failed:
                    failed.append(True)
                    raise USBError("pipe")
                sent.append(data[:1])
                return len(data)

            failed = []
            with patch.object(handle, "bulkWrite", write):
                radio._sendEP5(b"A" * 64 + b"B" * 64 + b"C" * 64)
            self.assertEqual(sent, [b"A", b"C"])
            self.assertEqual(radio.xmit_queue[:1] or sent[-1:], [b"B" * 64])

    def test_l10_recvall_prints_a_traceback(self):
        """Asking for a command that never arrived fails inside rflib."""
        with stock() as (radio, _), patch("sys.excepthook") as report:
            radio.recv_mbox[rflib.APP_NIC] = {}
            self.assertIsNone(radio.recvAll(rflib.APP_NIC, rflib.NIC_RECV))
            self.assertIs(report.call_args.args[0], TypeError)

    def test_l12_debug_codes_are_mixed_up(self):
        """The error text comes from the position code, and clearing returns None."""
        with stock() as (radio, handle):
            handle.codes = [rflib.LC_MAIN_RFIF, rflib.LCE_RF_RXOVF]
            self.assertIn("last error: None", radio.reprDebugCodes())
            self.assertIsNone(radio.clearDebugCodes())

    def test_l13_part_number_failure_becomes_a_value(self):
        """Without an answer the part number is -1 instead of an error."""
        with stock() as (radio, _):
            timeout = rflib.ChipconUsbTimeoutException
            with patch.object(radio, "send", side_effect=timeout):
                self.assertEqual(radio.getPartNum(), -1)

    def test_l14_endpoint_zero_ping_reads_memory(self):
        """ep0Ping uses the request number of ep0Peek."""
        with stock() as (radio, handle):
            handle.memory[3:6] = b"RAM"
            radio.ep0Ping(3)
            self.assertIn("RAM", radio.printed.getvalue())


class SettingIssues(unittest.TestCase):
    """Radio, modem, and packet settings."""

    def test_l15_front_end_ignores_the_filter_width(self):
        """Wide filters keep the narrowband front end (fixed upstream)."""
        with stock() as (radio, handle):
            radio.setMdmChanBW(500e3)
            values = [handle.memory[at] for at in (rflib.FREND1, rflib.TEST2)]
            self.assertEqual(values, [0x56, 0x81])

    def test_l16_relative_threshold_is_always_zero(self):
        """setEnableCCA masks relthresh after shifting it (fixed upstream)."""
        with stock() as (radio, handle):
            radio.setEnableCCA(relthresh=3)
            self.assertEqual(handle.memory[rflib.AGCCTRL1] >> 4 & 3, 0)

    def test_l17_dc_filter_is_inverted(self):
        """Enabling the filter sets the bit that turns it off."""
        with stock() as (radio, handle):
            radio.setEnableMdmDCFilter(True)
            self.assertEqual(handle.memory[rflib.MDMCFG2] & 0x80, 0x80)

    def test_l18_frequency_offset_is_a_raw_byte(self):
        """setFsOffset accepts neither hertz nor negative values."""
        with stock() as (radio, _):
            for offset in (5000, -5):
                with self.assertRaises((ValueError, OverflowError)):
                    radio.setFsOffset(offset)

    def test_l19_adjusting_forgets_the_current_offset(self):
        """The measured error replaces an offset instead of adding to it."""
        with stock() as (radio, handle):
            radio.setFsOffset(10)
            handle.memory[rflib.FREQEST] = 2
            with patch.object(handle, "_measure"):
                radio.adjustFreqOffset()
            self.assertEqual(radio.getFsOffset(), 2)

    def test_l20_frequency_is_rounded_down(self):
        """The error reaches a whole step instead of half of one."""
        step = 24e6 / 2**16
        with stock() as (radio, _):
            radio.setFreq(433e6 - 1)
            error = 433e6 - 1 - radio.getFreq()[0]
            self.assertGreater(error, step / 2)

    def test_l21_calculated_deviation_collapses(self):
        """Above 2.4 kBd the result starts near zero again, which can even fail."""
        with stock() as (radio, _):
            radio.setMdmDRate(2500)
            with self.assertRaises(ValueError):
                radio.calculateMdmDeviatn()
            radio.setMdmDRate(6000)
            radio.calculateMdmDeviatn()
            self.assertLess(radio.getMdmDeviatn(), 2100)

    def test_l22_calculated_filter_ignores_deviation(self):
        """A 150 kHz deviation gets the same filter as 5 kHz."""
        with stock() as (radio, _):
            widths = set()
            radio.setFreq(433e6)
            radio.setMdmDRate(4800)
            for deviation in (5e3, 150e3):
                radio.setMdmDeviatn(deviation)
                radio.calculatePktChanBW()
                widths.add(radio.getMdmChanBW())
            self.assertEqual(len(widths), 1)
            self.assertLess(widths.pop(), 300e3)

    def test_l23_packet_format_is_misread(self):
        """The report shifts by five bits, but the field starts at bit four."""
        with stock() as (radio, handle):
            handle.memory[rflib.PKTCTRL0] = 0x20
            shown = radio.reprPacketConfig().split("Packet Format:")[1].split("\n")[0]
            self.assertEqual(shown.strip(), rflib.PKT_FORMATS[1])

    def test_l24_lowball_level_two_has_no_carrier_sense(self):
        """The level's documentation promises SYNCM_CARRIER_15_of_16."""
        with stock() as (radio, _):
            radio.lowball(2)
            self.assertEqual(radio.getMdmSyncMode(), rflib.SYNCM_15_of_16)

    def test_l25_second_lowball_restore_does_nothing(self):
        """It neither restores nor complains."""
        with stock() as (radio, _):
            radio.lowball()
            radio.lowballRestore()
            radio.setFreq(868e6)
            radio.lowballRestore()
            self.assertAlmostEqual(radio.getFreq()[0] / 1e6, 868, places=2)

    def test_l26_idle_radio_starts_receiving(self):
        """Changing a register ends idle mode, contrary to the documentation."""
        with stock() as (radio, _):
            radio.strobeModeIDLE()
            radio.setChannel(1)
            self.assertEqual(radio.getMARCSTATE()[1], rflib.MARC_STATE_RX)


class TrafficIssues(unittest.TestCase):
    """Transmission, spectrum, hopping, and captures."""

    def test_l27_transmit_errors_are_return_values(self):
        """Nothing is sent, and only the return value says so."""
        with stock() as (radio, handle):
            result = radio.RFxmit(bytes(300), repeat=1)
            self.assertEqual(result, rflib.PY_TX_BLOCKSIZE_INCOMPAT)
            self.assertEqual(handle.sent, [])

    def test_l28_slow_packets_exceed_the_time_limit(self):
        """255 bytes at 100 Bd need 20 seconds and get 10."""
        with stock() as (radio, _), patch.object(radio, "send") as send:
            radio.RFxmit(bytes(255))
            self.assertLess(send.call_args.kwargs["wait"], 255 * 8 / 100 * 1000)

    def test_l30_long_test_frame_lacks_a_byte(self):
        """RFtestLong omits the block count the firmware expects."""
        with (
            stock() as (radio, _),
            patch.object(radio, "send", return_value=(b"\0", 0)) as send,
        ):
            radio.RFtestLong(b"Z" * 300)
            data = send.call_args.args[2]
            self.assertEqual(data[:3], struct.pack("<H", 300) + b"Z")

    def test_l31_spectrum_does_not_restore_the_frequency(self):
        """The saved configuration is the object that is then modified."""
        with stock() as (radio, _):
            radio.setFreq(433.92e6)
            radio._doSpecAn(915e6, 100e3, 20)
            radio._stopSpecAn()
            self.assertAlmostEqual(radio.getFreq()[0] / 1e6, 914, places=2)

    def test_l33_spectrum_excludes_the_2_4_ghz_dongles(self):
        """No chip may exceed 936 MHz, and the message about it fails as well."""
        with stock() as (radio, _), self.assertRaisesRegex(TypeError, "arguments"):
            radio._doSpecAn(2.44e9, 250e3, 100)

    def test_l34_hop_periods_become_a_second(self):
        """The timer value becomes zero, which the chip reads as 256.

        Upstream fixed this for periods from about two milliseconds.
        """
        for period in (1, 150, 1500):
            with stock() as (radio, handle):
                radio.setMACperiod(period)
                self.assertEqual(handle.memory[rflib.X_T2PR], 0)

    def test_l35_threshold_includes_the_timer(self):
        """getMACthreshold reads two 16-bit fields as one number."""
        with stock() as (radio, handle):
            handle.mac[1:3] = [6, 3]
            self.assertEqual(radio.getMACthreshold(), 3 << 16 | 6)

    def test_l36_state_is_unknown_during_a_sweep(self):
        """getFHSSstate has no names for the firmware's other states."""
        with stock() as (radio, _):
            radio._doSpecAn(433e6, 100e3, 20)
            with self.assertRaises(KeyError):
                radio.getFHSSstate()

    def test_l43_any_frequency_is_accepted(self):
        """Frequencies that no chip can tune are written, or end in struct.error."""
        with stock() as (radio, handle):
            for freq in (100e6, 1.5e9):
                radio.setFreq(freq)
                self.assertAlmostEqual(handle.radio.freq, freq, delta=400)
            with self.assertRaises(struct.error):
                radio.setFreq(7e9)

    def test_l37_captures_cannot_be_saved(self):
        """savePkts uses a function that Python 3 removed (fixed upstream)."""
        with self.assertRaises(NameError):
            rflib.savePkts([], os.devnull)


class BitToolIssues(unittest.TestCase):
    """The functions in rflib.bits."""

    def _quiet(self, func, *args):
        """Return a function's result and what it printed."""
        with redirect_stdout(StringIO()) as output:
            result = func(*args)
        return result, output.getvalue()

    def test_l38_whitening_drops_the_last_byte(self):
        """Three bytes go in, two come out."""
        self.assertEqual(len(bits.whitenData(b"abc", seed=0x7F)), 2)

    def test_l39_manchester_search_returns_nothing(self):
        """Swapped arguments raise, the error is hidden, and nothing is returned."""
        data = b"\x55\xaa" * 20
        self.assertIsNone(self._quiet(bits.findManchesterData, data)[0])

    def test_l40_line_codes_fail_on_python_3(self):
        """All four functions join bytes with a str (fixed upstream)."""
        for func in (
            bits.manchester_encode,
            bits.manchester_decode,
            bits.diff_manchester_decode,
            bits.biphase_mark_coding_encode,
        ):
            with self.assertRaises(TypeError, msg=func.__name__):
                self._quiet(func, b"\x66\x99")

    def test_l41_wtfo_works_without_data(self):
        """The bit length is taken from the empty result list, not the input."""
        result, printed = self._quiet(bits.wtfo, b"\x12\x34")
        self.assertEqual((len(result), bool(printed)), (16, True))

    def test_l42_helpers_print(self):
        """Library functions write debugging output to the terminal."""
        repeated = b"\x12\x34\x56\x78\x9a\xbc\xde\xf0" * 6
        for func, data in (
            (bits.strBitReverse, b"\x12"),
            (bits.detectRepeatPatterns, repeated),
            (bits.findSyncWordDoubled, b"\xaa\xaa\xd3\x91\xd3\x91\x00"),
            (bits.findManchester, b"\xaa"),
        ):
            self.assertTrue(self._quiet(func, data)[1], func.__name__)


if __name__ == "__main__":
    unittest.main()
