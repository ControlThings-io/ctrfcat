"""Commands for the hardware itself: find, start, inspect, reset, and stop it."""

import asyncio
import struct
import time
from importlib.metadata import version

import rflib
from ctui import Argument, CommandError, CommandResult, command

from ctrfcat.core import RadioApp
from ctrfcat.discovery import (
    UsbId,
    choose,
    complete_dongles,
    describe_dongles,
    find_dongles,
)
from ctrfcat.dongle import Dongle, DongleLost
from ctrfcat.formatting import aligned, clock, plural, printable
from ctrfcat.options import USB_COMMANDS, UsbApp, UsbCommand, usb_commands
from ctrfcat.payloads import Payload, hex_lines
from ctrfcat.profiles import LAST_PROFILE, compare_profiles, describe_profile
from ctrfcat.suggestions import Suggestions, measured, switch
from ctrfcat.units import Count, Milliseconds, format_milliseconds, format_seconds

PING_DATA = Payload("text:ABCDEFGHIJKLMNOPQRSTUVWXYZ")
# The chip's USB address register. rflib's ep0GetAddr returns flash memory instead.
USBADDR = 0xDE00
# Where the firmware looks for its serial number, a dongle without one holds this part
# of its bootloader. It is the same on every YARD Stick One.
UNSET_SERIAL = bytes.fromhex("d005d006d0078d828e838ff0ec0211d1")
BOOTLOADER_WARNING = (
    "Switch to the bootloader? The dongle then only accepts new firmware until it is "
    "plugged in again."
)
# Code pairs in the memory that rflib checks for CC-Bootloader.
BOOTLOADER_MARKS = ((0xDF46, 0xF0), (0xDF47, 0x0D))
WAITS = (("1000", "One second, RfCat's default"), ("5000", "Five seconds"))
WAIT = Argument(
    "Time to wait for an answer",
    completer=measured(Milliseconds, format_milliseconds, WAITS),
    flags=("--wait",),
)
STATUS_CODES = {
    0: "none",
    2: "USB started",
    10: "USB resumed",
    11: "USB reset",
    12: "USB command received",
    13: "radio interrupt handled",
    16: "radio event",
    17: "radio data",
    18: "sending a message to the computer",
    19: "part of a message was sent to the computer",
    20: "a message was sent to the computer",
}
ERROR_CODES = {
    0: "none",
    1: "data for the computer was overwritten",
    4: "a control request was refused",
    5: "a command arrived while another was being read",
    6: "a command was too long",
    7: "a malformed command arrived",
    8: "the USB endpoint stalled",
    9: "USB data was left over",
    16: "receive overflow: packets came faster than they were read",
    17: "transmit underflow: data came slower than it was sent",
    18: "a packet was dropped, or a long transmission ran out of data",
    19: "the radio never started transmitting; the channel may have been busy",
    20: "the radio never stopped transmitting",
    21: "the command does not fit the current radio mode",
    22: "the block size does not fit the current mode",
    23: "a long transmission was continued without being started",
    24: "the transmit buffer was full",
}


def _ping_control(dongle: Dongle) -> bool:
    """Return whether the control endpoint echoes a request.

    This works while the firmware no longer reads ordinary commands. rflib's
    ep0Ping sends the request for reading memory instead.
    """
    request, value, length = rflib.const.EP0_CMD_PING0, 0x5250, 8
    reply = bytes(
        dongle._recvEP0(  # pylint: disable=protected-access
            request=request, value=value, length=length, timeout=1000
        )
    )
    # The first byte is the request type, which depends on the operating system.
    return reply[1:] == struct.pack("<BHHH", request, value, 0, length)


def _check_command(application: UsbApp, cmd: UsbCommand | None) -> None:
    """Refuse a command name that belongs to another firmware application."""
    if cmd is not None and cmd.app not in (None, application.value):
        raise CommandError(
            f"{USB_COMMANDS[cmd.app][cmd][0]} belongs to {UsbApp.named(cmd.app)}, not "
            f"to {application}"
        )


def _describe_code(names: dict[int, str], code: int) -> str:
    """Return a firmware status code with its meaning."""
    return f"{code:#04x}  {names.get(code, 'unknown')}"


