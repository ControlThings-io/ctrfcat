"""Rules that hold for every command: arguments, suggestions, and help pages."""

import inspect
import re
import shlex
import unittest
from pathlib import Path
from types import UnionType
from typing import get_args, get_origin

from ctui import CommandNotFound, CommandValidationError, PathCompleter
from support import AppTestCase, typed

from ctrfcat.component_help import OVERVIEWS
from ctrfcat.core import PROJECT_CHANGES
from ctrfcat.registers import RegisterName
from ctrfcat.suggestions import Choice, Suggestions

# Parameters that Command.execute has for itself.
RESERVED = {"self", "app", "raw_input"}
# rflib gives these a default, but they are the value that the command is about.
OPTIONAL_VALUES = {
    "aes set iv": "iv",
    "aes set key": "key",
    "aes set mode": "mode",
    "bits decode": "code",
    "bits encode": "code",
    "bits shift": "count",
    "dongle send": "data",
    "dongle start": "device",
    "hop get": "setting",
    "modem get": "setting",
    "modem set chanspc": "chanspc",
    "packet get": "setting",
    "packet set flen": "flen",
    "packet set vlen": "maxlen",
    "radio config diff": "other",
    "radio config raw": "data",
    "radio get": "setting",
    "radio lowball": "level",
    "rfcat": "method",
}


