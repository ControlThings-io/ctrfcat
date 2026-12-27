"""Save radio traffic in the active project as named captures.

A capture is one ctui recording session with its packets as records, so project
export, saveas, and reset cover them without extra work. The session's metadata
holds the capture's name and the radio settings it was made with.
"""

import asyncio
import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from ctui import CommandError, CommandValidationError, CompletionItem

from ctrfcat.formatting import Packet, date_and_time, plural
from ctrfcat.options import Modulation
from ctrfcat.registers import WRITABLE_SIZE
from ctrfcat.settings import RadioSettings

PROTOCOL = "rf"
# What can go wrong with the project file, such as a full disk.
STORAGE_ERRORS = (sqlite3.Error, OSError)
WRITE_DELAY = 0.5
WRITE_SIZE = 250


class NewCaptureName(str):
    """A name that works as one word in commands and as a file name."""

    label = "capture"

    def __new__(cls, text: str):
        """Accept letters, digits, dots, hyphens, and underscores."""
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", text):
            raise CommandValidationError(
                f"{cls.label} names use letters, digits, dots, hyphens, and "
                "underscores, such as garage-door"
            )
        return super().__new__(cls, text)


@dataclass(frozen=True)
class Capture:
    """A stored capture without its packets."""

    id: int
    started: datetime
    ended: datetime | None
    packets: int
    size: int
    metadata: dict[str, Any]

    @property
    def name(self) -> str:
        """Return the name, or a stand-in for sessions of other origin."""
        return str(self.metadata.get("name") or f"session-{self.id}")

    @property
    def activity(self) -> str:
        """Return which command made the capture."""
        return str(self.metadata.get("activity", ""))

    @property
    def radio(self) -> RadioSettings | None:
        """Return the radio settings at the start, when they were recorded."""
        return read_radio(self.metadata.get("radio"))

    @property
    def details(self) -> str:
        """Return one line that tells this capture apart from others."""
        parts = [plural(self.packets, "packet"), f"{date_and_time(self.started)} UTC"]
        if self.radio:
            parts.insert(1, self.radio.summary)
        return ", ".join(parts)


def radio_metadata(radio: RadioSettings) -> dict[str, Any]:
    """Return settings in the form that read_radio understands."""
    return {
        "registers": radio.registers.hex(),
        "mhz": radio.mhz,
        "blocksize": radio.blocksize,
    }


def read_radio(value: Any) -> RadioSettings | None:
    """Return settings from a capture's metadata, or None when they are unusable.

    Imported captures and edited projects can contain anything.
    """
    try:
        registers = bytes.fromhex(value["registers"])
        mhz, blocksize = int(value["mhz"]), int(value.get("blocksize", 0))
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    if len(registers) < WRITABLE_SIZE or not 1 <= mhz <= 100 or blocksize < 0:
        return None
    return RadioSettings(registers, mhz, blocksize)


def tuning(radio: RadioSettings) -> dict[str, Any]:
    """Return the settings that decide how a payload is to be read."""
    return {
        "freq": round(radio.carrier),
        "modulation": Modulation.named(radio.modulation),
        "drate": round(radio.drate, 3),
    }


def _iso(timestamp: float) -> str:
    """Return a time in the form that ctui stores."""
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


@dataclass
class Session:
    """A capture that is being written."""

    id: int
    name: str
    activity: str
    radio: RadioSettings
    count: int = 0
    pending: list[Packet] = field(default_factory=list)


