"""Commands that review, export, and replay recorded packets."""

import asyncio
import statistics
import time
from itertools import pairwise
from pathlib import Path

from ctui import (
    Argument,
    CommandError,
    CommandResult,
    CommandValidationError,
    PathCompleter,
    command,
)
from tabulate import tabulate

from ctrfcat.analysis import (
    checksum_lines,
    frame_table,
    payload_table,
    statistics_rows,
    structure_table,
)
from ctrfcat.capture_files import choose_format, export_text, import_text, packet_tuning
from ctrfcat.core import RadioApp
from ctrfcat.dongle import Dongle
from ctrfcat.formatting import (
    CARRIER,
    LEVEL_AFTER,
    Packet,
    PacketTable,
    aligned,
    bullets,
    date_and_time,
    decoded,
    plural,
)
from ctrfcat.options import ExportFormat, TrafficDirection, View
from ctrfcat.recording import Capture, NewCaptureName, complete_captures
from ctrfcat.settings import RadioSettings
from ctrfcat.suggestions import Suggestions
from ctrfcat.traffic_commands import COUNT_REPEATS, GAP, UNIQUE, VIEW, RepeatCount
from ctrfcat.transmitting import ENDLESS, ENDLESS_WARNING, TransmitJob, plan
from ctrfcat.units import Milliseconds, format_seconds

MAX_SHOWN = 200
# Seconds between two rounds of a replay when nothing else tells.
DEFAULT_PAUSE = 0.1
NAME = Argument("Name of the capture", completer=Suggestions(complete_captures))
DIRECTION = TrafficDirection.argument(
    "Only received or only transmitted packets", ("--direction",)
)
PATH = Argument("File to write", completer=PathCompleter())


class PacketNumbers(tuple):
    """Packets chosen by number, such as 3, 5-9, or 20- for all from 20."""

    label = "packets"

    def __new__(cls, text: str):
        """Parse numbers and ranges into pairs of first and last."""
        ranges = []
        try:
            for part in text.split(","):
                first, separator, last = part.strip().partition("-")
                start = int(first)
                end = int(last) if last else (None if separator else start)
                if start < 1 or (end is not None and end < start):
                    raise ValueError(part)
                ranges.append((start, end))
        except ValueError as error:
            raise CommandValidationError(
                "packets must be numbers and ranges, such as 3, 5-9, or 20-"
            ) from error
        return super().__new__(cls, ranges)

    def __contains__(self, number: object) -> bool:
        """Return whether a packet number is chosen."""
        return any(
            first <= number and (last is None or number <= last) for first, last in self
        )


NUMBERS = Argument(
    "Only these packets, such as 3, 5-9, or 20- for all from 20", flags=("--packets",)
)


