"""Services and operations that every command group shares.

RadioApp owns the dongle, the running job, the recorder, and the output pane. Each
command module subclasses it and describes only syntax and results; RfcatApp in
app.py joins those modules into the application.
"""

import asyncio
import inspect
import sqlite3
import time
from collections import Counter, deque
from collections.abc import Callable, Iterator
from contextlib import suppress
from contextvars import ContextVar
from functools import partial
from types import UnionType
from typing import Any, get_args

import rflib
from ctui import (
    CommandError,
    CommandResult,
    CompletionContext,
    CompletionItem,
    ConfirmationRequired,
    CtuiApp,
    PathCompleter,
)

from ctrfcat.connection import Connection
from ctrfcat.dongle import Dongle, TransmissionStopped
from ctrfcat.formatting import Packet, aligned, bullets, clock, decoded, plural
from ctrfcat.jobs import POLL, Job, JobRunner
from ctrfcat.options import Encoding, RadioMode
from ctrfcat.output import OutputPane
from ctrfcat.profiles import LAST_PROFILE, TEMPLATES, describe_profile
from ctrfcat.recording import Recorder
from ctrfcat.resolution import resolve_command
from ctrfcat.settings import RadioSettings
from ctrfcat.suggestions import Suggestions

# These commands put another project in place of the one that is being recorded to.
PROJECT_CHANGES = {
    "project create",
    "project import",
    "project load",
    "project reset",
    "project saveas",
}
RECENT_PAYLOADS = 15
LONGEST_SUGGESTION = 64

_approval: ContextVar[Callable[[str], Any] | None] = ContextVar(
    "approval", default=None
)


