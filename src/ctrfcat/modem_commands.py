"""Commands for the modem: modulation, data rate, filters, and synchronization."""

from ctui import Argument, CommandError, CompletionItem, command

from ctrfcat.controls import SettingControls, setting_names
from ctrfcat.dongle import Dongle
from ctrfcat.formatting import plural
from ctrfcat.options import (
    DATA_RATES,
    DEVIATIONS,
    SPACINGS,
    SYNC_WORDS,
    BitSyncLimit,
    Modulation,
    Preamble,
    SyncMode,
)
from ctrfcat.settings import SETTINGS
from ctrfcat.suggestions import Suggestions, measured, switch
from ctrfcat.units import (
    Baud,
    Byte,
    Hertz,
    Integer,
    SyncWord,
    format_baud,
    format_hertz,
)

ModemSetting = setting_names("modem")


class SpacingExponent(Integer):
    """The exponent of the channel spacing register."""

    label = "exponent"
    minimum, maximum = 0, 3


def _suggest_filters(context) -> list[tuple[str, str]]:
    """Return the filter widths that this dongle's chip offers."""
    dongle = context.connection.dongle
    clock = (dongle.mhz if dongle else 24) * 1e6
    radio = dongle.settings if dongle else None
    widths = sorted(
        clock / (8 * (4 + mantissa) * 2**exponent)
        for mantissa in range(4)
        for exponent in range(4)
    )
    items = []
    for width in widths:
        text = "Passes less noise when narrow, tolerates more frequency error when wide"
        if radio:
            fits = width >= radio.needed_bandwidth
            text = "Fits the current signal" if fits else "Narrower than the signal"
        items.append((f"{width / 1e3:g}k", text))
    return items


def _suggest_sync_words(context) -> list[CompletionItem]:
    """Suggest words from the last discovery, then well-known ones."""
    found = context.app.sync_words.most_common(8)
    items = [
        CompletionItem(
            f"{word:04X}", f"Seen in {plural(count, 'packet')} by radio discover"
        )
        for word, count in found
    ]
    known = {f"{word:04X}" for word, _ in found}
    return items + [
        CompletionItem(text, help) for text, help in SYNC_WORDS if text not in known
    ]


