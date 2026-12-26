"""The terminal, the command line, background jobs, and the map of RfCat's methods."""

import asyncio
import contextlib
import inspect
import io
import os
import re
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import rflib
from ctui import CommandError
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from support import PATIENCE, READ_TIMEOUT, AppTestCase, busy

from ctrfcat.app import RfcatApp
from ctrfcat.jobs import Job
from ctrfcat.rfcat_map import COMMANDS, LEFT_OUT
from ctrfcat.simulator import Gate, SimulatedDongle

F8 = "\x1b[19~"
RECEIVE, TRANSMIT = rflib.RFST_SRX, rflib.RFST_STX


class RfcatMapTests(AppTestCase):
    """Where each method of RfCat went."""

    def test_the_map_is_complete(self):
        """Every public method of the installed rflib has a command or a reason."""
        methods = {
            name
            for name, value in inspect.getmembers(rflib.RfCat, callable)
            if not name.startswith("_")
        }
        self.assertEqual(methods - set(COMMANDS) - set(LEFT_OUT), set())
        self.assertEqual(set(COMMANDS) & set(LEFT_OUT), set())

    async def test_every_entry_names_a_command(self):
        """The commands in the map exist, with every flag that it mentions."""
        for method, text in COMMANDS.items():
            with self.subTest(method=method):
                name = self.app.command_name(text)
                self.assertTrue(name, text)
                usage = self.app.format_help(name)
                for flag in re.findall(r"--[\w-]+", text):
                    self.assertIn(flag, usage)

    async def test_the_command(self):
        """Users find a method in any spelling, and learn why some are missing."""
        text = await self.run_command("rfcat")
        self.assertRegex(text, r"setMdmDRate +modem set drate\n")
        for name in ("setMdmDRate", "setmdmdrate", "'d.setMdmDRate(4800)'"):
            with self.subTest(name=name):
                text = await self.run_command(f"rfcat {name}")
                self.assertTrue(text.startswith("d.setMdmDRate: modem set drate\n"))
                self.assertIn("Usage: modem set drate", text)
        self.assertIn(
            "d.pokeReg is not available: current firmware ignores it",
            await self.run_command("rfcat pokeReg"),
        )
        await self.assert_refused("rfcat setMdmRate", "did you mean setMdmDRate")
        found = await self.complete("rfcat setMdmDR")
        self.assertEqual(found, {"setMdmDRate": "modem set drate"})


class CountingJob(Job):
    """Count in the background until stopped."""

    title = "Counting"
    exclusive = False
    failure: Exception | None = None
    cleaned = 0

    async def work(self):
        """Count, or fail as a test wants."""
        while not self.expired():
            if self.failure:
                raise self.failure
            self.done += 1
            await self.pause(0.001)

    async def finish(self):
        """Remember that the radio would have been restored."""
        self.cleaned += 1


