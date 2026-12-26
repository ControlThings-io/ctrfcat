"""Decode, describe, and check the radio's configuration.

RfCat has one getter per value and each reads the dongle again. Decoding a single
snapshot instead keeps status, completion, captures, and advice consistent, and
works for saved settings without a dongle. SETTINGS drives every get, set, and
config command. Tests compare the decoding with rflib's getters.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NamedTuple

from ctui import CommandError

from ctrfcat import options
from ctrfcat.registers import BASE, BY_NAME, SIZE, WRITABLE_SIZE
from ctrfcat.units import (
    Baud,
    BlockLength,
    Byte,
    Frequency,
    Hertz,
    PreambleQuality,
    SignedHertz,
    SyncWord,
    format_baud,
    format_dbm,
    format_frequency,
    format_hertz,
)

# Datasheet table 68 gives 73 to 77 dB depending on frequency and data rate.
RSSI_OFFSET = 74
MARC_STATES = {
    0x00: "sleep",
    0x01: "idle",
    0x0D: "receiving",
    0x0E: "receiving",
    0x0F: "receiving",
    0x11: "receive overflow",
    0x12: "ready to transmit",
    0x13: "transmitting",
    0x14: "transmitting",
    0x16: "transmit underflow",
}
# Frequency ranges TI specifies, by the high nibble of the part number.
BANDS = {
    0x0: ((300e6, 348e6), (391e6, 464e6), (782e6, 928e6)),
    0x1: ((300e6, 348e6), (391e6, 464e6), (782e6, 928e6)),
    0x8: ((2400e6, 2483.5e6),),
    0x9: ((2400e6, 2483.5e6),),
}
DRATE_LIMITS = {
    0x00: (1200, 500e3),
    0x10: (1200, 250e3),
    0x30: (1200, 250e3),
    0x70: (26e3, 500e3),
}


class Note(NamedTuple):
    """Settings that do not work together, or not well.

    about names the settings that can solve it, and tells one problem from others.
    """

    about: tuple[str, ...]
    text: str


def signed(byte: int) -> int:
    """Return a byte as a two's complement number."""
    return byte - 256 if byte > 127 else byte


def rssi_dbm(byte: int) -> float:
    """Return an RSSI register value in dBm at the antenna input."""
    return signed(byte) / 2 - RSSI_OFFSET


def band_text(bands: tuple[tuple[float, float], ...]) -> str:
    """Return frequency ranges in words."""
    ranges = ", ".join(f"{low / 1e6:g}-{high / 1e6:g}" for low, high in bands)
    return f"{ranges} MHz"


