"""Saved radio settings: the radio config commands and the profiles behind them."""

import json
import unittest
from pathlib import Path

from ctui import CommandError
from support import AppTestCase, simulated, typed

from ctrfcat.options import Encoding
from ctrfcat.profiles import (
    TEMPLATES,
    check_profile,
    compare_profiles,
    describe_profile,
    load_profile,
    profile_rows,
    profile_summary,
)
from ctrfcat.registers import BY_NAME


class ProfileTests(unittest.TestCase):
    """Settings as JSON."""

    def test_a_profile_restores_everything(self):
        """Loading a profile gives the same registers, whatever was set before."""
        with simulated() as (dongle, handle):
            dongle.setFreq(433.92e6)
            dongle.setMdmModulation(0x30)
            dongle.setMdmDRate(4800)
            dongle.setMdmChanBW(200e3)
            dongle.makePktVLEN(77)
            dongle.setEnablePktCRC(False)
            dongle.setPower(0x60)
            wanted = dongle.snapshot().configuration
            profile = describe_profile(dongle.snapshot(), Encoding("none"), 1)
            profile = json.loads(json.dumps(profile))
            dongle.setup900MHz()
            self.assertNotEqual(dongle.snapshot().configuration, wanted)
            load_profile(dongle, profile)
            self.assertEqual(dongle.snapshot().configuration, wanted)
            self.assertEqual(handle.amplifier, 1)

    def test_templates(self):
        """Every template can be loaded, and gives the values that it names."""
        for name, template in TEMPLATES.items():
            with self.subTest(name=name), simulated() as (dongle, _):
                radio = load_profile(dongle, template)
                self.assertAlmostEqual(radio.freq, template["freq"], delta=400)
                self.assertAlmostEqual(
                    radio.drate, template["drate"], delta=template["drate"] * 0.01
                )
                self.assertEqual(
                    profile_summary(template).split()[:3], radio.summary.split()[:3]
                )

    def test_another_crystal(self):
        """Named settings move to a chip whose registers would mean other values."""
        with simulated() as (dongle, _):
            before = dongle.snapshot()
            profile = describe_profile(before, Encoding("none"))
            profile |= {"mhz": 26, "freq": 433.92e6, "registers": "ff" * 50}
            radio = load_profile(dongle, profile)
            self.assertAlmostEqual(radio.freq, 433.92e6, delta=400)
            self.assertEqual(radio["AGCCTRL0"], before["AGCCTRL0"])

    def test_mistakes_in_an_edited_profile(self):
        """Nothing is written unless everything is right."""
        good = TEMPLATES["fsk-868"]
        self.assertTrue(check_profile(good, 24))
        for change, pattern in (
            ({"frequency": 1}, "unknown settings: frequency"),
            ({"freq": "x"}, "no valid frequency: 'x'"),
            ({"freq": None}, "no valid frequency"),
            ({"freq": 7e9}, "Frequency must be"),
            ({"modulation": "FM"}, "no valid modulation"),
            ({"drate": 5e6}, "Data rate must be"),
            ({"syncword": "D3917"}, "no valid sync word"),
            ({"crc": "maybe"}, "no valid"),
            ({"len": {"mode": "fixed"}}, "no valid packet length"),
            ({"len": 5}, "no valid packet length"),
            ({"pqt": 8}, "no valid preamble quality: 8"),
            ({"registers": "xyz"}, "not valid hex"),
            ({"registers": "0011"}, "must be 50 bytes, not 2"),
            ({"endec": "rot13"}, "encod"),
        ):
            with self.subTest(change=change), simulated() as (dongle, _):
                before = dongle.snapshot().configuration
                with self.assertRaisesRegex(CommandError, f"(?i){pattern}"):
                    load_profile(dongle, {**good, **change})
                self.assertEqual(dongle.snapshot().configuration, before)
        for profile in (None, 5, [], {}, {"mhz": 24}):
            with (
                self.subTest(profile=profile),
                self.assertRaisesRegex(CommandError, "does not hold radio settings"),
            ):
                check_profile(profile, 24)

    def test_comparing(self):
        """Differences have names, and raw registers appear only when needed."""
        with simulated() as (dongle, _):
            first = describe_profile(dongle.snapshot(), Encoding("none"))
            self.assertEqual(compare_profiles(first, first), [])
            dongle.poke(BY_NAME["FREQ2"].address, b"\x12\x14\x7a")
            dongle.poke(BY_NAME["FREND0"].address, b"\x12")
            second = describe_profile(dongle.snapshot(), Encoding("manchester"))
        self.assertEqual(
            compare_profiles(first, second),
            [
                ["Frequency", "901.999878 MHz", "433.919678 MHz"],
                ["Encoder", "none", "manchester"],
                ["FREND0", "0x10", "0x12"],
            ],
        )
        names = [row[0] for row in compare_profiles(first, TEMPLATES["ook-433"])]
        self.assertEqual(names[:3], ["Frequency", "Clear channel", "Modulation"])
        self.assertNotIn("FREND0", names)

    def test_texts(self):
        """A profile is readable without its registers."""
        rows = dict(profile_rows(TEMPLATES["fsk-868"]))
        self.assertEqual(rows["Frequency"], "868.300000 MHz")
        self.assertEqual(rows["Packet length"], "variable, up to 255 bytes")
        self.assertEqual(rows["CRC"], "on")
        for value, text in ((192, "0xc0"), (192.0, "0xc0"), (1.5, "1.5"), ("?", "?")):
            self.assertEqual(profile_rows({"power": value})[0][1], text)
        for value in (None, 5, [], {}, {"mhz": 24}):
            self.assertEqual(profile_summary(value), "no radio settings")


