"""Commands that decide where packets end and what happens to their bytes."""

from ctui import Argument, CommandResult, command

from ctrfcat.controls import SettingControls, setting_names
from ctrfcat.options import AddressCheck, Encoding
from ctrfcat.suggestions import measured, switch
from ctrfcat.units import BlockLength, Byte, PreambleQuality

PacketSetting = setting_names("packet")
FIXED_LENGTHS = (
    ("30", "RfCat's choice for discovering unknown signals"),
    ("60", "Several repetitions of a short remote code"),
    ("255", "Longest ordinary packet"),
    ("512", "Longest block, received in large-block mode"),
)
QUALITIES = (
    ("0", "Do not require a preamble"),
    ("2", "Require 8 preamble bits"),
    ("4", "Require 16 preamble bits"),
)


class MaximumLength(Byte):
    """The longest packet to accept in variable-length mode."""

    label = "length"
    minimum = 1


def _count_bytes(value: int) -> str:
    """Return a length for the hint shown while it is typed."""
    return f"{value} bytes"


def _count_bits(value: int) -> str:
    """Return a preamble quality threshold in bits."""
    return f"{value * 4} preamble bits"


class PacketCommands(SettingControls):
    """The packet command group."""

    @command(name="packet status", result_title="Packet status", record_history=False)
    async def packet_status(self):
        """Show every packet setting, and combinations that will not work."""
        return await self.report("packet")

    @command(
        name="packet get",
        arguments={
            "setting": PacketSetting.argument("Setting to read; all if omitted")
        },
    )
    async def packet_get(self, setting: PacketSetting | None = None):
        """Read one packet setting, or all of them."""
        return await self.current("packet", setting)

    @command(
        name="packet set flen",
        arguments={
            "flen": Argument(
                "Bytes in every packet, 1 to 512",
                completer=measured(BlockLength, _count_bytes, FIXED_LENGTHS),
            )
        },
    )
    async def packet_set_flen(self, flen: BlockLength = BlockLength(255)):
        """Use packets of a fixed length.

        This suits unknown signals, because the radio then ends every packet at the
        same point whatever it contains. Lengths above 255 also turn on the
        firmware's large-block mode, which only affects reception.
        """
        return await self.change("len", {"mode": "fixed", "bytes": int(flen)})

    @command(
        name="packet set vlen",
        arguments={"maxlen": Argument("Longest packet to accept, 1 to 255")},
    )
    async def packet_set_vlen(self, maxlen: MaximumLength = MaximumLength(255)):
        """Use packets that begin with a length byte.

        The radio adds the byte when it sends, and removes it from received packets.
        """
        return await self.change("len", {"mode": "variable", "bytes": int(maxlen)})

    @command(
        name="packet set pqt",
        arguments={
            "num": Argument(
                "Threshold 0 to 7, in steps of four bits",
                completer=measured(PreambleQuality, _count_bits, QUALITIES),
            )
        },
    )
    async def packet_set_pqt(self, num: PreambleQuality):
        """Require some preamble before a sync word counts, against false starts."""
        return await self.change("pqt", num)

    @command(
        name="packet set addr",
        arguments={"addr": Argument("Address byte, such as 0x42")},
    )
    async def packet_set_addr(self, addr: Byte):
        """Set the address that packet set addrcheck compares."""
        return await self.change("addr", addr)

    @command(
        name="packet set addrcheck",
        arguments={"check": AddressCheck.argument("Which packets to accept")},
    )
    async def packet_set_addrcheck(self, check: AddressCheck):
        """Drop packets for other addresses in the radio."""
        return await self.change("addrcheck", check)

    @command(
        name="packet set crc",
        arguments={
            "enable": Argument(
                "Hardware checksum",
                completer=switch(
                    "Append a CRC-16, and drop packets where it is wrong",
                    "Send and deliver packets without a check",
                ),
            )
        },
    )
    async def packet_set_crc(self, enable: bool):
        """Let the radio add and check TI's CRC-16."""
        return await self.change("crc", enable)

    @command(
        name="packet set datawhitening",
        arguments={
            "enable": Argument(
                "Hardware whitening",
                completer=switch(
                    "Combine data with TI's PN9 sequence",
                    "Send data unchanged",
                ),
            )
        },
    )
    async def packet_set_datawhitening(self, enable: bool):
        """Whiten everything after the sync word."""
        return await self.change("datawhitening", enable)

    @command(
        name="packet set appendstatus",
        arguments={
            "enable": Argument(
                "Status bytes",
                completer=switch(
                    "Append two status bytes, which RfCat's firmware discards",
                    "Deliver packets without status bytes",
                ),
            )
        },
    )
    async def packet_set_appendstatus(self, enable: bool):
        """Let the radio append RSSI and LQI; standard firmware drops them."""
        return await self.change("appendstatus", enable)

    @command(
        name="packet set endec",
        arguments={"encoding": Encoding.argument("Encoding to add and remove")},
    )
    async def packet_set_endec(self, encoding: Encoding):
        """Encode payloads before sending, and decode them for display.

        This computer does the work, not the radio. Captures keep the bytes that were
        on the air, so another encoding can be tried on them later.
        """
        self.connection.require()
        self.encoding = encoding
        self.pane.refresh()
        return CommandResult.append(f"Encoder: {encoding}  ({encoding.option.help})")