class RadioSettings:  # pylint: disable=too-many-public-methods
    """An immutable snapshot of the radio registers, decoded on demand.

    registers holds the block at 0xDF00: 50 configuration bytes, optionally
    followed by status bytes. mhz is the chip's crystal frequency. blocksize is
    the firmware's large-block length, or zero; no register holds it.
    """

    def __init__(self, registers: bytes, mhz: int = 24, blocksize: int = 0):
        """Keep the raw bytes; missing status bytes read as zero."""
        self.registers = bytes(registers)
        self.mhz = mhz
        self.blocksize = blocksize
        self.clock = mhz * 1e6

    def __getitem__(self, name: str) -> int:
        """Return a register byte by name."""
        offset = BY_NAME[name].address - BASE
        return self.registers[offset] if offset < len(self.registers) else 0

    def bits(self, register: str, field: str) -> int:
        """Return a named bit field."""
        return next(
            item.extract(self[register])
            for item in BY_NAME[register].fields
            if item.name == field
        )

    @property
    def configuration(self) -> bytes:
        """Return only the writable bytes, which define the configuration."""
        return self.registers[:WRITABLE_SIZE]

    @property
    def freq(self) -> float:
        """Return the base frequency in Hz."""
        number = self["FREQ2"] << 16 | self["FREQ1"] << 8 | self["FREQ0"]
        return number * self.clock / 2**16

    @property
    def carrier(self) -> float:
        """Return the frequency on air, with channel and offset applied."""
        return self.freq + self["CHANNR"] * self.chanspc + self.fsoffset

    @property
    def fsif(self) -> float:
        """Return the intermediate frequency in Hz."""
        return self.bits("FSCTRL1", "FREQ_IF") * self.clock / 2**10

    @property
    def fsoffset(self) -> float:
        """Return the frequency offset in Hz."""
        return signed(self["FSCTRL0"]) * self.clock / 2**14

    @property
    def freqest(self) -> float:
        """Return by how much an FSK or MSK signal is off now, in Hz."""
        return signed(self["FREQEST"]) * self.clock / 2**14

    @property
    def modulation(self) -> int:
        """Return the MOD_* constant."""
        return self["MDMCFG2"] & 0x70

    @property
    def drate(self) -> float:
        """Return the symbol rate in baud."""
        exponent = self.bits("MDMCFG4", "DRATE_E")
        return self.clock * (256 + self["MDMCFG3"]) * 2**exponent / 2**28

    @property
    def deviatn(self) -> float:
        """Return the frequency deviation in Hz."""
        mantissa = self.bits("DEVIATN", "DEVIATION_M")
        exponent = self.bits("DEVIATN", "DEVIATION_E")
        return self.clock * (8 + mantissa) * 2**exponent / 2**17

    @property
    def chanbw(self) -> float:
        """Return the receive filter bandwidth in Hz."""
        mantissa = self.bits("MDMCFG4", "CHANBW_M")
        exponent = self.bits("MDMCFG4", "CHANBW_E")
        return self.clock / (8 * (4 + mantissa) * 2**exponent)

    @property
    def chanspc(self) -> float:
        """Return the channel spacing in Hz."""
        exponent = self.bits("MDMCFG1", "CHANSPC_E")
        return self.clock * (256 + self["MDMCFG0"]) * 2**exponent / 2**18

    @property
    def syncword(self) -> int:
        """Return the sync word."""
        return self["SYNC1"] << 8 | self["SYNC0"]

    @property
    def syncmode(self) -> int:
        """Return the SYNCM_* constant."""
        return self.bits("MDMCFG2", "SYNC_MODE")

    @property
    def variable(self) -> bool:
        """Return whether packets carry their own length byte."""
        return self.bits("PKTCTRL0", "LENGTH_CONFIG") == 1

    @property
    def length(self) -> int:
        """Return the fixed packet length, or the longest variable length."""
        return self.blocksize or self["PKTLEN"]

    def airtime(self, count: int) -> float:
        """Return the seconds needed to send a packet with count payload bytes."""
        preamble = int(options.Preamble.named(self["MDMCFG1"] & 0x70))
        sync = {0: 0, 3: 4, 4: 0, 7: 4}.get(self.syncmode, 2)
        body = count + self.variable + 2 * self.bits("PKTCTRL0", "CRC_EN")
        if self.bits("MDMCFG1", "FEC_EN"):
            body *= 2
        total = (preamble + sync if sync else 0) + body
        return total * 8 * (1 + self.bits("MDMCFG2", "MANCHESTER_EN")) / self.drate

    @property
    def unqualified(self) -> bool:
        """Return whether even noise is received as packets."""
        return self.syncmode == 0 and not self.bits("PKTCTRL1", "PQT")

    @property
    def cca(self) -> dict[str, int]:
        """Return the clear channel settings by RfCat parameter name."""
        absolute = self.bits("AGCCTRL1", "CARRIER_SENSE_ABS_THR")
        return {
            "mode": self.bits("MCSM1", "CCA_MODE"),
            "absthresh": absolute - 16 if absolute > 7 else absolute,
            "relthresh": self.bits("AGCCTRL1", "CARRIER_SENSE_REL_THR"),
            "magn": self.bits("AGCCTRL2", "MAGN_TARGET"),
        }

    @property
    def power(self) -> int:
        """Return the PA_TABLE byte used for full output."""
        if self.modulation == options.Modulation("ASK_OOK").value:
            return self["PA_TABLE1"] or self["PA_TABLE0"]
        return self["PA_TABLE0"]

    @property
    def power_dbm(self) -> int | None:
        """Return the chip's typical output in dBm, or None when TI lists none."""
        levels = options.power_levels(self.freq)
        return next((dbm for dbm, byte in levels.items() if byte == self.power), None)

    @property
    def signal_bandwidth(self) -> float:
        """Return the bandwidth this modulation occupies, in Hz.

        FSK uses Carson's rule. Other modulations are taken as one symbol rate
        wide, which is what rflib assumes when it calculates a filter.
        """
        if options.Modulation.named(self.modulation) in ("ASK_OOK", "MSK"):
            return self.drate
        return 2 * self.deviatn + self.drate

    @property
    def needed_bandwidth(self) -> float:
        """Return the filter width TI recommends for this signal, in Hz.

        The signal should fill at most 80% of the filter after allowing for two
        crystals that are each off by 20 ppm.
        """
        return (self.signal_bandwidth + 4 * 20e-6 * self.freq) / 0.8

    @property
    def summary(self) -> str:
        """Return frequency, modulation, and data rate on one line."""
        return (
            f"{self.carrier / 1e6:.3f} MHz "
            f"{options.Modulation.named(self.modulation)} {format_baud(self.drate)}"
        )

    @property
    def bands(self) -> tuple[tuple[float, float], ...]:
        """Return the frequency ranges TI specifies, or nothing when unknown."""
        known = len(self.registers) == SIZE
        return BANDS.get(self["PARTNUM"] >> 4, ()) if known else ()

    def advice(
        self, before: "RadioSettings | None" = None, changed: str = ""
    ) -> list[str]:
        """Return combinations that will not work, or not well, and why.

        With earlier settings in before, leave out what was wrong already, unless it
        is about the setting that was changed since.
        """
        known = {note.about for note in before.notes()} if before else ()
        return [
            note.text
            for note in self.notes()
            if note.about not in known or changed in note.about
        ]

    def notes(self) -> list[Note]:
        """Return every combination that will not work, or not well."""
        notes = []
        name = options.Modulation.named(self.modulation)
        bands = self.bands
        if bands and not any(low <= self.carrier <= high for low, high in bands):
            text = (
                f"{format_frequency(self.carrier)} is outside the ranges TI specifies "
                f"({band_text(bands)}); reception and output may be poor or absent"
            )
            notes.append(Note(("freq",), text))
        low, high = DRATE_LIMITS.get(self.modulation, (0, 1e9))
        # Rounding puts a requested 500 kBd slightly above the limit.
        if not low * 0.99 <= self.drate <= high * 1.01:
            text = (
                f"{name} is specified from {format_baud(low)} to {format_baud(high)}, "
                f"not {format_baud(self.drate)}"
            )
            notes.append(Note(("drate", "modulation"), text))
        manchester = self.bits("MDMCFG2", "MANCHESTER_EN")
        if manchester and name in ("MSK", "4FSK"):
            text = f"Manchester encoding does not work with {name}"
            notes.append(Note(("manchester", "modulation"), text))
        if self.bits("MDMCFG1", "FEC_EN"):
            if self.variable:
                text = "FEC only works with fixed-length packets"
                notes.append(Note(("fec", "len"), text))
            if manchester:
                text = "FEC does not work together with Manchester encoding"
                notes.append(Note(("fec", "manchester"), text))
        if self.bits("MDMCFG2", "DEM_DCFILT_OFF") and self.drate > 100e3:
            text = "The DC filter should be on above 100 kBd"
            notes.append(Note(("dcfilter", "drate"), text))
        if self.signal_bandwidth > self.chanbw:
            text = (
                f"The signal is about {format_hertz(self.signal_bandwidth)} wide, but "
                f"the receive filter passes {format_hertz(self.chanbw)}; use modem "
                "calculate chanbw"
            )
            notes.append(Note(("chanbw", "deviatn", "drate", "modulation"), text))
        if quality := self.bits("PKTCTRL1", "PQT") if self.syncmode & 3 == 0 else 0:
            text = (
                f"Without a sync word, only what follows {4 * quality} alternating "
                "bits is received; use packet set pqt 0 to receive everything"
            )
            notes.append(Note(("pqt", "syncmode"), text))
        if name == "ASK_OOK" and (
            self.bits("FREND0", "PA_POWER") == 0
            or self["PA_TABLE0"] == self["PA_TABLE1"]
        ):
            text = (
                "Both ASK levels have equal power, so transmissions would carry no "
                "data; use radio set power"
            )
            notes.append(Note(("power", "modulation"), text))
        return notes


