"""CC1110/CC1111 radio registers: names, addresses, purposes, and bit fields.

The table covers the 62 bytes at 0xDF00 that rflib calls the radio
configuration. Field names follow TI's CC1110Fx/CC1111Fx datasheet, section 13.19.
"""

from dataclasses import dataclass, field

from ctui import CommandValidationError, CompletionItem

from ctrfcat.suggestions import matching

BASE = 0xDF00
SIZE = 0x3E
WRITABLE_SIZE = 0x32


@dataclass(frozen=True)
class Field:
    """A named bit range inside a register."""

    name: str
    high: int
    low: int

    @property
    def size(self) -> int:
        """Return the number of bits."""
        return self.high - self.low + 1

    def extract(self, value: int) -> int:
        """Return this field's value from a register byte."""
        return (value >> self.low) & ((1 << self.size) - 1)

    @property
    def span(self) -> str:
        """Return the bit range as text, such as 6:4 or 7."""
        return str(self.low) if self.size == 1 else f"{self.high}:{self.low}"


@dataclass(frozen=True)
class Register:
    """One radio register."""

    name: str
    address: int
    help: str
    fields: tuple[Field, ...] = field(default=())

    @property
    def writable(self) -> bool:
        """Return whether the register holds configuration instead of status."""
        return self.address < BASE + WRITABLE_SIZE


def _register(offset: int, name: str, text: str, fields: str = "") -> Register:
    """Build a register from a compact 7:NAME 6-4:NAME field list."""
    parsed = []
    for item in fields.split():
        span, _, label = item.partition(":")
        high, _, low = span.partition("-")
        parsed.append(Field(label, int(high), int(low or high)))
    return Register(name, BASE + offset, text, tuple(parsed))


