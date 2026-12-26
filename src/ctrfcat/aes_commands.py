"""Commands for the AES coprocessor, which can encrypt and decrypt packets."""

from ctui import Argument, CommandResult, command

from ctrfcat.core import RadioApp
from ctrfcat.dongle import Dongle
from ctrfcat.formatting import aligned
from ctrfcat.options import AesMode, Inbound, Outbound
from ctrfcat.payloads import AesBlock

ZEROS = AesBlock(bytes(16))
# The mode byte holds the block mode in its upper half and the directions below.
OUTBOUND, INBOUND = 0x0C, 0x03
BLOCK = "16 bytes in hex; all zeros if omitted"


def describe_mode(mode: int) -> str:
    """Return the coprocessor's mode byte in words."""
    outbound, inbound = mode & OUTBOUND, mode & INBOUND
    # Without the enable bit, the type bit has no effect.
    outbound = outbound if outbound & 0x08 else 0
    inbound = inbound if inbound & 0x02 else 0
    cipher = mode & 0xF0
    name = f"{AesMode.named(cipher)}  ({AesMode.describe(cipher)})"
    return aligned(
        (
            ("AES", "on" if inbound or outbound else "off"),
            ("Mode", name),
            ("Received packets", Inbound.named(inbound)),
            ("Sent packets", Outbound.named(outbound)),
        )
    )


class AesCommands(RadioApp):
    """The aes command group."""

    @command(name="aes status", result_title="AES status", record_history=False)
    async def aes_status(self):
        """Show the mode; the chip cannot return keys."""
        reply, _ = await self.operate(Dongle.getAESmode)
        return describe_mode(reply[0])

    @command(
        name="aes set mode",
        arguments={
            "mode": AesMode.argument("Block cipher mode"),
            "inbound": Inbound.argument(
                "What to do with received packets", ("--inbound",)
            ),
            "outbound": Outbound.argument(
                "What to do with sent packets", ("--outbound",)
            ),
        },
    )
    async def aes_set_mode(
        self,
        mode: AesMode = AesMode("CBC"),
        inbound: Inbound = Inbound("decrypt"),
        outbound: Outbound = Outbound("encrypt"),
    ):
        """Turn encryption on in a mode, after setting key and IV.

        The radio pads data to 16 bytes, and nothing in a received packet tells how
        many bytes are padding.
        """
        value = mode.value | inbound.value | outbound.value
        await self.operate(Dongle.setAESmode, value)
        return CommandResult.append(describe_mode(value))

    @command(
        name="aes set key",
        record_history=False,
        arguments={"key": Argument(BLOCK)},
    )
    async def aes_set_key(self, key: AesBlock = ZEROS):
        """Set the 128-bit key until the dongle restarts.

        The command stays out of the project's history.
        """
        await self.operate(Dongle.setAESkey, key)
        return CommandResult.append("AES key set")

    @command(name="aes set iv", record_history=False, arguments={"iv": Argument(BLOCK)})
    async def aes_set_iv(self, iv: AesBlock = ZEROS):  # pylint: disable=invalid-name
        """Set the 128-bit initialization vector.

        Chained modes change it with every packet, so set it again after a packet
        was lost.
        """
        await self.operate(Dongle.setAESiv, iv)
        return CommandResult.append("AES IV set")

    @command(name="aes off")
    async def aes_off(self):
        """Send and receive packets without encryption; the key stays set."""
        await self.operate(Dongle.setAESmode, 0)
        return CommandResult.append("AES: off")