def _range(name: str, mhz: int) -> tuple[float, float]:
    """Return the lowest and highest value the registers can express."""
    clock = mhz * 1e6
    return {
        "freq": (clock * 2**-16, clock * (2**24 - 1) * 2**-16),
        "drate": (clock * 2**-20, clock * 511 * 2**-13),
        "deviatn": (clock * 2**-14, clock * 15 * 2**-10),
        "chanbw": (clock / 448, clock / 32),
        "chanspc": (clock * 2**-10, clock * 511 * 2**-15),
        "fsif": (0, clock * 0x1F * 2**-10),
        "fsoffset": (-clock * 128 * 2**-14, clock * 127 * 2**-14),
    }[name]


RANGED = ("freq", "drate", "deviatn", "chanbw", "chanspc", "fsif", "fsoffset")


def check_range(name: str, value: float, mhz: int) -> float:
    """Return value, or raise when the chip's registers cannot express it.

    rflib computes a wrong register value instead of failing for most of these. The
    registers reach far beyond the frequencies that TI specifies.
    """
    low, high = _range(name, mhz)
    # Accept a value that merely rounds to a limit, such as a filter of 53.5 kHz.
    slack = 0 if name == "freq" else 0.005
    if value < low - abs(low) * slack or value > high * (1 + slack):
        show = {"freq": format_frequency, "drate": format_baud}.get(name, format_hertz)
        raise CommandError(
            f"{SETTINGS[name].label} must be {show(low)} to {show(high)} on this "
            f"{mhz} MHz chip"
        )
    return min(max(value, low), high)