class JobTests(AppTestCase):
    """The life of a background job."""

    async def test_limits(self):
        """A job ends at its count, after its time, or when asked."""
        await self.start()
        for options, reason in (
            ({"count": 5}, "count reached"),
            ({"duration": 0.02}, "time is up"),
        ):
            with self.subTest(reason=reason):
                job = CountingJob(self.app, **options)
                await self.app.jobs.start(job)
                self.assertEqual(self.app.jobs.find(CountingJob), job)
                await self.idle()
                self.assertEqual((job.reason, job.cleaned), (reason, 1))
                self.assertIn(f"Counting ended: {reason} (", self.shown)

    async def test_failures(self):
        """An error ends the job, is reported once, and cleans up."""
        await self.start()
        for error, text in (
            (CommandError("no luck"), "Counting ended: no luck ("),
            (KeyError("x"), "Counting ended: KeyError: 'x' ("),
        ):
            with self.subTest(error=error):
                job = CountingJob(self.app)
                job.failure = error
                await self.app.jobs.start(job)
                await self.idle()
                self.assertEqual((job.error, job.cleaned), (error, 1))
                self.assertIn(text, self.shown)

    async def test_a_job_that_cannot_start(self):
        """Nothing runs when the preparation fails, and cleaning up still happens."""
        await self.start()
        job = CountingJob(self.app)
        with patch.object(job, "prepare", side_effect=CommandError("not now")):
            with self.assertRaisesRegex(CommandError, "not now"):
                await self.app.jobs.start(job)
        self.assertEqual((self.app.jobs.running, job.cleaned), ([], 1))

    async def test_sharing_the_radio(self):
        """An exclusive job runs alone; of other jobs, one of each role may run."""
        await self.start()

        class Other(CountingJob):
            """A job with another role, which shares the radio."""

            role = "transmit"

        class Alone(CountingJob):
            """A job that needs the radio for itself."""

            title = "Alone"
            exclusive = True

        await self.app.jobs.start(CountingJob(self.app))
        await self.app.jobs.start(Other(self.app))
        for kind in (CountingJob, Alone):
            with self.assertRaisesRegex(CommandError, "Counting is running"):
                await self.app.jobs.start(kind(self.app))
        await self.app.jobs.stop()
        self.assertEqual(self.app.jobs.running, [])
        await self.app.jobs.start(Alone(self.app))
        with self.assertRaisesRegex(CommandError, "Alone is running"):
            await self.app.jobs.start(Other(self.app))

    async def test_stopping_nothing(self):
        """radio stop explains itself when nothing runs."""
        for text in ("radio stop", "dongle start sim", "radio stop"):
            result = await self.run_command(text)
        self.assertEqual(result, "Nothing is running")


