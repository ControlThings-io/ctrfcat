"""Finite option lists for command arguments, with the values the radio uses.

Names follow rflib's constants, and tests compare every value with them. Limits
quoted in descriptions come from TI's CC1110Fx/CC1111Fx datasheet (SWRS033H), and
the 2.4 GHz power levels from the CC2510Fx/CC2511Fx datasheet (SWRS055G).
"""

from ctui import CommandValidationError, CompletionItem

from ctrfcat.suggestions import Choice, Option


class Modulation(Choice):
    """Modulation formats (rflib MOD_*)."""

    label = "modulation"
    prefixes = ("MOD_",)
    options = (
        Option("2FSK", 0x00, "Two-tone frequency shift keying, up to 500 kBd"),
        Option("GFSK", 0x10, "2-FSK with Gaussian shaping, up to 250 kBd"),
        Option("ASK_OOK", 0x30, "Amplitude or on-off keying, up to 250 kBd"),
        Option("4FSK", 0x40, "Four-tone FSK; no Manchester; not in TI's datasheet"),
        Option("MSK", 0x70, "Minimum shift keying, 26 kBd and up; no Manchester"),
    )

    @classmethod
    def _key(cls, text: str) -> str:
        """Also accept the common spellings 2-FSK, OOK, and ASK."""
        key = Choice._key(text)
        return {
            "2_FSK": "2FSK",
            "4_FSK": "4FSK",
            "OOK": "ASK_OOK",
            "ASK": "ASK_OOK",
        }.get(key, key)


class SyncMode(Choice):
    """How a received packet qualifies for delivery (rflib SYNCM_*)."""

    label = "sync mode"
    prefixes = ("SYNCM_",)
    numeric = True
    options = (
        Option("NONE", 0, "No sync word: raw demodulator output, mostly noise"),
        Option("15_of_16", 1, "Sync word with at most one bit wrong"),
        Option("16_of_16", 2, "Exact 16-bit sync word"),
        Option("30_of_32", 3, "Sync word sent twice, at most two bits wrong"),
        Option("CARRIER", 4, "Any signal above the carrier-sense threshold"),
        Option("CARRIER_15_of_16", 5, "Carrier sense plus 15 of 16 sync bits"),
        Option("CARRIER_16_of_16", 6, "Carrier sense plus an exact sync word"),
        Option("CARRIER_30_of_32", 7, "Carrier sense plus 30 of 32 sync bits"),
    )


class Preamble(Choice):
    """Minimum preamble length in bytes (rflib MFMCFG1_NUM_PREAMBLE_*)."""

    label = "preamble length"
    prefixes = ("MFMCFG1_NUM_PREAMBLE_",)
    options = tuple(
        Option(
            str(count), index << 4, f"{count * 8} bits of 1010... before the sync word"
        )
        for index, count in enumerate((2, 3, 4, 6, 8, 12, 16, 24))
    )


class BitSyncLimit(Choice):
    """Data-rate offset the receiver may correct (rflib BSCFG_BS_LIMIT_*)."""

    label = "bit sync limit"
    prefixes = ("BSCFG_BS_LIMIT_",)
    options = (
        Option("0", 0, "No data-rate correction"),
        Option("3", 1, "Follow data rates up to 3.125% off"),
        Option("6", 2, "Follow data rates up to 6.25% off"),
        Option("12", 3, "Follow data rates up to 12.5% off; use when guessing"),
    )


class CcaMode(Choice):
    """When the radio may transmit from receive mode."""

    label = "CCA mode"
    options = (
        Option("0", 0, "Always transmit; do not check the channel"),
        Option("1", 1, "Transmit when signal strength is below the threshold"),
        Option("2", 2, "Transmit unless a packet is being received"),
        Option("3", 3, "Transmit when below the threshold and not receiving"),
    )


class CarrierThreshold(Choice):
    """Absolute carrier-sense threshold relative to the AGC target."""

    label = "absolute threshold"
    options = (
        Option("0", 0, "At the AGC target level"),
        *(
            Option(str(step), step, f"{step} dB above the AGC target")
            for step in range(1, 8)
        ),
        *(
            Option(f"-{step}", -step, f"{step} dB below the AGC target")
            for step in range(1, 8)
        ),
        Option("-8", -8, "Absolute threshold disabled"),
    )


