"""Parsing of typed values, payload notations, and completion helpers."""

import unittest
from types import SimpleNamespace

import rflib
from ctui import CommandValidationError, CompletionItem, HexBytes

from ctrfcat import options, registers
from ctrfcat.payloads import AesBlock, Payload, ascii_view, bit_text, hex_lines
from ctrfcat.suggestions import Choice, Suggestions, matching, measured, switch
from ctrfcat.units import (
    Baud,
    Byte,
    Count,
    Frequency,
    Hertz,
    Milliseconds,
    Seconds,
    SignedHertz,
    SyncWord,
    Word,
    format_baud,
    format_frequency,
    format_hertz,
)


def context(word="", **arguments):
    """Return the parts of a CompletionContext that providers read."""
    return SimpleNamespace(word=word, arguments=arguments, app=None)


class UnitTests(unittest.TestCase):
    """A misread unit would tune the radio somewhere else, so notation matters."""

    def test_frequencies_accept_every_usual_notation(self):
        """Hz, scientific notation, suffixes, and bare MHz mean the same thing."""
        for text in ("433920000", "433.92M", "433.92MHz", "433.92", "433920k"):
            with self.subTest(text=text):
                self.assertAlmostEqual(Frequency(text), 433.92e6)
        self.assertAlmostEqual(Frequency("4.3392e8"), 433.92e6)

    def test_other_units(self):
        """Rates, widths, and times accept their suffixes."""
        self.assertEqual(Baud("4.8k"), 4800)
        self.assertEqual(Baud("4800"), 4800)
        self.assertEqual(Hertz("325kHz"), 325000)
        self.assertEqual(SignedHertz("-5k"), -5000)
        self.assertEqual(Milliseconds("400"), 400)
        self.assertEqual(Milliseconds("2s"), 2000)
        self.assertEqual(Seconds("500ms"), 0.5)

    def test_bad_quantities_explain_the_notation(self):
        """Rejected text names an example instead of a Python type."""
        for kind, text in (
            (Frequency, "abc"),
            (Frequency, "-433"),
            (Hertz, "nan"),
            (Baud, "inf"),
            (Seconds, ""),
        ):
            with self.subTest(kind=kind.__name__, text=text):
                with self.assertRaises(CommandValidationError) as caught:
                    kind(text)
                self.assertIn("must look like", str(caught.exception))

    def test_integers_accept_prefixes_and_check_limits(self):
        """Hexadecimal and binary work, and each type keeps its range."""
        self.assertEqual(Byte("0xff"), 255)
        self.assertEqual(Word("0b11"), 3)
        for kind, text in ((Byte, "256"), (Byte, "-1"), (Count, "0"), (Word, "x")):
            with self.subTest(kind=kind.__name__, text=text):
                with self.assertRaises(CommandValidationError):
                    kind(text)

    def test_sync_words_are_always_hexadecimal(self):
        """0C4E, 0x0c4e, and all-digit words such as 2020 are read as hex."""
        self.assertEqual(SyncWord("0C4E"), 0x0C4E)
        self.assertEqual(SyncWord("0x0c4e"), 0x0C4E)
        self.assertEqual(SyncWord("2020"), 0x2020)
        with self.assertRaises(CommandValidationError):
            SyncWord("12345")

    def test_formatting(self):
        """Frequencies show single Hz, because tuning steps are below 1 kHz."""
        self.assertEqual(format_frequency(433.92e6), "433.920000 MHz")
        self.assertEqual(format_hertz(93750), "93.75 kHz")
        self.assertEqual(format_baud(4800), "4.8 kBd")


