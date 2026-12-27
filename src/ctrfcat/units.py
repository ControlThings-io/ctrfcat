"""Engineering-unit values accepted by commands and shown in results.

Each type is a plain float or int subclass that parses command text, so ctui can
use it as an annotation and rflib can use the result as an ordinary number.
Malformed text raises CommandValidationError with an example of valid input.
"""

import math
import re

from ctui import CommandValidationError

_NUMBER = re.compile(
    r"(?P<number>[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)\s*(?P<unit>[a-z]*)",
    re.IGNORECASE,
)
_HERTZ = {
    "": 1.0,
    "hz": 1.0,
    "k": 1e3,
    "khz": 1e3,
    "m": 1e6,
    "mhz": 1e6,
    "g": 1e9,
    "ghz": 1e9,
}


class Quantity(float):
    """A finite number written with an optional unit suffix.

    Subclasses set label and example for error messages, units for the accepted
    suffixes, and signed when negative values are meaningful. larger is the suffix
    that is easily forgotten after a small number. Suffixes are not case-sensitive
    because none of these values has a useful milli prefix.
    """

    label = "value"
    example = "10"
    units = {"": 1.0}
    larger = ""
    signed = False

    def __new__(cls, value):
        """Parse text, or accept a number that is already in the base unit."""
        number = cls.parse(value) if isinstance(value, str) else float(value)
        if not math.isfinite(number) or (number < 0 and not cls.signed):
            raise CommandValidationError(cls.expected())
        return super().__new__(cls, number)

    @classmethod
    def expected(cls) -> str:
        """Return the message shown when text cannot be parsed."""
        return f"{cls.label} must look like {cls.example}"

    @classmethod
    def parse(cls, text: str) -> float:
        """Return text as a float in the base unit."""
        match = _NUMBER.fullmatch(text.strip())
        if not match or match["unit"].lower() not in cls.units:
            raise CommandValidationError(cls.expected())
        return float(match["number"]) * cls.units[match["unit"].lower()]


class Frequency(Quantity):
    """A carrier frequency in Hz; bare numbers below 10,000 are read as MHz.

    No supported radio tunes below 10 kHz, so 433.92 can only mean 433.92 MHz.
    """

    label = "frequency"
    example = "433.92M, 433.92, or 433920000"
    units = _HERTZ

    @classmethod
    def parse(cls, text: str) -> float:
        """Return text in Hz, treating small bare numbers as MHz."""
        value = super().parse(text)
        bare = not text.strip()[-1:].isalpha()
        return value * 1e6 if bare and value < 10_000 else value


class Hertz(Quantity):
    """A bandwidth, spacing, or deviation in Hz."""

    label = "value"
    example = "25k, 25khz, or 25000"
    units = _HERTZ
    larger = "k"


class SignedHertz(Hertz):
    """A frequency difference in Hz that may be negative."""

    example = "-5k, 1500, or 12.5khz"
    signed = True


class Baud(Quantity):
    """A symbol rate in baud."""

    label = "data rate"
    example = "4800, 4.8k, or 250k"
    units = {
        "": 1.0,
        "bd": 1.0,
        "baud": 1.0,
        "bps": 1.0,
        "k": 1e3,
        "kbd": 1e3,
        "kbaud": 1e3,
        "kbps": 1e3,
        "m": 1e6,
    }
    larger = "k"


class Milliseconds(Quantity):
    """A time span in milliseconds, the unit RfCat uses for timeouts."""

    label = "time"
    example = "1000, 250ms, or 2s"
    units = {"": 1.0, "us": 1e-3, "ms": 1.0, "s": 1e3, "m": 6e4, "min": 6e4}
    larger = "s"


class Seconds(Quantity):
    """A time span in seconds for run limits and dwell times."""

    label = "time"
    example = "30, 1.5, 500ms, or 5m"
    units = {"": 1.0, "ms": 1e-3, "s": 1.0, "m": 60.0, "min": 60.0, "h": 3600.0}
    larger = "m"