class CarrierRise(Choice):
    """Relative carrier-sense threshold."""

    label = "relative threshold"
    options = (
        Option("0", 0, "Relative threshold disabled"),
        Option("1", 1, "Signal rises by 6 dB between samples"),
        Option("2", 2, "Signal rises by 10 dB between samples"),
        Option("3", 3, "Signal rises by 14 dB between samples"),
    )


class AgcTarget(Choice):
    """Automatic gain control target amplitude (AGCCTRL2.MAGN_TARGET)."""

    label = "AGC target"
    options = tuple(
        Option(str(index), index, f"{level} dB channel filter amplitude{note}")
        for index, (level, note) in enumerate(
            (
                (24, "; most headroom for strong neighbors"),
                (27, ""),
                (30, ""),
                (33, "; chip default"),
                (36, ""),
                (38, ""),
                (40, ""),
                (42, "; most sensitive"),
            )
        )
    )


class LowballLevel(Choice):
    """How little the receiver demands before reporting data."""

    label = "lowball level"
    options = (
        Option("0", 0, "No filtering at all: constant noise plus any signal"),
        Option("1", 1, "Anything above carrier sense; the usual starting point"),
        Option("2", 2, "Sync word aaaa with one bit wrong; carrier not required"),
        Option("3", 3, "Carrier sense plus an exact aaaa sync word"),
    )


class RadioMode(Choice):
    """State the radio returns to between operations (rflib setMode*)."""

    label = "radio mode"
    options = (
        Option("rx", 0x02, "Receive; packets wait in the queue until read"),
        Option("tx", 0x03, "Transmit a continuous carrier, which blocks the channel"),
        Option("idle", 0x04, "Neither receive nor transmit"),
    )


class Strobe(Choice):
    """One-time state change that leaves the configured mode alone."""

    label = "strobe"
    options = (
        Option("rx", 0x02, "Start receiving once"),
        Option("tx", 0x03, "Transmit a carrier until the next operation"),
        Option("idle", 0x04, "Stop receiving or transmitting"),
        Option("fstxon", 0x00, "Lock the synthesizer, ready to transmit quickly"),
        Option("cal", 0x01, "Calibrate the synthesizer for this frequency"),
        Option("return", None, "Go back to the configured radio mode"),
    )


class AesMode(Choice):
    """AES coprocessor block modes (rflib ENCCS_MODE_*)."""

    label = "AES mode"
    prefixes = ("ENCCS_MODE_",)
    options = (
        Option("CBC", 0x00, "Cipher block chaining; rflib's default"),
        Option("CFB", 0x10, "Cipher feedback; wrong in RfCat's firmware"),
        Option("OFB", 0x20, "Output feedback; wrong in RfCat's firmware"),
        Option("CTR", 0x30, "Counter mode; wrong in RfCat's firmware"),
        Option("ECB", 0x40, "Independent blocks; the last one is wrong"),
        Option("CBCMAC", 0x50, "CBC authentication code"),
    )


class Inbound(Choice):
    """What the coprocessor does to received packets."""

    label = "inbound"
    options = (
        Option("decrypt", 0x02, "Decrypt received packets"),
        Option("encrypt", 0x03, "Encrypt received packets"),
        Option("off", 0x00, "Deliver received packets unchanged"),
    )


class Outbound(Choice):
    """What the coprocessor does to transmitted packets."""

    label = "outbound"
    options = (
        Option("encrypt", 0x0C, "Encrypt packets before sending"),
        Option("decrypt", 0x08, "Decrypt packets before sending"),
        Option("off", 0x00, "Send packets unchanged"),
    )


class AddressCheck(Choice):
    """Hardware address filter (PKTCTRL1.ADR_CHK)."""

    label = "address check"
    prefixes = ("ADR_CHK_",)
    options = (
        Option("off", 0, "Accept every packet"),
        Option("match", 1, "First byte must equal the packet address"),
        Option("match-00", 2, "Packet address, or broadcast 00"),
        Option("match-00-ff", 3, "Packet address, or broadcast 00 or ff"),
    )


class HopState(Choice):
    """Frequency-hopping MAC states (rflib FHSS_STATE_*)."""

    label = "hop state"
    prefixes = ("FHSS_STATE_",)
    options = (
        Option("NONHOPPING", 0, "Stay on one channel; normal transmit works"),
        Option("DISCOVERY", 1, "Listen for a hopping network"),
        Option("SYNCHING", 2, "Wait on one channel to synchronize"),
        Option("SYNCHED", 3, "Hop in step with a master"),
        Option("SYNC_MASTER", 4, "Lead a hopping network; beacons about every 35 s"),
        Option("SYNCINGMASTER", 5, "Lead, and send a beacon on each channel now"),
    )


