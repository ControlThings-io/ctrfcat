"""Helpers shared by tests that use the simulated dongle."""

import asyncio
import io
import re
import shlex
import tempfile
import time
import unittest
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

from ctui.completion import CommandCompleter
from prompt_toolkit.document import Document
from usb_bus import UsbBus

from ctrfcat.app import RfcatApp
from ctrfcat.dongle import Dongle
from ctrfcat.simulator import Gate, Sensor, SimulatedDongle

# Reads end this fast, in milliseconds. Closing a dongle waits for the current one.
READ_TIMEOUT = 5
# Seconds that a test waits for something that should happen at once. A busy computer
# can stand still for longer than one expects, so tests wait for what they need to see
# and never just for some time.
PATIENCE = 10


@contextmanager
def simulated(devices=(), **options):
    """Open a Dongle on a simulator, by default with no radio devices nearby."""
    handle = SimulatedDongle(list(devices))
    with patch("ctrfcat.dongle.READ_TIMEOUT", READ_TIMEOUT):
        dongle = Dongle(handle, **options)
        try:
            yield dongle, handle
        finally:
            dongle.close()


def wait_until(condition: Callable[[], Any]) -> None:
    """Wait for something that another thread does."""
    deadline = time.monotonic() + PATIENCE
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("Something that a test waits for did not happen")
        time.sleep(0.001)


async def eventually(condition: Callable[[], Any]) -> None:
    """Wait for something that a job or another thread does."""
    async with asyncio.timeout(PATIENCE):
        while not condition():
            await asyncio.sleep(0.001)


def typed(path: Path) -> str:
    """Return a path as a command needs it; ctui drops unquoted backslashes."""
    return shlex.quote(str(path))


def busy(device: type[Gate] | type[Sensor], period: float = 0.15):
    """Return a simulated device that transmits more often than usual."""
    result = device()
    result.period = period
    return result


class AppTestCase(unittest.IsolatedAsyncioTestCase):
    """Run commands in an application that has no interface.

    dongle start sim opens a simulator with the devices of this class. handle is
    the latest one, which plays the part of everything on the air.
    """

    def devices(self) -> list:
        """Return the radio devices in range; none unless a test needs some."""
        return []

    async def asyncSetUp(self):
        """Open an application with an empty project."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        self.handle = None
        for name, value in (
            ("ctrfcat.dongle.READ_TIMEOUT", READ_TIMEOUT),
            ("ctrfcat.discovery.SimulatedDongle", self._simulator),
            # Tests never touch dongles that are plugged into this computer.
            ("usb.backend.libusb1.get_backend", UsbBus),
        ):
            patcher = patch(name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app = await self.open_app()

    def _simulator(self) -> SimulatedDongle:
        """Boot a simulated dongle, and remember it."""
        self.handle = SimulatedDongle(self.devices())
        return self.handle

    async def open_app(self) -> RfcatApp:
        """Start another application on the same data, and close it at the end."""
        app = RfcatApp(data_dir=self.directory)
        await app.backend.open()
        await app.on_start()
        self.addAsyncCleanup(self.close_app, app)
        return app

    async def close_app(self, app: RfcatApp) -> None:
        """Close an application, unless a test already has."""
        if app.backend.connection:
            try:
                await app.on_stop()
            finally:
                await app.backend.close()

    async def run_command(self, text: str, **options) -> str:
        """Run a command like the interface does, and return its result."""
        result = await self.app.dispatch(text, **options)
        self.assertTrue(result.accepted, f"{text} was rejected")
        return result.output or ""

    async def run_all(self, *commands: str) -> str:
        """Run commands in order, and return the last one's result."""
        return [await self.run_command(text) for text in commands][-1]

    async def start(self, *commands: str) -> str:
        """Start the simulated dongle, and run more commands."""
        return await self.run_all("dongle start sim", *commands)

    async def assert_refused(self, text: str, pattern: str, **options) -> None:
        """Check that a command fails with a message for the user."""
        with self.assertRaisesRegex(Exception, pattern) as caught:
            await self.app.dispatch(text, **options)
        self.assertRegex(type(caught.exception).__module__, r"^ct(ui|rfcat)\.")

    @property
    def shown(self) -> str:
        """Return the text that arrived in the background so far."""
        self.app.pane.flush()
        return self.app.output_text

    async def until(self, pattern: str) -> re.Match:
        """Wait until background text matches, and return the match."""
        deadline = asyncio.get_running_loop().time() + PATIENCE
        while not (found := re.search(pattern, self.shown, re.MULTILINE)):
            if asyncio.get_running_loop().time() > deadline:
                self.fail(f"{pattern!r} did not appear in:\n{self.shown}")
            await asyncio.sleep(0.01)
        return found

    async def idle(self) -> None:
        """Wait until no job runs any more."""
        await eventually(lambda: not self.app.jobs.running)

    async def begin_xmit(self, payload: bytes) -> asyncio.Task:
        """Start a transmission, and return its command once the packet is on the air.

        At 1200 baud, 255 bytes leave almost two seconds to do something meanwhile.
        """
        sending = asyncio.create_task(self.run_command(f"radio xmit {payload.hex()}"))
        await eventually(lambda: self.handle.transmitting)
        return sending

    async def complete(self, text: str) -> dict[str, str]:
        """Return the suggestions for unfinished input with their descriptions."""
        completer = CommandCompleter(self.app.commands, self.app)
        return {
            item.text: item.display_meta_text
            async for item in completer.get_completions_async(Document(text), None)
        }

    async def cli(self, *commands: str) -> tuple[int, str, str]:
        """Run commands like ctrfcat -c, and return status, output, and errors.

        app becomes the application that runs them.
        """
        stdout, stderr = io.StringIO(), io.StringIO()
        arguments = [part for text in commands for part in ("-c", text)]
        await self.close_app(self.app)
        self.app = RfcatApp(data_dir=self.directory)
        status = await self.app.run_cli(arguments, stdout=stdout, stderr=stderr)
        return status, stdout.getvalue(), stderr.getvalue()
