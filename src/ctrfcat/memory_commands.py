"""Commands that read and write chip memory and radio registers."""

from ctui import Argument, CommandError, CommandResult, CompletionItem, command
from tabulate import tabulate

from ctrfcat.core import RadioApp
from ctrfcat.dongle import Dongle
from ctrfcat.formatting import aligned, bullets, plural
from ctrfcat.payloads import Payload, ascii_view
from ctrfcat.registers import (
    BASE,
    REGISTERS,
    SIZE,
    RegisterName,
    complete_registers,
    complete_writable,
)
from ctrfcat.suggestions import Suggestions
from ctrfcat.units import Byte, Integer, Word

ROW_BYTES = 16
CHUNK = 256
# The control endpoint moves at most this much in one request.
CONTROL_CHUNK = 64
PLACES = (
    ("0xdf00", "Radio registers, 62 bytes"),
    ("0xde00", "USB controller registers"),
    ("0xf000", "Start of RAM, 4 KB"),
    ("0x0000", "Start of flash memory"),
)
EP0 = Argument(
    "Use the control endpoint, which works when the firmware is stuck",
    flags=("--ep0",),
)
SUPPRESS = Argument(
    "Do not idle the radio around the change, as RfCat does otherwise",
    flags=("--suppress",),
)


class Address(Word):
    """An address in the chip's memory."""

    label = "address"


class ByteCount(Integer):
    """How many bytes to read."""

    label = "bytecount"
    minimum, maximum = 1, 0x10000


class BitNumber(Integer):
    """The position of a register field's lowest bit."""

    label = "bitnum"
    minimum, maximum = 0, 7


class BitSize(Integer):
    """The number of bits in a register field."""

    label = "bitsz"
    minimum, maximum = 1, 8


def _places(_context) -> list[CompletionItem]:
    """Suggest where to find something in memory."""
    return [CompletionItem(address, text) for address, text in PLACES]


ADDRESS = Argument("Address such as 0xdf00", completer=Suggestions(_places))


def memory_rows(address: int, data: bytes) -> str:
    """Return memory with addresses, 16 bytes per line."""
    lines = []
    for start in range(0, len(data), ROW_BYTES):
        chunk = data[start : start + ROW_BYTES]
        lines.append(
            f"{address + start:#06x}  {chunk.hex(' '):<{ROW_BYTES * 3 - 1}}  "
            f"|{ascii_view(chunk)}|"
        )
    return "\n".join(lines)


def _check_end(address: int, count: int) -> None:
    """Refuse a range that leaves the address space."""
    if address + count > 0x10000:
        raise CommandError(
            f"{plural(count, 'byte')} at {address:#06x} would go beyond 0xffff"
        )


