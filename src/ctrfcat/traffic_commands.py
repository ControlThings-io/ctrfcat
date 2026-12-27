"""Commands that send and receive packets with the current radio settings."""

import rflib
from ctui import Argument, CommandError, CommandResult, command

from ctrfcat.core import RadioApp, complete_payloads
from ctrfcat.dongle import Dongle, TransmissionStopped
from ctrfcat.formatting import LEVEL_AFTER, Packet, encoded, packet_line, plural
from ctrfcat.options import View
from ctrfcat.payloads import Payload
from ctrfcat.receiving import ListenJob, ReceiveJob
from ctrfcat.recording import NewCaptureName
from ctrfcat.suggestions import measured
from ctrfcat.transmitting import ENDLESS, ENDLESS_WARNING, TransmitJob, plan
from ctrfcat.units import (
    BlockLength,
    Count,
    Integer,
    Milliseconds,
    Seconds,
    format_milliseconds,
    format_seconds,
)

TEST_DATA = Payload("text:XYZABCDEFGHIJKL")
TIMEOUTS = (
    ("1000", "One second, RfCat's default"),
    ("5000", "Five seconds"),
    ("30s", "Half a minute"),
)
GAPS = (
    ("10", "As fast as many remotes repeat"),
    ("100", "Ten packets per second"),
    ("1000", "One packet per second"),
)
DURATIONS = (
    ("10", "Ten seconds"),
    ("60", "One minute"),
    ("10m", "Ten minutes"),
    ("1h", "One hour"),
)
DATA = Argument("Bytes as hex, text:..., or bits:...", completer=complete_payloads)
GAP = Argument(
    "Time from the start of one packet to the next",
    completer=measured(Milliseconds, format_milliseconds, GAPS),
    flags=("--gap",),
)
COUNT = Argument("Stop after this many packets", flags=("--count",))
DURATION = Argument(
    "Stop after this time, such as 30 or 5m",
    completer=measured(Seconds, format_seconds, DURATIONS),
    flags=("--duration",),
)
VIEW = View.argument("How to show payloads", ("--view",))
UNIQUE = Argument("Show each payload only once", flags=("--unique",))
RSSI = Argument(
    "Add the channel level just after each packet, which is not the packet's own",
    flags=("--rssi",),
)
CONFIRM_ENDLESS = Argument(
    "Allow endless transmission without asking", flags=("--confirm",)
)


class RepeatCount(Integer):
    """How often to repeat; 65535 means until stopped, as in RfCat."""

    label = "repeat"
    minimum, maximum = 0, ENDLESS


REPEATS = (
    ("1", "Send twice"),
    ("9", "Send ten times, enough for most remotes"),
    (str(ENDLESS), "Repeat until radio stop; asks for confirmation"),
)


def _count_repeats(value: int) -> str:
    """Return a repeat count in words."""
    return "until radio stop" if value == ENDLESS else f"{value + 1} transmissions"


COUNT_REPEATS = Argument(
    "Repetitions after the first transmission; 65535 never ends",
    completer=measured(RepeatCount, _count_repeats, REPEATS),
    flags=("--repeat",),
)