class CaptureCommands(RadioApp):
    """The capture command group."""

    async def _chosen(
        self,
        name: str,
        numbers: PacketNumbers | None,
        direction: TrafficDirection | None,
    ) -> tuple[Capture, list[Packet]]:
        """Return a capture and those of its packets that were asked for."""
        capture = await self.recorder.find(name)
        packets = [
            packet
            for packet in await self.recorder.packets(capture)
            if (numbers is None or packet.number in numbers)
            and (direction is None or packet.direction == direction.value)
        ]
        if not packets:
            raise CommandError(f"Capture {name} has no such packets")
        return capture, packets

    @command(name="capture list", result_title="Captures", record_history=False)
    async def capture_list(self):
        """List the captures in the active project."""
        await self.recorder.flush()
        captures = await self.recorder.captures()
        if not captures:
            return (
                "This project has no captures yet; use radio listen or radio capture."
            )
        rows = [
            (
                item.name,
                item.packets,
                item.size,
                date_and_time(item.started),
                item.radio.summary if item.radio else "-",
            )
            for item in captures
        ]
        headers = ("Name", "Packets", "Bytes", "Started (UTC)", "Radio")
        return tabulate(rows, headers=headers, disable_numparse=True)

    @command(
        name="capture show",
        arguments={
            "name": NAME,
            "packets": NUMBERS,
            "direction": DIRECTION,
            "view": VIEW,
            "unique": UNIQUE,
        },
    )
    async def capture_show(
        self,
        name: str,
        packets: PacketNumbers | None = None,
        direction: TrafficDirection | None = None,
        view: View = View("hex"),
        unique: bool = False,
    ):
        """Show recorded packets, decoded with the current packet set endec."""
        capture, chosen = await self._chosen(name, packets, direction)
        if unique:
            first = {packet.payload: packet for packet in reversed(chosen)}
            chosen = sorted(first.values(), key=lambda packet: packet.number)
        hidden = chosen[MAX_SHOWN:]
        chosen = chosen[:MAX_SHOWN]
        retuned = any("freq" in packet.metadata for packet in chosen)
        measured = any("rssi_after" in packet.metadata for packet in chosen)
        extras = (CARRIER,) * retuned + (LEVEL_AFTER,) * measured
        table = PacketTable(view, self.encoding, self.pane.columns, extras)
        lines = [f"Capture {capture.name}: {capture.details}", table.header]
        for packet in chosen:
            packet.metadata = packet_tuning(packet, capture.radio)
            rate = packet.metadata.get("drate")
            if view == "pulses" and not rate:
                raise CommandError(
                    "The pulse view needs a data rate, which this capture does not have"
                )
            lines.append(table.row(packet, rate or 1))
        if hidden:
            lines.append(
                f"{plural(len(hidden), 'more packet')}; continue with --packets "
                f"{hidden[0].number}-"
            )
        return CommandResult.append("\n".join(lines))

    @command(
        name="capture stats",
        arguments={"name": NAME, "packets": NUMBERS, "direction": DIRECTION},
    )
    async def capture_stats(
        self,
        name: str,
        packets: PacketNumbers | None = None,
        direction: TrafficDirection | None = None,
    ):
        """Compare packets: timing, lengths, changing bytes, and checksums."""
        capture, chosen = await self._chosen(name, packets, direction)
        payloads = [decoded(self.encoding, packet.payload)[0] for packet in chosen]
        keyed = [
            payload
            for packet, payload in zip(chosen, payloads)
            if packet_tuning(packet, capture.radio).get("modulation") == "ASK_OOK"
        ]
        rows = [("Capture", capture.name)]
        if capture.radio:
            rows.append(("Radio", capture.radio.summary))
        sections = [
            aligned([*rows, *statistics_rows(chosen)]),
            payload_table(payloads),
            # Packets that begin anywhere in a frame cannot be compared byte by byte.
            frame_table(keyed) or structure_table(payloads),
            checksum_lines(payloads),
        ]
        return CommandResult.append("\n\n".join(filter(None, sections)))

    @command(
        name="capture export",
        arguments={
            "name": NAME,
            "path": PATH,
            "format": ExportFormat.argument(
                "File format; from the file name if omitted", ("--format",)
            ),
            "packets": NUMBERS,
            "direction": DIRECTION,
            "replace": Argument("Overwrite an existing file", flags=("--replace",)),
        },
    )
    async def capture_export(
        self,
        name: str,
        path: Path,
        format: ExportFormat | None = None,
        packets: PacketNumbers | None = None,
        direction: TrafficDirection | None = None,
        replace: bool = False,
    ):
        """Write packets to a .json, .csv, or .txt file."""
        # pylint: disable=redefined-builtin
        kind = choose_format(path, format)
        capture, chosen = await self._chosen(name, packets, direction)
        text = export_text(capture, chosen, kind)

        def write() -> None:
            """Create the file, unless it exists and may not be replaced."""
            with path.open("w" if replace else "x", encoding="utf-8") as file:
                file.write(text)

        try:
            await asyncio.to_thread(write)
        except FileExistsError as error:
            raise CommandError(
                f"{path} exists. Re-run with --replace to overwrite it"
            ) from error
        except OSError as error:
            raise CommandError(f"Cannot write {path}: {error.strerror}") from error
        return CommandResult.append(
            f"Exported {plural(len(chosen), 'packet')} of {name} to {path} as {kind}"
        )

    @command(
        name="capture import",
        arguments={
            "path": Argument("File to read", completer=PathCompleter()),
            "name": Argument(
                "Name for the capture; from the file if omitted", flags=("--name",)
            ),
        },
    )
    async def capture_import(self, path: Path, name: NewCaptureName | None = None):
        """Read a capture from exported JSON, or from a file with hex lines."""
        try:
            # Some editors start a file with a byte order mark, which -sig removes.
            text = await asyncio.to_thread(path.read_text, "utf-8-sig")
        except (OSError, UnicodeDecodeError) as error:
            raise CommandError(f"Cannot read {path}: {error}") from error
        metadata, packets = import_text(text, time.time())
        if not packets:
            raise CommandError(f"{path} contains no packets")
        try:
            name = name or NewCaptureName(str(metadata.get("name") or path.stem))
        except CommandValidationError as error:
            raise CommandError(f"{error}. Use --name to choose one") from error
        started = metadata.pop("started", None)
        metadata = {"activity": "import", **metadata}
        await self.recorder.store(name, metadata, packets, started)
        return CommandResult.append(
            f"Imported {plural(len(packets), 'packet')} as {name}"
        )

    @command(
        name="capture rename",
        arguments={"name": NAME, "new_name": Argument("New name for the capture")},
    )
    async def capture_rename(self, name: str, new_name: NewCaptureName):
        """Give a capture another name."""
        await self.recorder.rename(await self.recorder.find(name), new_name)
        return CommandResult.append(f"Capture {name} is now {new_name}")

    @command(
        name="capture delete",
        arguments={
            "name": NAME,
            "confirm": Argument("Delete without asking", flags=("--confirm",)),
        },
    )
    async def capture_delete(self, name: str, confirm: bool = False):
        """Delete a capture with all of its packets."""
        capture = await self.recorder.find(name)
        question = f"Delete {name} with {plural(capture.packets, 'packet')}?"
        if not await self.approve(question, confirm):
            return CommandResult.rejected()
        await self.recorder.remove(capture)
        return CommandResult.append(f"Capture deleted: {name}")

    @command(
        name="capture replay",
        arguments={
            "name": NAME,
            "packets": NUMBERS,
            "direction": TrafficDirection.argument(
                "Send received or transmitted packets", ("--direction",)
            ),
            "gap": GAP,
            "tune": Argument(
                "First load the settings the capture was made with", flags=("--tune",)
            ),
            "repeat": COUNT_REPEATS,
            "confirm": Argument(
                "Allow endless transmission without asking", flags=("--confirm",)
            ),
        },
    )
    async def capture_replay(
        self,
        name: str,
        packets: PacketNumbers | None = None,
        direction: TrafficDirection = TrafficDirection("rx"),
        gap: Milliseconds | None = None,
        tune: bool = False,
        repeat: RepeatCount = RepeatCount(0),
        confirm: bool = False,
    ):
        """Transmit recorded packets again, with their original timing.

        Payloads are sent exactly as they were received. --tune changes everything
        but the output power, and the settings stay changed.
        """
        self.connection.require()
        self.jobs.check()
        capture, chosen = await self._chosen(name, packets, direction)
        endless = repeat == ENDLESS
        delays = _delays(chosen, None if gap is None else gap / 1000)
        what = f"{plural(len(chosen), 'packet')} of {name}"
        if len(chosen) > 1:
            what += f" in {format_seconds(sum(delays[1:]))}"
        if repeat:
            what += ", again and again" if endless else f", {repeat + 1} times"

        def schedule():
            """Yield every packet with its delay, round after round."""
            first = True
            while True:
                for delay, packet in zip(delays, chosen):
                    yield (0 if first else delay), packet.payload
                    first = False

        count = None if endless else len(chosen) * (repeat + 1)
        job = TransmitJob(self, schedule(), what, count=count)
        self.jobs.admit(job)
        if endless and not await self.approve(ENDLESS_WARNING, confirm):
            return CommandResult.rejected()
        radio = await self.operate(Dongle.snapshot)
        if tune:
            radio = await self._tune(capture)
        elif capture.radio and capture.radio.summary != radio.summary:
            note = (
                f"{name} was received on {capture.radio.summary}, but the radio is "
                f"set to {radio.summary}. --tune loads the capture's settings"
            )
            self.pane.append(bullets([note], self.pane.columns))
        plan(max((packet.payload for packet in chosen), key=len), radio)
        return await self.jobs.start(job)

    async def _tune(self, capture: Capture) -> RadioSettings:
        """Load the settings of a capture, but keep the output power."""
        if not capture.radio:
            raise CommandError(f"Capture {capture.name} has no radio settings")
        if capture.radio.mhz != self.connection.require().mhz:
            raise CommandError(
                f"Capture {capture.name} was made with a {capture.radio.mhz} MHz "
                "crystal, so its settings do not fit this dongle"
            )

        def work(dongle: Dongle) -> RadioSettings:
            """Write the settings, and set the power for their modulation."""
            power = dongle.snapshot().power
            dongle.restore(capture.radio)
            dongle.setPower(power)
            dongle.before_lowball = None
            dongle.flush()
            return dongle.snapshot()

        return await self.operate(work)


def _delays(packets: list[Packet], gap: float | None) -> list[float]:
    """Return the time before each packet; the first one starts another round."""
    if gap is not None:
        return [gap] * len(packets)
    pauses = [
        max(later.timestamp - earlier.timestamp, 0)
        for earlier, later in pairwise(packets)
    ]
    return [statistics.median(pauses) if pauses else DEFAULT_PAUSE, *pauses]