class SyntaxTests(AppTestCase):
    """The same rules for all commands, also for those added later."""

    def own_commands(self) -> dict:
        """Return the commands that are not part of ctui."""
        return {
            name: item
            for name, item in self.app.commands.commands.items()
            if name.split()[0] not in ("help", "exit", "project")
        }

    def parameters(self):
        """Yield command name, parameter, and argument for every parameter."""
        for name, item in self.own_commands().items():
            for parameter in item.parameters:
                yield name, parameter, item.arguments.get(parameter.name)

    async def test_names_do_not_collide_with_ctui(self):
        """ctui passes its own values to commands by name."""
        for name, parameter, _ in self.parameters():
            with self.subTest(command=name, parameter=parameter.name):
                self.assertNotIn(parameter.name, RESERVED)

    async def test_everything_is_explained(self):
        """Commands and arguments have short descriptions in one style."""
        for name, item in self.own_commands().items():
            with self.subTest(command=name):
                first = item.desc
                self.assertRegex(first, r"^[A-Z].*\.$")
                self.assertLessEqual(len(first), 79)
        for name, parameter, argument in self.parameters():
            with self.subTest(command=name, parameter=parameter.name):
                self.assertTrue(argument and argument.help)
                self.assertRegex(argument.help, r"^[A-Z0-9].*([^.]|\.\.\.)$")
                self.assertLessEqual(len(argument.help), 79)

    async def test_required_values_are_positional_and_options_have_flags(self):
        """What a method requires has a place, and what it can do has a name."""
        for name, parameter, argument in self.parameters():
            with self.subTest(command=name, parameter=parameter.name):
                if parameter.default is inspect.Parameter.empty:
                    self.assertFalse(argument.flags)
                elif OPTIONAL_VALUES.get(name) == parameter.name:
                    self.assertFalse(argument.flags)
                else:
                    flag = parameter.name.replace("_", "-")
                    self.assertEqual(argument.flags, (f"--{flag}",))

    async def test_finite_options_are_suggested(self):
        """Every argument with a fixed list of values offers it, with meanings."""
        checked = 0
        for name, parameter, argument in self.parameters():
            kind = plain(self.app.commands.commands[name].hints[parameter.name])
            choice = isinstance(kind, type) and issubclass(kind, Choice)
            if not choice and (kind is not bool or argument.flags):
                continue
            with self.subTest(command=name, parameter=parameter.name):
                lead = await self.lead(name, parameter)
                found = await self.complete(lead)
                # A command may continue here as well, such as lowball restore.
                found.pop("restore", None)
                expected = (
                    [option.name for option in kind.options]
                    if choice
                    else ["on", "off"]
                )
                self.assertEqual(list(found), expected)
                for text, help_text in found.items():
                    self.assertGreater(len(help_text), 4, text)
                checked += 1
        self.assertGreater(checked, 40)

    async def lead(self, name: str, parameter) -> str:
        """Return a command up to the place of a parameter."""
        words = [name]
        for other in self.app.commands.commands[name].parameters:
            if other.name == parameter.name:
                break
            if self.app.commands.commands[name].arguments[other.name].flags:
                continue
            kind = plain(self.app.commands.commands[name].hints[other.name])
            choice = isinstance(kind, type) and issubclass(kind, Choice)
            words.append(kind.options[0].name if choice else EXAMPLES[other.name])
        flags = self.app.commands.commands[name].arguments[parameter.name].flags
        return " ".join([*words, *flags, ""])

    async def test_every_suggestion_has_a_meaning(self):
        """Open values are suggested with descriptions as well."""
        await self.start("radio listen --duration 0.1")
        await self.idle()
        self.handle.inject(b"\1\2\3")
        await self.run_command("radio recv")
        for name, parameter, argument in self.parameters():
            if not argument.completer or type(argument.completer) is PathCompleter:
                continue
            with self.subTest(command=name, parameter=parameter.name):
                lead = await self.lead(name, parameter)
                for text, help_text in (await self.complete(lead)).items():
                    self.assertGreater(len(help_text), 4, text)

    async def test_suggested_values_are_accepted(self):
        """Every value that completion offers can be parsed."""
        await self.start()
        for name, parameter, argument in self.parameters():
            if not argument.completer or type(argument.completer) is PathCompleter:
                continue
            kind = plain(self.app.commands.commands[name].hints[parameter.name])
            if kind in (bool, str):
                continue
            with self.subTest(command=name, parameter=parameter.name):
                for text in await self.complete(await self.lead(name, parameter)):
                    # Hints insert nothing, and lowball restore is a command.
                    if text not in ("", "restore"):
                        kind(text)

    async def test_open_values_are_never_replaced(self):
        """ctui expands unique prefixes of choices, which must not touch data."""
        await self.start()
        self.handle.inject(bytes.fromhex("48414c4c4f"))
        await self.run_command("radio recv")
        for text, sent in (("48", "48"), ("48414c", "48414c")):
            result = await self.run_command(f"radio xmit {text}")
            self.assertIn(f"  {sent}  |", result)
        await self.run_command("radio set freq 433.9")
        self.assertIn("433.899", await self.run_command("radio get freq"))
        for name, parameter, argument in self.parameters():
            if not argument.completer:
                continue
            kind = plain(self.app.commands.commands[name].hints[parameter.name])
            finite = kind in (bool, RegisterName) or (
                isinstance(kind, type) and issubclass(kind, Choice)
            )
            with self.subTest(command=name, parameter=parameter.name):
                self.assertTrue(
                    finite
                    or isinstance(argument.completer, Suggestions)
                    or type(argument.completer) is PathCompleter
                )

    async def test_choices_expand_and_ignore_case(self):
        """The first letters of a choice are enough, in any case."""
        await self.start()
        for text, expected in (
            ("ask", "ASK_OOK"),
            ("OOK", "ASK_OOK"),
            ("mod_gfsk", "GFSK"),
            ("2-FSK", "2FSK"),
            ("Ms", "MSK"),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    await self.run_command(f"modem set modulation {text}"),
                    f"Modulation: {expected}",
                )
        self.assertEqual(
            list(await self.complete("modem set modulation a")), ["ask_ook"]
        )
        self.assertEqual(
            list(await self.complete("modem set modulation A")), ["ASK_OOK"]
        )

    async def test_mistakes_name_the_alternatives(self):
        """A wrong choice lists the right ones."""
        await self.assert_refused(
            "modem set modulation am", "one of: 2FSK, GFSK, ASK_OOK, 4FSK, MSK"
        )
        await self.assert_refused("packet set crc maybe", "crc|enable|bool")

    async def test_confirmations_can_be_skipped_with_a_flag(self):
        """Commands ask only where the radio could disturb others or data is lost."""
        for name, item in self.own_commands().items():
            self.assertIsNone(item.confirmation, name)
        with_flag = {
            name
            for name, parameter, _ in self.parameters()
            if parameter.name == "confirm"
        }
        self.assertEqual(
            with_flag,
            {
                "capture delete",
                "capture replay",
                "dongle bootloader",
                "radio config delete",
                "radio set mode",
                "radio strobe",
                "radio testtx",
                "radio xmit",
            },
        )

    async def test_ctui_commands_say_how_to_confirm(self):
        """On the command line, their question alone would leave users puzzled."""
        await self.assert_refused("exit", "Add confirm at the end to approve")
        await self.run_command("project create old")
        await self.run_command("project create new")
        await self.assert_refused("project delete old", "Add confirm at the end")
        await self.run_command("project delete old confirm")


