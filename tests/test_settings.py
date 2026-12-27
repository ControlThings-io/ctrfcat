"""Decoding, advice, and limits, compared with rflib's own getters."""

import random
import unittest

import rflib
from ctui import CommandError
from support import simulated

from ctrfcat import options
from ctrfcat.registers import BASE, SIZE, WRITABLE_SIZE
from ctrfcat.settings import SETTINGS, RadioSettings, check_range, rssi_dbm


def configured(**changes):
    """Return the simulator's power-on settings with some values changed."""
    with simulated() as (dongle, _):
        for name, value in changes.items():
            SETTINGS[name].apply(dongle, value)
        return dongle.snapshot()


class DecodingTests(unittest.TestCase):
    """One decoder replaces some thirty rflib getters, so they must agree."""

    def test_decoding_matches_rflib_getters(self):
        """Random register contents decode to the same values on both crystals."""
        source = random.Random(5)
        with simulated() as (dongle, handle):
            for _ in range(40):
                handle.memory[BASE : BASE + WRITABLE_SIZE] = source.randbytes(
                    WRITABLE_SIZE
                )
                # rflib reads the unused bits of this register as well.
                handle.memory[rflib.DEVIATN] &= 0x77
                for mhz in (24, 26):
                    self._compare(dongle, mhz)

    def _compare(self, dongle, mhz):
        """Compare every value that both implementations read."""
        dongle.mhz = mhz
        ours = dongle.snapshot()
        theirs = {
            "freq": dongle.getFreq(mhz)[0],
            "fsif": dongle.getFsIF(mhz),
            "drate": dongle.getMdmDRate(mhz),
            "deviatn": dongle.getMdmDeviatn(mhz),
            "chanbw": dongle.getMdmChanBW(mhz),
            "chanspc": dongle.getMdmChanSpc(mhz),
            "syncword": dongle.getMdmSyncWord(),
            "syncmode": dongle.getMdmSyncMode(),
            "modulation": dongle.getMdmModulation(),
        }
        for name, value in theirs.items():
            with self.subTest(setting=name, mhz=mhz):
                self.assertAlmostEqual(getattr(ours, name), value, delta=1)
        flags = {
            "manchester": dongle.getEnableMdmManchester(),
            "fec": dongle.getEnableMdmFEC(),
            "crc": dongle.getEnablePktCRC(),
            "datawhitening": dongle.getEnablePktDataWhitening(),
            "appendstatus": dongle.getEnablePktAppendStatus(),
            "dcfilter": dongle.getEnableMdmDCFilter(),
            "pqt": dongle.getPktPQT(),
            "channel": dongle.getChannel(),
        }
        for name, value in flags.items():
            with self.subTest(setting=name, mhz=mhz):
                self.assertEqual(int(SETTINGS[name].read(ours)), int(value))
        preamble = int(options.Preamble.named(dongle.getMdmNumPreamble()))
        self.assertEqual(int(SETTINGS["numpreamble"].read(ours)), preamble)
        self.assertEqual(ours["BSCFG"] & 3, dongle.getBSLimit())

    def test_every_setting_survives_saving_and_loading(self):
        """A value read from one dongle and applied to another is unchanged."""
        examples = {
            "freq": 433.92e6,
            "channel": 7,
            "power": 0x84,
            "fsif": 351562.5,
            "fsoffset": -5859.375,
            "cca": {"mode": 1, "absthresh": -3, "relthresh": 2, "magn": 5},
            "modulation": "ASK_OOK",
            "drate": 4797.6,
            "deviatn": 20507.8,
            "chanbw": 300000,
            "chanspc": 199951,
            "syncword": "2DD4",
            "syncmode": "30_of_32",
            "numpreamble": "8",
            "manchester": True,
            "fec": True,
            "dcfilter": False,
            "bslimit": "12",
            "len": {"mode": "variable", "bytes": 60},
            "crc": True,
            "datawhitening": True,
            "pqt": 3,
            "addr": 0x42,
            "addrcheck": "match-00",
            "appendstatus": False,
        }
        self.assertEqual(
            set(examples), {name for name, item in SETTINGS.items() if item.apply}
        )
        for name, value in examples.items():
            setting = SETTINGS[name]
            with self.subTest(setting=name), simulated() as (dongle, _):
                setting.apply(dongle, setting.parse(value))
                first = dongle.snapshot()
                saved = setting.read(first)
                if isinstance(value, float | int) and not isinstance(value, bool):
                    self.assertAlmostEqual(saved, value, delta=abs(value) * 0.04 + 1)
                else:
                    self.assertEqual(saved, value)
                setting.apply(dongle, setting.parse(saved))
                self.assertEqual(
                    dongle.snapshot().configuration.hex(), first.configuration.hex()
                )

    def test_every_setting_can_be_shown(self):
        """Display functions handle power-on values and cover all settings."""
        radio = configured()
        for name, setting in SETTINGS.items():
            with self.subTest(setting=name):
                self.assertTrue(setting.show(radio))
                self.assertTrue(setting.label and setting.help)
                self.assertIn(setting.component, ("radio", "modem", "packet"))

    def test_signal_strength(self):
        """RSSI follows the datasheet formula with a signed register."""
        self.assertEqual(rssi_dbm(0x80), -138)
        self.assertEqual(rssi_dbm(0x00), -74)
        self.assertEqual(rssi_dbm(0x28), -54)

    def test_airtime(self):
        """A packet's duration includes preamble, sync word, and CRC."""
        radio = configured(
            drate=1200,
            numpreamble=options.Preamble("4"),
            syncmode=options.SyncMode("16_of_16"),
            len={"mode": "variable", "bytes": 60},
            crc=True,
        )
        self.assertAlmostEqual(radio.airtime(10), 19 * 8 / 1200, places=2)


