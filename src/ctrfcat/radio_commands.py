"""Commands that tune the radio, set its power, and switch its state."""

import rflib
from ctui import Argument, CommandError, CommandResult, CompletionItem, command

from ctrfcat.controls import SettingControls, setting_names
from ctrfcat.dongle import Dongle, OffsetMeter
from ctrfcat.formatting import plural
from ctrfcat.jobs import POLL, STOP_KEY
from ctrfcat.options import (
    FREQUENCIES,
    AgcTarget,
    CarrierRise,
    CarrierThreshold,
    CcaMode,
    LowballLevel,
    Preset,
    RadioMode,
    Strobe,
    power_levels,
)
from ctrfcat.settings import SETTINGS
from ctrfcat.suggestions import Suggestions, measured, switch
from ctrfcat.units import (
    BlockLength,
    Byte,
    Frequency,
    Hertz,
    Milliseconds,
    PreambleQuality,
    SignedHertz,
    SyncWord,
    format_frequency,
    format_hertz,
    format_milliseconds,
    format_seconds,
)

RadioSetting = setting_names("radio")
CARRIER_WARNING = (
    "Transmit an unmodulated carrier until radio stop? This blocks other "
    "users of the frequency."
)
CONFIRM_CARRIER = Argument(
    "Allow the continuous carrier without asking", flags=("--confirm",)
)
INVERT = Argument(
    "For ASK and OOK, swap the power of ones and zeros", flags=("--invert",)
)
INTERMEDIATE = (
    ("117.1875k", "Narrowband filters, up to about 100 kHz"),
    ("140.625k", "RfCat's default"),
    ("281.25k", "TI's setting for 250 kBd"),
)
PACKET_WAITS = (
    ("10000", "Ten seconds"),
    ("60000", "A minute, for devices that rarely transmit"),
)
OFFSETS = (
    ("0", "No fine tuning"),
    ("10k", "Slightly above the set frequency"),
)


def _suggest_power(context) -> list[CompletionItem]:
    """Suggest TI's settings for the current frequency, strongest first."""
    dongle = context.app.connection.dongle
    radio = dongle.settings if dongle else None
    levels = power_levels(radio.freq if radio else 433.92e6)
    place = f" at {radio.freq / 1e6:.0f} MHz" if radio else ""
    return [
        CompletionItem(f"{byte:#04x}", f"About {dbm} dBm from the chip{place}")
        for dbm, byte in levels.items()
    ]


