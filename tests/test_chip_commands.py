"""Commands close to the chip: memory, registers, AES, and hopping."""

import asyncio
import re
import unittest

from ctui import CommandError, CommandValidationError
from support import AppTestCase, simulated

from ctrfcat.dongle import Dongle
from ctrfcat.hop_commands import ChannelList
from ctrfcat.registers import REGISTERS


class MemoryTests(AppTestCase):
    """Reading and writing memory."""

    async def test_peek(self):
        """Memory is shown with addresses, 16 bytes per line."""
        await self.start()
        expected = bytes(self.handle.memory[0xDF00:0xDF28])
        for option in ("", " --ep0"):
            with self.subTest(option=option):
                text = await self.run_command(
                    f"memory peek 0xdf00 --bytecount 40{option}"
                )
                rows = [line.split("  ") for line in text.splitlines()]
                self.assertEqual(
                    [row[0] for row in rows], ["0xdf00", "0xdf10", "0xdf20"]
                )
                self.assertEqual(
                    bytes.fromhex("".join(line[8:55] for line in text.splitlines())),
                    expected,
                )

    async def test_large_reads(self):
        """More than one request is needed for these."""
        await self.start()
        self.handle.memory[0xF000:0xF400] = bytes(range(256)) * 4
        for option in ("", " --ep0"):
            text = await self.run_command(
                f"memory peek 0xf000 --bytecount 1000{option}"
            )
            data = "".join(line[8:55] for line in text.splitlines())
            self.assertEqual(bytes.fromhex(data), (bytes(range(256)) * 4)[:1000])

    async def test_poke(self):
        """What is written is read back and shown."""
        await self.start()
        for text, expected in (
            ("memory poke 0xf000 deadbeef", b"\xde\xad\xbe\xef"),
            ("memory poke 0xf000 'text:hi'", b"hi"),
            (f"memory poke 0xf000 {'5a' * 600}", b"\x5a" * 600),
            ("memory poke8 0xf000 7", b"\7"),
            ("memory poke16 0xf000 0x1234", b"\x34\x12"),
        ):
            with self.subTest(command=text[:40]):
                result = await self.run_command(text)
                self.assertIn(expected[:16].hex(" "), result)
                size = len(expected)
                self.assertEqual(self.handle.memory[0xF000 : 0xF000 + size], expected)

    async def test_limits(self):
        """Ranges must fit into 64 KB, and flash cannot be written this way."""
        await self.start()
        for text, pattern in (
            ("memory peek 0xfff0 --bytecount 40", "would go beyond 0xffff"),
            ("memory poke 0xffff 0102", "would go beyond 0xffff"),
            ("memory poke16 0xffff 1", "would go beyond 0xffff"),
            ("memory peek 0x10000", "address must be 0 to 0xffff"),
            ("memory peek 0 --bytecount 0", "bytecount must be 1 to 65536"),
            ("memory poke8 0xf000 256", "0 to 255"),
        ):
            with self.subTest(command=text):
                await self.assert_refused(text, pattern)
        self.assertIn(
            "it may be read-only", await self.run_command("memory poke 0x100 01")
        )

    async def test_register_pokes_update_the_status(self):
        """The status bar follows a change that went around the radio commands."""
        await self.start()
        await self.run_command("memory poke 0xdf09 12147a")
        self.assertIn("| 433.920 MHz", self.app.describe_state())

    async def test_other_registers(self):
        """Interrupts and the USB address have commands of their own."""
        await self.start()
        text = await self.run_command("memory interrupts")
        self.assertRegex(text, r"^IEN0 +0x00  00000000\n")
        self.assertEqual(await self.run_command("dongle address"), "USB address: 5")