class Recorder:
    """Write packets in batches, and read captures back.

    Writing each packet by itself would cost three transactions. Packets reach the
    database within half a second instead. A failed write must not stop the radio,
    so it is only reported through warn. Only begin raises, before a job starts.
    """

    def __init__(self, backend, warn: Callable[[str], None]):
        """Use the project backend of a ctui application."""
        self.backend = backend
        self.warn = warn
        self.job: Session | None = None
        self.traffic: Session | None = None
        self._writer: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    # Writing -------------------------------------------------------------------

    async def begin(
        self, activity: str, name: str | None, radio: RadioSettings, **details
    ) -> Session:
        """Create a capture; without a name, number it after its activity."""
        details = {"radio": radio_metadata(radio), **details}
        try:
            names = {capture.name for capture in await self.captures()}
            if name is None:
                number = 1
                while (name := f"{activity}-{number}") in names:
                    number += 1
            elif name in names:
                raise CommandError(
                    f"Capture {name} exists. Choose another name, or use capture "
                    f"delete {name} first"
                )
            metadata = {"name": name, "activity": activity, **details}
            identifier = await self.backend.records.start_session(PROTOCOL, metadata)
        except STORAGE_ERRORS as error:
            raise CommandError(f"Cannot record in this project: {error}") from error
        return Session(identifier, name, activity, radio)

    async def add(self, packet: Packet, radio: RadioSettings) -> None:
        """Record a packet in the running job's capture.

        Without a job it goes to a traffic capture, which starts with the first
        packet and ends when the dongle is stopped or the project changes. A packet
        notes the tuning where it is no longer the one its capture started with.
        """
        session = self.job or await self._collect_traffic(radio)
        if session is None:
            return
        started = tuning(session.radio)
        packet.metadata |= {
            name: value
            for name, value in tuning(radio).items()
            if value != started[name]
        }
        session.count += 1
        packet.number = session.count
        session.pending.append(packet)
        if len(session.pending) >= WRITE_SIZE:
            await self.flush()
        elif self._writer is None:
            self._writer = asyncio.create_task(self._write_soon())

    async def _collect_traffic(self, radio: RadioSettings) -> Session | None:
        """Return the traffic capture, or None after a warning.

        Several packets can need a new one at the same time.
        """
        async with self._lock:
            if self.traffic is None:
                try:
                    self.traffic = await self.begin("traffic", None, radio)
                except CommandError as error:
                    self.warn(str(error))
            return self.traffic

    async def _write_soon(self) -> None:
        """Write whatever arrived within the delay."""
        await asyncio.sleep(WRITE_DELAY)
        self._writer = None
        await self.flush()

    async def flush(self) -> None:
        """Write every waiting packet now."""
        async with self._lock:
            for session in (self.job, self.traffic):
                if session:
                    await self._save(session)

    async def _save(self, session: Session) -> None:
        """Write a session's waiting packets, or warn that they are lost."""
        packets, session.pending = session.pending, []
        if not packets:
            return
        try:
            await self._write(session.id, packets)
        except STORAGE_ERRORS as error:
            lost = plural(len(packets), "packet")
            self.warn(f"Recording failed, {lost} not saved: {error}")

    async def _write(self, identifier: int, packets: list[Packet]) -> None:
        """Insert packets into a session in one transaction."""
        rows = [
            (
                identifier,
                _iso(packet.timestamp),
                packet.direction,
                PROTOCOL,
                packet.payload,
                json.dumps(packet.metadata) if packet.metadata else None,
            )
            for packet in packets
        ]
        connection = self.backend.connection
        await connection.executemany(
            "INSERT INTO records (session_id, timestamp, direction, protocol, "
            "payload, metadata) VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
        await connection.commit()
        await self.backend.touch()

    async def end(self, session: Session) -> None:
        """Finish a capture; one without packets leaves no trace."""
        async with self._lock:
            while session.pending:
                # More packets can arrive while some are being written.
                await self._save(session)
            if session is self.job:
                self.job = None
            if session is self.traffic:
                self.traffic = None
        try:
            if session.count:
                await self.backend.records.end_session(session.id)
            else:
                await self.delete(session.id)
        except STORAGE_ERRORS as error:
            self.warn(f"Capture {session.name} was not completed: {error}")

    async def close(self) -> None:
        """Finish every open capture, before the project changes or closes."""
        if self._writer:
            self._writer.cancel()
            self._writer = None
        for session in (self.job, self.traffic):
            if session:
                await self.end(session)

    # Reading -------------------------------------------------------------------

    async def captures(self) -> list[Capture]:
        """Return all captures in the order they were made."""
        cursor = await self.backend.connection.execute(
            "SELECT s.id, s.started_at, s.ended_at, s.metadata, COUNT(r.id), "
            "COALESCE(SUM(LENGTH(r.payload)), 0) FROM record_sessions s "
            "LEFT JOIN records r ON r.session_id = s.id WHERE s.protocol = ? "
            "GROUP BY s.id ORDER BY s.id",
            (PROTOCOL,),
        )
        return [
            Capture(
                row[0],
                datetime.fromisoformat(row[1]),
                datetime.fromisoformat(row[2]) if row[2] else None,
                row[4],
                row[5],
                json.loads(row[3]) if row[3] else {},
            )
            for row in await cursor.fetchall()
        ]

    async def find(self, name: str) -> Capture:
        """Return the capture with this name, including packets still in memory."""
        await self.flush()
        captures = await self.captures()
        for capture in captures:
            if capture.name == name:
                return capture
        if not captures:
            raise CommandError(
                "This project has no captures yet; use radio listen or radio capture"
            )
        raise CommandError(f"There is no capture {name}; capture list shows them all")

    async def packets(self, capture: Capture) -> list[Packet]:
        """Return a capture's packets in the order they were recorded."""
        entries = await self.backend.records.query(session=capture.id)
        return [
            Packet(
                bytes(entry.payload),
                entry.timestamp.timestamp(),
                entry.direction,
                entry.metadata or {},
                number,
            )
            for number, entry in enumerate(entries, 1)
        ]

    # Editing -------------------------------------------------------------------

    async def _release(self, capture: Capture) -> None:
        """Make sure nothing writes to a capture before it is changed."""
        if self.job and self.job.id == capture.id:
            raise CommandError(
                f"Capture {capture.name} is still recording; use radio stop first"
            )
        if self.traffic and self.traffic.id == capture.id:
            await self.end(self.traffic)

    async def rename(self, capture: Capture, name: str) -> None:
        """Give a capture another name."""
        await self._release(capture)
        if name in {item.name for item in await self.captures()}:
            raise CommandError(f"Capture {name} exists already")
        metadata = json.dumps({**capture.metadata, "name": name})
        await self.backend.connection.execute(
            "UPDATE record_sessions SET metadata = ? WHERE id = ?",
            (metadata, capture.id),
        )
        await self.backend.connection.commit()
        await self.backend.touch()

    async def remove(self, capture: Capture) -> None:
        """Delete a capture with its packets."""
        await self._release(capture)
        await self.delete(capture.id)

    async def delete(self, identifier: int) -> None:
        """Delete a recording session and its records."""
        connection = self.backend.connection
        await connection.execute(
            "DELETE FROM records WHERE session_id = ?", (identifier,)
        )
        await connection.execute(
            "DELETE FROM record_sessions WHERE id = ?", (identifier,)
        )
        await connection.commit()
        await self.backend.touch()

    async def store(
        self,
        name: str,
        metadata: dict[str, Any],
        packets: list[Packet],
        started: float | None = None,
    ) -> None:
        """Save a complete capture from elsewhere, such as an imported file.

        started defaults to the time of the first packet.
        """
        if name in {capture.name for capture in await self.captures()}:
            raise CommandError(f"Capture {name} exists; choose another with --name")
        records, connection = self.backend.records, self.backend.connection
        identifier = await records.start_session(PROTOCOL, {**metadata, "name": name})
        await self._write(identifier, packets)
        await records.end_session(identifier)
        first = packets[0].timestamp if started is None else started
        await connection.execute(
            "UPDATE record_sessions SET started_at = ?, ended_at = ? WHERE id = ?",
            (_iso(first), _iso(packets[-1].timestamp), identifier),
        )
        await connection.commit()


async def complete_captures(context) -> list[CompletionItem]:
    """Suggest the project's captures, the newest first."""
    captures = await context.app.recorder.captures()
    return [CompletionItem(item.name, item.details) for item in reversed(captures)]