class RadioCommands(SettingControls):
    """Tuning, power, state, and complete setups in the radio command group."""

    @command(name="radio status", result_title="Radio status", record_history=False)
    async def radio_status(self):
        """Show every radio, modem, and packet setting, and what will not work."""
        dongle = self.connection.require()
        title = f"{self.connection.found.label} ({dongle.chipstr})"
        return f"{title}\n\n{await self.report('radio', 'modem', 'packet')}"

    @command(
        name="radio get",
        arguments={"setting": RadioSetting.argument("Setting to read; all if omitted")},
    )
    async def radio_get(self, setting: RadioSetting | None = None):
        """Read one radio setting or measurement, or all of them."""
        return await self.current("radio", setting)

    # Tuning --------------------------------------------------------------------

    @command(
        name="radio set freq",
        arguments={
            "freq": Argument(
                "Frequency, such as 433.92M; numbers below 10000 are MHz",
                completer=measured(Frequency, format_frequency, FREQUENCIES),
            )
        },
    )
    async def radio_set_freq(self, freq: Frequency):
        """Tune to a frequency, rounded to the synthesizer's nearest step."""
        return await self.change("freq", freq)

    @command(
        name="radio set channel",
        arguments={
            "channel": Argument("Channel 0 to 255, counted in modem channel spacings")
        },
    )
    async def radio_set_channel(self, channel: Byte):
        """Move away from the base frequency by a number of channels."""
        return await self.change("channel", channel)

    @command(
        name="radio set fsif",
        arguments={
            "freq": Argument(
                "Intermediate frequency, such as 140.625k",
                completer=measured(Hertz, format_hertz, INTERMEDIATE),
            )
        },
    )
    async def radio_set_fsif(self, freq: Hertz):
        """Set the receiver's intermediate frequency."""
        return await self.change("fsif", freq)

    @command(
        name="radio set fsoffset",
        arguments={
            "offset": Argument(
                "Offset such as -5k or 1500 Hz",
                completer=measured(SignedHertz, format_hertz, OFFSETS),
            )
        },
    )
    async def radio_set_fsoffset(self, offset: SignedHertz):
        """Shift the frequency a little, to correct another radio's error."""
        return await self.change("fsoffset", offset)

    @command(
        name="radio adjust fsoffset",
        arguments={
            "timeout": Argument(
                "How long to wait for a packet",
                completer=measured(Milliseconds, format_milliseconds, PACKET_WAITS),
                flags=("--timeout",),
            )
        },
    )
    async def radio_adjust_fsoffset(self, timeout: Milliseconds = Milliseconds(10000)):
        """Wait for a packet, and correct the frequency by the error measured on it.

        The receiver measures it for FSK, GFSK, and MSK, not for ASK or OOK. Use this
        beside radio listen to see the packet. Repeat it to come closer.
        """
        self.jobs.check()
        radio = await self.operate(Dongle.snapshot)
        dongle = self.connection.require()
        if radio.modulation == rflib.MOD_ASK_OOK:
            raise CommandError("The receiver measures no offset for ASK or OOK")
        if dongle.mode == rflib.RFST_SIDLE:
            raise CommandError("The radio is idle; use radio set mode rx first")
        meter, error = OffsetMeter(dongle), None
        with self.jobs.attend("Adjust", "adjust", duration=timeout / 1000) as job:
            while error is None and not job.expired():
                error = await self.connection.run(meter.measure, POLL)
        if error is None:
            waited = format_seconds(job.waited)
            raise CommandError(f"No packet stood out from the noise within {waited}")
        return await self.change(
            "fsoffset",
            error,
            lambda dongle, error: dongle.adjustFreqOffset(dongle.mhz, error=error),
        )

    # Power ---------------------------------------------------------------------

    @command(
        name="radio set power",
        arguments={
            "power": Argument(
                "Power amplifier byte from TI's datasheet, 0x00 to 0xff",
                completer=Suggestions(_suggest_power),
            ),
            "invert": INVERT,
        },
    )
    async def radio_set_power(self, power: Byte, invert: bool = False):
        """Set the output power; the same byte means another level on each band."""
        return await self.change(
            "power", power, lambda dongle, value: dongle.setPower(value, invert=invert)
        )

    @command(name="radio set maxpower", arguments={"invert": INVERT})
    async def radio_set_maxpower(self, invert: bool = False):
        """Set the highest output power for the current frequency."""
        return await self.change(
            "power", None, lambda dongle, _: dongle.setMaxPower(invert=invert)
        )

    @command(
        name="radio set ampmode",
        arguments={
            "mode": Argument(
                "Whether to use the external amplifiers",
                completer=switch(
                    "Amplify transmission and reception (YARD Stick One)",
                    "Connect the chip directly to the antenna",
                ),
            )
        },
    )
    async def radio_set_ampmode(self, mode: bool):
        """Switch the amplifiers of a YARD Stick One; other dongles have none."""
        await self.operate(Dongle.setAmpMode, int(mode))
        text = f"Amplifier: {'on' if mode else 'off'}"
        if "YARDSTICK" not in self.connection.firmware:
            text += "  (this firmware accepts the setting but has no amplifier)"
        return CommandResult.append(text)

    # State ---------------------------------------------------------------------

    @command(
        name="radio set cca",
        arguments={
            "mode": CcaMode.argument("When transmitting is allowed"),
            "absthresh": CarrierThreshold.argument(
                "Level that counts as a busy channel", ("--absthresh",)
            ),
            "relthresh": CarrierRise.argument(
                "Sudden rise that counts as a busy channel", ("--relthresh",)
            ),
            "magn": AgcTarget.argument("Gain control target", ("--magn",)),
        },
    )
    async def radio_set_cca(
        self,
        mode: CcaMode,
        absthresh: CarrierThreshold = CarrierThreshold("0"),
        relthresh: CarrierRise = CarrierRise("0"),
        magn: AgcTarget = AgcTarget("3"),
    ):
        """Set when the channel is clear to send, and what counts as a signal.

        The thresholds also decide what modem set syncmode CARRIER receives. Noise can
        make a free channel look busy; --absthresh 3 prevents most of that, and
        --relthresh makes it worse.
        """
        values = {
            "mode": mode.value,
            "absthresh": absthresh.value,
            "relthresh": relthresh.value,
            "magn": magn.value,
        }
        return await self.change("cca", values)

    @command(
        name="radio set mode",
        arguments={
            "mode": RadioMode.argument("State to return to after every operation"),
            "confirm": CONFIRM_CARRIER,
        },
    )
    async def radio_set_mode(self, mode: RadioMode, confirm: bool = False):
        """Choose between receiving, idling, and a continuous carrier."""
        self.connection.require()
        self.jobs.check(alone=True)
        if mode == "tx" and not await self.approve(CARRIER_WARNING, confirm):
            return CommandResult.rejected()
        names = {"rx": "setModeRX", "tx": "setModeTX", "idle": "setModeIDLE"}
        await self.operate(getattr(Dongle, names[mode]))
        self.pane.refresh()
        text = f"Radio mode: {mode}  ({mode.option.help})"
        if mode == "tx":
            text += f"\nradio stop or {STOP_KEY.upper()} ends it."
        return CommandResult.append(text)

    @command(
        name="radio strobe",
        arguments={
            "state": Strobe.argument("State to enter now"),
            "confirm": CONFIRM_CARRIER,
        },
    )
    async def radio_strobe(self, state: Strobe, confirm: bool = False):
        """Change the radio's state once; the next operation ends it.

        radio set mode changes the state that lasts.
        """
        self.connection.require()
        self.jobs.check(alone=True)
        if state == "tx" and not await self.approve(CARRIER_WARNING, confirm):
            return CommandResult.rejected()
        names = {
            "rx": "strobeModeRX",
            "tx": "strobeModeTX",
            "idle": "strobeModeIDLE",
            "fstxon": "strobeModeFSTXON",
            "cal": "strobeModeCAL",
            "return": "strobeModeReturn",
        }

        def work(dongle: Dongle):
            """Enter the state and read back what the radio does now."""
            if state == "tx" and dongle.snapshot().cca["mode"]:
                raise CommandError(
                    "The radio would ignore this on a busy channel. Use radio set "
                    "cca 0 first"
                )
            getattr(dongle, names[state])()
            return dongle.snapshot()

        radio = await self.operate(work)
        shown = SETTINGS["state"]
        return CommandResult.append(f"{shown.label}: {shown.show(radio)}")

    # Complete setups -----------------------------------------------------------

    @command(
        name="radio lowball",
        arguments={
            "level": LowballLevel.argument("How little a signal must fulfill"),
            "sync": Argument("Sync word for levels 2 and 3", flags=("--sync",)),
            "length": Argument("Bytes per received block", flags=("--length",)),
            "pqt": Argument(
                "Preamble bits required, in steps of four", flags=("--pqt",)
            ),
            "crc": Argument("Drop packets with a wrong CRC", flags=("--crc",)),
            "fec": Argument("Use forward error correction", flags=("--fec",)),
            "datawhite": Argument("Remove data whitening", flags=("--datawhite",)),
        },
    )
    async def radio_lowball(
        self,
        level: LowballLevel = LowballLevel("1"),
        sync: SyncWord = SyncWord(0xAAAA),
        length: BlockLength = BlockLength(250),
        pqt: PreambleQuality = PreambleQuality(0),
        crc: bool = False,
        fec: bool = False,
        datawhite: bool = False,
    ):
        """Remove the receiver's filters to see signals of unknown format.

        Set frequency, modulation, and data rate first. radio lowball restore
        returns to the settings from before.
        """

        def work(dongle: Dongle):
            """Enter lowball and drop what was received before."""
            dongle.lowball(level.value, sync, length, pqt, crc, fec, datawhite)
            dongle.flush()
            return dongle.snapshot()

        await self.operate(work)
        self.pane.refresh()
        return CommandResult.append(
            f"Lowball: level {level}, blocks of {plural(length, 'byte')}  "
            f"({level.option.help})\nUse radio listen to receive, and radio lowball "
            "restore to go back"
        )

    @command(name="radio lowball restore")
    async def radio_lowball_restore(self):
        """Return to the settings from before radio lowball."""

        def work(dongle: Dongle):
            """Leave lowball and drop what was received with it."""
            dongle.lowballRestore()
            dongle.flush()
            return dongle.snapshot()

        radio = await self.operate(work)
        self.pane.refresh()
        return CommandResult.append(f"Lowball ended: {radio.summary}")

    @command(
        name="radio preset",
        arguments={"name": Preset.argument("RfCat setup to load")},
    )
    async def radio_preset(self, name: Preset):
        """Load one of RfCat's built-in radio setups."""

        def work(dongle: Dongle):
            """Write the setup and leave modes that it does not know about."""
            dongle.set_blocksize(0)
            getattr(dongle, name.value)()
            dongle.before_lowball = None
            dongle.flush()
            return dongle.snapshot()

        radio = await self.operate(work)
        return self.with_notes(
            f"Preset {name}: {radio.summary}  ({name.option.help})", radio.advice()
        )
