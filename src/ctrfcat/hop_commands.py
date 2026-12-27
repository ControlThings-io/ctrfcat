"""Commands for frequency hopping, which the firmware times by itself."""

from math import ceil

import rflib
from ctui import (
    Argument,
    CommandResult,
    CommandValidationError,
    CompletionItem,
    command,
)

from ctrfcat.core import RadioApp, complete_payloads
from ctrfcat.dongle import Dongle
from ctrfcat.formatting import Packet, aligned, encoded, packet_line, plural
from ctrfcat.hopping import SENDING_STATES
from ctrfcat.options import HopState
from ctrfcat.payloads import Payload
from ctrfcat.suggestions import Choice, Option, Suggestions, measured
from ctrfcat.units import (
    Byte,
    Integer,
    Milliseconds,
    format_frequency,
    format_milliseconds,
)

PERIODS = (
    ("10", "Fast hopping"),
    ("100", "Ten channels per second"),
    ("300", "Leaves time to send short packets"),
    ("400", "Longest stay per channel under US rules"),
)


# Timer cycles per channel that hop xmit needs.
FEWEST_CYCLES = 3
# Milliseconds of a cycle that should remain after a packet. Two dongles stay in step
# until their clocks differ by this much, which takes minutes.
SPARE_TIME = 5


class ChannelList(tuple):
    """Channel numbers such as 1,5,9-13, in hopping order."""

    label = "channels"

    def __new__(cls, text):
        """Parse numbers and ranges from 0 to 255."""
        if not isinstance(text, str):
            return super().__new__(cls, text)
        channels: list[int] = []
        try:
            for part in text.split(","):
                first, separator, last = part.strip().partition("-")
                start = int(first, 0)
                end = int(last, 0) if separator else start
                if not (0 <= start <= 255 and 0 <= end <= 255):
                    raise CommandValidationError(cls.expected())
                step = 1 if end >= start else -1
                channels += range(start, end + step, step)
        except ValueError as error:
            raise CommandValidationError(cls.expected()) from error
        if not 1 <= len(channels) <= 255:
            raise CommandValidationError(cls.expected())
        return super().__new__(cls, channels)

    @staticmethod
    def expected() -> str:
        """Return the message shown when text cannot be parsed."""
        return "channels must be 1 to 255 numbers from 0 to 255, such as 1,5,9-13"

    @property
    def cycle(self) -> "ChannelList":
        """Return the part that repeats until the end of the list."""
        for size in range(1, len(self)):
            if all(item == self[index % size] for index, item in enumerate(self)):
                return ChannelList(self[:size])
        return self

    def __str__(self) -> str:
        """Return the list with ranges written short."""
        parts: list[list[int]] = []
        for channel in self:
            if parts and channel == parts[-1][-1] + 1:
                parts[-1].append(channel)
            else:
                parts.append([channel])
        return ",".join(
            f"{part[0]}-{part[-1]}" if len(part) > 2 else ",".join(map(str, part))
            for part in parts
        )


class Threshold(Integer):
    """Timer cycles per channel; rflib's FHSS_SET_MAC_THRESHOLD."""

    label = "threshold"
    minimum, maximum = 1, 255


class HopSetting(Choice):
    """A hopping value that can be read."""

    label = "hop setting"
    options = (
        Option("channels", "Channels", "Hop list, in order"),
        Option("state", "State", "Role in the hopping network"),
        Option("period", "Period", "Time on each channel"),
        Option("threshold", "Threshold", "Timer cycles per channel"),
    )


def _suggest_channels(context) -> list[CompletionItem]:
    """Suggest hop lists, with the frequencies they mean."""
    dongle = context.app.connection.dongle
    radio = dongle.settings if dongle else None
    items = []
    for text, words in (
        ("0-24", "25 channels, the US minimum for signals of 250 kHz or more"),
        ("0-49", "50 channels, the US minimum for narrower signals"),
    ):
        if radio:
            last = radio.freq + ChannelList(text)[-1] * radio.chanspc
            words += f"; up to {last / 1e6:.3f} MHz"
        items.append(CompletionItem(text, words))
    return items