class RegisterTests(AppTestCase):
    """Radio registers by name."""

    async def test_list(self):
        """Every register is listed with its purpose."""
        await self.start()
        text = await self.run_command("register list")
        self.assertEqual(len(text.splitlines()), 2 + len(REGISTERS))
        self.assertRegex(text, r"PKTLEN +0xdf02 +0xff +Fixed length")

    async def test_get(self):
        """Names, addresses, and unnamed registers can be read."""
        await self.start()
        for name in ("MDMCFG2", "mdmcfg2", "0xdf0e"):
            with self.subTest(name=name):
                text = await self.run_command(f"register get {name}")
                self.assertIn("MDMCFG2 (0xdf0e): 0x01  00000001  Modulation", text)
                self.assertRegex(text, r"\[2:0\] SYNC_MODE +1  \(001\)")
        self.assertRegex(
            await self.run_command("register get 0xf000"),
            r"^0xf000: 0x[0-9a-f]{2}  [01]{8}$",
        )
        await self.assert_refused("register get NOTHING", "NOTHING|register")

    async def test_set(self):
        """The new value is read back, and named settings follow."""
        await self.start()
        text = await self.run_command("register set PKTLEN 77")
        self.assertIn("PKTLEN (0xdf02): 0x4d  01001101", text)
        text = await self.run_command("register setbits MDMCFG2 4 3 3 --suppress")
        self.assertRegex(text, r"\[6:4\] MOD_FORMAT +3")
        self.assertIn("ASK_OOK", self.app.describe_state())
        for text, pattern in (
            ("register set RSSI 1", "RSSI is a read-only status register"),
            ("register setbits MDMCFG2 6 3 3", "bit 8 is not one"),
            ("register setbits MDMCFG2 4 2 9", "9 does not fit into 2 bits"),
            ("register setbits MDMCFG2 8 1 1", "bitnum must be 0 to 7"),
        ):
            with self.subTest(command=text):
                await self.assert_refused(text, pattern)

    async def test_suggestions(self):
        """All names are suggested for reading, and writable ones for writing."""
        found = await self.complete("register get RS")
        self.assertEqual(found, {"RSSI": "Signal strength (read-only)"})
        self.assertNotIn("RSSI", await self.complete("register set RS"))
        self.assertIn("mdmcfg2", await self.complete("register setbits mdm"))


class AesTests(AppTestCase):
    """The AES coprocessor."""

    async def test_mode(self):
        """Mode and directions are written and shown in words."""
        await self.start()
        self.assertRegex(await self.run_command("aes status"), r"^AES +off\n")
        for text, value in (
            ("aes set mode", 0x0E),
            ("aes set mode ECB --inbound off", 0x4C),
            ("aes set mode CTR --inbound encrypt --outbound decrypt", 0x3B),
        ):
            with self.subTest(command=text):
                self.assertRegex(await self.run_command(text), r"^AES +on\n")
                self.assertEqual(self.handle.aes, value)
        self.assertRegex(
            await self.run_command("aes status"),
            r"Mode +CTR .*\nReceived packets +encrypt\nSent packets +decrypt",
        )
        await self.run_command("aes off")
        self.assertEqual(self.handle.aes, 0x30)
        self.assertRegex(await self.run_command("aes status"), r"^AES +off\n")

    async def test_modes_that_the_firmware_gets_wrong(self):
        """Only CBC and its authentication code follow the standard."""
        await self.start()
        for mode, note in (
            ("CBC", None),
            ("CBCMAC", None),
            ("ECB", "Note: .*last 16 bytes"),
            ("CFB", "Note: .*this mode wrong"),
        ):
            text = await self.run_command(f"aes set mode {mode}")
            with self.subTest(mode=mode):
                self.assertRegex(text, note or "^AES")
                self.assertEqual("Note" in text, bool(note))

    async def test_a_key_after_a_stream_mode_is_refused(self):
        """It would hang the firmware, also when the dongle was started again."""
        await self.start("aes set key", "aes set mode CTR", "radio xmit 01", "aes off")
        for text in ("aes set key", "aes set iv", f"dongle send NIC 8 {'00' * 16}"):
            await self.assert_refused(text, "dongle reset")
        self.assertFalse(self.handle.hung)
        with simulated() as (first, handle):
            first.setAESmode(self.handle.aes)
            first.close()
            second = Dongle(handle)
            with self.assertRaisesRegex(CommandError, "dongle reset"):
                second.setAESiv()
            second.close()
        await self.run_all("dongle reset", "aes set key", "aes set mode ECB")
        await self.run_all("radio xmit 01", "aes set key")

    async def test_keys_stay_out_of_the_history(self):
        """A key is sent to the dongle and written nowhere."""
        await self.start("aes set key 000102030405060708090a0b0c0d0e0f", "aes set iv")
        history = await self.run_command("project history")
        self.assertNotIn("aes set", history)
        self.assertIn("dongle start sim", history)
        await self.assert_refused("aes set key 0011", "exactly 16 bytes, not 2")