class PayloadTests(unittest.TestCase):
    """Payload notations and their display."""

    def test_notations(self):
        """Hex with separators, text, and bits all become bytes."""
        for text in ("deadbeef", "DE:AD:BE:EF", "de ad be ef", "de-ad-be-ef"):
            with self.subTest(text=text):
                self.assertEqual(Payload(text), b"\xde\xad\xbe\xef")
        self.assertEqual(Payload("text:HALLO"), b"HALLO")
        self.assertEqual(Payload("bits:1110 1000"), b"\xe8")
        self.assertEqual(Payload("a53c"), HexBytes("a53c"))
        self.assertEqual(Payload("0xbe 0b10101100 0d10"), b"\xbe\xac\x0a")

    def test_hex_may_start_like_a_prefix(self):
        """Every byte that a payload can begin with is read as it is shown."""
        for first in range(256):
            for data in (bytes([first]), bytes([first, 1]), bytes([first, 0x22, 0xD0])):
                for separator in ("", " ", ":", "-", "_"):
                    text = data.hex(separator) if separator else data.hex()
                    self.assertEqual(Payload(text), data, text)

    def test_bad_payloads(self):
        """Half bytes and other characters are rejected."""
        for text in ("abc", "0b1", "0d1", "xyz", "a:b", "bits:12", ""):
            with self.subTest(text=text), self.assertRaises(CommandValidationError):
                Payload(text)

    def test_aes_blocks_are_sixteen_bytes(self):
        """A key of any other length never reaches the dongle."""
        self.assertEqual(len(AesBlock("00" * 16)), 16)
        with self.assertRaises(CommandValidationError):
            AesBlock("00" * 15)

    def test_display(self):
        """Views escape control bytes and wrap long payloads."""
        self.assertEqual(ascii_view(b"A\x00\x1b[31m\xff"), "A..[31m.")
        self.assertEqual(bit_text(b"\xa5"), "10100101")
        self.assertEqual(hex_lines(b"Hi"), ["4869  |Hi|"])
        first, second = hex_lines(bytes(40), 32)
        self.assertEqual(first.index("|"), second.index("|"))


class SuggestionTests(unittest.IsolatedAsyncioTestCase):
    """Completion explains every value and never rewrites submitted text."""

    def test_choices_accept_rfcat_names_and_common_spellings(self):
        """Constants with rflib's prefix and any letter case are understood."""
        for text in ("ASK_OOK", "ask-ook", "MOD_ASK_OOK", "ook"):
            with self.subTest(text=text):
                choice = options.Modulation(text)
                self.assertEqual((str(choice), choice.value), ("ASK_OOK", 0x30))
        self.assertEqual(options.SyncMode("3").value, 3)
        with self.assertRaises(CommandValidationError) as caught:
            options.Modulation("QAM")
        self.assertIn("2FSK, GFSK, ASK_OOK, 4FSK, MSK", str(caught.exception))

    def test_every_option_has_a_description(self):
        """No finite list offers an unexplained value."""
        lists = [item for item in vars(options).values() if isinstance(item, type)]
        for choice in lists:
            if not issubclass(choice, Choice) or choice is Choice:
                continue
            with self.subTest(choice=choice.__name__):
                self.assertTrue(choice.options)
                for option in choice.options:
                    self.assertGreater(len(option.help), 5, option.name)
                    self.assertEqual(choice(option.name).value, option.value)
        for table in (
            options.FREQUENCIES,
            options.DATA_RATES,
            options.DEVIATIONS,
            options.SPACINGS,
            options.SYNC_WORDS,
        ):
            for text, description in table:
                self.assertGreater(len(description), 5, text)

    def test_matching_follows_the_typed_case(self):
        """Suggestions keep the user's case, because ctui filters by it."""
        items = [CompletionItem("ASK_OOK", "help")]
        self.assertEqual([item.value for item in matching("ask", items)], ["ask_ook"])
        self.assertEqual([item.value for item in matching("ASK", items)], ["ASK_OOK"])
        self.assertEqual(matching("fsk", items), [])

    async def test_measured_shows_how_a_number_is_read(self):
        """Typing 433.9 is answered with its meaning before it is sent."""
        provide = measured(Frequency, format_frequency, options.FREQUENCIES)
        items = await provide(context("433.9"))
        self.assertEqual(items[0].help, "= 433.900000 MHz")
        self.assertEqual(items[1].value, "433.92M")
        self.assertEqual((await provide(context("zzz"))), [])

    async def test_suggestions_may_be_asynchronous(self):
        """Providers that search USB or a database are awaited."""

        async def provider(_context):
            """Return one item."""
            return [CompletionItem("one", "first")]

        self.assertEqual(len(await Suggestions(provider)(context("o"))), 1)

    def test_switch(self):
        """On and off each say what they do."""
        items = switch("Enable it", "Disable it")(context("o"))
        self.assertEqual([item.value for item in items], ["on", "off"])
        self.assertEqual(items[1].help, "Disable it")