def timing_notes(dongle: Dongle) -> list[str]:
    """Return why packets sent while hopping would upset the timer, if they would.

    The firmware sends inside the timer's interrupt. If that takes longer than a cycle,
    it loses time, and has none left to answer the computer.
    """
    notes: list[str] = []
    if dongle.snapshot().variable:
        # The firmware cannot send these packets while it hops.
        return notes
    cycle, needed = dongle.hop_cycle()
    threshold = dongle.getMACdata()[1]
    if cycle < needed + SPARE_TIME:
        period = needed + SPARE_TIME
        period = ceil(period * max(threshold, FEWEST_CYCLES) / 10 + 0.1) * 10
        notes.append(
            f"Sending a packet takes {needed:.0f} ms, which is too long for a timer "
            f"cycle of {cycle:.0f} ms. Dongles that send would fall out of step and "
            f"may stop answering; use hop set period {period} or more to send"
        )
    if threshold < FEWEST_CYCLES:
        notes.append(
            f"The firmware sends from the third cycle on, so hop xmit needs hop set "
            f"threshold {FEWEST_CYCLES} or more"
        )
    return notes


class HopCommands(RadioApp):
    """The hop command group."""

    async def _hopping(self) -> dict[str, tuple[str, str]]:
        """Return label and text of everything known about hopping."""

        def work(dongle: Dongle) -> tuple:
            """Read hop list, state, and timing."""
            channels, _ = dongle.getChannels()
            return (
                dongle.getMACdata(),
                channels,
                dongle.hop_period(),
                dongle.check_hopping(),
                dongle.snapshot(),
            )

        data, table, period, running, radio = await self.operate(work)
        state, threshold, _, _, hops, index = data[:6]
        text = HopState.describe(state)
        channels = ChannelList(table).cycle
        return {
            "running": ("Hopping", "yes" if running else "no"),
            "state": ("State", HopState.named(state) + (f"  ({text})" if text else "")),
            "period": ("Period", f"{format_milliseconds(period)} on each channel"),
            "threshold": ("Threshold", f"{plural(threshold, 'cycle')} per channel"),
            "channels": ("Channels", str(channels) or "none"),
            "count": ("Round", f"{hops} hops over {plural(len(channels), 'channel')}"),
            "position": ("Position", str(index)),
            "frequency": ("Frequency", format_frequency(radio.carrier)),
        }

    @command(name="hop status", result_title="Hop status", record_history=False)
    async def hop_status(self):
        """Show whether the radio hops, how fast, and over which channels."""
        return aligned((await self._hopping()).values())

    @command(
        name="hop get",
        arguments={"setting": HopSetting.argument("Value to read; all if omitted")},
    )
    async def hop_get(self, setting: HopSetting | None = None):
        """Read one hopping value, or all that can be set."""
        rows = await self._hopping()
        names = [setting] if setting else [item.name for item in HopSetting.options]
        return CommandResult.append(aligned(rows[name] for name in names))

    @command(
        name="hop set channels",
        arguments={
            "channels": Argument(
                "Channel numbers in order, such as 1,5,9-13",
                completer=Suggestions(_suggest_channels),
            )
        },
    )
    async def hop_set_channels(self, channels: ChannelList):
        """Set the hop list; a channel is one step of modem set chanspc."""
        hops = await self.operate(Dongle.load_channels, list(channels))
        text = f"Channels: {channels}  ({plural(len(channels), 'channel')}"
        if hops % len(channels):
            text += (
                f"; the firmware makes {hops} hops per round, so the first "
                f"{hops % len(channels)} come up once more"
            )
        return CommandResult.append(f"{text})")

    @command(
        name="hop set state",
        arguments={"state": HopState.argument("Role in the hopping network")},
    )
    async def hop_set_state(self, state: HopState):
        """Set the role; the last three states also start the hop timer."""

        def work(dongle: Dongle) -> list[str]:
            """Set the state, after looking for what would disturb the timer."""
            sends = state.value in SENDING_STATES
            notes = timing_notes(dongle) if sends else []
            dongle.setFHSSstate(state.value)
            return notes

        notes = await self.operate(work)
        return self.with_notes(f"State: {state}  ({state.option.help})", notes)

    @command(
        name="hop set period",
        arguments={
            "dwell": Argument(
                "Time on each channel, such as 100 or 0.4s",
                completer=measured(Milliseconds, format_milliseconds, PERIODS),
            )
        },
    )
    async def hop_set_period(self, dwell: Milliseconds):
        """Set the time per channel, as closely as the chip's timer allows."""

        def work(dongle: Dongle) -> tuple[float, list[str]]:
            """Set the timer and return the period that results."""
            dongle.setMACperiod(dwell, dongle.mhz)
            return dongle.hop_period(), timing_notes(dongle)

        actual, notes = await self.operate(work)
        text = f"Period: {format_milliseconds(actual)} on each channel"
        if format_milliseconds(actual) != format_milliseconds(dwell):
            text += f"  (nearest step to {format_milliseconds(dwell)})"
        return self.with_notes(text, notes)

    @command(
        name="hop set threshold",
        arguments={"value": Argument("Timer cycles per channel, 1 to 255")},
    )
    async def hop_set_threshold(self, value: Threshold):
        """Set timer cycles per channel, which multiply the time on each."""

        def work(dongle: Dongle) -> tuple[float, list[str]]:
            """Set the threshold and return the period that results."""
            dongle.setMACthreshold(value)
            return dongle.hop_period(), timing_notes(dongle)

        period, notes = await self.operate(work)
        text = (
            f"Threshold: {plural(value, 'cycle')} per channel, "
            f"{format_milliseconds(period)} each"
        )
        return self.with_notes(text, notes)

    @command(name="hop start")
    async def hop_start(self):
        """Hop through the channels on the timer's schedule.

        The radio keeps its state. Use hop set state SYNCHED or SYNC_MASTER to send
        packets while it hops.
        """
        await self.operate(Dongle.startHopping)
        rows = await self._hopping()
        return CommandResult.append(
            f"Hopping: {rows['channels'][1]}, {rows['period'][1]}"
        )

    @command(name="hop stop")
    async def hop_stop(self):
        """Stay on one channel, and let normal transmissions work again."""

        def work(dongle: Dongle) -> float:
            """Stop the timer, leave the hopping state, and return the frequency."""
            dongle.stopHopping()
            dongle.setFHSSstate(rflib.FHSS_STATE_NONHOPPING)
            dongle.check_hopping()
            return dongle.snapshot().carrier

        carrier = await self.operate(work)
        return CommandResult.append(
            f"Hopping stopped on {format_frequency(carrier)}; radio set channel 0 "
            "returns to the base frequency"
        )

    @command(name="hop next")
    async def hop_next(self):
        """Move to the next channel of the list by hand."""
        await self.operate(Dongle.nextChannel)
        radio = await self.operate(Dongle.snapshot)
        return CommandResult.append(
            f"Channel: {radio['CHANNR']}, {format_frequency(radio.carrier)}"
        )

    @command(
        name="hop change", arguments={"channel": Argument("Channel number, 0 to 255")}
    )
    async def hop_change(self, channel: Byte):
        """Move to a channel at once, also one that is not on the list."""
        await self.operate(Dongle.changeChannel, channel)
        radio = await self.operate(Dongle.snapshot)
        return CommandResult.append(
            f"Channel: {channel}, {format_frequency(radio.carrier)}"
        )

    @command(name="hop sync")
    async def hop_sync(self):
        """Wait on one channel, and start hopping when a packet arrives.

        Set the same channels, period, and radio settings as the network first. With
        two dongles, use packet set flen 28 for the beacons, then hop sync on one and
        hop set state SYNCINGMASTER on the other, again if a beacon was missed.
        """
        await self.operate(Dongle.mac_SyncCell)
        radio = await self.operate(Dongle.snapshot)
        return CommandResult.append(
            f"Waiting for a packet on {format_frequency(radio.carrier)}; hop status "
            "shows when hopping started"
        )

    @command(
        name="hop xmit",
        arguments={
            "data": Argument(
                "Bytes as hex, text:..., or bits:..., up to 240",
                completer=complete_payloads,
            )
        },
    )
    async def hop_xmit(self, data: Payload):
        """Send a packet in the next free timer cycle, and wait until it is sent."""
        frame = encoded(self.encoding, data)
        packet = Packet(frame, 0, "tx", {"hopping": True})
        _, packet.timestamp = await self.operate(Dongle.FHSSxmit, frame)
        await self.record(packet)
        if self.jobs.show_sent(packet):
            return CommandResult.success()
        return CommandResult.append(packet_line(packet, self.encoding))