class TrafficCommands(RadioApp):
    """Transmitting and receiving in the radio command group."""

    @command(
        name="radio xmit",
        arguments={
            "data": DATA,
            "repeat": COUNT_REPEATS,
            "offset": Argument(
                "Bytes to leave out of each repetition, such as a preamble",
                flags=("--offset",),
            ),
            "gap": GAP,
            "confirm": CONFIRM_ENDLESS,
        },
    )
    async def radio_xmit(
        self,
        data: Payload,
        repeat: RepeatCount = RepeatCount(0),
        offset: int = 0,
        gap: Milliseconds | None = None,
        confirm: bool = False,
    ):
        """Transmit data now, once or repeatedly.

        The radio adds preamble, sync word, length, and CRC as configured. Repeats of
        fixed-length data follow each other without a pause, in one transmission.
        With --gap, or with variable-length packets, each one is a packet of its own.
        """
        if offset < 0:
            raise CommandError("--offset cannot be negative")
        radio = self.connection.require().settings
        radio = radio or await self.operate(Dongle.snapshot)
        self.jobs.check()
        plans = plan(
            encoded(self.encoding, data),
            radio,
            repeat,
            offset,
            None if gap is None else gap / 1000,
        )
        if plans.count is None and not await self.approve(ENDLESS_WARNING, confirm):
            return CommandResult.rejected()
        if plans.count == 1:
            try:
                packet, shown = await self.transmit(plans.first)
            except TransmissionStopped as error:
                # The user asked for it, so it is not worth an error dialog.
                return CommandResult.append(str(error))
            airtime = radio.airtime(len(packet.payload))
            lines = [] if shown else [packet_line(packet, self.encoding, airtime)]
            lines += [f"  {plans.note}"] if plans.note else []
            return CommandResult.append("\n".join(lines))
        what = f"{plural(len(data), 'byte')} in {plans.note}"
        job = TransmitJob(self, plans.schedule(), what, count=plans.count)
        return await self.jobs.start(job)

    @command(
        name="radio testtx",
        arguments={
            "data": Argument(
                "Bytes to send; RfCat's test text if omitted",
                completer=complete_payloads,
                flags=("--data",),
            ),
            "interval": Argument(
                "Time from the start of one packet to the next",
                completer=measured(Milliseconds, format_milliseconds, GAPS),
                flags=("--interval",),
            ),
            "count": COUNT,
            "confirm": CONFIRM_ENDLESS,
        },
    )
    async def radio_testtx(
        self,
        data: Payload = TEST_DATA,
        interval: Milliseconds = Milliseconds(400),
        count: Count | None = None,
        confirm: bool = False,
    ):
        """Transmit a test packet again and again, to find it with a receiver."""
        self.connection.require()
        self.jobs.check()
        if count is None and not await self.approve(ENDLESS_WARNING, confirm):
            return CommandResult.rejected()
        frame = encoded(self.encoding, data)
        limit = f"{count} times" if count else "until stopped"
        what = (
            f"{plural(len(data), 'byte')} every {format_milliseconds(interval)}, "
            f"{limit}: {data.hex()}"
        )

        def schedule():
            """Yield the same packet forever."""
            delay = 0
            while True:
                yield delay, frame
                delay = interval / 1000

        return await self.jobs.start(TransmitJob(self, schedule(), what, count=count))

    @command(
        name="radio recv",
        arguments={
            "timeout": Argument(
                "How long to wait for a packet",
                completer=measured(Milliseconds, format_milliseconds, TIMEOUTS),
                flags=("--timeout",),
            ),
            "blocksize": Argument(
                "Receive one block of this many bytes instead, up to 512",
                flags=("--blocksize",),
            ),
        },
    )
    async def radio_recv(
        self,
        timeout: Milliseconds = Milliseconds(1000),
        blocksize: BlockLength | None = None,
    ):
        """Show the next packet, also one that arrived before this command."""
        dongle = self.connection.require()
        self.jobs.check()
        if self.jobs.find(ReceiveJob):
            raise CommandError("Packets already appear as they arrive")
        if dongle.mode == rflib.RFST_SIDLE:
            raise CommandError("The radio is idle; use radio set mode rx first")
        before, run = dongle.blocksize, self.connection.run
        with self.jobs.attend("Receive", "receive", duration=timeout / 1000) as job:
            if blocksize:
                await run(_set_blocksize, blocksize)
            try:
                message = await self.await_message(job, rflib.APP_NIC, rflib.NIC_RECV)
            finally:
                if blocksize and self.connection.connected:
                    await run(_set_blocksize, before)
        if message is None:
            return CommandResult.append(
                f"No packet within {format_seconds(job.waited)}"
            )
        packet = Packet(*message)
        await self.record(packet)
        line = packet_line(packet, self.encoding)
        if waiting := dongle.waiting:
            line += f"\n  {plural(waiting, 'more packet')} waiting"
        return CommandResult.append(line)

    @command(
        name="radio dump",
        arguments={
            "maxnum": Argument("Stop after this many packets", flags=("--maxnum",)),
            "timeout": Argument(
                "Stop when nothing arrives for this long",
                completer=measured(Milliseconds, format_milliseconds, TIMEOUTS),
                flags=("--timeout",),
            ),
            "view": VIEW,
        },
    )
    async def radio_dump(
        self,
        maxnum: Count = Count(100),
        timeout: Milliseconds = Milliseconds(1000),
        view: View = View("hex"),
    ):
        """Show packets until the channel is quiet."""
        job = ListenJob(self, count=maxnum, silence=timeout / 1000, view=view)
        return await self.jobs.start(job)

    @command(
        name="radio listen",
        arguments={
            "count": COUNT,
            "duration": DURATION,
            "view": VIEW,
            "unique": UNIQUE,
            "rssi": RSSI,
        },
    )
    async def radio_listen(
        self,
        count: Count | None = None,
        duration: Seconds | None = None,
        view: View = View("hex"),
        unique: bool = False,
        rssi: bool = False,
    ):
        """Show packets as they arrive, until radio stop.

        Radio settings can change and packets can be sent meanwhile. Everything
        received is also saved in the project; see capture list.
        """
        extras = (LEVEL_AFTER,) if rssi else ()
        limits = {"count": count, "duration": duration}
        job = ListenJob(self, view=view, unique=unique, extras=extras, **limits)
        return await self.jobs.start(job)

    @command(
        name="radio capture",
        arguments={
            "name": Argument("Name for the capture, such as garage-door"),
            "count": COUNT,
            "duration": DURATION,
            "view": VIEW,
            "unique": UNIQUE,
            "rssi": RSSI,
        },
    )
    async def radio_capture(
        self,
        name: NewCaptureName,
        count: Count | None = None,
        duration: Seconds | None = None,
        view: View = View("hex"),
        unique: bool = False,
        rssi: bool = False,
    ):
        """Listen, and save the packets under a name of your choice."""
        extras = (LEVEL_AFTER,) if rssi else ()
        limits = {"count": count, "duration": duration}
        job = ListenJob(
            self, name=name, view=view, unique=unique, extras=extras, **limits
        )
        return await self.jobs.start(job)

    @command(name="radio stop")
    async def radio_stop(self):
        """End a running job, a transmission in progress, or a continuous carrier."""
        dongle = self.connection.dongle
        sending = self.sending or (dongle and dongle.patience)
        if await self.jobs.stop() or sending:
            # Whatever ends reports that itself.
            return CommandResult.success()
        if self.connection.connected and await self.operate(Dongle.end_carrier):
            self.pane.refresh()
            return CommandResult.append("Carrier stopped; the radio receives again")
        return CommandResult.append("Nothing is running")


def _set_blocksize(dongle: Dongle, size: int) -> None:
    """Change the length of received blocks, and drop those of the old length."""
    if size != dongle.blocksize:
        dongle.set_blocksize(size)
        dongle.flush()
        dongle.snapshot()
