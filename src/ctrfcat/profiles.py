"""Complete radio settings as JSON: describe, check, compare, and load them.

A profile names every setting, so it stays readable, can be edited by hand, and fits
a dongle with another crystal. It also holds the raw registers, because rflib and
SmartRF Studio tune some that no named setting covers.
"""

import math
from typing import Any

from ctui import CommandError

from ctrfcat.options import Encoding
from ctrfcat.registers import BASE, REGISTERS, SIZE, WRITABLE_SIZE
from ctrfcat.settings import RANGED, SETTINGS, RadioSettings, check_range
from ctrfcat.units import format_baud, format_frequency, format_hertz

LAST_PROFILE = "last"


def _byte(value: float) -> str:
    """Return a register value in hex, also one that was edited to 192.0."""
    return f"{int(value):#04x}" if float(value).is_integer() else str(value)


_FORMATS = {
    "freq": format_frequency,
    "drate": format_baud,
    "power": _byte,
    "addr": _byte,
}
# The bits that named settings account for. A comparison shows raw registers only
# where others differ, and all registers that are not listed here.
_NAMED_BITS = {
    **dict.fromkeys(("SYNC1", "SYNC0", "PKTLEN", "ADDR", "CHANNR", "FSCTRL0"), 0xFF),
    **dict.fromkeys(("FREQ2", "FREQ1", "FREQ0", "MDMCFG4", "MDMCFG3"), 0xFF),
    **dict.fromkeys(("MDMCFG2", "MDMCFG0"), 0xFF),
    "PKTCTRL1": 0xE7,
    "PKTCTRL0": 0x47,
    "FSCTRL1": 0x1F,
    "MDMCFG1": 0xF3,
    "DEVIATN": 0x77,
    "MCSM1": 0x30,
    "BSCFG": 0x03,
    "AGCCTRL2": 0x07,
    "AGCCTRL1": 0x3F,
}


def _raw_ook(freq: float) -> dict[str, Any]:
    """Return a wide OOK receiver for remotes, without any packet format."""
    return {
        "freq": freq,
        "modulation": "ASK_OOK",
        "drate": 4800.0,
        "chanbw": 300e3,
        "syncmode": "CARRIER",
        # Remotes send no preamble. The highest gain control target loses the fewest
        # pulses at the beginning, and carrier sense needs a fixed level.
        "pqt": 0,
        "cca": {"mode": 0, "absthresh": 0, "relthresh": 1, "magn": 7},
        "manchester": False,
        "fec": False,
        "len": {"mode": "fixed", "bytes": 120},
        "crc": False,
        "datawhitening": False,
    }


def _packet_fsk(freq: float) -> dict[str, Any]:
    """Return TI's default packet format at 38.4 kBd."""
    return {
        "freq": freq,
        "modulation": "2FSK",
        "drate": 38400.0,
        "deviatn": 20e3,
        "chanbw": 100e3,
        "syncword": "D391",
        "syncmode": "15_of_16",
        "manchester": False,
        "fec": False,
        "len": {"mode": "variable", "bytes": 255},
        "crc": True,
        "datawhitening": False,
    }


TEMPLATES = {
    "ook-315": _raw_ook(315e6),
    "ook-433": _raw_ook(433.92e6),
    "fsk-868": _packet_fsk(868.3e6),
    "fsk-915": _packet_fsk(915e6),
}


def describe_profile(
    radio: RadioSettings, encoding: Encoding, amplifier: int | None = None
) -> dict[str, Any]:
    """Return a profile of the current settings; AES keys are never part of it."""
    profile = {
        name: setting.read(radio) for name, setting in SETTINGS.items() if setting.apply
    }
    profile["endec"] = str(encoding)
    if amplifier is not None:
        profile["ampmode"] = amplifier
    return {
        **profile,
        "mhz": radio.mhz,
        "registers": radio.configuration.hex(),
    }


def profile_summary(profile: Any) -> str:
    """Return frequency, modulation, and data rate as far as a profile has them."""
    if not isinstance(profile, dict):
        return "no radio settings"
    parts = []
    if isinstance(profile.get("freq"), int | float):
        parts.append(f"{profile['freq'] / 1e6:.3f} MHz")
    if "modulation" in profile:
        parts.append(str(profile["modulation"]))
    if isinstance(profile.get("drate"), int | float):
        parts.append(format_baud(profile["drate"]))
    return " ".join(parts) or "no radio settings"


