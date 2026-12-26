"""Settings of the radio, modem, and packet groups, and the radio's state."""

import asyncio
import re
import unittest
from dataclasses import replace

import rflib
from support import AppTestCase

from ctrfcat.settings import SETTINGS
from ctrfcat.simulator import transmitted


class SettingCommandTests(AppTestCase):
    """Every set command changes the dongle, and get reads it back."""

    async def test_every_setting(self):
        """Each command answers with the value that get and status show."""
        await self.start("modem set modulation GFSK", "packet set vlen")
        for text, expected in (
            ("radio set freq 868.3M", "Frequency: 868.300049 MHz"),
            ("radio set freq 915000000", "Frequency: 915.000000 MHz"),
            ("radio set freq 433.92", "Frequency: 433.920044 MHz"),
            ("radio set channel 5", "Channel: 5"),
            ("radio set power 0xc0", "Output power: 0xc0"),
            ("radio set maxpower", "Output power: 0xc0"),
            ("radio set fsif 140.625k", "Intermediate freq: 140.625 kHz"),
            ("radio set fsoffset 5k", "Frequency offset: 4.395 kHz"),
            ("radio set cca 2 --absthresh -3 --magn 7", "Clear channel: 2"),
            ("modem set modulation 2fsk", "Modulation: 2FSK"),
            ("modem set drate 9600", "Data rate: 9.59 kBd"),
            ("modem set deviatn 20k", "Deviation: 20.508 kHz"),
            ("modem set chanbw 200k", "Channel bandwidth: 187.5 kHz"),
            ("modem set chanspc 200k", "Channel spacing: 199.951 kHz"),
            (
                "modem set chanspc --mantissa 0 --exponent 1",
                "Channel spacing: 46.875 kHz",
            ),
            ("modem set syncword 2dd4", "Sync word: 2DD4"),
            ("modem set syncmode 16_of_16", "Sync mode: 16_of_16"),
            ("modem set syncmode 1", "Sync mode: 15_of_16"),
            ("modem set numpreamble 8", "Preamble: 8 bytes"),
            ("modem set manchester on", "Manchester: on"),
            ("modem set manchester off", "Manchester: off"),
            ("modem set dcfilter off", "DC filter: off"),
            ("modem set bslimit 12", "Data rate tolerance: 12"),
            ("packet set flen 60", "Packet length: fixed, 60 bytes"),
            ("modem set fec on", "Error correction: on"),
            ("modem set fec off", "Error correction: off"),
            ("packet set flen", "Packet length: fixed, 255 bytes"),
            ("packet set flen 300", "Packet length: fixed, 300 bytes"),
            ("packet set vlen 40", "Packet length: variable, up to 40 bytes"),
            ("packet set pqt 4", "Preamble quality: 4"),
            ("packet set addr 0x42", "Address: 0x42"),
            ("packet set addrcheck match-00", "Address check: match-00"),
            ("packet set crc on", "CRC: on"),
            ("packet set datawhitening on", "Data whitening: on"),
            ("packet set appendstatus off", "Append status: off"),
            ("packet set endec manchester", "Encoder: manchester"),
        ):
            with self.subTest(command=text):
                result = await self.run_command(text)
                self.assertTrue(
                    result.startswith(expected), f"{result!r} for {expected!r}"
                )
                group = text.split()[0]
                self.assertIn(
                    normal(result.splitlines()[0].partition("  (nearest")[0]),
                    normal(await self.run_command(f"{group} status")),
                )

    async def test_get_reads_every_setting(self):
        """get answers with a name's label and value, and with all without a name."""
        await self.start()
        for group in ("radio", "modem", "packet"):
            names = await self.complete(f"{group} get ")
            every = normal(await self.run_command(f"{group} get"))
            for name in names:
                with self.subTest(group=group, setting=name):
                    text = await self.run_command(f"{group} get {name}")
                    self.assertRegex(text, r"^[A-Z][^:\n]+: \S.*(\n  \S.*)?$")
                    if name not in ("rssi", "lqi", "freqest"):
                        self.assertIn(normal(text), every)
        self.assertEqual(
            {name for name, item in SETTINGS.items() if item.component == "modem"},
            set(await self.complete("modem get ")),
        )

    async def test_get_sees_changes_made_elsewhere(self):
        """Values are read from the dongle, not remembered."""
        await self.start()
        self.handle.memory[0xDF00:0xDF02] = b"\x12\x34"
        self.assertEqual(
            await self.run_command("modem get syncword"),
            "Sync word: 1234",
        )

    async def test_rounding_is_only_mentioned_when_it_matters(self):
        """The radio has steps, and a large difference deserves a remark."""
        await self.start("modem set modulation GFSK")
        self.assertNotIn("nearest", await self.run_command("modem set drate 38400"))
        self.assertIn(
            "(nearest step to 120 kHz)", await self.run_command("modem set chanbw 120k")
        )

    async def test_values_outside_the_chips_range_are_refused(self):
        """The message tells what is possible, and nothing changes."""
        await self.start("radio set freq 433.92M")
        before = bytes(self.handle.memory[0xDF00:0xDF32])
        for text, pattern in (
            ("radio set freq 7000M", "Frequency must be .* to 6143"),
            ("radio scan --basefreq 6143M --count 10", "Frequency must be"),
            ("radio set channel 256", "0 to 255"),
            ("radio set power 0x100", "0 to 255"),
            ("modem set drate 2M", "Bd"),
            ("modem set deviatn 1M", "Hz"),
            ("modem set chanspc 1M", "Hz"),
            ("modem set chanspc", "Give either"),
            ("modem set chanspc 200k --mantissa 1 --exponent 1", "Give either"),
            ("modem set chanspc --mantissa 1", "Give either"),
            ("modem set syncword 12345", "sync|hex"),
            ("packet set flen 513", "1 to 512"),
            ("packet set flen 0", "1 to 512"),
            ("packet set vlen 256", "1 to 255"),
            ("packet set pqt 8", "0 to 7"),
            ("radio set freq", "Missing argument: freq"),
            ("radio set freq 1 2", "Too many arguments"),
            ("radio set freq abc", "freq"),
        ):
            with self.subTest(command=text):
                await self.assert_refused(text, pattern)
        self.assertEqual(bytes(self.handle.memory[0xDF00:0xDF32]), before)

    async def test_unspecified_frequencies_are_allowed(self):
        """The chip often works a little beyond its ranges, so this is a note."""
        await self.start()
        for text in ("390M", "2.45G"):
            with self.subTest(freq=text):
                self.assertRegex(
                    await self.run_command(f"radio set freq {text}"),
                    r"^Frequency: .* MHz\nNote: .* outside the ranges TI specifies",
                )

    async def test_combinations_that_fail_are_pointed_out_once(self):
        """A note appears with the change that causes a problem, not later."""
        await self.start("modem set modulation MSK", "modem set drate 100k")
        first = await self.run_command("modem set drate 4800")
        self.assertRegex(first, r"\nNote: .*MSK")
        self.assertNotIn("Note:", await self.run_command("radio set channel 1"))
        self.assertIn("Note:", await self.run_command("modem status"))
        self.assertIn("Note:", await self.run_command("modem set drate 4801"))

    async def test_calculations(self):
        """RfCat chooses values that fit the data rate."""
        await self.start(
            "radio set freq 433.92M",
            "modem set modulation GFSK",
            "modem set drate 38.4k",
        )
        self.assertRegex(
            await self.run_command("modem calculate deviatn"),
            r"^Deviation: 2\d\.\d+ kHz",
        )
        self.assertRegex(
            await self.run_command("modem calculate chanbw"), r"^Channel bandwidth: \d+"
        )
        radio = self.app.connection.dongle.settings
        self.assertGreaterEqual(radio.chanbw, radio.needed_bandwidth)
        await self.run_all("modem set drate 500k", "modem set deviatn 350k")
        self.assertIn(
            "Note: This is the widest filter",
            await self.run_command("modem calculate chanbw"),
        )

    async def test_adjusting_the_offset(self):
        """A packet's error moves the offset, and radio listen shows the packet."""
        await self.start("modem set modulation GFSK", "modem set drate 9600")
        await self.assert_refused("radio adjust fsoffset --timeout 50", "No packet")
        signal = transmitted(self.handle.radio, b"HALLO")
        await self.run_command("radio listen")
        adjusting = asyncio.create_task(self.run_command("radio adjust fsoffset"))
        # On a slow computer, a packet can be over before anything is measured.
        while not adjusting.done():
            await asyncio.sleep(0.1)
            self.handle.air(replace(signal, freq=signal.freq + 6e3))
        self.assertRegex(await adjusting, r"^Frequency offset: 5\.859 kHz")
        await self.until("HALLO")
        await self.run_all("radio stop", "radio set mode idle")
        await self.assert_refused("radio adjust fsoffset", "idle")
        await self.run_command("modem set modulation ook")
        await self.assert_refused("radio adjust fsoffset", "no offset for ASK or OOK")

    async def test_power_moves_with_the_modulation(self):
        """OOK takes the power for ones from another table entry."""
        await self.start("radio set freq 433.92M", "radio set power 0x60")
        for text, table in (
            ("modem set modulation ook", (0x00, 0x60)),
            ("modem set modulation ook --invert", (0x60, 0x00)),
            ("radio set power 0x84", (0x00, 0x84)),
            ("modem set modulation gfsk", (0x84, 0x00)),
        ):
            with self.subTest(command=text):
                await self.run_command(text)
                radio = self.app.connection.dongle.settings
                self.assertEqual((radio["PA_TABLE0"], radio["PA_TABLE1"]), table)
                self.assertIn(
                    f"{max(table):#04x}", await self.run_command("radio get power")
                )

    async def test_amplifier(self):
        """The YARD Stick One's amplifiers switch on and off."""
        await self.start()
        self.assertEqual(
            await self.run_command("radio set ampmode on"), "Amplifier: on"
        )
        self.assertEqual(self.handle.amplifier, 1)
        self.assertIn("Amplifier: on", await self.run_command("radio get ampmode"))
        self.app.connection.firmware = "DONSDONGLE"
        self.assertIn(
            "has no amplifier", await self.run_command("radio set ampmode off")
        )

    async def test_commands_need_a_dongle(self):
        """Without one, the message says how to start it."""
        for text in (
            "radio status",
            "radio set freq 433.92M",
            "modem get drate",
            "packet status",
            "radio set mode rx",
            "radio xmit aa",
            "radio listen",
            "radio recv",
            "radio discover",
            "radio scan",
            "radio specan",
            "radio testtx",
            "radio config save x",
            "radio lowball",
            "aes status",
            "hop status",
            "memory peek 0xdf00",
            "register list",
            "dongle ping",
            "dongle reset",
            "dongle codes",
        ):
            with self.subTest(command=text):
                await self.assert_refused(
                    text, "No dongle is started. Use dongle start"
                )