EXAMPLES = {
    "addr": "0xdf00",
    "application": "SYSTEM",
    "bitnum": "0",
    "bitsz": "1",
    "channels": "1",
    "cmd": "SYS_CMD_PING",
    "data": "0102",
    "device": "sim",
    "drate": "4800",
    "key": "00",
    "name": "last",
    "path": "x.json",
    "register": "PKTLEN",
    "start": "0",
}


def plain(annotation):
    """Return the type of a single value for an annotation."""
    if isinstance(annotation, UnionType):
        annotation = get_args(annotation)[0]
    if get_origin(annotation) is list:
        annotation = get_args(annotation)[0]
    return annotation


class HelpTests(AppTestCase):
    """Overview pages and generated references."""

    async def test_every_group_has_an_overview(self):
        """The first word of a command alone opens a page about it."""
        groups = {
            name.split()[0]
            for name in self.app.commands.commands
            if name.split()[0] not in ("help", "exit", "project", "rfcat")
        }
        self.assertEqual(groups, set(OVERVIEWS))
        for group in groups:
            with self.subTest(group=group):
                self.assertEqual(await self.run_command(group), OVERVIEWS[group])

    async def test_overviews_fit_a_small_window(self):
        """Popups have room for 74 columns in an 80-column terminal."""
        for group, text in OVERVIEWS.items():
            for line in text.splitlines():
                with self.subTest(group=group, line=line):
                    self.assertLessEqual(len(line), 79)

    async def test_overview_examples_work(self):
        """The examples of a page run in their order after dongle start."""
        checked = 0
        for group, text in OVERVIEWS.items():
            await self.start()
            if group == "capture":
                await self.run_command("project create examples")
                await self.run_command("radio listen")
                for number in range(4):
                    self.handle.inject(bytes([number, 1, 2]))
                await self.until("  4  .*030102")
                await self.run_command("radio stop")
            for line in text.split("\n\n")[1].splitlines():
                with self.subTest(command=line):
                    await self.try_example(line)
                    checked += 1
            await self.run_command("packet set endec none")
            if self.app.connection.connected:
                await self.run_command("dongle stop")
        self.assertGreater(checked, 60)

    async def try_example(self, line: str) -> None:
        """Run one example; time limits are shortened, and jobs hear a packet."""
        command, _ = self.app.commands.resolve(line)
        self.assertTrue(line.startswith(command.name))
        if line == "dongle start":
            # This needs hardware, and the next example starts the simulator.
            await self.run_command("dongle stop")
            return
        line = line.replace("garage.json", typed(Path(self.directory) / "garage.json"))
        await self.run_command(line.replace("--duration 30", "--duration 0.2"))
        if self.app.jobs.running and "listen" in line:
            self.handle.inject(b"\1\2\3\4")
            await self.until("01020304")
        await self.run_command("radio stop")

    async def test_help_lists_choices(self):
        """The reference explains the words that an argument accepts."""
        text = await self.run_command("help modem set modulation")
        self.assertIn("Choices for modulation:\n  2FSK     Two-tone", text)
        text = await self.run_command("help radio set cca")
        for name in ("mode", "--absthresh", "--relthresh", "--magn"):
            self.assertIn(f"\nChoices for {name}:\n", text)
        text = await self.run_command("help packet set crc")
        self.assertIn("Choices for enable:\n  on   Append", text)
        self.assertTrue(text.rstrip().endswith("."))

    async def test_help_for_every_command(self):
        """Every reference can be generated, and names all arguments."""
        for name, item in self.app.commands.commands.items():
            with self.subTest(command=name):
                text = await self.run_command(f"help {name}")
                self.assertTrue(text.startswith(f"Help: {name}\n"))
                for parameter in item.parameters:
                    argument = item.arguments.get(parameter.name)
                    label = argument.flags[0] if argument and argument.flags else ""
                    self.assertIn(label or parameter.name.upper(), text)

    async def test_hints_show_readable_types(self):
        """Types appear as words, not as Python expressions."""
        for name in self.app.commands.commands:
            text = await self.run_command(f"help {name}")
            with self.subTest(command=name):
                self.assertNotRegex(text, r"ctrfcat\.|<class|\| None")


