"""Commands for the AES coprocessor, which can encrypt and decrypt packets."""

import rflib
from ctui import Argument, CommandResult, command

from ctrfcat.core import RadioApp
from ctrfcat.dongle import AES_MODE, STREAM_MODES, Dongle
from ctrfcat.formatting import aligned
from ctrfcat.options import AesMode, Inbound, Outbound
from ctrfcat.payloads import AesBlock

ZEROS = AesBlock(bytes(16))
# The mode byte holds the block mode in its upper half and the directions below.
OUTBOUND, INBOUND = 0x0C, 0x03
ECB_NOTE = (
    "RfCat's firmware handles the last 16 bytes of each packet as if the mode were "
    "CBC, so no device, not even another RfCat, can read them"
)
STREAM_NOTE = (
    "RfCat's firmware gets this mode wrong. No device, not even another RfCat, can "
    "read what it sends, and it can't read others"
)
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
        many bytes are padding. CBC and CBCMAC follow the standard. After CFB, OFB,
        or CTR, only dongle reset allows another key or IV.
        """
        value = mode.value | inbound.value | outbound.value
        await self.operate(Dongle.setAESmode, value)
        notes = [ECB_NOTE] if mode.value == rflib.ENCCS_MODE_ECB else []
        if mode.value in STREAM_MODES:
            notes = [STREAM_NOTE]
        return self.with_notes(describe_mode(value), notes)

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

        def stop(dongle: Dongle) -> None:
            """Keep the mode's name, which tells the next session what was used."""
            dongle.setAESmode(dongle.getAESmode()[0][0] & AES_MODE)

        await self.operate(stop)
        return CommandResult.append("AES: off")