class ModemCommands(SettingControls):
    """The modem command group."""

    @command(name="modem status", result_title="Modem status", record_history=False)
    async def modem_status(self):
        """Show every modem setting, and combinations that will not work."""
        return await self.report("modem")

    @command(
        name="modem get",
        arguments={"setting": ModemSetting.argument("Setting to read; all if omitted")},
    )
    async def modem_get(self, setting: ModemSetting | None = None):
        """Read one modem setting, or all of them."""
        return await self.current("modem", setting)

    @command(
        name="modem set modulation",
        arguments={
            "modulation": Modulation.argument("How bits become radio signals"),
            "invert": Argument(
                "For ASK and OOK, swap the power of ones and zeros",
                flags=("--invert",),
            ),
        },
    )
    async def modem_set_modulation(self, modulation: Modulation, invert: bool = False):
        """Choose the modulation; the output power moves along."""
        return await self.change(
            "modulation",
            modulation,
            lambda dongle, value: dongle.setMdmModulation(value.value, invert=invert),
        )

    @command(
        name="modem set drate",
        arguments={
            "drate": Argument(
                "Symbols per second, such as 4800 or 4.8k",
                completer=measured(Baud, format_baud, DATA_RATES),
            )
        },
    )
    async def modem_set_drate(self, drate: Baud):
        """Set the data rate; a symbol is the shortest pulse of the signal."""
        return await self.change("drate", drate)

    @command(
        name="modem set deviatn",
        arguments={
            "deviatn": Argument(
                "Distance of each tone from the carrier, such as 20k",
                completer=measured(Hertz, format_hertz, DEVIATIONS),
            )
        },
    )
    async def modem_set_deviatn(self, deviatn: Hertz):
        """Set the frequency deviation of 2-FSK, GFSK, and 4-FSK."""
        return await self.change("deviatn", deviatn)

    @command(
        name="modem set chanbw",
        arguments={
            "bw": Argument(
                "Receive filter width, such as 100k",
                completer=measured(Hertz, format_hertz, _suggest_filters),
            )
        },
    )
    async def modem_set_chanbw(self, bw: Hertz):
        """Set the receive filter; the chip offers 16 widths."""
        return await self.change("chanbw", bw)

    @command(
        name="modem set chanspc",
        arguments={
            "chanspc": Argument(
                "Distance between channels, such as 200k",
                completer=measured(Hertz, format_hertz, SPACINGS),
            ),
            "mantissa": Argument(
                "Raw MDMCFG0 value instead of a distance", flags=("--mantissa",)
            ),
            "exponent": Argument(
                "Raw CHANSPC_E value, 0 to 3; goes with --mantissa",
                flags=("--exponent",),
            ),
        },
    )
    async def modem_set_chanspc(
        self,
        chanspc: Hertz | None = None,
        mantissa: Byte | None = None,
        exponent: SpacingExponent | None = None,
    ):
        """Set the channel spacing as a distance or as raw register values."""
        if chanspc is not None and mantissa is None and exponent is None:
            return await self.change("chanspc", chanspc)
        if chanspc is not None or mantissa is None or exponent is None:
            raise CommandError(
                "Give either a distance, or --mantissa together with --exponent"
            )
        return await self.change(
            "chanspc",
            None,
            lambda dongle, _: dongle.setMdmChanSpc(
                chanspc_m=mantissa, chanspc_e=exponent, mhz=dongle.mhz
            ),
        )

    @command(
        name="modem set syncword",
        arguments={
            "word": Argument(
                "Two bytes in hex, such as 2DD4",
                completer=Suggestions(_suggest_sync_words),
            )
        },
    )
    async def modem_set_syncword(self, word: SyncWord):
        """Set the bits that mark the start of a packet."""
        return await self.change("syncword", word)

    @command(
        name="modem set syncmode",
        arguments={"mode": SyncMode.argument("What starts a packet")},
    )
    async def modem_set_syncmode(self, mode: SyncMode):
        """Set how much of the sync word must match, or do without it."""
        return await self.change("syncmode", mode)

    @command(
        name="modem set numpreamble",
        arguments={"preamble": Preamble.argument("Preamble bytes to send")},
    )
    async def modem_set_numpreamble(self, preamble: Preamble):
        """Set the length of the preamble before the sync word."""
        return await self.change("numpreamble", preamble)

    @command(
        name="modem set manchester",
        arguments={
            "enable": Argument(
                "Hardware Manchester encoding",
                completer=switch(
                    "Encode preamble, sync word, and data; halves the bit rate",
                    "Send one symbol per bit",
                ),
            )
        },
    )
    async def modem_set_manchester(self, enable: bool):
        """Encode everything on the air as Manchester in the radio.

        packet set endec manchester encodes only the payload instead.
        """
        return await self.change("manchester", enable)

    @command(
        name="modem set fec",
        arguments={
            "enable": Argument(
                "Forward error correction",
                completer=switch(
                    "Correct bit errors; needs a fixed packet length",
                    "Send data once, without redundancy",
                ),
            )
        },
    )
    async def modem_set_fec(self, enable: bool):
        """Use TI's convolutional code with interleaving."""
        return await self.change("fec", enable)

    @command(
        name="modem set dcfilter",
        arguments={
            "enable": Argument(
                "DC blocking filter",
                completer=switch(
                    "Better sensitivity; required above 100 kBd",
                    "Saves a little current",
                ),
            )
        },
    )
    async def modem_set_dcfilter(self, enable: bool):
        """Turn the filter before the demodulator on or off."""
        return await self.change("dcfilter", enable)

    @command(
        name="modem set bslimit",
        arguments={
            "limit": BitSyncLimit.argument("Percentage the data rate may be off")
        },
    )
    async def modem_set_bslimit(self, limit: BitSyncLimit):
        """Set how far the receiver follows an inexact data rate."""
        return await self.change("bslimit", limit)

    @command(name="modem calculate deviatn")
    async def modem_calculate_deviatn(self):
        """Set the deviation that TI recommends for the current data rate."""
        return await self.change(
            "deviatn",
            None,
            lambda dongle, _: dongle.calculateMdmDeviatn(dongle.mhz),
        )

    @command(name="modem calculate chanbw")
    async def modem_calculate_chanbw(self):
        """Set the narrowest receive filter that fits the current signal.

        It leaves room for the frequency error of two ordinary crystals.
        """
        result = await self.change(
            "chanbw", None, lambda dongle, _: dongle.calculatePktChanBW(dongle.mhz)
        )
        radio = await self.operate(Dongle.snapshot)
        if radio.needed_bandwidth > radio.chanbw:
            raise CommandError(
                f"{SETTINGS['chanbw'].label} set to its maximum, but the signal needs "
                f"{format_hertz(radio.needed_bandwidth)}. Reduce the data rate or the "
                "deviation"
            )
        return result