class ResolutionTests(AppTestCase):
    """Abbreviated commands, and what cannot be one."""

    def resolved(self, text: str) -> tuple[str, str]:
        """Return the command name and the rest for some input."""
        command, rest = self.app.commands.resolve(text)
        return command.name, rest

    async def test_abbreviations(self):
        """The beginning of each word is enough while it is unique."""
        for text, expected in (
            ("radio stat", ("radio status", "")),
            ("ra set freq 433.92M", ("radio set freq", "433.92M")),
            ("mo se mo ask", ("modem set modulation", "ask")),
            ("do star sim", ("dongle start", "sim")),
            ("pack get", ("packet get", "")),
            ("ca li", ("capture list", "")),
            ("radio conf sa x", ("radio config save", "x")),
            ("  radio   xmit  aa", ("radio xmit", "aa")),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.resolved(text), expected)

    async def test_exact_words_win(self):
        """A complete name is never ambiguous."""
        for text, expected in (
            ("radio", ("radio", "")),
            ("radio config", ("radio config", "")),
            ("radio lowball", ("radio lowball", "")),
            ("radio lowball 1", ("radio lowball", "1")),
            ("radio lowball restore", ("radio lowball restore", "")),
            ("dongle codes", ("dongle codes", "")),
            ("dongle codes clear", ("dongle codes clear", "")),
            ("memory poke 0xdf00 01", ("memory poke", "0xdf00 01")),
        ):
            with self.subTest(text=text):
                self.assertEqual(self.resolved(text), expected)

    async def test_ambiguous_and_unknown_words(self):
        """The message tells which commands were possible."""
        for text, pattern in (
            ("dongle st", "ambiguous.*dongle start, dongle status, dongle stop"),
            ("m", "ambiguous.*memory, modem"),
            ("radio fly", "Unknown command: radio fly. Try radio: "),
            ("radio liste-n", "Try radio: listen"),
            ("modem set drat3 4800", "Try modem set: drate"),
            ("raido", "Unknown command: raido. Did you mean radio"),
        ):
            with (
                self.subTest(text=text),
                self.assertRaisesRegex(CommandNotFound, pattern),
            ):
                self.resolved(text)

    async def test_negative_numbers(self):
        """A minus sign before a number is not an option."""
        await self.start()
        for text in ("-5k", "-1500", "-.9k"):
            with self.subTest(text=text):
                result = await self.run_command(f"radio set fsoffset {text}")
                self.assertIn("Frequency offset: -", result)
        self.assertEqual(self.resolved("modem set drate -4800")[1], "-- -4800")
        await self.assert_refused("modem set drate -4800", "data rate|must")

    async def test_project_commands_still_work(self):
        """The commands that ctui brings along resolve the same way."""
        self.assertEqual(self.resolved("project history")[0], "project history")
        self.assertEqual(self.resolved("proj li")[0], "project list")
        for name in PROJECT_CHANGES:
            self.assertIn(name, self.app.commands.commands)