class ConstantTests(unittest.TestCase):
    """Values must agree with the constants of the installed rflib."""

    def test_options_match_rflib(self):
        """Each option maps to the constant of the same name."""
        for choice, prefix, names in (
            (options.Modulation, "MOD_", {}),
            (options.SyncMode, "SYNCM_", {}),
            (options.Preamble, "MFMCFG1_NUM_PREAMBLE_", {}),
            (options.BitSyncLimit, "BSCFG_BS_LIMIT_", {}),
            (options.AesMode, "ENCCS_MODE_", {}),
            (options.HopState, "FHSS_STATE_", {}),
            (options.UsbApp, "APP_", {}),
            (options.RadioMode, "RFST_S", {}),
            (
                options.AddressCheck,
                "ADR_CHK_",
                {
                    "off": "NONE",
                    "match": "NO_BRDCST",
                    "match-00": "0_BRDCST",
                    "match-00-ff": "0_255_BRDCST",
                },
            ),
        ):
            for option in choice.options:
                name = prefix + names.get(option.name, option.name.upper())
                if not hasattr(rflib, name):
                    name = prefix + option.name
                with self.subTest(constant=name):
                    self.assertEqual(getattr(rflib, name), option.value)
        aes = options.AesMode("CBC").value | options.Inbound("decrypt").value
        aes |= options.Outbound("encrypt").value
        self.assertEqual(aes, rflib.AES_CRYPTO_DEFAULT)

    def test_usb_commands_match_rflib(self):
        """Command names in the raw USB suggestions exist with that number."""
        for app, commands in options.USB_COMMANDS.items():
            for number, (name, use) in commands.items():
                with self.subTest(command=name):
                    self.assertTrue(use)
                    command = options.UsbCommand(name.lower())
                    self.assertEqual((command, command.app), (number, app))
                    # rflib defines no constants for some commands it does not use.
                    self.assertEqual(getattr(rflib, name, number), number)
        self.assertEqual(options.UsbCommand("0x82"), rflib.SYS_CMD_PING)
        self.assertIsNone(options.UsbCommand("130").app)
        for text in ("256", "-1", "PING", ""):
            with self.subTest(text=text), self.assertRaises(CommandValidationError):
                options.UsbCommand(text)

    def test_registers_match_rflib(self):
        """Names and addresses agree with rflib's register constants."""
        for register in registers.REGISTERS:
            with self.subTest(register=register.name):
                self.assertEqual(getattr(rflib, register.name), register.address)
                self.assertTrue(register.help)
        self.assertEqual(len(rflib.RadioConfig()), registers.SIZE)

    def test_register_names(self):
        """Registers are found by name or address, and reads know the fields."""
        register = registers.RegisterName("mdmcfg2").register
        self.assertEqual(register.name, "MDMCFG2")
        self.assertEqual(
            registers.RegisterName(hex(register.address)), register.address
        )
        values = {item.name: item.extract(0x33) for item in register.fields}
        self.assertEqual(values["MOD_FORMAT"], 3)
        with self.assertRaises(CommandValidationError):
            registers.RegisterName("NOSUCH")


if __name__ == "__main__":
    unittest.main()