class CommandLineTests(AppTestCase):
    """ctrfcat -c, where each command waits for the one before."""

    def devices(self):
        """Return a remote that is pressed often."""
        return [busy(Gate, 0.1)]

    async def test_a_session(self):
        """Received packets and results arrive on standard output in order."""
        status, stdout, stderr = await self.cli(
            "dongle start sim",
            "radio config load ook-433",
            "modem set drate 2400",
            "radio capture remote --count 2",
            "capture list",
        )
        self.assertEqual((status, stderr), (0, ""))
        lines = stdout.splitlines()
        self.assertEqual(lines[0], "Dongle STARTED: Simulated YARD Stick One")
        self.assertIn("Recording as remote. Ctrl-C ends it.", lines)
        self.assertRegex(
            stdout, r"\n   2  \d\d:\d\d:\d\d\.\d{3} (?s:.*)\nCapture ended: count"
        )
        self.assertRegex(lines[-1], r"^remote +2 ")

    async def test_errors(self):
        """The first error ends the run with status 2 and says where it is."""
        status, stdout, stderr = await self.cli(
            "dongle start sim", "radio set freq fast", "radio xmit 00"
        )
        self.assertEqual(status, 2)
        self.assertIn("radio set freq fast\n               ^\nError: ", stderr)
        self.assertNotIn("TX", stdout)

    async def test_missing_confirmation(self):
        """Without a dialog, the message names the flag."""
        status, _, stderr = await self.cli("dongle start sim", "radio set mode tx")
        self.assertEqual(status, 2)
        self.assertRegex(stderr, r"Error: Transmit an unmodulated carrier.*--confirm")

    async def test_a_failed_job(self):
        """Losing the dongle ends the run with an error."""
        running = asyncio.create_task(
            self.cli("dongle start sim", "radio listen", "capture list")
        )
        while not any(job.task for job in self.app.jobs.running):
            await asyncio.sleep(0.005)
        self.handle.unplug()
        status, stdout, stderr = await running
        self.assertEqual(status, 2)
        self.assertIn("Listen ended: the dongle was lost", stdout)
        self.assertIn("Error: ", stderr)
        self.assertNotIn("Name", stdout)

    async def test_files(self):
        """A file holds one command per line."""
        path = Path(self.directory) / "commands.txt"
        path.write_text("# practice\n\ndongle start sim\nradio get freq\n")
        await self.close_app(self.app)
        app = RfcatApp(data_dir=self.directory)
        output = io.StringIO()
        self.assertEqual(await app.run_cli(["-f", str(path)], stdout=output), 0)
        self.assertRegex(output.getvalue(), r"\nFrequency: 90\d\.\d+ MHz\n$")

    @unittest.skipIf(sys.platform == "win32", "Windows has no SIGINT for one process")
    def test_interrupting(self):
        """Ctrl-C ends a capture, which is then complete in the project."""
        with tempfile.TemporaryDirectory() as directory:
            environment = {**os.environ, "XDG_DATA_HOME": directory, "HOME": directory}
            command = [sys.executable, "-m", "ctrfcat"]
            with subprocess.Popen(
                [*command, "-c", "dongle start sim", "-c", "radio capture walk"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=environment,
            ) as process:
                for line in process.stdout:
                    if "Recording as walk" in line:
                        break
                process.send_signal(signal.SIGINT)
                stdout, stderr = process.communicate(timeout=20)
            self.assertEqual(process.returncode, 130, stderr)
            self.assertIn("Capture ended: interrupted", stdout)
            self.assertNotIn("Traceback", stderr)


class Terminal:
    """A running terminal interface with an injected keyboard."""

    def __init__(self, app, pipe):
        """Keep the application and its keyboard."""
        self.app = app
        self.pipe = pipe
        self._floats = app.app.layout.container.floats
        self._usual = len(self._floats)

    @property
    def text(self) -> str:
        """Return what the output window contains."""
        return self.app.layout.output_field.text

    @property
    def dialog(self) -> bool:
        """Return whether a dialog is open."""
        return len(self._floats) > self._usual

    async def wait(self, condition) -> None:
        """Wait until condition returns something true."""
        async with asyncio.timeout(PATIENCE):
            while not condition():
                await asyncio.sleep(0.005)

    async def enter(self, text: str, expected: str) -> None:
        """Type a command, and wait for its text in the output window."""
        self.pipe.send_text(f"{text}\n")
        await self.wait(lambda: expected in self.text)

    async def open_dialog(self, text: str) -> None:
        """Type a command that opens a dialog, and wait until it is drawn.

        Keys only reach the buttons of a dialog that has been drawn once.
        """
        self.pipe.send_text(f"{text}\n")
        await self.wait(lambda: self.dialog)
        drawn = self.app.app.render_counter
        self.app.app.invalidate()
        await self.wait(lambda: self.app.app.render_counter > drawn)

    async def answer(self, keys: str) -> None:
        """Send keys to a dialog, and wait until it is closed."""
        self.press(keys)
        await self.wait(lambda: not self.dialog)

    def press(self, keys: str) -> None:
        """Send keys that are not a command."""
        self.pipe.send_text(keys)


class WideOutput(DummyOutput):
    """A terminal without a screen, large enough for every table."""

    def get_size(self) -> Size:
        """Return the size of the terminal."""
        return Size(rows=40, columns=120)


class TerminalTests(unittest.IsolatedAsyncioTestCase):
    """Use the real interface with the keyboard."""

    @contextlib.asynccontextmanager
    async def terminal(self):
        """Run the interface with a simulated dongle, and quit it at the end."""
        ready = asyncio.Event()

        class TestApp(RfcatApp):
            """Tell the test when the interface accepts input."""

            async def on_ready(self):
                """Greet, then let the test continue."""
                await super().on_ready()
                ready.set()

        def simulator():
            """Return a dongle with a busy remote nearby."""
            return SimulatedDongle([busy(Gate, 0.1)])

        with (
            tempfile.TemporaryDirectory() as directory,
            create_pipe_input() as pipe,
            create_app_session(input=pipe, output=WideOutput()),
            patch("ctrfcat.dongle.READ_TIMEOUT", READ_TIMEOUT),
            patch("ctrfcat.discovery.SimulatedDongle", simulator),
        ):
            app = TestApp(data_dir=directory)
            running = asyncio.create_task(app.run_async())
            try:
                await asyncio.wait_for(ready.wait(), PATIENCE)
                yield Terminal(app, pipe)
                pipe.send_text("exit confirm\n")
                await asyncio.wait_for(running, PATIENCE)
                self.assertIsNone(app.connection.dongle)
            finally:
                if not running.done():
                    app.exit()
                    await running

    async def test_a_session(self):
        """Greeting, setup, listening, and the stop key work together."""
        async with self.terminal() as terminal:
            await terminal.wait(lambda: "ControlThings RFCat" in terminal.text)
            await terminal.enter("dongle start sim", "Dongle STARTED")
            await terminal.enter("radio config load ook-433", "Config loaded")
            await terminal.enter("radio listen", "Recording as listen-1")
            await terminal.wait(
                lambda: re.search(r"^   3  .*rx", terminal.text, re.MULTILINE)
            )
            self.assertRegex(terminal.app.describe_state(), r"Listen: \d+ received")
            await terminal.enter("radio get freq", "Frequency: 433.920")
            terminal.press("radio get")
            terminal.press(F8)
            await terminal.wait(lambda: "Listen ended: stopped" in terminal.text)
            self.assertEqual(terminal.app.layout.input_field.text, "radio get")
            terminal.press("\x03")

    async def test_dialogs(self):
        """Lists open over the output, and a carrier needs a yes."""
        async with self.terminal() as terminal:
            await terminal.enter("dongle start sim", "Dongle STARTED")
            before = terminal.text
            await terminal.open_dialog("register list")
            await terminal.answer("\r")
            self.assertEqual(terminal.text, before)
            handle = terminal.app.connection.dongle._handle
            for keys, mode in (("\t\r", RECEIVE), ("\r", TRANSMIT)):
                with self.subTest(keys=keys):
                    await terminal.open_dialog("radio set mode tx")
                    self.assertEqual(handle.mode, RECEIVE)
                    await terminal.answer(keys)
                    await terminal.wait(lambda mode=mode: handle.mode == mode)
                    terminal.press("\x03")
            await terminal.wait(lambda: "CARRIER ON" in terminal.app.describe_state())
            terminal.press(F8)
            await terminal.wait(
                lambda: "CARRIER ON" not in terminal.app.describe_state()
            )

    async def test_a_spectrum_covers_the_text_for_a_while(self):
        """The chart takes the window, and the text returns with what happened."""
        async with self.terminal() as terminal:
            await terminal.enter("dongle start sim", "Dongle STARTED")
            before = terminal.text
            terminal.press("radio specan --centfreq 433.92M\n")
            await terminal.wait(lambda: terminal.text.startswith("Spectrum "))
            await terminal.wait(lambda: "Peaks: 433." in terminal.text)
            terminal.press("bits invert 00\n")
            await asyncio.sleep(0.1)
            terminal.press(F8)
            await terminal.wait(lambda: "Spectrum ended: stopped" in terminal.text)
            self.assertTrue(terminal.text.startswith(before))
            self.assertIn("ff  |.|", terminal.text)
            self.assertNotIn("latest sweep", terminal.text.partition("Spectrum")[0])

    async def test_scrolling_back(self):
        """New packets do not move the lines that the user is reading."""
        async with self.terminal() as terminal:
            await terminal.enter("dongle start sim", "Dongle STARTED")
            await terminal.enter("radio config load ook-433", "Config loaded")
            await terminal.enter("radio listen", "Recording as listen-1")
            buffer = terminal.app.layout.output_field.buffer
            buffer.cursor_position = 5
            await terminal.wait(
                lambda: re.search(r"^   3  .*rx", terminal.text, re.MULTILINE)
            )
            self.assertEqual(buffer.cursor_position, 5)
            buffer.cursor_position = len(buffer.text)
            await terminal.wait(
                lambda: re.search(r"^   5  .*rx", terminal.text, re.MULTILINE)
            )
            self.assertGreater(
                buffer.document.cursor_position_row, buffer.document.line_count - 3
            )

    async def test_quitting_while_listening(self):
        """Leaving ends the job, writes the packets, and releases the dongle."""
        async with self.terminal() as terminal:
            await terminal.enter("dongle start sim", "Dongle STARTED")
            await terminal.enter("radio config load ook-433", "Config loaded")
            await terminal.enter("radio listen", "Recording as listen-1")
            await terminal.wait(
                lambda: re.search(r"^   1  .*rx", terminal.text, re.MULTILINE)
            )


if __name__ == "__main__":
    unittest.main()