@dataclass(frozen=True)
class Setting:
    """One radio value: how to read, show, parse, and apply it.

    read returns a JSON-compatible value for saved settings, and show returns
    display text. parse converts a saved value back and apply writes it to a
    dongle; both are None for measurements that cannot be set.
    """

    component: str
    name: str
    label: str
    help: str
    read: Callable[[RadioSettings], Any]
    show: Callable[[RadioSettings], str]
    parse: Callable[[Any], Any] | None = None
    apply: Callable[[Any, Any], None] | None = None


def _named(choice: type, value: Any) -> str:
    """Return an option name followed by its explanation."""
    text = choice.describe(value)
    return choice.named(value) + (f"  ({text})" if text else "")


def _show_power(radio: RadioSettings) -> str:
    """Return the power byte with TI's typical output level."""
    level = radio.power_dbm
    text = f"{radio.power:#04x}"
    if level is not None:
        text += f"  (about {level} dBm from the chip)"
    return text


def _show_carrier(radio: RadioSettings) -> str:
    """Return the base frequency, plus the frequency on air when it differs."""
    text = format_frequency(radio.freq)
    if radio["CHANNR"] or radio["FSCTRL0"]:
        text += f"  ({format_frequency(radio.carrier)} on air)"
    return text


def _show_deviation(radio: RadioSettings) -> str:
    """Return the deviation, and what it is worth with the current modulation."""
    remarks = {
        "ASK_OOK": "  (not used with ASK_OOK)",
        "MSK": "  (only shapes the phase changes with MSK)",
    }
    name = options.Modulation.named(radio.modulation)
    return format_hertz(radio.deviatn) + remarks.get(name, "")