def value_text(name: str, value: Any) -> str:
    """Return a saved value the way commands show it."""
    if isinstance(value, bool):
        return "on" if value else "off"
    if name == "numpreamble":
        return f"{value} bytes"
    if isinstance(value, dict):
        if set(value) == {"mode", "bytes"}:
            limit = "up to " if value["mode"] == "variable" else ""
            return f"{value['mode']}, {limit}{value['bytes']} bytes"
        return ", ".join(f"{key} {item}" for key, item in value.items())
    if name in _FORMATS and isinstance(value, int | float):
        return _FORMATS[name](value)
    return format_hertz(value) if isinstance(value, float) else str(value)


def profile_rows(profile: dict[str, Any]) -> list[tuple[str, str]]:
    """Return a label and text for each setting in a profile."""
    rows = [
        (setting.label, value_text(name, profile[name]))
        for name, setting in SETTINGS.items()
        if name in profile
    ]
    if "endec" in profile:
        rows.append(("Encoder", str(profile["endec"])))
    if "ampmode" in profile:
        rows.append(("Amplifier", "on" if profile["ampmode"] else "off"))
    return rows


def compare_profiles(first: dict[str, Any], second: dict[str, Any]) -> list[list[str]]:
    """Return name, first, and second value for all settings that differ.

    Raw registers follow when both profiles have them for the same crystal and
    differ in something that no named setting explains. Settings that only one
    profile has are left out.
    """
    before, after = dict(profile_rows(first)), dict(profile_rows(second))
    rows = [
        [label, text, after[label]]
        for label, text in before.items()
        if after.get(label, text) != text
    ]
    one, two = _registers(first), _registers(second)
    if first.get("mhz") != second.get("mhz") or not one or not two:
        return rows
    for register in REGISTERS:
        offset = register.address - BASE
        if offset >= min(len(one), len(two), WRITABLE_SIZE):
            continue
        if (one[offset] ^ two[offset]) & ~_NAMED_BITS.get(register.name, 0):
            rows.append([register.name, f"{one[offset]:#04x}", f"{two[offset]:#04x}"])
    return rows


def _registers(profile: dict[str, Any]) -> bytes:
    """Return a profile's raw registers, or nothing when it has none."""
    try:
        registers = bytes.fromhex(profile.get("registers", ""))
    except (TypeError, ValueError) as error:
        raise CommandError("The registers of this config are not valid hex") from error
    if len(registers) not in (0, WRITABLE_SIZE, SIZE):
        raise CommandError(
            f"The registers of this config must be {WRITABLE_SIZE} bytes, not "
            f"{len(registers)}"
        )
    return registers


def check_profile(profile: Any, mhz: int) -> dict[str, Any]:
    """Return a profile's settings as the values that apply functions expect.

    Checking everything first keeps a mistake in an edited profile from leaving the
    radio half configured. mhz is the crystal of the dongle it is meant for.
    """
    if not isinstance(profile, dict):
        raise CommandError("This config does not hold radio settings")
    known = {*SETTINGS, "endec", "ampmode", "mhz", "registers"}
    if unknown := sorted(set(profile) - known):
        raise CommandError(f"This config has unknown settings: {', '.join(unknown)}")
    values = {}
    for name, setting in SETTINGS.items():
        if name not in profile or not setting.apply:
            continue
        try:
            values[name] = setting.parse(profile[name])
        except (CommandError, KeyError, TypeError, ValueError) as error:
            raise CommandError(
                f"This config has no valid {setting.label.lower()}: {profile[name]!r}"
            ) from error
        if name in RANGED:
            check_range(name, values[name], mhz)
    if "endec" in profile:
        Encoding(profile["endec"])
    if not values and not _registers(profile):
        raise CommandError("This config does not hold radio settings")
    return values


def load_profile(dongle: Any, profile: dict[str, Any]) -> RadioSettings:
    """Write a profile to a dongle and return the resulting settings.

    Registers only fit the crystal they were calculated for. Named settings are then
    written where the registers did not already provide them.
    """
    values = check_profile(profile, dongle.mhz)
    registers = _registers(profile)
    if registers and profile.get("mhz") == dongle.mhz:
        dongle.restore(RadioSettings(registers, dongle.mhz))
    radio = dongle.snapshot()
    # The modulation decides which power table entry is used.
    for name in sorted(values, key=lambda name: name != "modulation"):
        current = SETTINGS[name].read(radio)
        wanted = profile[name]
        if current == wanted or (
            isinstance(wanted, float) and math.isclose(current, wanted, rel_tol=1e-9)
        ):
            continue
        SETTINGS[name].apply(dongle, values[name])
        radio = dongle.snapshot()
    if "ampmode" in profile:
        dongle.setAmpMode(int(bool(profile["ampmode"])))
    dongle.before_lowball = None
    dongle.flush()
    return radio