class Encoding(Choice):
    """Host-side transform applied to every payload (rflib setEnDeCoder)."""

    label = "encoder"
    options = (
        Option("none", None, "Send and show bytes exactly as the radio handles them"),
        Option("invert", "invert", "Flip every bit, as in rflib's InverseCat"),
        Option("reverse", "reverse", "Reverse the bit order inside each byte"),
        Option("manchester", "manchester", "Manchester with 1 sent as high-low"),
        Option("manchester-ieee", "manchester-ieee", "Manchester, 1 as low-high"),
    )


class View(Choice):
    """How received payloads are displayed."""

    label = "view"
    options = (
        Option("hex", "hex", "Hexadecimal with printable ASCII"),
        Option("bits", "bits", "Binary digits, for finding symbol patterns"),
        Option("pulses", "pulses", "High and low durations in microseconds"),
    )


class Preset(Choice):
    """rflib's built-in radio setups, named after its setup methods."""

    label = "preset"
    options = (
        Option(
            "900mhz",
            "setup900MHz",
            "500 kBd MSK receiver, sync 0B0B; keeps the frequency",
        ),
        Option(
            "900mhz-hoptrans",
            "setup900MHzHopTrans",
            "Variable-length MSK for hopping, sync 0B0B; keeps the frequency",
        ),
        Option(
            "900mhz-conttrans",
            "setup900MHzContTrans",
            "Variable-length MSK on 920 MHz, sync 0B0B",
        ),
        Option(
            "rfstudio-902pkttx",
            "setup_rfstudio_902PktTx",
            "SmartRF Studio 250 kBd GFSK near 902 MHz, sync 0B0B",
        ),
        Option(
            "24330mhz",
            "setup24330MHz",
            "2.4 GHz link for CC2510/CC2511 dongles; keeps the frequency",
        ),
    )


class TrafficDirection(Choice):
    """Which recorded traffic to show."""

    label = "direction"
    options = (
        Option("rx", "rx", "Only received packets"),
        Option("tx", "tx", "Only transmitted packets"),
    )


class ExportFormat(Choice):
    """File formats for exported captures."""

    label = "format"
    options = (
        Option("json", "json", "Everything, including radio settings; can be imported"),
        Option("csv", "csv", "One row per packet for spreadsheets and pandas"),
        Option("hex", "hex", "One hex payload per line for other tools"),
    )


class UsbApp(Choice):
    """Firmware applications that accept raw commands (rflib APP_*)."""

    label = "application"
    prefixes = ("APP_",)
    numeric = True
    options = (
        Option("NIC", 0x42, "Radio, AES, and hopping commands"),
        Option("SPECAN", 0x43, "Spectrum analyzer data"),
        Option("DEBUG", 0xFE, "Firmware debug messages"),
        Option("SYSTEM", 0xFF, "Memory, ping, build information, and reset"),
    )

    @classmethod
    def lookup(cls, text: str) -> Option | None:
        """Also accept any other application number from 0 to 255."""
        option = super().lookup(text)
        if option is None:
            try:
                number = int(text, 0)
            except ValueError:
                return None
            if 0 <= number <= 0xFF:
                return Option(f"{number:#04x}", number, "Custom firmware application")
        return option