REGISTERS = (
    _register(0x00, "SYNC1", "Sync word, high byte"),
    _register(0x01, "SYNC0", "Sync word, low byte"),
    _register(0x02, "PKTLEN", "Fixed length, or maximum variable length"),
    _register(
        0x03,
        "PKTCTRL1",
        "Preamble quality, status bytes, and address check",
        "7-5:PQT 2:APPEND_STATUS 1-0:ADR_CHK",
    ),
    _register(
        0x04,
        "PKTCTRL0",
        "Whitening, packet format, CRC, and length mode",
        "6:WHITE_DATA 5-4:PKT_FORMAT 2:CRC_EN 1-0:LENGTH_CONFIG",
    ),
    _register(0x05, "ADDR", "Address for packet filtering"),
    _register(0x06, "CHANNR", "Channel number"),
    _register(0x07, "FSCTRL1", "Intermediate frequency", "4-0:FREQ_IF"),
    _register(0x08, "FSCTRL0", "Signed frequency offset", "7-0:FREQOFF"),
    _register(0x09, "FREQ2", "Base frequency, high byte"),
    _register(0x0A, "FREQ1", "Base frequency, middle byte"),
    _register(0x0B, "FREQ0", "Base frequency, low byte"),
    _register(
        0x0C,
        "MDMCFG4",
        "Channel bandwidth and data-rate exponent",
        "7-6:CHANBW_E 5-4:CHANBW_M 3-0:DRATE_E",
    ),
    _register(0x0D, "MDMCFG3", "Data-rate mantissa", "7-0:DRATE_M"),
    _register(
        0x0E,
        "MDMCFG2",
        "Modulation, Manchester, and sync mode",
        "7:DEM_DCFILT_OFF 6-4:MOD_FORMAT 3:MANCHESTER_EN 2-0:SYNC_MODE",
    ),
    _register(
        0x0F,
        "MDMCFG1",
        "FEC, preamble length, and channel spacing exponent",
        "7:FEC_EN 6-4:NUM_PREAMBLE 1-0:CHANSPC_E",
    ),
    _register(0x10, "MDMCFG0", "Channel spacing mantissa", "7-0:CHANSPC_M"),
    _register(
        0x11, "DEVIATN", "Frequency deviation", "6-4:DEVIATION_E 2-0:DEVIATION_M"
    ),
    _register(
        0x12,
        "MCSM2",
        "Receive timeout",
        "4:RX_TIME_RSSI 3:RX_TIME_QUAL 2-0:RX_TIME",
    ),
    _register(
        0x13,
        "MCSM1",
        "Clear channel check and the state after each packet",
        "5-4:CCA_MODE 3-2:RXOFF_MODE 1-0:TXOFF_MODE",
    ),
    _register(
        0x14,
        "MCSM0",
        "Automatic calibration and close-range attenuation",
        "5-4:FS_AUTOCAL 1-0:CLOSE_IN_RX",
    ),
    _register(
        0x15,
        "FOCCFG",
        "Frequency offset compensation",
        "5:FOC_BS_CS_GATE 4-3:FOC_PRE_K 2:FOC_POST_K 1-0:FOC_LIMIT",
    ),
    _register(
        0x16,
        "BSCFG",
        "Bit synchronization",
        "7-6:BS_PRE_KI 5-4:BS_PRE_KP 3:BS_POST_KI 2:BS_POST_KP 1-0:BS_LIMIT",
    ),
    _register(
        0x17,
        "AGCCTRL2",
        "Gain limits and AGC target",
        "7-6:MAX_DVGA_GAIN 5-3:MAX_LNA_GAIN 2-0:MAGN_TARGET",
    ),
    _register(
        0x18,
        "AGCCTRL1",
        "Carrier-sense thresholds",
        "6:AGC_LNA_PRIORITY 5-4:CARRIER_SENSE_REL_THR 3-0:CARRIER_SENSE_ABS_THR",
    ),
    _register(
        0x19,
        "AGCCTRL0",
        "AGC timing and filtering",
        "7-6:HYST_LEVEL 5-4:WAIT_TIME 3-2:AGC_FREEZE 1-0:FILTER_LENGTH",
    ),
    _register(
        0x1A,
        "FREND1",
        "Receive front end currents",
        "7-6:LNA_CURRENT 5-4:LNA2MIX_CURRENT 3-2:LODIV_BUF_CURRENT_RX 1-0:MIX_CURRENT",
    ),
    _register(
        0x1B,
        "FREND0",
        "Transmit front end and power table index",
        "5-4:LODIV_BUF_CURRENT_TX 2-0:PA_POWER",
    ),
    _register(
        0x1C,
        "FSCAL3",
        "Synthesizer charge pump calibration",
        "7-6:FSCAL3_HIGH 5-4:CHP_CURR_CAL_EN 3-0:FSCAL3_LOW",
    ),
    _register(
        0x1D,
        "FSCAL2",
        "VCO selection and current calibration",
        "5:VCO_CORE_H_EN 4-0:FSCAL2",
    ),
    _register(0x1E, "FSCAL1", "VCO coarse tuning calibration", "5-0:FSCAL1"),
    _register(0x1F, "FSCAL0", "Synthesizer calibration control", "6-0:FSCAL0"),
    _register(0x23, "TEST2", "Receiver sensitivity test setting"),
    _register(0x24, "TEST1", "Receiver sensitivity test setting"),
    _register(0x25, "TEST0", "VCO selection calibration", "1:VCO_SEL_CAL_EN"),
    *(
        _register(
            0x2E - index,
            f"PA_TABLE{index}",
            (
                "Output power; the level of a 0 in ASK/OOK"
                if index == 0
                else (
                    "Output power of a 1 in ASK/OOK"
                    if index == 1
                    else "Output power step for ASK shaping"
                )
            ),
        )
        for index in range(7, -1, -1)
    ),
    _register(0x2F, "IOCFG2", "Test signal on P1_7", "6:GDO2_INV 5-0:GDO2_CFG"),
    _register(
        0x30, "IOCFG1", "Test signal on P1_6", "7:GDO_DS 6:GDO1_INV 5-0:GDO1_CFG"
    ),
    _register(0x31, "IOCFG0", "Test signal on P1_5", "6:GDO0_INV 5-0:GDO0_CFG"),
    _register(0x36, "PARTNUM", "Chip part number (read-only)"),
    _register(0x37, "VERSION", "Chip version (read-only)"),
    _register(0x38, "FREQEST", "Measured frequency offset (read-only)"),
    _register(
        0x39, "LQI", "CRC result and link quality (read-only)", "7:CRC_OK 6-0:LQI_EST"
    ),
    _register(0x3A, "RSSI", "Signal strength (read-only)"),
    _register(0x3B, "MARCSTATE", "Radio state (read-only)", "4-0:MARC_STATE"),
    _register(
        0x3C,
        "PKTSTATUS",
        "Packet and carrier status (read-only)",
        "7:CRC_OK 6:CS 5:PQT_REACHED 4:CCA 3:SFD",
    ),
    _register(0x3D, "VCO_VC_DAC", "Synthesizer test status (read-only)"),
)
BY_NAME = {register.name: register for register in REGISTERS}
BY_ADDRESS = {register.address: register for register in REGISTERS}


class RegisterName(int):
    """An XDATA register address given as a name or a number.

    Any address is accepted because rflib's register calls work on all of XDATA;
    register is None when the address is not a known radio register.
    """

    register: Register | None

    def __new__(cls, text):
        """Look up a register name, or parse an address."""
        register = BY_NAME.get(str(text).strip().upper())
        if register is None:
            try:
                address = int(text, 0) if isinstance(text, str) else int(text)
            except ValueError:
                address = -1
            if not 0 <= address <= 0xFFFF:
                raise CommandValidationError(
                    "register must be a name such as MDMCFG2 or an address such as 0xdf0e"
                )
            register = BY_ADDRESS.get(address)
        else:
            address = register.address
        instance = super().__new__(cls, address)
        instance.register = register
        return instance

    @property
    def label(self) -> str:
        """Return the register name, or the address when it has none."""
        return self.register.name if self.register else f"{int(self):#06x}"


def complete_registers(context) -> list[CompletionItem]:
    """Suggest every register by name."""
    return matching(
        context.word, [CompletionItem(item.name, item.help) for item in REGISTERS]
    )


def complete_writable(context) -> list[CompletionItem]:
    """Suggest configuration registers, leaving out read-only status."""
    return matching(
        context.word,
        [CompletionItem(item.name, item.help) for item in REGISTERS if item.writable],
    )
