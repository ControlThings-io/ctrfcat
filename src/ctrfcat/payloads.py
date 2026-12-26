"""Payload input and safe payload rendering shared by every radio command."""

import re

from ctui import CommandValidationError, HexBytes

LINE_BYTES = 32
# Pairs of hex digits, either with one separator throughout or with any spaces.
_PAIRS = re.compile(r"[0-9a-f]{2}(?:([:_-])[0-9a-f]{2}(?:\1[0-9a-f]{2})*)?", re.I)
_DIGITS = re.compile(r"[0-9a-f]+", re.I)


def parse_hex(text: str) -> bytes:
    """Return bytes from hex in any of ctui's notations.

    HexBytes takes 0b and 0d at the start of plain hex for a number's base. It
    refuses 0b1122 and reads 0b01 as one byte. Payloads often start with these bytes,
    and ctrfcat shows them that way, so digits alone always mean hex here.
    """
    digits = "".join(text.split())
    if _PAIRS.fullmatch(digits):
        digits = re.sub("[:_-]", "", digits)
    if _DIGITS.fullmatch(digits):
        if len(digits) % 2:
            raise ValueError("hexadecimal input must contain complete byte pairs")
        return bytes.fromhex(digits)
    return bytes(HexBytes(text))


class Payload(bytes):
    """Bytes entered as hexadecimal, as text:..., or as bits:....

    Plain input is hex, as parse_hex reads it. text: takes the rest literally as
    UTF-8. bits: takes ones and zeros, ignoring spaces, and pads the final byte
    with zeros because the radio only handles whole bytes.
    """

    def __new__(cls, value=b""):
        """Parse command text, or copy a bytes-like value."""
        if not isinstance(value, str):
            return super().__new__(cls, bytes(value))
        prefix, separator, rest = value.partition(":")
        if separator and prefix.lower() == "text":
            data = rest.encode("utf-8")
        elif separator and prefix.lower() == "bits":
            data = cls._bits(rest)
        else:
            try:
                data = parse_hex(value)
            except ValueError as error:
                raise CommandValidationError(
                    f"payload must be hex, text:..., or bits:...: {error}"
                ) from error
        if not data:
            raise CommandValidationError("payload cannot be empty")
        return super().__new__(cls, data)

    @staticmethod
    def _bits(text: str) -> bytes:
        """Return binary digits packed most significant bit first."""
        digits = "".join(text.replace("_", " ").split())
        if not digits or set(digits) - {"0", "1"}:
            raise CommandValidationError("bits: must be followed by ones and zeros")
        digits += "0" * (-len(digits) % 8)
        return int(digits, 2).to_bytes(len(digits) // 8, "big")


class AesBlock(Payload):
    """A 128-bit AES key or initialization vector."""

    def __new__(cls, value=b""):
        """Parse a payload and require exactly 16 bytes."""
        block = super().__new__(cls, value)
        if len(block) != 16:
            raise CommandValidationError(
                f"AES keys and IVs are exactly 16 bytes, not {len(block)}"
            )
        return block


def ascii_view(data: bytes) -> str:
    """Return printable ASCII with a dot in place of every other byte.

    Received bytes are untrusted, so terminal control characters never pass.
    """
    return "".join(chr(byte) if 0x20 <= byte < 0x7F else "." for byte in data)


def bit_text(data: bytes) -> str:
    """Return data as binary digits in groups of eight."""
    return " ".join(f"{byte:08b}" for byte in data)


def hex_lines(data: bytes, width: int = LINE_BYTES) -> list[str]:
    """Return data as hex and ASCII, width bytes per line.

    Short data keeps one line. Longer data pads every line to the same length so
    the ASCII column stays aligned.
    """
    lines = []
    for start in range(0, max(len(data), 1), width):
        chunk = data[start : start + width]
        pad = width * 2 if len(data) > width else 0
        lines.append(f"{chunk.hex():<{pad}}  |{ascii_view(chunk)}|")
    return lines