class MemoryCommands(RadioApp):
    """The memory and register command groups."""

    # Memory --------------------------------------------------------------------

    @command(
        name="memory peek",
        arguments={
            "addr": ADDRESS,
            "bytecount": Argument("Bytes to read", flags=("--bytecount",)),
            "ep0": EP0,
        },
    )
    async def memory_peek(
        self, addr: Address, bytecount: ByteCount = ByteCount(1), ep0: bool = False
    ):
        """Read memory and show it in hex and ASCII."""
        _check_end(addr, bytecount)

        def work(dongle: Dongle) -> bytes:
            """Read in pieces that fit into one request."""
            data = b""
            size = CONTROL_CHUNK if ep0 else CHUNK
            read = dongle.ep0Peek if ep0 else dongle.peek
            while len(data) < bytecount:
                count = min(size, bytecount - len(data))
                part = bytes(read(addr + len(data), count))
                if not part:
                    raise CommandError(
                        f"Nothing came back from {addr + len(data):#06x}"
                    )
                data += part
            return data

        return CommandResult.append(memory_rows(addr, await self.operate(work)))

    @command(
        name="memory poke",
        arguments={
            "addr": ADDRESS,
            "data": Argument("Bytes to write, in hex"),
            "ep0": EP0,
        },
    )
    async def memory_poke(self, addr: Address, data: Payload, ep0: bool = False):
        """Write bytes to memory, then show what is there."""
        _check_end(addr, len(data))

        def work(dongle: Dongle) -> bytes:
            """Write in pieces that fit into one request, and read back."""
            size = CONTROL_CHUNK if ep0 else CHUNK
            write, read = dongle.poke, dongle.peek
            if ep0:
                write, read = dongle.ep0Poke, dongle.ep0Peek
            result = b""
            for start in range(0, len(data), size):
                part = bytes(data[start : start + size])
                write(addr + start, part)
                result += bytes(read(addr + start, len(part)))
            return result

        return await self._written(addr, bytes(data), await self.operate(work))

    @command(
        name="memory poke8",
        arguments={"addr": ADDRESS, "value": Argument("Value from 0 to 255")},
    )
    async def memory_poke8(self, addr: Address, value: Byte):
        """Write one byte, given as a number."""
        return await self._poke_number(addr, value, Dongle.poke8, 1)

    @command(
        name="memory poke16",
        arguments={"addr": ADDRESS, "value": Argument("Value from 0 to 65535")},
    )
    async def memory_poke16(self, addr: Address, value: Word):
        """Write a 16-bit number, low byte first."""
        return await self._poke_number(addr, value, Dongle.poke16, 2)

    async def _poke_number(self, addr: int, value: int, write, size: int):
        """Write a number, and show the memory afterwards."""
        _check_end(addr, size)

        def work(dongle: Dongle) -> bytes:
            """Write the number and read it back."""
            write(dongle, addr, value)
            return dongle.peek(addr, size)

        data = value.to_bytes(size, "little")
        return await self._written(addr, data, await self.operate(work))

    async def _written(self, addr: int, data: bytes, result: bytes) -> CommandResult:
        """Return memory after a write, and say when it holds something else."""
        if addr < BASE + SIZE and addr + len(data) > BASE:
            await self.operate(Dongle.snapshot)
        text = memory_rows(addr, result)
        if result != data:
            text += "\nThe memory does not hold what was written; it may be read-only"
        return CommandResult.append(text)

    @command(name="memory interrupts")
    async def memory_interrupts(self):
        """Show the chip's interrupt and DMA registers."""
        registers = await self.operate(Dongle.getInterruptRegisters)
        return CommandResult.append(
            aligned(
                (name, f"{value[0]:#04x}  {value[0]:08b}")
                for name, value in registers.items()
            )
        )

    @command(name="memory address")
    async def memory_address(self):
        """Show the USB controller's registers, starting with USBADDR.

        This uses the control endpoint, like RfCat's ep0GetAddr.
        """
        data = await self.operate(Dongle.ep0GetAddr)
        return CommandResult.append(memory_rows(0xDE00, bytes(data)))

    # Registers -----------------------------------------------------------------

    @command(name="register list", result_title="Radio registers", record_history=False)
    async def register_list(self):
        """List every radio register with its value and purpose."""
        radio = await self.operate(Dongle.snapshot)
        rows = [
            (item.name, f"{item.address:#06x}", f"{radio[item.name]:#04x}", item.help)
            for item in REGISTERS
        ]
        headers = ("Name", "Address", "Value", "Purpose")
        return tabulate(rows, headers=headers, disable_numparse=True)

    @command(
        name="register get",
        arguments={
            "register": Argument(
                "Name such as MDMCFG2, or an address", completer=complete_registers
            )
        },
    )
    async def register_get(self, register: RegisterName):
        """Show a register's value and what each bit field holds."""
        value = await self.operate(Dongle.peek, register)
        return CommandResult.append(_register_text(register, value[0]))

    @command(
        name="register set",
        arguments={
            "register": Argument(
                "Name such as MDMCFG2, or an address", completer=complete_writable
            ),
            "value": Argument("Value from 0 to 255, such as 0x3b"),
            "suppress": SUPPRESS,
        },
    )
    async def register_set(
        self, register: RegisterName, value: Byte, suppress: bool = False
    ):
        """Write a register, idling the radio for a moment."""
        return await self._change(
            register,
            lambda dongle: dongle.setRFRegister(register, value, suppress),
        )

    @command(
        name="register setbits",
        arguments={
            "register": Argument(
                "Name such as MDMCFG2, or an address", completer=complete_writable
            ),
            "bitnum": Argument("Lowest bit of the field, 0 to 7"),
            "bitsz": Argument("Number of bits in the field"),
            "val": Argument("New value of the field"),
            "suppress": SUPPRESS,
        },
    )
    async def register_setbits(
        self,
        register: RegisterName,
        bitnum: BitNumber,
        bitsz: BitSize,
        val: Byte,
        suppress: bool = False,
    ):
        """Change some bits of a register, and keep the others."""
        if bitnum + bitsz > 8:
            raise CommandError(
                f"A register has 8 bits; bit {bitnum + bitsz - 1} is not one"
            )
        if val >= 1 << bitsz:
            raise CommandError(f"{val} does not fit into {plural(bitsz, 'bit')}")
        return await self._change(
            register,
            lambda dongle: dongle.setRFbits(register, bitnum, bitsz, val, suppress),
        )

    async def _change(self, register: RegisterName, write) -> CommandResult:
        """Write a register, and show the value that it has afterwards."""
        if register.register and not register.register.writable:
            raise CommandError(f"{register.label} is a read-only status register")
        before = self.connection.require().settings

        def work(dongle: Dongle):
            """Write, read back, and update the decoded settings."""
            write(dongle)
            value = dongle.peek(register)[0]
            return value, dongle.snapshot()

        value, radio = await self.operate(work)
        text, notes = _register_text(register, value), radio.advice(before)
        return CommandResult.append(f"{text}\n{bullets(notes)}" if notes else text)


def _register_text(register: RegisterName, value: int) -> str:
    """Return a register's value, purpose, and bit fields."""
    lines = [f"{register.label} ({int(register):#06x}): {value:#04x}  {value:08b}"]
    known = register.register
    if known:
        lines[0] += f"  {known.help}"
        rows = [
            (
                f"[{item.span}] {item.name}",
                str(item.extract(value))
                + (f"  ({item.extract(value):0{item.size}b})" if item.size > 1 else ""),
            )
            for item in known.fields
        ]
        if rows:
            lines.append(aligned(rows, "  "))
    return "\n".join(lines)