def _show_cca(radio: RadioSettings) -> str:
    """Return the clear channel mode and its thresholds."""
    cca = radio.cca
    return (
        f"{_named(options.CcaMode, cca['mode'])}\n"
        f"  absthresh {cca['absthresh']}, relthresh {cca['relthresh']}, "
        f"magn {cca['magn']}"
    )


def _show_lqi(radio: RadioSettings) -> str:
    """Return link quality; TI defines higher as better for this chip."""
    return f"{radio['LQI'] & 0x7F} of 127  (higher is better)"


def _show_state(radio: RadioSettings) -> str:
    """Return the radio's current state in words and as rflib names it."""
    state = radio["MARCSTATE"] & 0x1F
    return f"{MARC_STATES.get(state, 'changing state')}  (MARCSTATE {state:#04x})"


def _length(radio: RadioSettings) -> dict[str, Any]:
    """Return the packet length mode and limit."""
    return {"mode": "variable" if radio.variable else "fixed", "bytes": radio.length}


def _show_length(radio: RadioSettings) -> str:
    """Return the packet length mode and limit in words."""
    if radio.variable:
        return f"variable, up to {radio.length} bytes"
    return f"fixed, {radio.length} bytes"


def _parse_length(value: dict[str, Any]) -> dict[str, Any]:
    """Return a saved packet length, or raise when it is not usable."""
    limit = {"fixed": BlockLength.maximum, "variable": 0xFF}[value["mode"]]
    if not 1 <= int(value["bytes"]) <= limit:
        raise ValueError(f"the length must be 1 to {limit} bytes")
    return {"mode": value["mode"], "bytes": int(value["bytes"])}


def _apply_length(dongle: Any, value: dict[str, Any]) -> None:
    """Set fixed or variable packet length from a saved value."""
    make = dongle.makePktVLEN if value["mode"] == "variable" else dongle.makePktFLEN
    make(value["bytes"])


def _parse_cca(value: dict[str, int]) -> dict[str, int]:
    """Return saved clear channel settings, or raise when one is not possible."""
    kinds = {
        "mode": options.CcaMode,
        "absthresh": options.CarrierThreshold,
        "relthresh": options.CarrierRise,
        "magn": options.AgcTarget,
    }
    return {name: kind(value[name]).value for name, kind in kinds.items()}


def _flag(value: Any) -> bool:
    """Return a saved switch; bool() would take the text "off" for on."""
    if not isinstance(value, bool):
        raise ValueError("must be true or false")
    return value


def _switch(register: str, field: str, inverted: bool = False) -> dict[str, Callable]:
    """Return read, show, and parse functions for a one-bit setting."""

    def read(radio: RadioSettings) -> bool:
        """Return whether the feature is on."""
        return bool(radio.bits(register, field)) != inverted

    return {
        "read": read,
        "show": lambda radio: "on" if read(radio) else "off",
        "parse": _flag,
    }


def _preamble(radio: RadioSettings) -> str:
    """Return the preamble length in bytes as an option name."""
    return options.Preamble.named(radio["MDMCFG1"] & 0x70)


