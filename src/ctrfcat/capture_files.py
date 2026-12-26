"""Write captures to files for other tools, and read them back."""

import csv
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ctui import CommandError

from ctrfcat.formatting import Packet
from ctrfcat.options import ExportFormat
from ctrfcat.payloads import parse_hex
from ctrfcat.recording import Capture, read_radio, tuning
from ctrfcat.settings import RadioSettings

FORMAT = "ctrfcat-capture"
VERSION = 1
# What a packet can say about itself, and the type of each value.
METADATA = {
    "freq": (int, float),
    "modulation": str,
    "drate": (int, float),
    "rssi_after": (int, float),
    "hopping": bool,
}
SUFFIXES = {".json": "json", ".csv": "csv", ".txt": "hex", ".hex": "hex"}
COLUMNS = (
    "number",
    "time",
    "direction",
    "length",
    "data",
    "freq",
    "modulation",
    "drate",
)


def choose_format(path: Path, chosen: ExportFormat | None) -> str:
    """Return the requested format, or the one that the file name stands for."""
    if chosen:
        return chosen.value
    try:
        return SUFFIXES[path.suffix.lower()]
    except KeyError as error:
        raise CommandError(
            "The file name does not tell the format; end it with .json, .csv, or "
            ".txt, or use --format"
        ) from error


def _time(timestamp: float) -> str:
    """Return a time in ISO 8601 with its offset from UTC."""
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def packet_tuning(packet: Packet, radio: RadioSettings | None) -> dict[str, Any]:
    """Return frequency, modulation, and data rate that a packet was received with."""
    return {**(tuning(radio) if radio else {}), **packet.metadata}


def export_text(capture: Capture, packets: list[Packet], kind: str) -> str:
    """Return packets of a capture as JSON, CSV, or lines of hex."""
    if kind == "hex":
        return "".join(f"{packet.payload.hex()}\n" for packet in packets)
    if kind == "csv":
        target = io.StringIO()
        writer = csv.writer(target, lineterminator="\n")
        writer.writerow(COLUMNS)
        for packet in packets:
            values = packet_tuning(packet, capture.radio)
            writer.writerow(
                (
                    packet.number,
                    _time(packet.timestamp),
                    packet.direction,
                    len(packet.payload),
                    packet.payload.hex(),
                    *(values.get(name, "") for name in COLUMNS[5:]),
                )
            )
        return target.getvalue()
    document = {
        "format": FORMAT,
        "version": VERSION,
        "name": capture.name,
        "activity": capture.activity,
        "started": _time(capture.started.timestamp()),
        "radio": capture.metadata.get("radio"),
        "summary": capture.radio.summary if capture.radio else None,
        "packets": [
            {
                "time": _time(packet.timestamp),
                "direction": packet.direction,
                "data": packet.payload.hex(),
                **({"metadata": packet.metadata} if packet.metadata else {}),
            }
            for packet in packets
        ],
    }
    return json.dumps(document, indent=2) + "\n"


def import_text(text: str, moment: float) -> tuple[dict[str, Any], list[Packet]]:
    """Return metadata and packets from an exported JSON file or lines of hex.

    The metadata may hold started, the time when the capture began. moment is the
    time given to packets from files that do not hold any.
    """
    if text.lstrip().startswith("{"):
        try:
            return _import_json(json.loads(text))
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise CommandError(f"The file is not a valid capture: {error}") from error
    packets = []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.partition("#")[0].strip()
        if not line:
            continue
        try:
            packets.append(Packet(parse_hex(line), moment))
        except ValueError as error:
            raise CommandError(f"Line {number} is not hex: {error}") from error
    return {}, packets


def _import_json(document: dict[str, Any]) -> tuple[dict[str, Any], list[Packet]]:
    """Return metadata and packets from an exported document."""
    if document.get("format") != FORMAT or document.get("version") != VERSION:
        raise CommandError(f"The file is not a version {VERSION} ctrfcat capture")
    packets = []
    for entry in document["packets"]:
        if entry["direction"] not in ("rx", "tx"):
            raise ValueError(f"direction {entry['direction']!r}")
        moment = datetime.fromisoformat(entry["time"])
        metadata = dict(entry.get("metadata") or {})
        for name, value in metadata.items():
            if name not in METADATA or not isinstance(value, METADATA[name]):
                raise ValueError(f"{name} {value!r}")
        packets.append(
            Packet(
                bytes.fromhex(entry["data"]),
                moment.timestamp(),
                entry["direction"],
                metadata,
            )
        )
    metadata = {
        name: document[name]
        for name in ("name", "activity", "radio")
        if document.get(name)
    }
    if "radio" in metadata and not read_radio(metadata["radio"]):
        raise ValueError("the radio settings are not complete")
    if "started" in document:
        started = datetime.fromisoformat(document["started"])
        metadata["started"] = started.timestamp()
    return metadata, packets