class Integer(int):
    """A whole number written in decimal, hexadecimal, octal, or binary.

    Subclasses bound the value with minimum and maximum.
    """

    label = "value"
    minimum: int | None = None
    maximum: int | None = None
    # How messages show the maximum.
    notation = "d"

    def __new__(cls, value):
        """Parse text with an optional 0x, 0o, or 0b prefix, or accept an int."""
        try:
            number = cls.parse(value) if isinstance(value, str) else int(value)
        except ValueError as error:
            raise CommandValidationError(cls.expected()) from error
        if (cls.minimum is not None and number < cls.minimum) or (
            cls.maximum is not None and number > cls.maximum
        ):
            raise CommandValidationError(cls.expected())
        return super().__new__(cls, number)

    @classmethod
    def parse(cls, text: str) -> int:
        """Return text as an integer, allowing leading zeros in decimal."""
        text = text.strip()
        try:
            return int(text, 0)
        except ValueError:
            return int(text, 10)

    @classmethod
    def expected(cls) -> str:
        """Return the message shown when text cannot be parsed."""
        if cls.minimum is None or cls.maximum is None:
            limit = "" if cls.minimum is None else f" of at least {cls.minimum}"
            return f"{cls.label} must be a whole number{limit}, such as 10 or 0x0a"
        return f"{cls.label} must be {cls.minimum} to {cls.maximum:{cls.notation}}"


class Count(Integer):
    """A number of things to do or show, at least one."""

    label = "count"
    minimum = 1


class Byte(Integer):
    """An unsigned 8-bit value."""

    minimum, maximum = 0, 0xFF


class Word(Integer):
    """An unsigned 16-bit value, such as an XDATA address."""

    minimum, maximum = 0, 0xFFFF
    notation = "#x"


class BlockLength(Integer):
    """A receive length that the firmware supports."""

    label = "length"
    minimum, maximum = 1, 512


class PreambleQuality(Integer):
    """The preamble quality threshold, in steps of four bits."""

    label = "preamble quality"
    minimum, maximum = 0, 7


class SyncWord(int):
    """A 16-bit sync word, always written in hexadecimal."""

    def __new__(cls, value):
        """Parse one to four hex digits with an optional 0x prefix."""
        if not isinstance(value, str):
            number = int(value)
        else:
            digits = value.strip().lower().removeprefix("0x")
            if not re.fullmatch(r"[0-9a-f]{1,4}", digits):
                raise CommandValidationError(cls.expected())
            number = int(digits, 16)
        if not 0 <= number <= 0xFFFF:
            raise CommandValidationError(cls.expected())
        return super().__new__(cls, number)

    @staticmethod
    def expected() -> str:
        """Return the message shown when text cannot be parsed."""
        return "sync word must be one to four hex digits, such as D391"


def format_frequency(value: float) -> str:
    """Return a carrier frequency in MHz with 1 Hz resolution."""
    return f"{value / 1e6:.6f} MHz"


def format_megahertz(value: float) -> str:
    """Return a frequency for tables and charts in MHz, without the unit."""
    return f"{value / 1e6:.3f}"


def format_hertz(value: float) -> str:
    """Return a bandwidth, spacing, or offset in the most readable unit."""
    size = abs(value)
    if size >= 1e6:
        return f"{_trim(value / 1e6, 4)} MHz"
    if size >= 1e3:
        return f"{_trim(value / 1e3, 3)} kHz"
    return f"{_trim(value, 1)} Hz"


def format_baud(value: float) -> str:
    """Return a symbol rate in kBd, or Bd below one thousand."""
    return f"{_trim(value / 1e3, 3)} kBd" if value >= 1e3 else f"{_trim(value, 1)} Bd"


def format_dbm(value: float | None) -> str:
    """Return a signal level, or a dash when none was measured."""
    return "-" if value is None else f"{value:.1f} dBm"


def format_milliseconds(value: float) -> str:
    """Return a time span given in milliseconds."""
    return f"{_trim(value, 3)} ms"


def format_seconds(value: float) -> str:
    """Return an elapsed time in the most readable unit."""
    if value < 0.1:
        return f"{value * 1000:.0f} ms"
    if value < 60:
        return f"{value:.1f} s"
    minutes, seconds = divmod(int(value), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02}:{seconds:02} h"
    return f"{minutes}:{seconds:02} min"


def _trim(value: float, places: int) -> str:
    """Return value rounded to places without trailing zeros."""
    text = f"{value:.{places}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text