SETTINGS = {
    setting.name: setting
    for setting in (
        Setting(
            "radio",
            "freq",
            "Frequency",
            "Carrier frequency of channel 0",
            lambda radio: radio.freq,
            _show_carrier,
            Frequency,
            lambda dongle, value: dongle.setFreq(value, dongle.mhz),
        ),
        Setting(
            "radio",
            "channel",
            "Channel",
            "Channel number, added to the frequency in spacing steps",
            lambda radio: radio["CHANNR"],
            lambda radio: str(radio["CHANNR"]),
            Byte,
            lambda dongle, value: dongle.setChannel(int(value)),
        ),
        Setting(
            "radio",
            "power",
            "Output power",
            "Power amplifier setting",
            lambda radio: radio.power,
            _show_power,
            Byte,
            lambda dongle, value: dongle.setPower(int(value)),
        ),
        Setting(
            "radio",
            "fsif",
            "Intermediate freq",
            "Receiver intermediate frequency",
            lambda radio: radio.fsif,
            lambda radio: format_hertz(radio.fsif),
            Hertz,
            lambda dongle, value: dongle.setFsIF(
                check_range("fsif", value, dongle.mhz), dongle.mhz
            ),
        ),
        Setting(
            "radio",
            "fsoffset",
            "Frequency offset",
            "Fine tuning added to the frequency",
            lambda radio: radio.fsoffset,
            lambda radio: format_hertz(radio.fsoffset),
            SignedHertz,
            lambda dongle, value: dongle.setFsOffset(
                check_range("fsoffset", value, dongle.mhz), dongle.mhz
            ),
        ),
        Setting(
            "radio",
            "cca",
            "Clear channel",
            "When transmitting is allowed, and carrier-sense thresholds",
            lambda radio: radio.cca,
            _show_cca,
            _parse_cca,
            lambda dongle, value: dongle.setEnableCCA(**value),
        ),
        Setting(
            "radio",
            "state",
            "Radio state",
            "What the radio is doing now",
            lambda radio: radio["MARCSTATE"] & 0x1F,
            _show_state,
        ),
        Setting(
            "radio",
            "rssi",
            "Signal strength",
            "Current level on the channel",
            lambda radio: rssi_dbm(radio["RSSI"]),
            lambda radio: format_dbm(rssi_dbm(radio["RSSI"])),
        ),
        Setting(
            "radio",
            "lqi",
            "Link quality",
            "Demodulator quality estimate for the last sync word",
            lambda radio: radio["LQI"] & 0x7F,
            _show_lqi,
        ),
        Setting(
            "radio",
            "freqest",
            "Measured offset",
            "Frequency error of an FSK or MSK signal while it lasts",
            lambda radio: radio.freqest,
            lambda radio: format_hertz(radio.freqest),
        ),
        Setting(
            "modem",
            "modulation",
            "Modulation",
            "How bits become radio signals",
            lambda radio: options.Modulation.named(radio.modulation),
            lambda radio: options.Modulation.named(radio.modulation),
            options.Modulation,
            lambda dongle, value: dongle.setMdmModulation(value.value),
        ),
        Setting(
            "modem",
            "drate",
            "Data rate",
            "Symbol rate",
            lambda radio: radio.drate,
            lambda radio: (
                f"{format_baud(radio.drate)}  ({1e6 / radio.drate:.1f} us per symbol)"
            ),
            Baud,
            lambda dongle, value: dongle.setMdmDRate(
                check_range("drate", value, dongle.mhz), dongle.mhz
            ),
        ),
        Setting(
            "modem",
            "deviatn",
            "Deviation",
            "Distance of each FSK tone from the carrier",
            lambda radio: radio.deviatn,
            _show_deviation,
            Hertz,
            lambda dongle, value: dongle.setMdmDeviatn(
                check_range("deviatn", value, dongle.mhz), dongle.mhz
            ),
        ),
        Setting(
            "modem",
            "chanbw",
            "Channel bandwidth",
            "Receive filter width",
            lambda radio: radio.chanbw,
            lambda radio: format_hertz(radio.chanbw),
            Hertz,
            lambda dongle, value: dongle.setMdmChanBW(
                check_range("chanbw", value, dongle.mhz), dongle.mhz
            ),
        ),
        Setting(
            "modem",
            "chanspc",
            "Channel spacing",
            "Distance between channels",
            lambda radio: radio.chanspc,
            lambda radio: format_hertz(radio.chanspc),
            Hertz,
            lambda dongle, value: dongle.setMdmChanSpc(
                check_range("chanspc", value, dongle.mhz), mhz=dongle.mhz
            ),
        ),
        Setting(
            "modem",
            "syncword",
            "Sync word",
            "Bits that mark the start of a packet",
            lambda radio: f"{radio.syncword:04X}",
            lambda radio: f"{radio.syncword:04X}",
            SyncWord,
            lambda dongle, value: dongle.setMdmSyncWord(int(value)),
        ),
        Setting(
            "modem",
            "syncmode",
            "Sync mode",
            "What qualifies as the start of a packet",
            lambda radio: options.SyncMode.named(radio.syncmode),
            lambda radio: _named(options.SyncMode, radio.syncmode),
            options.SyncMode,
            lambda dongle, value: dongle.setMdmSyncMode(value.value),
        ),
        Setting(
            "modem",
            "numpreamble",
            "Preamble",
            "Bytes sent before the sync word",
            _preamble,
            lambda radio: f"{_preamble(radio)} bytes",
            options.Preamble,
            lambda dongle, value: dongle.setMdmNumPreamble(value.value),
        ),
        Setting(
            "modem",
            "manchester",
            "Manchester",
            "Hardware Manchester encoding of the whole packet",
            **_switch("MDMCFG2", "MANCHESTER_EN"),
            apply=lambda dongle, value: dongle.setEnableMdmManchester(value),
        ),
        Setting(
            "modem",
            "fec",
            "Error correction",
            "Forward error correction with interleaving",
            **_switch("MDMCFG1", "FEC_EN"),
            apply=lambda dongle, value: dongle.setEnableMdmFEC(value),
        ),
        Setting(
            "modem",
            "dcfilter",
            "DC filter",
            "Digital DC blocking filter before the demodulator",
            **_switch("MDMCFG2", "DEM_DCFILT_OFF", inverted=True),
            apply=lambda dongle, value: dongle.setEnableMdmDCFilter(value),
        ),
        Setting(
            "modem",
            "bslimit",
            "Data rate tolerance",
            "Rate error the receiver may correct",
            lambda radio: options.BitSyncLimit.named(radio["BSCFG"] & 3),
            lambda radio: _named(options.BitSyncLimit, radio["BSCFG"] & 3),
            options.BitSyncLimit,
            lambda dongle, value: dongle.setBSLimit(value.value),
        ),
        Setting(
            "packet",
            "len",
            "Packet length",
            "Fixed or variable length, and its limit",
            _length,
            _show_length,
            _parse_length,
            _apply_length,
        ),
        Setting(
            "packet",
            "crc",
            "CRC",
            "Hardware CRC-16; packets that fail are dropped",
            **_switch("PKTCTRL0", "CRC_EN"),
            apply=lambda dongle, value: dongle.setEnablePktCRC(value),
        ),
        Setting(
            "packet",
            "datawhitening",
            "Data whitening",
            "PN9 whitening of everything after the sync word",
            **_switch("PKTCTRL0", "WHITE_DATA"),
            apply=lambda dongle, value: dongle.setEnablePktDataWhitening(value),
        ),
        Setting(
            "packet",
            "pqt",
            "Preamble quality",
            "Alternating bits required before a packet, in steps of four",
            lambda radio: radio.bits("PKTCTRL1", "PQT"),
            lambda radio: (
                f"{radio.bits('PKTCTRL1', 'PQT')}  "
                f"({4 * radio.bits('PKTCTRL1', 'PQT')} bits)"
            ),
            PreambleQuality,
            lambda dongle, value: dongle.setPktPQT(int(value)),
        ),
        Setting(
            "packet",
            "addr",
            "Address",
            "This radio's packet address",
            lambda radio: radio["ADDR"],
            lambda radio: f"{radio['ADDR']:#04x}",
            Byte,
            lambda dongle, value: dongle.setPktAddr(int(value)),
        ),
        Setting(
            "packet",
            "addrcheck",
            "Address check",
            "Hardware filter on the first payload byte",
            lambda radio: options.AddressCheck.named(radio["PKTCTRL1"] & 3),
            lambda radio: _named(options.AddressCheck, radio["PKTCTRL1"] & 3),
            options.AddressCheck,
            lambda dongle, value: dongle.setPktAddrCheck(value.value),
        ),
        Setting(
            "packet",
            "appendstatus",
            "Append status",
            "RSSI and LQI bytes after the payload; RfCat firmware discards them",
            **_switch("PKTCTRL1", "APPEND_STATUS"),
            apply=lambda dongle, value: dongle.setEnablePktAppendStatus(value),
        ),
    )
}
