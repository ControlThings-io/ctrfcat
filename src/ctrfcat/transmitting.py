"""Plan transmissions, and send several packets as a job.

RfCat's firmware ignores the repeat count that it is sent, so all repetition
happens on this computer.
"""

from collections.abc import Iterator
from dataclasses import dataclass

import rflib
from ctui import CommandError

from ctrfcat.formatting import plural
from ctrfcat.jobs import Job
from ctrfcat.settings import RadioSettings
from ctrfcat.units import format_milliseconds, format_seconds

# RfCat's repeat count for transmissions that only the user ends.
ENDLESS = 65535
ENDLESS_WARNING = (
    "Transmit again and again until radio stop? This can block other users of the "
    "frequency."
)


@dataclass(frozen=True)
class Plan:
    """What to send: one frame, then the same one again until count is reached.

    count is None for an endless transmission, and gap is the time from the start
    of one packet to the next in seconds. note explains how repeats are sent.
    """

    first: bytes
    again: bytes = b""
    count: int | None = 1
    gap: float = 0
    note: str = ""

    def schedule(self) -> Iterator[tuple[float, bytes]]:
        """Yield the delay before each packet, and the packet."""
        yield 0, self.first
        while True:
            yield self.gap, self.again


def plan(
    data: bytes,
    radio: RadioSettings,
    repeat: int = 0,
    offset: int = 0,
    gap: float | None = None,
) -> Plan:
    """Decide how to send data and its repetitions.

    offset skips bytes in every repetition, as in RfCat. Fixed-length data and its
    repetitions become one frame without a pause, which is what RfCat's firmware
    intends. A gap, or variable-length packets, need separate packets.
    """
    limit = rflib.RF_MAX_TX_BLOCK if radio.variable else rflib.RF_MAX_TX_LONG
    if len(data) > limit:
        hint = "; use packet set flen to send more" if radio.variable else ""
        raise CommandError(f"One transmission holds at most {limit} bytes{hint}")
    if not repeat:
        return Plan(data)
    if offset >= len(data):
        raise CommandError(
            f"--offset must be less than the {plural(len(data), 'byte')} of data"
        )
    again = data[offset:]
    if repeat == ENDLESS:
        return Plan(data, again, None, gap or 0, "separate packets, until radio stop")
    if gap is None and not radio.variable:
        size = len(data) + len(again) * repeat
        if size > limit:
            raise CommandError(
                f"The repetitions add up to {size} bytes, but one transmission holds "
                f"at most {limit}. Use --gap to send separate packets"
            )
        note = f"{plural(repeat, 'repeat')} without a pause"
        return Plan(data + again * repeat, note=note)
    note = f"{repeat + 1} separate packets"
    if gap:
        note += f", {format_milliseconds(gap * 1000)} from start to start"
    return Plan(data, again, repeat + 1, gap or 0, note)


class TransmitJob(Job):
    """Send packets on a schedule, without keeping the radio from anything else.

    Settings may change between two packets, and a listening job shows each of them
    among what it receives.
    """

    title = "Transmit"
    exclusive = False

    def __init__(
        self, app, schedule: Iterator[tuple[float, bytes]], what: str, **limits
    ):
        """schedule yields the delay before a packet in seconds, and the packet."""
        super().__init__(app, **limits)
        self.schedule = schedule
        self.what = what

    @property
    def progress(self) -> str:
        """Return the number of packets for the status bar."""
        total = f" of {self.count}" if self.count else ""
        return f"Transmit: {self.done}{total}"

    def summary(self) -> str:
        """Return how much was sent in which time."""
        return f"{plural(self.done, 'packet')}, {format_seconds(self.elapsed)}"

    async def prepare(self) -> None:
        """Say what is going to be sent."""
        self.app.pane.append(f"Transmitting {self.what}. {self.ending}")

    async def work(self) -> None:
        """Send packets until the schedule or a limit ends."""
        due = self.elapsed
        for delay, frame in self.schedule:
            due += delay
            if due > self.elapsed:
                await self.pause(due - self.elapsed)
            else:
                # Sending takes longer than the schedule allows; do not catch up.
                due = self.elapsed
            if self.expired():
                return
            self.app.jobs.show_sent(await self.app.transmit(frame))
            self.done += 1
            self.app.pane.refresh()
        self.reason = "everything sent"