class HopTests(AppTestCase):
    """Frequency hopping."""

    def test_channel_lists(self):
        """Lists have ranges in both directions, and are shown the same way."""
        for text, expected in (
            ("1,5,9-13", (1, 5, 9, 10, 11, 12, 13)),
            ("3-1", (3, 2, 1)),
            ("0x10", (16,)),
        ):
            self.assertEqual(ChannelList(text), expected)
        self.assertEqual(str(ChannelList("1,2,3,7,8")), "1-3,7,8")
        self.assertEqual(ChannelList((1, 2, 3, 1, 2)).cycle, (1, 2, 3))
        self.assertEqual(ChannelList((4,) * 5).cycle, (4,))
        for text in ("", "a", "256", "-1", "1,,2", "0-255", "0-99999999999"):
            with self.subTest(text=text), self.assertRaises(CommandValidationError):
                ChannelList(text)

    async def test_setup(self):
        """List, timing, and state are set and read back."""
        await self.start("modem set chanspc 100k")
        text = await self.run_command("hop set channels 1,5,9-13")
        self.assertIn("Channels: 1,5,9-13  (7 channels)", text)
        self.assertEqual(bytes(self.handle.channels[:7]), bytes([1, 5, *range(9, 14)]))
        text = await self.run_command("hop set period 100")
        self.assertRegex(text, r"^Period: 98\.304 ms on each channel  \(nearest step")
        text = await self.run_command("hop set threshold 3")
        self.assertRegex(text, r"^Threshold: 3 cycles per channel, 49\.152 ms each\n")
        await self.run_command("hop set state NONHOPPING")
        status = await self.run_command("hop status")
        self.assertRegex(status, r"Hopping +no\nState +NONHOPPING")
        self.assertRegex(status, r"Channels +1,5,9-13\nRound +7 hops over 7 channels")
        for line in (await self.run_command("hop get")).splitlines():
            self.assertIn(line, status)
        self.assertEqual(
            await self.run_command("hop get channels"), "Channels  1,5,9-13"
        )

    async def test_hopping(self):
        """Packets are queued while the radio hops, and sent on the next channel."""
        await self.start("packet set flen", "hop set channels 0-24")
        await self.assert_refused("hop xmit 0102", "hopping|SYNCHED|state")
        text = await self.run_all("hop set state SYNCHED", "hop start")
        self.assertRegex(text, r"^Hopping: 0-24, \d+")
        self.assertRegex(
            await self.run_command("hop xmit 0102"),
            r"^TX .*  0102  \|\.\.\|$",
        )
        self.assertIn("hopping", self.app.describe_state())
        await self.assert_refused("radio xmit 0102", "hop xmit|hop stop")
        text = await self.run_command("hop stop")
        self.assertIn("Hopping stopped on", text)
        await self.run_command("radio xmit 0304")
        self.assertIn("0102", await self.run_command("capture show traffic-1"))

    async def test_periods_that_leave_no_time_to_send(self):
        """A note says from which period on packets fit into the timer's cycles."""
        await self.start("packet set flen 28", "modem set drate 38.4k")
        text = await self.run_command("hop set period 100")
        self.assertRegex(text, r"takes \d+ ms, but a timer cycle only 16 ms")
        period = re.search(r"hop set period (\d+)", text)[1]
        self.assertNotIn("Note", await self.run_command(f"hop set period {period}"))
        self.assertNotIn("Note", await self.run_command("hop set state SYNCHED"))
        self.assertIn(
            "hop set threshold 3", await self.run_command("hop set threshold 2")
        )
        await self.run_command("packet set vlen 28")
        self.assertNotIn("Note", await self.run_command("hop set period 100"))

    async def test_moving_by_hand(self):
        """The radio goes to the next channel, or to any."""
        await self.start("modem set chanspc 200k", "hop set channels 0-24")
        self.assertRegex(
            await self.run_command("hop next"), r"^Channel: 1, 902\.19\d+ MHz"
        )
        self.assertRegex(
            await self.run_command("hop change 7"), r"^Channel: 7, 903\.39\d+ MHz"
        )
        self.assertEqual(await self.run_command("radio get channel"), "Channel: 7")

    async def test_waiting_for_a_network(self):
        """Synchronizing waits on one channel until told to stop."""
        await self.start("hop sync")
        self.assertRegex(await self.run_command("hop status"), r"State +SYNCHING")
        await self.run_command("hop stop")
        self.assertRegex(await self.run_command("hop status"), r"State +NONHOPPING")

    async def test_listening_while_hopping(self):
        """Received packets are shown while the firmware changes channels."""
        await self.start("packet set flen 20", "hop start", "radio listen")
        self.handle.inject(b"\1\2")
        await self.until("  0102  ")
        await asyncio.sleep(0)
        await self.run_command("radio stop")


if __name__ == "__main__":
    unittest.main()