# Firmware command numbers per application, for dongle send and dongle recv.
USB_COMMANDS = {
    0x42: {
        0x01: ("NIC_RECV", "Received packets"),
        0x02: ("NIC_XMIT", "Transmit up to 255 bytes"),
        0x03: ("NIC_SET_ID", "Set the network ID"),
        0x05: ("NIC_SET_RECV_LARGE", "Receive blocks over 255 bytes"),
        0x06: ("NIC_SET_AES_MODE", "Set the AES mode bits"),
        0x07: ("NIC_GET_AES_MODE", "Read the AES mode"),
        0x08: ("NIC_SET_AES_IV", "Set the 16-byte IV"),
        0x09: ("NIC_SET_AES_KEY", "Set the 16-byte key"),
        0x0A: ("NIC_SET_AMP_MODE", "Switch the external amplifier"),
        0x0B: ("NIC_GET_AMP_MODE", "Read the amplifier mode"),
        0x0C: ("NIC_LONG_XMIT", "Start a long transmission"),
        0x0D: ("NIC_LONG_XMIT_MORE", "Continue a long transmission"),
        0x10: ("FHSS_SET_CHANNELS", "Load the hop table"),
        0x11: ("FHSS_NEXT_CHANNEL", "Hop once"),
        0x12: ("FHSS_CHANGE_CHANNEL", "Tune to one channel"),
        0x13: ("FHSS_SET_MAC_THRESHOLD", "Set cycles per hop"),
        0x14: ("FHSS_GET_MAC_THRESHOLD", "Read cycles per hop"),
        0x15: ("FHSS_SET_MAC_DATA", "Broken in current firmware"),
        0x16: ("FHSS_GET_MAC_DATA", "Read hopping timers and counters"),
        0x17: ("FHSS_XMIT", "Queue a packet for the next hop"),
        0x18: ("FHSS_GET_CHANNELS", "Read the hop table"),
        0x20: ("FHSS_SET_STATE", "Set the hopping state"),
        0x21: ("FHSS_GET_STATE", "Read the hopping state"),
        0x22: ("FHSS_START_SYNC", "Synchronize to a cell"),
        0x23: ("FHSS_START_HOPPING", "Start hopping"),
        0x24: ("FHSS_STOP_HOPPING", "Stop hopping"),
        0x40: ("RFCAT_START_SPECAN", "Start spectrum sweeps"),
        0x41: ("RFCAT_STOP_SPECAN", "Stop spectrum sweeps"),
    },
    0x43: {
        0x01: ("SPECAN_QUEUE", "Levels of one sweep"),
    },
    0xFE: {
        0xF0: ("DEBUG_CMD_STRING", "A line of text"),
        0xF1: ("DEBUG_CMD_HEX", "One byte in hex"),
        0xF2: ("DEBUG_CMD_HEX16", "Two bytes in hex"),
        0xF3: ("DEBUG_CMD_HEX32", "Four bytes in hex"),
        0xF4: ("DEBUG_CMD_INT", "A number"),
    },
    0xFF: {
        0x80: ("SYS_CMD_PEEK", "Read memory"),
        0x81: ("SYS_CMD_POKE", "Write memory"),
        0x82: ("SYS_CMD_PING", "Send data back"),
        0x83: ("SYS_CMD_STATUS", "Read the USB buffer status"),
        0x84: ("SYS_CMD_POKE_REG", "Does nothing in current firmware"),
        0x85: ("SYS_CMD_GET_CLOCK", "Read the firmware clock"),
        0x86: ("SYS_CMD_BUILDTYPE", "Read the build name"),
        0x87: ("SYS_CMD_BOOTLOADER", "Enter the bootloader"),
        0x88: ("SYS_CMD_RFMODE", "Set the radio mode"),
        0x89: ("SYS_CMD_COMPILER", "Read the compiler version"),
        0x8E: ("SYS_CMD_PARTNUM", "Read the chip part number"),
        0x8F: ("SYS_CMD_RESET", "Restart the firmware"),
        0x90: ("SYS_CMD_CLEAR_CODES", "Clear debug codes"),
        0x91: ("SYS_CMD_DEVICE_SERIAL_NUMBER", "Read the serial number"),
        0x93: ("SYS_CMD_LED_MODE", "Switch the LED"),
    },
}


class UsbCommand(int):
    """A firmware command given by number or by the name rflib has for it.

    app is the application that a name belongs to, and None for a number.
    """

    label = "command"
    app: int | None = None

    def __new__(cls, text):
        """Look up a name such as SYS_CMD_PING, or parse 0 to 255."""
        name = str(text).strip().upper().replace("-", "_")
        for app, commands in USB_COMMANDS.items():
            for number, (known, _) in commands.items():
                if name == known:
                    instance = super().__new__(cls, number)
                    instance.app = app
                    return instance
        try:
            number = int(str(text), 0)
        except ValueError:
            number = -1
        if not 0 <= number <= 0xFF:
            raise CommandValidationError(
                f"{cls.label} must be a name such as SYS_CMD_PING, or 0 to 255"
            )
        return super().__new__(cls, number)


def usb_commands(context) -> list[CompletionItem]:
    """Suggest commands of the application that was entered before them."""
    application = context.arguments.get("application")
    commands = USB_COMMANDS.get(application.value, {}) if application else {}
    return [
        CompletionItem(name, f"{number:#04x}: {use}")
        for number, (name, use) in commands.items()
    ]