class CompletionTests(AppTestCase):
    """What appears while a command is typed."""

    async def test_groups_come_in_a_useful_order(self):
        """The menu begins with what is needed first."""
        found = [
            name
            for name in await self.complete("")
            if name not in ("help", "exit", "project")
        ]
        self.assertEqual(found[0], "dongle")
        self.assertLess(found.index("radio"), found.index("bits"))
        self.assertEqual(
            (await self.complete("ra"))["radio"],
            "Tune, listen, transmit, and explore.",
        )

    async def test_dongles(self):
        """Without hardware, Tab picks the simulated dongle."""
        found = await self.complete("dongle start ")
        self.assertEqual(next(iter(found)), "sim")

    async def test_numbers_show_how_they_are_read(self):
        """The meaning of a number appears before the command is sent."""
        for text, expected in (
            ("radio set freq 433.92", {"433.92": "= 433.920000 MHz"}),
            ("modem set drate 48", {"48": "= 48 Bd", "48k": "= 48 kBd"}),
            ("radio listen --duration 5m", {"5m": "= 5:00 min"}),
            ("radio xmit aa --repeat 3", {"3": "= 4 transmissions"}),
        ):
            with self.subTest(text=text):
                found = await self.complete(text)
                self.assertLessEqual(expected.items(), found.items())

    async def test_a_presets_number_is_not_offered_twice(self):
        """A complete preset shows its own description."""
        found = await self.complete("radio set freq 433.92M")
        self.assertNotIn("= 433.920000 MHz", found.values())

    async def test_current_values_in_get(self):
        """Suggested settings show what the radio uses now."""
        self.assertIn("frequency", (await self.complete("radio get "))["freq"].lower())
        await self.start("radio set freq 433.92M")
        found = await self.complete("radio get ")
        self.assertEqual(found["freq"], "Frequency: 433.920044 MHz")

    async def test_recent_payloads(self):
        """What was just received can be sent, the newest first."""
        await self.start()
        for payload in (b"\xaa\1", b"\xaa\2", b"\xaa\1"):
            self.handle.inject(payload)
            await self.run_command("radio recv")
        found = await self.complete("radio xmit ")
        self.assertEqual(list(found), ["aa01", "aa02"])
        self.assertRegex(found["aa01"], r"^rx \d\d:\d\d:\d\d\.\d{3}, 2 bytes$")

    async def test_power_depends_on_the_band(self):
        """Suggested power settings belong to the frequency."""
        await self.start("radio set freq 868.3M")
        found = await self.complete("radio set power ")
        self.assertEqual(found["0xc2"], "About 10 dBm from the chip at 868 MHz")
        await self.run_command("radio set freq 433.92M")
        self.assertIn("0xc0", await self.complete("radio set power "))

    async def test_filters_tell_whether_they_fit(self):
        """Filter widths say if the current signal passes."""
        await self.start("modem set drate 100k", "modem set deviatn 50k")
        found = await self.complete("modem set chanbw ")
        self.assertEqual(len(found), 16)
        self.assertEqual(found["750k"], "Fits the current signal")
        self.assertEqual(found["53.5714k"], "Narrower than the signal")

    async def test_commands_of_the_chosen_application(self):
        """Raw commands are those of the application before them."""
        self.assertIn("SYS_CMD_PING", await self.complete("dongle send SYSTEM "))
        found = await self.complete("dongle send NIC ")
        self.assertNotIn("SYS_CMD_PING", found)
        self.assertEqual(found["NIC_XMIT"], "0x02: Transmit up to 255 bytes")

    async def test_registers(self):
        """Only registers that can change are offered for writing."""
        self.assertIn("RSSI", await self.complete("register get "))
        self.assertNotIn("RSSI", await self.complete("register set "))

    async def test_quoted_input_is_completed(self):
        """Quotes around earlier arguments do not matter."""
        found = await self.complete(f"bits encode {shlex.quote('text:a b')} ")
        self.assertIn("manchester", found)


class ValueTypeTests(unittest.TestCase):
    """Annotations explain themselves in messages."""

    def test_choices_have_labels(self):
        """Every choice names itself in its error message."""
        for kind in Choice.__subclasses__():
            with self.subTest(kind=kind.__name__):
                self.assertNotEqual(kind.label, "value")
                with self.assertRaisesRegex(
                    CommandValidationError, re.escape(kind.label)
                ):
                    kind("nonsense!")


if __name__ == "__main__":
    unittest.main()
