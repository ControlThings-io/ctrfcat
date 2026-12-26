"""The bits commands, which need no radio."""

import unittest

from support import AppTestCase

from ctrfcat.bits import from_bits
from ctrfcat.simulator import Gate


class BitsCommandTests(AppTestCase):
    """What the commands print for known data."""

    async def test_conversions(self):
        """Each result is shown in hex and ASCII."""
        for text, expected in (
            ("bits invert f00f", "0ff0  |..|"),
            ("bits reverse 80", "01  |.|"),
            ("bits reverse 8001f0 --all", "0f8001  |...|"),
            ("bits shift 5562c0ff", "aac581fe  |....|"),
            ("bits shift 5562c0ff 8", "62c0ff00  |b...|"),
            ("bits xor 01020304 ff", "fefdfcfb  |....|"),
            ("bits whiten 000000", "ffe11d  |...|"),
            ("bits whiten ffe11d", "000000  |...|"),
            ("bits encode f0", "aa55  |.U|"),
            ("bits encode f0 pwm", "db6924  |.i$|"),
            ("bits section deadbeef 4 12", "ea  |.|"),
        ):
            with self.subTest(command=text):
                self.assertEqual(await self.run_command(text), expected)

    async def test_show(self):
        """All notations of the same bytes are shown together."""
        text = await self.run_command("bits show text:HALLO")
        for expected in (
            "Length         5 bytes, 40 bits",
            "Hex            48414c4c4f  |HALLO|",
            "Bits           01001000 01000001",
            "Bits reversed  12823232f2",
        ):
            self.assertIn(expected, text)

    async def test_line_codes(self):
        """Every code can be reversed, and mistakes are counted."""
        for name in await self.complete("bits encode f0 "):
            with self.subTest(code=name):
                encoded = await self.run_command(f"bits encode a53c {name}")
                data = encoded.split("  |")[0]
                text = await self.run_command(f"bits decode {data} {name}")
                self.assertTrue(text.startswith("a53c  |.<|"), text)
        text = await self.run_command("bits decode aa5fff")
        self.assertRegex(text, r"\d+ invalid symbols? read as 0")

    async def test_searches(self):
        """Sync words, repetitions, Manchester code, and checksums are found."""
        text = await self.run_command("bits syncwords aaaaaaaad391d391")
        self.assertIn("D391  sent twice, nearly certain", text)
        text = await self.run_command("bits syncwords aaaaaaaa2dd4")
        self.assertRegex(text.splitlines()[1], "^2DD4  ")
        self.assertEqual(
            await self.run_command("bits syncwords 0000"),
            "No preamble of 2 bytes followed by a word",
        )
        text = await self.run_command(f"bits repeats {'0123456789abcdef' * 3}")
        self.assertIn("bits 0 and 64, 64 long, 64 apart: 0123456789abcdef", text)
        await self.assert_refused("bits repeats 0102 --size 1", "size|pattern")
        text = await self.run_command(f"bits manchester 00{'5566aa' * 4}00")
        self.assertRegex(text, r"^From bit \d+, 4\d bits: [01]+\n  [0-9a-f]+")
        text = await self.run_command("bits checksum 21071000000866a6,21071000010867a8")
        self.assertTrue(text.startswith("sum of bytes"))
        text = await self.run_command("bits checksum 21071000000866a6")
        self.assertIn("Confirm this with other payloads", text)
        self.assertEqual(
            await self.run_command("bits checksum 0102"), "No known checksum fits"
        )

    async def test_frames(self):
        """A remote's frames are listed, and suggested for the next command."""
        frame, code = Gate().frame, f"{0x5C9A31:024b}0"
        # The recording begins after the first of the 25 pulses.
        data = from_bits((frame * 3)[4:]).hex()
        text = await self.run_command(f"bits frames {data}")
        self.assertEqual(
            text.splitlines(),
            [
                "Frames with 31 or more zeros between them:",
                "From bit 0, 93 bits: e8eee88e88ee8e888ee888e8",
                f"  pulse widths: {code[1:]}",
                "From bit 124, 97 bits: 8e8eee88e88ee8e888ee888e80",
                f"  pulse widths: {code}",
                "From bit 252, 97 bits: 8e8eee88e88ee8e888ee888e80",
            ],
        )
        self.assertIn("8e8eee88e88ee8e888ee888e80", await self.complete("bits decode "))
        found = await self.complete(f"bits frames {data} --gap ")
        self.assertEqual(found["31"], "This many zeros occur 2 times")
        self.assertEqual(list(found), ["31", "3", "1"])
        await self.assert_refused("bits frames aabbccdd", "use --gap to say how many")
        await self.assert_refused("bits frames 0000 --gap 4", "all zeros")

    async def test_pictures_and_pulses(self):
        """Bits become blocks and durations."""
        self.assertEqual(
            await self.run_command("bits picture f00ff00f --width 16"),
            "    0  \u2588\u2588\u2588\u2588\u00b7\u00b7\u00b7\u00b7"
            "\u00b7\u00b7\u00b7\u00b7\u2588\u2588\u2588\u2588\n"
            "   16  \u2588\u2588\u2588\u2588\u00b7\u00b7\u00b7\u00b7"
            "\u00b7\u00b7\u00b7\u00b7\u2588\u2588\u2588\u2588",
        )
        await self.assert_refused("bits pulses f0", "use --drate")
        await self.assert_refused("bits pulses f0 --drate 0", "at least 1 Bd")
        self.assertEqual(
            await self.run_command("bits pulses f0f0 --drate 1000"),
            "+4000 -4000 +4000 -4000\nPositive is high; at 1 kBd",
        )
        await self.start("modem set drate 2000")
        self.assertIn("at 2.003 kBd", await self.run_command("bits pulses f0"))

    async def test_mistakes(self):
        """Messages say what would be right."""
        for text, pattern in (
            ("bits section deadbeef 4 80", "The data has 32 bits"),
            ("bits section deadbeef 8 8", "start must be before end"),
            ("bits picture 00 --width 0", "width must be 1 to 512"),
            ("bits whiten 00 --algorithm x", "algorithm must be one of: pn9"),
            ("bits encode 00 x", "line code must be one of: manchester"),
        ):
            with self.subTest(command=text):
                await self.assert_refused(text, pattern)

    async def test_results_are_suggested(self):
        """One step's result is the next step's first suggestion."""
        await self.run_command("bits invert f00f")
        found = await self.complete("bits reverse ")
        self.assertIn("0ff0", found)
        found = await self.complete("bits section deadbeef 4 ")
        self.assertEqual(found, {"32": "End of the payload"})

    async def test_reading_a_remote(self):
        """The commands lead from received bytes to the remote's code."""
        frame = Gate().frame
        data = int(frame.ljust(-(-len(frame) // 8) * 8, "0"), 2)
        text = await self.run_command(f"bits decode {data:0{len(frame) // 4}x} pwm")
        self.assertIn(f"{0x5C9A31:024b}", text)


if __name__ == "__main__":
    unittest.main()