FREQUENCIES = (
    ("303.875M", "US ceiling fans and gate remotes"),
    ("310M", "US garage doors and older car keys"),
    ("315M", "US and Asian car keys, remotes, and tire sensors"),
    ("318M", "US gate and garage remotes"),
    ("345M", "US wireless security sensors"),
    ("390M", "US garage doors; below the chip's specified 391 MHz"),
    ("418M", "Older telemetry and remote controls"),
    ("433.92M", "Worldwide ISM remotes, sensors, and meters"),
    ("868.3M", "European short-range devices"),
    ("868.42M", "Z-Wave in Europe"),
    ("902M", "Bottom of the US 900 MHz ISM band"),
    ("908.42M", "Z-Wave in the US"),
    ("915M", "Center of the US 900 MHz ISM band"),
    ("928M", "Top of the US 900 MHz ISM band"),
)
DATA_RATES = (
    ("1.2k", "Lowest specified rate; long range"),
    ("2.4k", "Slow sensors and OOK remotes"),
    ("4.8k", "Common for OOK remotes; about 208 us per symbol"),
    ("9.6k", "Telemetry and Z-Wave R1"),
    ("19.2k", "Telemetry and meters"),
    ("38.4k", "TI's reference rate; also RfCat's scan default"),
    ("50k", "Smart meters and industrial sensors"),
    ("100k", "Fast telemetry and Z-Wave R3"),
    ("250k", "Highest rate for GFSK, ASK, and OOK"),
    ("500k", "2-FSK and MSK only"),
)
DEVIATIONS = (
    ("5.1k", "TI's setting for 1.2 and 2.4 kBd"),
    ("20k", "TI's setting for 38.4 kBd"),
    ("25k", "Common in telemetry radios"),
    ("50k", "Wide deviation, common near 50 to 100 kBd"),
    ("129k", "TI's setting for 250 kBd"),
)
SPACINGS = (
    ("25k", "Narrowband channel plans"),
    ("50k", "Common telemetry channel plan"),
    ("100k", "Common for hopping systems"),
    ("200k", "Common plan in the 868 and 915 MHz bands"),
    ("250k", "RfCat's spectrum and scan step"),
)
SYNC_WORDS = (
    ("D391", "TI's default for CC11xx chips"),
    ("2DD4", "HopeRF and many hobby radio modules"),
    ("0C4E", "RfCat's own default"),
    ("543D", "Wireless M-Bus meters in T mode"),
    ("7696", "Wireless M-Bus meters in S mode"),
    ("904E", "IEEE 802.15.4g smart meters and networks"),
    ("AAAA", "Preamble pattern, as used by lowball"),
    ("0B0B", "rflib's 900 MHz presets"),
)
# Output power from table 72 in each datasheet: (upper limit in Hz, {dBm: PA_TABLE
# byte}). Below 1 GHz the limits match rflib's setMaxPower, so its choice is always
# the 10 dBm entry. The last group is for the 2.4 GHz chips.
POWER_TABLE = (
    (
        400e6,
        {10: 0xC2, 7: 0xCB, 5: 0x85, 0: 0x51, -5: 0x2B}
        | {-10: 0x34, -15: 0x1C, -20: 0x0D, -30: 0x12},
    ),
    (
        464e6,
        {10: 0xC0, 7: 0xC8, 5: 0x84, 0: 0x60, -5: 0x2C}
        | {-10: 0x34, -15: 0x1D, -20: 0x0E, -30: 0x12},
    ),
    (
        900e6,
        {10: 0xC2, 7: 0xCB, 5: 0x84, 0: 0x50, -5: 0x8F}
        | {-10: 0x27, -15: 0x1E, -20: 0x0E, -30: 0x03},
    ),
    (
        1e9,
        {10: 0xC0, 7: 0xC7, 5: 0x83, 0: 0x8E, -5: 0x57}
        | {-10: 0x26, -15: 0x1D, -20: 0x0D, -30: 0x03},
    ),
    (
        3e9,
        {1: 0xFF, 0: 0xFE, -2: 0xBF, -4: 0xAA, -6: 0x7F, -8: 0x99}
        | {-10: 0xCB, -12: 0x95, -14: 0x59, -16: 0x87, -18: 0xC8, -20: 0xC1}
        | {-22: 0x83, -24: 0x53, -26: 0x54, -28: 0x41, -30: 0x44},
    ),
)


def power_levels(freq: float) -> dict[int, int]:
    """Return dBm to PA_TABLE bytes for a frequency, highest level first."""
    return next((levels for limit, levels in POWER_TABLE if freq <= limit), {})