class AdviceTests(unittest.TestCase):
    """Advice names combinations that would waste an analyst's time."""

    def assert_advice(self, text, **changes):
        """Check that exactly the given change produces a note about text."""
        self.assertFalse([note for note in configured().advice() if text in note])
        notes = configured(**changes).advice()
        self.assertTrue([note for note in notes if text in note], notes)

    def test_problems_are_reported(self):
        """Each rule fires for the problem it describes."""
        self.assert_advice("outside the ranges", freq=600e6)
        self.assert_advice("is specified from", drate=600)
        self.assert_advice(
            "Manchester encoding does not work",
            modulation=options.Modulation("MSK"),
            manchester=True,
        )
        self.assert_advice(
            "FEC only works", fec=True, len={"mode": "variable", "bytes": 9}
        )
        self.assert_advice(
            "only what follows 8", syncmode=options.SyncMode("CARRIER"), pqt=2
        )
        self.assert_advice("DC filter", dcfilter=False, drate=250e3)
        self.assert_advice("receive filter passes", deviatn=100e3, chanbw=60e3)

    def test_good_settings_have_no_advice(self):
        """A usual OOK receiver setup is not criticized."""
        radio = configured(
            freq=433.92e6,
            modulation=options.Modulation("ASK_OOK"),
            drate=4800,
            chanbw=325e3,
        )
        self.assertEqual(radio.advice(), [])

    def test_saved_settings_have_no_chip(self):
        """Without status bytes the chip is unknown, so bands are not judged."""
        radio = RadioSettings(bytes(WRITABLE_SIZE))
        self.assertFalse([note for note in radio.advice() if "outside" in note])


class RangeTests(unittest.TestCase):
    """Values the registers cannot express are refused before rflib sees them."""

    def test_limits(self):
        """Every limit is accepted and values beyond it are not."""
        for name in ("drate", "deviatn", "chanbw", "chanspc", "fsif", "fsoffset"):
            with self.subTest(setting=name):
                with self.assertRaises(CommandError) as caught:
                    check_range(name, 1e9, 24)
                self.assertIn("on this 24 MHz chip", str(caught.exception))
        self.assertEqual(check_range("chanbw", 53.5e3, 24), 24e6 / 448)
        with self.assertRaises(CommandError):
            check_range("fsoffset", -300e3, 24)

    def test_whole_range_is_programmed_correctly(self):
        """The nearest register value is within one step everywhere."""
        for name, values, tolerance in (
            ("drate", (23, 600, 4800, 38400, 100e3, 250e3, 500e3, 1.49e6), 0.003),
            ("deviatn", (1465, 5100, 20e3, 47e3, 129e3, 350e3), 0.07),
            ("chanbw", (53.6e3, 100e3, 203e3, 325e3, 500e3, 750e3), 0.15),
            ("chanspc", (23.5e3, 25e3, 50e3, 199951, 250e3, 374e3), 0.003),
        ):
            for value in values:
                with self.subTest(setting=name, value=value):
                    actual = SETTINGS[name].read(configured(**{name: value}))
                    self.assertAlmostEqual(actual / value, 1, delta=tolerance)


class PowerTests(unittest.TestCase):
    """Output power in dBm comes from TI's tables."""

    def test_maximum_matches_rflib_below_1_ghz(self):
        """Our maximum and rflib's setMaxPower choose the same byte."""
        for freq in (315e6, 433.92e6, 500e6, 868.3e6, 915e6):
            with self.subTest(freq=freq), simulated() as (dongle, _):
                dongle.setFreq(freq)
                dongle.setMaxPower()
                ours = dongle.snapshot().power
                rflib.RfCat.setMaxPower(dongle)
                self.assertEqual(ours, dongle.snapshot().power)
                self.assertEqual(dongle.snapshot().power_dbm, 10)

    def test_power_follows_the_modulation(self):
        """OOK uses the second table entry for the on level, FSK the first."""
        for name in ("2FSK", "ASK_OOK"):
            radio = configured(
                freq=433.92e6, modulation=options.Modulation(name), power=0x60
            )
            with self.subTest(modulation=name):
                self.assertEqual((radio.power, radio.power_dbm), (0x60, 0))
                self.assertFalse([note for note in radio.advice() if "ASK" in note])

    def test_24_ghz_levels(self):
        """2.4 GHz chips have their own table, which rflib does not know."""
        levels = options.power_levels(2.45e9)
        self.assertEqual((max(levels), levels[1]), (1, 0xFF))
        self.assertEqual(options.power_levels(5e9), {})


class SnapshotTests(unittest.TestCase):
    """Snapshots keep raw bytes for exact restoration."""

    def test_configuration_excludes_status_registers(self):
        """Only the 50 writable bytes belong to a configuration."""
        radio = configured()
        self.assertEqual(len(radio.registers), SIZE)
        self.assertEqual(len(radio.configuration), WRITABLE_SIZE)


if __name__ == "__main__":
    unittest.main()
