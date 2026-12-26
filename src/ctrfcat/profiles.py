"""Complete radio settings as JSON: describe, check, compare, and load them.

A profile names every setting, so it stays readable, can be edited by hand, and fits
a dongle with another crystal. It also holds the raw registers, because rflib and
SmartRF Studio tune some that no named setting covers.
"""

import math
from typing import Any

from ctui import CommandError

from ctrfcat.options import Encoding
from ctrfcat.registers import REGISTERS
from ctrfcat.settings import SETTINGS, RadioSettings
from ctrfcat.units import format_baud, format_frequency, format_hertz

LAST_PROFILE = "last"
_FORMATS = {
    "freq": format_frequency,
    "drate": format_baud,
    "power": "{:#04x}".format,
    "addr": "{:#04x}".format,
}


def _raw_ook(freq: float) -> dict[str, Any]:
    """Return a wide OOK receiver for remotes, without any packet format."""
    return {
        "freq": freq,
        "modulation": "ASK_OOK",
        "drate": 4800.0,
        "chanbw": 300e3,
        "syncmode": "CARRIER",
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
    if isinstance(value, dict):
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

    Raw registers follow the named settings when both profiles have them for the
    same crystal. Settings that only one profile has are left out.
    """
    before, after = dict(profile_rows(first)), dict(profile_rows(second))
    rows = [
        [label, text, after[label]]
        for label, text in before.items()
        if after.get(label, text) != text
    ]
    if first.get("mhz") == second.get("mhz"):
        pairs = zip(_registers(first), _registers(second))
        rows += [
            [register.name, f"{one:#04x}", f"{two:#04x}"]
            for register, (one, two) in zip(REGISTERS, pairs)
            if one != two
        ]
    return rows


def _registers(profile: dict[str, Any]) -> bytes:
    """Return a profile's raw registers, or nothing when it has none."""
    try:
        return bytes.fromhex(profile.get("registers", ""))
    except (TypeError, ValueError) as error:
        raise CommandError("The registers of this config are not valid hex") from error


def check_profile(profile: Any) -> dict[str, Any]:
    """Return a profile's settings as the values that apply functions expect.

    Checking everything first keeps a mistake in an edited profile from leaving the
    radio half configured.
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
    if not values and not _registers(profile):
        raise CommandError("This config does not hold radio settings")
    return values


def load_profile(dongle: Any, profile: dict[str, Any]) -> RadioSettings:
    """Write a profile to a dongle and return the resulting settings.

    Registers only fit the crystal they were calculated for. Named settings are then
    written where the registers did not already provide them.
    """
    values = check_profile(profile)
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