class ConfigCommandTests(AppTestCase):
    """The radio config commands."""

    async def test_save_and_load(self):
        """Settings return under their name, together with the encoder."""
        await self.start(
            "radio set freq 433.92M",
            "modem set modulation ook",
            "packet set endec manchester",
        )
        self.assertEqual(
            await self.run_command("radio config save garage"),
            "Config saved: garage, 433.920 MHz ASK_OOK 38.361 kBd",
        )
        await self.run_all("radio set freq 868.3M", "packet set endec none")
        self.assertRegex(
            await self.run_command("radio config diff garage"),
            r"Frequency +433\.920044 MHz +868\.300049 MHz\n",
        )
        text = await self.run_command("radio config load garage")
        self.assertTrue(text.startswith("Config loaded: garage, 433.920 MHz ASK_OOK"))
        self.assertIn("endec manchester", self.app.describe_state())
        self.assertEqual(
            await self.run_command("radio config diff garage"),
            "garage and the dongle do not differ.",
        )
        self.assertIn(
            "Config replaced: garage",
            await self.run_command("radio config save garage"),
        )

    async def test_a_template_leaves_other_settings_alone(self):
        """That includes the encoder, which is not a register."""
        await self.start("packet set endec manchester", "radio set power 0x50")
        await self.run_command("radio config load ook-433")
        self.assertIn("endec manchester", self.app.describe_state())
        self.assertIn("0x50", await self.run_command("radio get power"))

    async def test_complete_settings_end_lowball(self):
        """There is nothing left to restore after everything was replaced."""
        await self.start()
        raw = await self.run_command("radio config raw")
        for text in (
            f"radio config raw {raw}",
            "radio config load fsk-868",
            "radio preset 900mhz",
        ):
            with self.subTest(command=text):
                await self.run_command("radio lowball")
                self.assertIn("| lowball", self.app.describe_state())
                await self.run_command(text)
                self.assertNotIn("lowball", self.app.describe_state())
                await self.assert_refused("radio lowball restore", "not active")

    async def test_list_and_show(self):
        """Saved settings and templates can be looked at without a dongle."""
        text = await self.run_command("radio config list")
        self.assertRegex(text, r"ook-433 +433\.920 MHz ASK_OOK 4\.8 kBd, template")
        text = await self.run_command("radio config show ook-433")
        self.assertRegex(text, r"^Name +ook-433\nFrequency +433\.920000 MHz\n")
        self.assertNotIn("Registers", text)
        await self.assert_refused("radio config show nothing", "nothing")
        self.assertRegex(
            await self.run_command("radio config diff ook-433 ook-315"),
            r"Frequency +433\.920000 MHz +315\.000000 MHz$",
        )
        await self.assert_refused("radio config diff ook-433", "No dongle is started")
        await self.assert_refused("radio config load ook-433", "No dongle is started")

    async def test_suggestions(self):
        """Names are suggested with what they contain."""
        found = await self.complete("radio config load ook")
        self.assertEqual(found["ook-315"], "315.000 MHz ASK_OOK 4.8 kBd, template")
        found = await self.complete("radio config save fsk-868")
        self.assertTrue(found["fsk-868"].startswith("Replace 868.300 MHz 2FSK"))

    async def test_delete(self):
        """Deleting asks, and templates come back."""
        await self.assert_refused("radio config delete ook-433", "--confirm")
        await self.run_command("radio config delete ook-433 --confirm")
        self.assertNotIn("ook-433", await self.run_command("radio config list"))
        await self.assert_refused("radio config delete ook-433 --confirm", "ook-433")
        await self.run_command("project load default")
        self.assertIn("ook-433", await self.run_command("radio config list"))

    async def test_raw(self):
        """The registers can be read and written like in RfCat."""
        await self.start("radio set freq 433.92M")
        raw = await self.run_command("radio config raw")
        self.assertEqual(len(raw), 2 * 50)
        await self.run_command("radio set freq 868.3M")
        for data in (raw, raw + "00" * 12):
            text = await self.run_command(f"radio config raw {data}")
            self.assertTrue(text.startswith("Registers written: 433.920 MHz 2FSK"))
        await self.assert_refused("radio config raw 0011", "50 bytes, or 62 .* not 2")

    async def test_configs_travel_with_ctuis_commands(self):
        """project configs exports, resets, and imports saved settings."""
        await self.start("radio set freq 433.92M", "radio config save garage")
        path = Path(self.directory) / "configs.json"
        await self.run_command(f"project configs export {typed(path)}")
        self.assertIn("garage", path.read_text())
        await self.run_command("project reset configs confirm")
        self.assertNotIn("garage", await self.run_command("radio config list"))
        await self.run_command(f"project configs import {typed(path)}")
        self.assertIn("garage", await self.run_command("radio config list"))

    async def test_configs_of_other_kinds(self):
        """Something else under a config name is refused with a message."""
        await self.start()
        await self.app.configs.save("odd", [1, 2])
        for text in ("load odd", "show odd", "diff odd"):
            with self.subTest(command=text):
                await self.assert_refused(
                    f"radio config {text}", "does not hold radio settings|Only radio"
                )
        self.assertIn("no radio settings", await self.run_command("radio config list"))


if __name__ == "__main__":
    unittest.main()