class DongleCommands(RadioApp):
    """The dongle command group."""

    @command(
        name="dongle discover",
        result_title="Dongles",
        record_history=False,
        arguments={
            "usb_id": Argument(
                "Also list this vendor and product ID, such as 1d50:605b",
                flags=("--usb-id",),
            )
        },
    )
    async def dongle_discover(self, usb_id: UsbId | None = None):
        """List connected RfCat dongles without opening them."""
        dongles = await asyncio.to_thread(find_dongles, usb_id, self.connection.found)
        return describe_dongles(dongles)

    @command(
        name="dongle start",
        arguments={
            "device": Argument(
                "Index or serial number of the dongle, or sim",
                completer=Suggestions(complete_dongles),
            ),
            "safe": Argument(
                "Send no commands yet, to inspect firmware that does not answer",
                flags=("--safe",),
            ),
            "usb_id": Argument(
                "Also accept this vendor and product ID, such as 1d50:605b",
                flags=("--usb-id",),
            ),
        },
    )
    async def dongle_start(
        self, device: str = "0", safe: bool = False, usb_id: UsbId | None = None
    ):
        """Connect to a dongle; the first one unless another is named.

        The radio starts in receive mode with whatever settings the dongle has now.
        They survive until it is unplugged or reset. sim starts a simulated dongle for
        practice, with a gate remote on 433.92 MHz and a sensor on 915 MHz nearby.
        """
        if self.connection.dongle and self.connection.dongle.lost:
            await self.release()
        self.connection.require_closed()
        dongles = []
        if device.lower() != "sim":
            dongles = await asyncio.to_thread(find_dongles, usb_id)
        await self.connection.open(choose(device, dongles), safe)
        label = self.connection.found.label
        if safe:
            return CommandResult.append(
                f"Dongle STARTED in safe mode: {label}\n"
                "Try dongle ping --ep0, dongle codes, and dongle reset --usb"
            )
        radio = await self.connection.run(Dongle.snapshot)
        dongle = self.connection.require()
        lines = [
            f"Dongle STARTED: {label}",
            f"Firmware: {self.connection.firmware} on a {dongle.chipstr} with "
            f"{dongle.mhz} MHz crystal",
            f"Radio: {radio.summary}, receiving",
        ]
        saved = (await self.configs.list()).get(LAST_PROFILE)
        if saved and compare_profiles(saved, describe_profile(radio, self.encoding)):
            lines.append(
                f"The settings from last time are saved: radio config load "
                f"{LAST_PROFILE}"
            )
        return CommandResult.append("\n".join(lines))

    @command(name="dongle stop")
    async def dongle_stop(self):
        """Silence the radio, finish recording, and let the dongle go.

        The current settings are saved as the config named last.
        """
        found = self.connection.found
        if not found:
            raise CommandError("No dongle is started")
        await self.release()
        return CommandResult.append(f"Dongle STOPPED: {found.label}")

    @command(name="dongle status", result_title="Dongle status", record_history=False)
    async def dongle_status(self):
        """Show hardware, firmware, and what this session is doing with them."""
        dongle, found = self.connection.require(), self.connection.found

        def work(dongle: Dongle) -> tuple:
            """Read what rflib calls the hardware configuration."""
            marks = [dongle.peek(address)[0] for address, _ in BOOTLOADER_MARKS]
            return dongle.getCompilerInfo(), dongle.getDeviceSerialNumber(), marks

        compiler, serial, marks = await self.operate(work)
        present = marks == [mark for _, mark in BOOTLOADER_MARKS]
        rows = [
            ("Dongle", found.label),
            ("Manufacturer", found.maker),
            ("USB ID", "" if found.simulated else found.usb_name),
            ("Chip", f"{dongle.chipstr}, {dongle.mhz} MHz crystal"),
            ("Firmware", self.connection.firmware),
            ("Compiler", printable(compiler.decode("ascii", "replace"))),
            ("Firmware serial", "not set" if serial == UNSET_SERIAL else serial.hex()),
            ("Bootloader", "CC-Bootloader" if present else "not installed"),
            ("RfCat library", f"{version('rfcat')} (rflib {rflib.RFLIB_VERSION})"),
            ("Radio", dongle.settings.summary if dongle.settings else "not read yet"),
            ("Activity", ", ".join(self.jobs.progress) or "none"),
        ]
        return aligned(row for row in rows if row[1])

    @command(
        name="dongle ping",
        arguments={
            "count": Argument("Number of requests", flags=("--count",)),
            "data": Argument("Bytes that must come back", flags=("--data",)),
            "wait": WAIT,
            "ep0": Argument(
                "Use the control endpoint, which works when the firmware is stuck",
                flags=("--ep0",),
            ),
        },
    )
    async def dongle_ping(
        self,
        count: Count = Count(10),
        data: Payload = PING_DATA,
        wait: Milliseconds = Milliseconds(1000),
        ep0: bool = False,
    ):
        """Check the USB connection: send data, compare the echo, and time it."""

        def ping(dongle: Dongle) -> float | None:
            """Return the milliseconds until the right answer came, or None."""
            started = time.perf_counter()
            try:
                if ep0:
                    good = _ping_control(dongle)
                else:
                    address = rflib.APP_SYSTEM, rflib.SYS_CMD_PING
                    good = dongle.send(*address, data, wait)[0] == data
            except DongleLost:
                raise
            except CommandError:
                good = False
            return (time.perf_counter() - started) * 1000 if good else None

        self.connection.require()
        results = []
        with self.jobs.attend("Ping", "ping", count=count) as job:
            while not job.expired():
                results.append(await self.connection.run(ping))
                job.done += 1
        times = [result for result in results if result is not None]
        text = f"{len(times)} of {plural(job.done, 'ping')} answered correctly"
        if times:
            text += (
                f"; min {min(times):.1f} ms, average {sum(times) / len(times):.1f} ms, "
                f"max {max(times):.1f} ms"
            )
        return CommandResult.append(text)

    @command(
        name="dongle reset",
        arguments={
            "usb": Argument(
                "Reset only the USB port, which helps when the firmware is stuck",
                flags=("--usb",),
            )
        },
    )
    async def dongle_reset(self, usb: bool = False):
        """Restart the chip, which sets every radio register to its default.

        This takes a few seconds. --usb keeps the registers, and makes a dongle
        answer again that no longer does; start it with --safe first.
        """
        self.connection.require()
        found = self.connection.found
        await self.jobs.stop()
        await self.finish_sending()
        await self.recorder.close()
        await self.connection.restart(usb_only=usb)
        radio = await self.connection.run(Dongle.snapshot)
        return CommandResult.append(
            f"Dongle RESET: {found.label}\nRadio: {radio.summary}, receiving"
        )

    @command(
        name="dongle bootloader",
        arguments={"confirm": Argument("Switch without asking", flags=("--confirm",))},
    )
    async def dongle_bootloader(self, confirm: bool = False):
        """Switch to the bootloader for a firmware update over USB.

        Flash with the tools that come with RfCat's firmware. Unplug the dongle and
        plug it in again to go back without an update.
        """
        self.connection.require()
        if not await self.approve(BOOTLOADER_WARNING, confirm):
            return CommandResult.rejected()
        found = self.connection.found
        await self.jobs.stop()
        await self.finish_sending()
        await self.recorder.close()
        await self.connection.leave(Dongle.bootloader)
        return CommandResult.append(f"Dongle in BOOTLOADER mode: {found.label}")

    @command(
        name="dongle led",
        arguments={
            "state": Argument(
                "Whether the LED may blink",
                completer=switch("Blink with radio traffic", "Keep the LED dark"),
            )
        },
    )
    async def dongle_led(self, state: bool):
        """Turn the activity LED on or off."""
        await self.operate(Dongle.setLedMode, int(state))
        return CommandResult.append(f"LED: {'on' if state else 'off'}")

    @command(name="dongle codes")
    async def dongle_codes(self):
        """Show the firmware's last status and error code.

        They are read through the control endpoint and usually still work when the
        firmware no longer answers commands.
        """
        codes = await self.operate(Dongle.getDebugCodes)
        if not codes or len(codes) != 2:
            raise CommandError("The dongle returned no codes")
        status, error = codes
        return CommandResult.append(
            f"Last status: {_describe_code(STATUS_CODES, status)}\n"
            f"Last error:  {_describe_code(ERROR_CODES, error)}"
        )

    @command(name="dongle codes clear")
    async def dongle_codes_clear(self):
        """Forget the firmware's last status and error code."""
        await self.operate(Dongle.clearDebugCodes)
        return CommandResult.append("Firmware codes cleared")

    @command(name="dongle address")
    async def dongle_address(self):
        """Show the USB address that the chip uses, read from its own register.

        This works through the control endpoint, so it also tells whether the dongle
        still answers there.
        """
        data = await self.operate(Dongle.ep0Peek, USBADDR, 1)
        if not data:
            raise CommandError("The dongle returned no address")
        return CommandResult.append(f"USB address: {data[0] & 0x7F}")

    @command(name="dongle log", result_title="Firmware messages", record_history=False)
    async def dongle_log(self):
        """Show text that the firmware sent, which explains some failures."""
        messages = list(self.connection.require().log)
        if not messages:
            return "The firmware has sent no messages."
        return "\n".join(f"{clock(moment)}  {text}" for moment, text in messages)

    @command(
        name="dongle send",
        arguments={
            "application": UsbApp.argument("Firmware application"),
            "cmd": Argument(
                "Command name such as SYS_CMD_PING, or its number",
                completer=Suggestions(usb_commands),
            ),
            "data": Argument("Command data as hex, text:..., or bits:..."),
            "wait": WAIT,
        },
    )
    async def dongle_send(
        self,
        application: UsbApp,
        cmd: UsbCommand,
        data: Payload | None = None,
        wait: Milliseconds = Milliseconds(1000),
    ):
        """Send a raw firmware command and show its answer.

        This reaches functions of custom firmware that ctrfcat has no command for.
        Nothing checks the data, and a wrong command can stop the firmware.
        """
        _check_command(application, cmd)
        reply, _ = await self.operate(
            Dongle.send, application.value, int(cmd), data or b"", wait
        )
        await self.operate(Dongle.snapshot)
        return CommandResult.append(_message_text(application.value, cmd, reply))

    @command(
        name="dongle recv",
        arguments={
            "application": UsbApp.argument("Firmware application"),
            "cmd": Argument(
                "Only messages of this command",
                completer=Suggestions(usb_commands),
                flags=("--cmd",),
            ),
            "wait": WAIT,
            "all": Argument(
                "Show every waiting message instead of the next one", flags=("--all",)
            ),
        },
    )
    async def dongle_recv(
        self,
        application: UsbApp,
        cmd: UsbCommand | None = None,
        wait: Milliseconds = Milliseconds(1000),
        all: bool = False,  # pylint: disable=redefined-builtin
    ):
        """Show a raw message that the firmware sent without being asked."""
        self.jobs.check(alone=True)
        _check_command(application, cmd)
        dongle = self.connection.require()
        if all:
            queues = dongle.recvAll(application.value, cmd)
            queues = queues if cmd is None else {cmd: queues}
            lines = [
                _message_text(application.value, number, payload)
                for number, messages in queues.items()
                for payload, _ in messages
            ]
            return CommandResult.append("\n".join(lines) or "No messages are waiting")
        with self.jobs.attend("Receive", "receive", duration=wait / 1000) as job:
            message = await self.await_message(job, application.value, cmd)
        if message is None:
            return CommandResult.append(
                f"No message within {format_seconds(job.waited)}"
            )
        return CommandResult.append(_message_text(application.value, cmd, message[0]))


def _message_text(app: int, cmd: int | None, payload: bytes) -> str:
    """Return a firmware message with the name of its command."""
    name, _ = USB_COMMANDS.get(app, {}).get(cmd, ("", ""))
    origin = f"{app:#04x}" + ("" if cmd is None else f"/{cmd:#04x}")
    lead = f"{origin} {name}".rstrip() + f", {plural(len(payload), 'byte')}: "
    if len(payload) <= 16:
        return lead + hex_lines(payload)[0]
    return "\n".join([lead.rstrip(), *(f"  {line}" for line in hex_lines(payload))])