class RadioApp(CtuiApp):
    """The state of one session and the operations commands are made of.

    Everything runs in one event loop. Blocking USB calls go through operate, which
    also keeps commands off the radio while a job needs it for itself.
    """

    def __init__(self, **kwargs):
        """Create all services; nothing is opened before the application runs."""
        super().__init__(**kwargs)
        # An instance attribute, so that ctui's completion resolves words alike.
        self.commands.resolve = partial(resolve_command, self.commands)
        for item in self.commands:
            # Leaving an argument out already means None. Help and hints then show
            # Count instead of ctrfcat.units.Count | None.
            item.hints = {key: _inner_type(hint) for key, hint in item.hints.items()}
        self.connection = Connection(self.dongle_lost)
        self.pane = OutputPane(self)
        self.jobs = JobRunner(self)
        self.recorder = Recorder(self.backend, self.pane.append)
        self.encoding = Encoding("none")
        self.recent: deque[Packet] = deque(maxlen=RECENT_PAYLOADS)
        self.sync_words: Counter[int] = Counter()
        self._air = asyncio.Lock()
        self._sent_at = 0.0
        self.statusbar = self.describe_state
        self._closing = False
        self._loss: asyncio.Task | None = None
        self._release: asyncio.Task | None = None
        self.on("command_started", self._before_command)
        for name, values in TEMPLATES.items():
            self.configs.register_template(name, values)

    # Dispatch ------------------------------------------------------------------

    async def dispatch(self, text, *, confirmed=False, confirm_callback=None):
        """Run one command, and show background output that came before its result."""
        if self._closing:
            raise CommandError("ctrfcat is closing")
        token = _approval.set((lambda _: True) if confirmed else confirm_callback)
        try:
            return await super().dispatch(
                text, confirmed=confirmed, confirm_callback=confirm_callback
            )
        except ConfirmationRequired as error:
            if "--confirm" in str(error):
                raise
            # ctui's own commands have no flag, and their question does not say so.
            raise ConfirmationRequired(
                f"{error} Add confirm at the end to approve without prompting."
            ) from error
        finally:
            _approval.reset(token)
            self.pane.flush()

    def format_help(self, target=""):
        """Return ctui's reference, and what the choices of each argument mean."""
        text = super().format_help(target)
        name = text.partition("\n")[0].removeprefix("Help: ")
        item = self.commands.commands.get(name)
        choices = "\n\n".join(self._choices(item)) if item else ""
        if not choices:
            return text
        body, separator, hint = text.rpartition("\n\nUse help <command>")
        return f"{body}\n\n{choices}{separator}{hint}"

    def _choices(self, item) -> Iterator[str]:
        """Yield the choices of every argument that only accepts certain words."""
        for parameter in item.parameters:
            argument = item.arguments.get(parameter.name)
            complete = argument and argument.completer
            # Suggestions for values that can be anything are not worth a list here.
            if (
                not complete
                or isinstance(complete, PathCompleter)
                or inspect.iscoroutinefunction(complete)
            ):
                continue
            context = CompletionContext(item, parameter, "", {}, self)
            label = ", ".join(argument.flags) or parameter.name
            rows = [(choice.value, choice.help) for choice in complete(context)]
            yield f"Choices for {label}:\n{aligned(rows, '  ')}"

    async def _before_command(self, command, arguments) -> None:
        """Finish recording before the project changes or is copied."""
        # pylint: disable=unused-argument
        if command.name in PROJECT_CHANGES:
            self.jobs.check(alone=True)
            await self.recorder.close()
        elif command.name.startswith("project"):
            await self.recorder.flush()

    async def approve(self, message: str, confirm: bool) -> bool:
        """Return whether the user agrees; confirm is the command's --confirm."""
        if confirm:
            return True
        callback = _approval.get()
        if callback is None:
            raise ConfirmationRequired(
                f"{message} Use --confirm to approve without prompting."
            )
        approved = callback(message)
        return bool(await approved if inspect.isawaitable(approved) else approved)

    # Radio ---------------------------------------------------------------------

    async def operate(self, func: Callable, *args, **kwargs) -> Any:
        """Call func(dongle, ...) unless a job has the radio to itself."""
        self.connection.require()
        self.jobs.check()
        return await self.connection.run(func, *args, **kwargs)

    async def receive(self, timeout: float) -> list[Packet]:
        """Return packets that arrived, waiting up to timeout seconds for one."""
        address = rflib.APP_NIC, rflib.NIC_RECV
        message = await self.connection.message(*address, timeout)
        if message is None:
            return []
        more = self.connection.require().recvAll(*address)
        packets = [Packet(payload, moment) for payload, moment in (message, *more)]
        if packets[0].timestamp >= self._sent_at:
            # A quick answer may be here before its request is recorded and shown.
            async with self._air:
                pass
        return packets

    async def await_message(self, job: Job, app: int, cmd: int | None) -> tuple | None:
        """Return the next (payload, timestamp), or None once job has expired.

        This looks at least once, because a message may have arrived before.
        """
        while True:
            left = max(job.duration - job.elapsed, 0)
            message = await self.connection.message(app, cmd, min(POLL, left))
            if message or job.expired():
                return message

    @property
    def sending(self) -> bool:
        """Return whether a transmission is in progress."""
        return self._air.locked()

    async def transmit(self, frame: bytes, **metadata) -> tuple[Packet, bool]:
        """Send bytes as one transmission, and record it.

        Return the packet, and whether a listening job has already shown it. One that
        still waits for another to end is given up when radio stop is used.
        """
        stops = self.jobs.stops
        async with self._air:
            if self.jobs.stops != stops:
                raise TransmissionStopped("Transmission stopped before it began")
            dongle = self.connection.require()
            dongle.stop_sending.clear()
            packet = Packet(frame, time.time(), "tx", metadata)
            self._sent_at = packet.timestamp
            await self.connection.run(Dongle.transmit, frame)
            await self.record(packet)
            return packet, self.jobs.show_sent(packet)

    async def finish_sending(self) -> None:
        """Wait until the packet on the air has ended and is recorded.

        Closing the dongle meanwhile would only make the firmware wait instead.
        """
        async with self._air:
            pass

    def with_notes(self, text: str, notes: list[str]) -> CommandResult:
        """Return a result followed by what the user should know about it."""
        if notes:
            text += "\n" + bullets(notes, self.pane.columns)
        return CommandResult.append(text)

    async def record(self, packet: Packet) -> None:
        """Save a packet in the project and offer its payload for completion."""
        await self.recorder.add(packet, self.connection.require().settings)
        data, _ = decoded(self.encoding, packet.payload)
        self.remember(Packet(data, packet.timestamp, packet.direction))

    def remember(self, packet: Packet) -> None:
        """Offer a payload in completion, each only once and the newest first."""
        if not 0 < len(packet.payload) <= LONGEST_SUGGESTION:
            return
        for item in self.recent:
            if item.payload == packet.payload:
                self.recent.remove(item)
                break
        self.recent.appendleft(packet)

    # Session -------------------------------------------------------------------

    def describe_state(self) -> str:
        """Return the status bar: project, dongle, tuning, mode, and job."""
        project = self.backend.current
        parts = [f"Project: {project.name if project else 'none'}"]
        dongle, found = self.connection.dongle, self.connection.found
        if not dongle or not found:
            parts.append("No dongle")
        else:
            parts.append(found.label)
            if dongle.lost:
                parts.append("disconnected")
            elif dongle.settings:
                mode = RadioMode.named(dongle.mode)
                parts += [
                    dongle.settings.summary,
                    "CARRIER ON" if mode == "tx" else mode,
                ]
            if dongle.hopping:
                parts.append("hopping")
            if dongle.before_lowball:
                parts.append("lowball")
        if self.encoding.value:
            parts.append(f"endec {self.encoding}")
        parts += self.jobs.progress
        if self.sending:
            parts.append("transmitting")
        return " | ".join(parts)

    def dongle_lost(self, reason: str) -> None:
        """Clean up after the dongle disappeared; the connection calls this."""
        self._loss = asyncio.create_task(self._report_loss(reason))

    async def _report_loss(self, reason: str) -> None:
        """Release a lost dongle and tell the user what remains."""
        saved = await self.release("the dongle was lost")
        self.pane.append(
            f"Dongle LOST: {reason}. Use dongle start to reconnect"
            + (f", and radio config load {LAST_PROFILE} for its settings" * saved)
        )
        self.pane.refresh()

    async def release(self, reason: str = "stopped") -> bool:
        """Stop all radio activity and close the dongle.

        Return whether its settings were saved for later. Callers at the same time
        share one release; the later one would otherwise close the dongle that the
        user starts next.
        """
        if not self._release or self._release.done():
            self._release = asyncio.create_task(self._release_dongle(reason))
        return await asyncio.shield(self._release)

    async def _release_dongle(self, reason: str) -> bool:
        """Do what release says; the USB device is let go even if a step fails."""
        saved = False
        try:
            await self.jobs.stop(reason)
            await self.finish_sending()
            await self.recorder.close()
            saved = await self._save_settings()
        finally:
            await self.connection.close()
            self.pane.refresh()
        return saved

    async def _save_settings(self) -> bool:
        """Keep the dongle's settings in the project, outside of lowball."""
        dongle = self.connection.dongle
        radio: RadioSettings | None = dongle and (
            dongle.before_lowball or dongle.settings
        )
        if not radio:
            return False
        with suppress(sqlite3.Error, OSError):
            profile = describe_profile(radio, self.encoding, dongle.amplifier)
            await self.configs.save(LAST_PROFILE, profile)
            return True
        return False

    async def on_start(self) -> None:
        """Accept commands, also when the same object runs again."""
        self._closing = False

    async def on_stop(self) -> None:
        """Stop the radio and finish recording before the project closes."""
        self._closing = True
        if self._loss and not self._loss.done():
            await self._loss
        await self.release("ctrfcat is closing")
        self.pane.flush()

    async def run_cli(self, arguments, *, stdout=None, stderr=None, program=None):
        """Run commands in order, streaming what jobs receive to stdout."""
        self.pane.start_stream(stdout)
        try:
            return await super().run_cli(
                arguments, stdout=stdout, stderr=stderr, program=program
            )
        finally:
            self.pane.stream = None


def _inner_type(annotation: Any) -> Any:
    """Return X for an annotation of X | None, and others unchanged."""
    kinds = [kind for kind in get_args(annotation) if kind is not type(None)]
    optional = isinstance(annotation, UnionType) and len(kinds) == 1
    return kinds[0] if optional else annotation


def _recent_payloads(context) -> list[CompletionItem]:
    """Suggest payloads that were received, sent, or calculated lately."""
    return [
        CompletionItem(
            item.payload.hex(),
            f"{item.direction} {clock(item.timestamp)}, "
            f"{plural(len(item.payload), 'byte')}",
        )
        for item in context.app.recent
    ]


complete_payloads = Suggestions(_recent_payloads)