class StateTests(AppTestCase):
    """Modes, strobes, lowball, and presets."""

    async def answer(self, text: str, agreed: bool) -> tuple[list[str], str | None]:
        """Run a command, answer its question, and return both."""
        questions = []

        async def ask(message):
            """Take the place of the interface's dialog."""
            questions.append(message)
            return agreed

        result = await self.app.dispatch(text, confirm_callback=ask)
        return questions, result.output if result.accepted else None

    async def test_carrier_needs_agreement(self):
        """A continuous carrier starts only after a yes, and radio stop ends it."""
        await self.start()
        for text in ("radio set mode tx", "radio strobe tx"):
            with self.subTest(command=text):
                await self.assert_refused(text, "Use --confirm to approve")
                questions, output = await self.answer(text, False)
                self.assertRegex(questions[0], "carrier until radio stop")
                self.assertIsNone(output)
                self.assertEqual(self.handle.mode, rflib.RFST_SRX)
        await self.run_command("radio set cca 0")
        questions, output = await self.answer("radio set mode tx", True)
        self.assertEqual(len(questions), 1)
        self.assertIn("radio stop or F8 ends it", output)
        self.assertEqual(self.handle.mode, rflib.RFST_STX)
        self.assertIn("CARRIER ON", self.app.describe_state())
        await self.assert_refused("radio xmit aa", "carrier|transmit")
        self.assertIn("Carrier stopped", await self.run_command("radio stop"))
        self.assertEqual(self.handle.mode, rflib.RFST_SRX)
        self.assertNotIn("CARRIER", self.app.describe_state())
        self.assertEqual(await self.run_command("radio stop"), "Nothing is running")

    async def test_carrier_with_a_flag(self):
        """--confirm answers the question in advance."""
        await self.start("radio set cca 0")
        self.assertIn(
            "Radio mode: tx", await self.run_command("radio set mode tx --confirm")
        )
        self.assertIn("Radio mode: idle", await self.run_command("radio set mode idle"))
        self.assertIn(
            "Radio state: transmitting",
            await self.run_command("radio strobe tx --confirm"),
        )

    async def test_strobes(self):
        """A strobe changes the state, and not the mode it returns to."""
        await self.start("radio set cca 0")
        for name, state in (
            ("idle", "idle"),
            ("rx", "receiving"),
            ("cal", "idle"),
            ("fstxon", "ready to transmit"),
            ("return", "receiving"),
        ):
            with self.subTest(strobe=name):
                self.assertRegex(
                    await self.run_command(f"radio strobe {name}"),
                    rf"^Radio state: {state}",
                )
                self.assertEqual(self.handle.mode, rflib.RFST_SRX)

    async def test_busy_channel_refuses_a_carrier(self):
        """The firmware would wait forever for a free channel."""
        await self.start("radio set cca 3")
        for text in ("radio set mode tx --confirm", "radio strobe tx --confirm"):
            with self.subTest(command=text):
                await self.assert_refused(text, "radio set cca 0")

    async def test_lowball_and_back(self):
        """Lowball changes many settings, and restore brings all of them back."""
        await self.start("radio set freq 433.92M", "modem set drate 4800")
        before = bytes(self.handle.memory[0xDF00:0xDF32])
        text = await self.run_command("radio lowball 1 --length 40")
        self.assertRegex(text, r"^Lowball: level 1, blocks of 40 bytes")
        self.assertIn("| lowball", self.app.describe_state())
        self.assertIn("Lowball is active", await self.run_command("radio status"))
        self.assertNotEqual(bytes(self.handle.memory[0xDF00:0xDF32]), before)
        self.assertEqual(
            await self.run_command("radio lowball restore"),
            "Lowball ended: 433.920 MHz 2FSK 4.795 kBd",
        )
        self.assertEqual(bytes(self.handle.memory[0xDF00:0xDF32]), before)
        self.assertNotIn("lowball", self.app.describe_state())
        await self.assert_refused("radio lowball restore", "Lowball is not active")

    async def test_every_lowball_level(self):
        """Each level can be entered from the one before."""
        await self.start()
        for level in "3210":
            with self.subTest(level=level):
                self.assertIn(
                    f"level {level}", await self.run_command(f"radio lowball {level}")
                )

    async def test_presets(self):
        """RfCat's setups load by name, except the one for other chips."""
        await self.start()
        for name in await self.complete("radio preset "):
            with self.subTest(preset=name):
                text = await self.run_command(f"radio preset {name}")
                self.assertRegex(text, rf"^Preset {name}: \d+\.\d+ MHz \S+ \d")

    async def test_status_shows_everything(self):
        """The overview contains each setting's label once."""
        await self.start()
        text = await self.run_command("radio status")
        self.assertTrue(text.startswith("Simulated YARD Stick One (CC1111)\n\nRadio\n"))
        for setting in SETTINGS.values():
            with self.subTest(setting=setting.name):
                self.assertEqual(
                    len(re.findall(rf"^  {re.escape(setting.label)}  ", text, re.M)), 1
                )


def normal(text: str) -> str:
    """Return text with single spaces and without the colon after a label."""
    return re.sub(r"[: ]+", " ", text)


if __name__ == "__main__":
    unittest.main()
