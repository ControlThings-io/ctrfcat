"""Recording, statistics, files, and the capture commands."""

import asyncio
import csv
import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from ctui import CommandError, CommandValidationError
from support import AppTestCase, eventually, typed

from ctrfcat.analysis import (
    ByteColumn,
    checksum_text,
    common_checksums,
    interval_text,
    payload_table,
    statistics_rows,
    structure_table,
)
from ctrfcat.bits import from_bits
from ctrfcat.capture_commands import PacketNumbers
from ctrfcat.capture_files import choose_format, import_text
from ctrfcat.formatting import Packet
from ctrfcat.options import ExportFormat
from ctrfcat.recording import NewCaptureName, read_radio
from ctrfcat.simulator import Gate

MOMENT = datetime(2026, 3, 4, 5, 6, 7, tzinfo=timezone.utc).timestamp()
REPORTS = [
    bytes([0x21, 0x07, 0x10, 0, count, 0x08, 0x66 + count % 2]) for count in range(6)
]
REPORTS = [report + bytes([sum(report) & 0xFF]) for report in REPORTS]


class AnalysisTests(unittest.TestCase):
    """Statistics that reveal the structure of a protocol."""

    def packets(self, payloads=REPORTS, gap=0.5):
        """Return packets with these payloads at regular times."""
        return [
            Packet(payload, MOMENT + gap * index, "rx", {}, index + 1)
            for index, payload in enumerate(payloads)
        ]

    def test_summary(self):
        """Counts, lengths, and times are listed."""
        packets = self.packets([*REPORTS, b"\1", b"\1"])
        packets[-1].direction = "tx"
        rows = dict(statistics_rows(packets))
        self.assertEqual(rows["Packets"], "7 rx, 1 tx")
        self.assertEqual(rows["Duration"], "3.5 s")
        self.assertEqual(rows["Lengths"], "8 (6x), 1 (2x)")
        self.assertEqual(rows["Different payloads"], "7")
        self.assertEqual(
            interval_text(packets), "shortest 500 ms, median 500 ms, longest 500 ms"
        )
        self.assertEqual(interval_text(packets[:1]), "-")

    def test_many_lengths(self):
        """Rare lengths are only counted."""
        rows = dict(statistics_rows(self.packets([bytes(n) for n in range(9)])))
        self.assertTrue(rows["Lengths"].endswith(", and 3 others"))

    def test_byte_columns(self):
        """Constant, counting, and changing bytes are told apart."""
        for values, expected in (
            ((7, 7, 7), "constant"),
            ((254, 255, 0, 1), "counts up"),
            ((1, 2, 1, 2), "one of 01 02"),
            ((1, 9, 3, 200, 77), "5 values"),
        ):
            with self.subTest(values=values):
                self.assertEqual(ByteColumn(0, values).text, expected)

    def test_structure(self):
        """The table shows which bytes belong together."""
        self.assertEqual(
            structure_table(REPORTS).splitlines()[:5],
            [
                "Bytes of the 6 packets with 8 bytes",
                "      0-3  constant  21071000",
                "        4  counts up",
                "        5  constant  08",
                "        6  one of 66 67",
            ],
        )
        self.assertEqual(structure_table([b"\1", b"\2"]), "")
        self.assertEqual(structure_table([b"\1"] * 5), "")
        long = structure_table([bytes([n]) * 60 for n in (1, 5, 3)])
        self.assertTrue(long.endswith("and more"))

    def test_frequent_payloads(self):
        """The table has the most frequent payload first and stays short."""
        lines = payload_table([b"\1", b"\2", b"\2"]).splitlines()
        self.assertEqual(lines[1], "      2x  02  |.|")
        many = payload_table([bytes([n]) for n in range(15)])
        self.assertTrue(many.endswith("  and 5 others"))
        self.assertIn("and 8 more bytes", payload_table([bytes(40)]))

    def test_checksums(self):
        """A checksum must explain every payload."""
        names = [checksum_text(match) for match in common_checksums(REPORTS)]
        self.assertIn("sum of bytes", names[0])
        self.assertEqual(common_checksums(REPORTS[:1] * 5), [])
        self.assertEqual(common_checksums([*REPORTS, b"\1\2\3\4\5"]), [])


class CaptureFileTests(unittest.TestCase):
    """Formats of exported captures."""

    def test_format_from_the_name(self):
        """The suffix decides unless the user does."""
        for name, expected in (
            ("a.json", "json"),
            ("a.CSV", "csv"),
            ("a.txt", "hex"),
            ("a.hex", "hex"),
        ):
            self.assertEqual(choose_format(Path(name), None), expected)
        self.assertEqual(choose_format(Path("a.txt"), ExportFormat("csv")), "csv")
        with self.assertRaisesRegex(CommandError, "use --format"):
            choose_format(Path("a.bin"), None)

    def test_hex_lines(self):
        """Lines of hex may have comments and separators."""
        metadata, packets = import_text("# notes\n\nde ad\n0xbeef # two\n00:11\n", 5)
        self.assertEqual(metadata, {})
        self.assertEqual(
            [packet.payload.hex() for packet in packets], ["dead", "beef", "0011"]
        )
        self.assertEqual({packet.timestamp for packet in packets}, {5})
        with self.assertRaisesRegex(CommandError, "Line 2 is not hex"):
            import_text("00\nxyz\n", 0)

    def test_broken_documents(self):
        """A wrong file is refused with a reason, whatever is wrong with it."""
        packet = {"time": "2026-01-01T00:00:00+00:00", "direction": "rx", "data": "00"}
        good = {"format": "ctrfcat-capture", "version": 1, "packets": [packet]}
        self.assertEqual(len(import_text(json.dumps(good), 0)[1]), 1)
        for change in (
            {"format": "other"},
            {"version": 2},
            {"packets": None},
            {"packets": [{}]},
            {"packets": [{**packet, "direction": "up"}]},
            {"packets": [{**packet, "data": "0"}]},
            {"packets": [{**packet, "data": 5}]},
            {"packets": [{**packet, "time": "yesterday"}]},
            {"packets": [{**packet, "metadata": {"freq": "x"}}]},
            {"packets": [{**packet, "metadata": {"unknown": 1}}]},
            {"packets": [{**packet, "metadata": 5}]},
            {"radio": {"registers": "00", "mhz": 24}},
            {"radio": "none"},
            {"started": "yesterday"},
            {"started": None},
        ):
            with self.subTest(change=change), self.assertRaises(CommandError):
                import_text(json.dumps({**good, **change}), 0)
        with self.assertRaises(CommandError):
            import_text("{broken", 0)

    def test_radio_settings_in_metadata(self):
        """Settings that cannot be used count as missing."""
        good = {"registers": "00" * 62, "mhz": 24}
        self.assertEqual(read_radio(good).mhz, 24)
        for value in (
            None,
            5,
            {},
            {**good, "registers": "00" * 10},
            {**good, "registers": "xx"},
            {**good, "mhz": 0},
            {**good, "mhz": "many"},
            {**good, "blocksize": -1},
        ):
            with self.subTest(value=value):
                self.assertIsNone(read_radio(value))


class NameTests(unittest.TestCase):
    """Names and packet numbers in commands."""

    def test_names(self):
        """Names are single words that also work as file names."""
        for text in ("garage-door", "a", "2026.03_walk"):
            self.assertEqual(NewCaptureName(text), text)
        for text in ("", "a b", ".hidden", "a/b", "-a", "x" * 65, "caf\u00e9"):
            with self.subTest(text=text), self.assertRaises(CommandValidationError):
                NewCaptureName(text)

    def test_packet_numbers(self):
        """Numbers and ranges select packets."""
        numbers = PacketNumbers("3, 5-7,20-")
        chosen = [number for number in range(1, 25) if number in numbers]
        self.assertEqual(chosen, [3, 5, 6, 7, 20, 21, 22, 23, 24])
        for text in ("", "0", "7-5", "a", "1--2", "-3", "1,,2"):
            with self.subTest(text=text), self.assertRaises(CommandValidationError):
                PacketNumbers(text)


class CaptureCommandTests(AppTestCase):
    """The capture command group with recorded packets."""

    async def record(self, name="walk", payloads=REPORTS) -> None:
        """Capture payloads under a name."""
        await self.run_command(f"radio capture {name} --count {len(payloads)}")
        for payload in payloads:
            self.handle.inject(payload)
        await self.idle()

    async def test_nothing_recorded_yet(self):
        """An empty project explains how to change that."""
        self.assertIn("no captures yet", await self.run_command("capture list"))
        await self.assert_refused("capture show x", "no captures yet")
        await self.start()
        await self.record()
        await self.assert_refused("capture show x", "There is no capture x; capture")

    async def test_list_and_show(self):
        """Recorded packets are listed, and shown in every view."""
        await self.start("radio set freq 433.92M")
        await self.record()
        self.assertRegex(
            await self.run_command("capture list"),
            r"walk +6 +48 +\d{4}-\d\d-\d\d \d\d:\d\d:\d\d  433\.920 MHz 2FSK 38\.361",
        )
        text = await self.run_command("capture show walk")
        self.assertRegex(text, r"^Capture walk: 6 packets, 433\.920 MHz 2FSK .* UTC\n")
        self.assertEqual(len(text.splitlines()), 8)
        text = await self.run_command("capture show walk --packets 2,5- --view bits")
        self.assertEqual(
            [line.split()[0] for line in text.splitlines()[2:]], ["2", "5", "6"]
        )
        self.assertIn("00100001 00000111", text)
        self.assertIn("+", await self.run_command("capture show walk --view pulses"))
        await self.assert_refused("capture show walk --packets 7", "no such packets")
        await self.assert_refused("capture show walk --direction tx", "no such packets")

    async def test_unique_and_long_captures(self):
        """Repetitions can be hidden, and long captures are shown in parts."""
        await self.start()
        await self.record("same", [b"\1", b"\2", b"\1"])
        text = await self.run_command("capture show same --unique")
        self.assertEqual(
            [line.split()[0] for line in text.splitlines()[2:]], ["1", "2"]
        )
        await self.record("long", [bytes([n]) for n in range(205)])
        text = await self.run_command("capture show long")
        self.assertTrue(text.endswith("5 more packets; continue with --packets 201-"))

    async def test_suggested_names(self):
        """Captures are suggested with their contents, the newest first."""
        await self.start()
        await self.record("first")
        await self.record("second", [b"\1"])
        found = await self.complete("capture show ")
        self.assertEqual(list(found), ["second", "first"])
        self.assertRegex(
            found["first"], r"^6 packets, 902\.000 MHz 2FSK 38\.361 kBd, .* UTC$"
        )

    async def test_stats(self):
        """Statistics combine counts, changing bytes, and the checksum."""
        await self.start()
        await self.record()
        text = await self.run_command("capture stats walk")
        for expected in (
            "Capture             walk",
            "Packets             6 rx",
            "Most frequent payloads",
            "Bytes of the 6 packets with 8 bytes",
            "counts up",
            "Possible checksum, the same for every payload\n  sum of bytes",
        ):
            self.assertIn(expected, text)

    async def test_repeated_frames(self):
        """Packets of an OOK remote are compared by their frames."""
        signal = Gate().frame * 3
        # The receiver starts anywhere in a frame.
        payloads = [from_bits(signal[start : start + 320]) for start in (0, 5, 38)]
        await self.start("modem set modulation ASK_OOK")
        await self.record("remote", payloads)
        text = await self.run_command("capture stats remote")
        self.assertIn(
            "\n\nRepeated frames, with pauses of 31 or more zeros between them\n",
            text,
        )
        self.assertRegex(
            text,
            rf"\n +\d+x  97 bits: 8e8e[0-9a-f]+\n +pulse widths: {0x5C9A31:024b}0",
        )
        self.assertNotIn("Bytes of the", text)
        # The same bytes received with another modulation have no pauses.
        await self.run_command("modem set modulation 2FSK")
        await self.record("other", payloads)
        text = await self.run_command("capture stats other")
        self.assertNotIn("Repeated frames", text)
        self.assertIn("Bytes of the 3 packets", text)

    async def test_export_and_import(self):
        """JSON brings everything back, also into another project."""
        await self.start("radio set freq 433.92M")
        await self.record()
        path = Path(self.directory) / "walk.json"
        text = await self.run_command(f"capture export walk {typed(path)}")
        self.assertEqual(text, f"Exported 6 packets of walk to {path} as json")
        document = json.loads(path.read_text())
        self.assertEqual(document["summary"], "433.920 MHz 2FSK 38.361 kBd")
        await self.assert_refused(f"capture export walk {typed(path)}", "--replace")
        await self.run_command(f"capture export walk {typed(path)} --replace")
        await self.assert_refused(
            f"capture import {typed(path)}", "exists; choose another"
        )
        # The first packet may come long after the start.
        started = datetime.fromisoformat(document["started"]) - timedelta(minutes=5)
        path.write_text(json.dumps({**document, "started": started.isoformat()}))
        before = await self.run_command("capture show walk")
        await self.run_command("project create other")
        self.assertEqual(
            await self.run_command(f"capture import {typed(path)}"),
            "Imported 6 packets as walk",
        )
        head, _, rows = (await self.run_command("capture show walk")).partition("\n")
        self.assertEqual(rows, before.partition("\n")[2])
        self.assertIn(f"{started:%Y-%m-%d %H:%M:%S} UTC", head)
        self.assertEqual(
            await self.run_command(f"capture import {typed(path)} --name again"),
            "Imported 6 packets as again",
        )

    async def test_importing_a_file_with_an_unusable_name(self):
        """The message says how to choose another one."""
        path = Path(self.directory) / "my capture.txt"
        path.write_text("0102\n")
        await self.assert_refused(
            f"capture import {typed(path)}", "Use --name to choose"
        )
        text = await self.run_command(f"capture import {typed(path)} --name mine")
        self.assertEqual(text, "Imported 1 packet as mine")

    async def test_importing_what_a_windows_editor_saved(self):
        """A byte order mark and Windows line ends are not part of the packets."""
        path = Path(self.directory) / "edited.txt"
        path.write_bytes(b"\xef\xbb\xbf0102\r\n0304\r\n")
        text = await self.run_command(f"capture import {typed(path)}")
        self.assertEqual(text, "Imported 2 packets as edited")
        self.assertIn("0102", await self.run_command("capture show edited"))

    async def test_export_for_other_tools(self):
        """CSV has one row per packet, and hex one line."""
        await self.start("radio set freq 433.92M")
        await self.record()
        path = Path(self.directory) / "walk.csv"
        await self.run_command(f"capture export walk {typed(path)} --packets 2-3")
        rows = list(csv.DictReader(path.read_text().splitlines()))
        self.assertEqual([row["number"] for row in rows], ["2", "3"])
        self.assertEqual(rows[0]["data"], REPORTS[1].hex())
        self.assertEqual(rows[0]["freq"], "433920044")
        self.assertEqual(rows[0]["modulation"], "2FSK")
        self.assertTrue(rows[0]["time"].endswith("+00:00"))
        path = Path(self.directory) / "walk.txt"
        await self.run_command(f"capture export walk {typed(path)}")
        self.assertEqual(
            path.read_text().split(), [payload.hex() for payload in REPORTS]
        )
        await self.run_command(f"capture import {typed(path)} --name plain")
        path = Path(self.directory) / "missing" / "walk.txt"
        await self.assert_refused(f"capture export walk {typed(path)}", "Cannot write")
        await self.assert_refused(f"capture import {typed(path)}", "Cannot read")
        path = Path(self.directory) / "empty.txt"
        path.write_text("# nothing\n")
        await self.assert_refused(
            f"capture import {typed(path)}", "contains no packets"
        )

    async def test_rename_and_delete(self):
        """Captures can be renamed, and deleted after a question."""
        await self.start()
        await self.record("first")
        await self.record("second")
        await self.assert_refused("capture rename first second", "exists already")
        self.assertEqual(
            await self.run_command("capture rename first door"),
            "Capture first is now door",
        )
        await self.assert_refused(
            "capture delete door", "Delete door with 6 packets. Use --confirm"
        )
        await self.run_command("capture delete door --confirm")
        self.assertNotIn("door", await self.run_command("capture list"))
        count = await self.app.backend.connection.execute(
            "SELECT COUNT(*) FROM records"
        )
        self.assertEqual((await count.fetchone())[0], 6)

    async def test_a_running_capture_is_protected(self):
        """It can be looked at, but not renamed or deleted."""
        await self.start("radio capture live")
        self.handle.inject(b"\1\2")
        await self.until("0102")
        self.assertIn("0102", await self.run_command("capture show live"))
        for text in ("capture rename live x", "capture delete live --confirm"):
            with self.subTest(command=text):
                await self.assert_refused(text, "still recording; use radio stop")

    async def test_replay(self):
        """Packets are sent again with their timing, some of them, or often."""
        await self.start("modem set drate 100k", "packet set flen 8")
        await self.record("walk", REPORTS[:3])
        await self.run_command("capture replay walk --packets 1,3 --gap 10 --repeat 1")
        await self.idle()
        self.assertIn("Transmitting 2 packets of walk in 10 ms, 2 times.", self.shown)
        sent = [signal.bits[-64:] for signal in self.handle.sent]
        self.assertEqual(
            sent, [f"{int(REPORTS[n].hex(), 16):064b}" for n in (0, 2, 0, 2)]
        )
        text = await self.run_command("capture show traffic-1")
        self.assertEqual(len(text.splitlines()), 6)
        await self.assert_refused(
            "capture replay walk --repeat 65535", "again and again.*--confirm"
        )

    async def test_replay_with_the_captures_settings(self):
        """--tune loads everything but the output power."""
        await self.start("radio set freq 433.92M", "modem set drate 100k")
        await self.record("walk", REPORTS[:1])
        await self.run_all("radio set freq 868.3M", "radio set power 0x50")
        await self.run_command("capture replay walk")
        await self.idle()
        self.assertRegex(self.shown, r"Note: walk was received on 433\.920 MHz")
        self.assertEqual(round(self.handle.sent[-1].freq / 1e6), 868)
        await self.run_command("capture replay walk --tune")
        await self.idle()
        self.assertEqual(round(self.handle.sent[-1].freq / 1e6), 434)
        self.assertIn("0x50", await self.run_command("radio get power"))
        await self.run_command("radio set freq 868.3M")
        await self.run_command("radio testtx --interval 5 --confirm")
        for options in ("--tune", "--repeat 65535"):
            with self.subTest(options=options):
                await self.assert_refused(
                    f"capture replay walk {options}", "Transmit is running"
                )
        self.assertIn("868.300", await self.run_command("radio get freq"))

    async def test_replay_checks_before_it_sends(self):
        """Packets that do not fit the settings are refused at once."""
        await self.start("packet set flen 300")
        await self.record("large", [bytes(300)])
        await self.run_command("packet set vlen")
        await self.assert_refused("capture replay large", "at most 255 bytes")
        path = Path(self.directory) / "bare.txt"
        path.write_text("0102\n")
        await self.run_command(f"capture import {typed(path)}")
        await self.assert_refused("capture replay bare --tune", "has no radio settings")
        await self.run_command("capture replay bare")
        await self.idle()
        self.assertEqual(len(self.handle.sent), 1)


class RecorderTests(AppTestCase):
    """What is written, when, and what happens if that fails."""

    async def test_single_packets_collect_in_a_traffic_capture(self):
        """Commands without a job share one capture until the dongle stops."""
        await self.start("radio xmit 0102", "radio xmit 0304")
        self.handle.inject(b"\5")
        await self.run_command("radio recv")
        await self.run_all("dongle stop", "dongle start sim", "radio xmit 0607")
        text = await self.run_command("capture list")
        self.assertRegex(text, r"traffic-1 +3 ")
        self.assertRegex(text, r"traffic-2 +1 ")
        text = await self.run_command("capture show traffic-1")
        self.assertEqual(
            [
                line.split()[2 if "1 " in line[:5] else 3]
                for line in text.splitlines()[2:]
            ],
            ["tx", "tx", "rx"],
        )

    async def test_packets_are_written_soon(self):
        """They reach the disk while listening goes on, so a crash loses little."""
        await self.start("radio listen")
        self.handle.inject(b"\1\2")
        (path,) = Path(self.directory).glob("**/databases/*.sqlite3")
        query = "SELECT direction, payload FROM records"
        with closing(sqlite3.connect(path)) as database:
            await eventually(lambda: database.execute(query).fetchall())
            self.assertEqual(database.execute(query).fetchall(), [("rx", b"\1\2")])
        self.assertTrue(self.app.jobs.running)

    async def test_failed_writes_do_not_stop_the_radio(self):
        """The user is told, and listening goes on."""
        await self.start("radio listen")
        with patch.object(
            self.app.recorder,
            "_write",
            side_effect=sqlite3.OperationalError("disk full"),
        ):
            self.handle.inject(b"\1")
            await self.until("Recording failed, 1 packet not saved: disk full")
        self.handle.inject(b"\2")
        await self.until("  02  ")
        self.assertTrue(self.app.jobs.running)

    async def test_packets_that_need_a_capture_at_the_same_time(self):
        """They end up in one, and none of them is lost."""
        await self.start()
        recorder, radio = self.app.recorder, self.app.connection.dongle.settings
        packets = [Packet(bytes([number]), MOMENT + number) for number in range(5)]
        await asyncio.gather(*(recorder.add(packet, radio) for packet in packets))
        self.assertEqual([packet.number for packet in packets], [1, 2, 3, 4, 5])
        await recorder.close()
        (capture,) = await recorder.captures()
        self.assertEqual((capture.name, capture.packets), ("traffic-1", 5))

    async def test_packets_that_arrive_while_a_capture_ends(self):
        """They are written as well."""
        await self.start()
        recorder, radio = self.app.recorder, self.app.connection.dongle.settings
        recorder.job = session = await recorder.begin("listen", None, radio)
        await recorder.add(Packet(b"\1", MOMENT), radio)
        write = recorder._write

        async def interrupted(identifier, packets):
            """Receive another packet while the first one is being written."""
            await write(identifier, packets)
            if session.count == 1:
                await recorder.add(Packet(b"\2", MOMENT + 1), radio)

        with patch.object(recorder, "_write", interrupted):
            await recorder.end(session)
        (capture,) = await recorder.captures()
        self.assertEqual((capture.packets, recorder.job), (2, None))

    async def test_a_project_that_cannot_be_written(self):
        """No job starts without a recording, but single packets still work."""
        await self.start()
        full = sqlite3.OperationalError("disk full")
        with patch.object(self.app.backend.records, "start_session", side_effect=full):
            await self.assert_refused("radio listen", "Cannot record.*: disk full")
            self.assertEqual(self.app.jobs.running, [])
            self.assertIn("TX", await self.run_command("radio xmit 01"))
            self.assertIn("Cannot record in this project: disk full", self.shown)
        self.assertIn("TX", await self.run_command("radio xmit 02"))
        self.assertIn("traffic-1", await self.run_command("capture list"))

    async def test_project_changes(self):
        """Another project cannot take over a running recording."""
        await self.start("radio listen")
        self.handle.inject(b"\1")
        await self.until("  01  ")
        for text in ("project create other", "project load default"):
            with self.subTest(command=text):
                await self.assert_refused(text, "Listen is running; use radio stop")
        await self.run_command("radio stop")
        await self.run_all("radio xmit 02", "project create other", "radio xmit 03")
        self.assertIn("traffic-1", await self.run_command("capture list"))
        self.assertNotIn("listen-1", await self.run_command("capture list"))
        await self.run_command("project load default")
        text = await self.run_command("capture list")
        self.assertIn("listen-1", text)
        self.assertIn("traffic-1", text)

    async def test_project_copies_contain_everything(self):
        """saveas and export include packets that are not written yet."""
        await self.start("radio xmit 0102", "project saveas copy")
        self.assertIn("0102", await self.run_command("capture show traffic-1"))
        path = Path(self.directory) / "backup.db"
        await self.run_command("radio xmit 0304")
        await self.run_command(f"project export {typed(path)}")
        with closing(sqlite3.connect(path)) as database:
            count = database.execute("SELECT COUNT(*) FROM records").fetchone()[0]
        self.assertEqual(count, 2)

    async def test_reset_removes_captures(self):
        """ctui's reset covers captures as well."""
        await self.start("radio xmit 0102")
        await self.run_command("project reset records confirm")
        self.assertIn("no captures", await self.run_command("capture list"))
        await self.run_command("radio xmit 0304")
        self.assertIn("traffic-1", await self.run_command("capture list"))

    async def test_records_of_other_tools_are_left_alone(self):
        """A session with another protocol is not a capture."""
        records = self.app.backend.records
        identifier = await records.start_session("modbus", {"name": "plc"})
        await records.end_session(identifier)
        self.assertIn("no captures", await self.run_command("capture list"))

    async def test_captures_without_a_name(self):
        """Sessions of other origin are still accessible."""
        records = self.app.backend.records
        identifier = await records.start_session("rf", None)
        await records.end_session(identifier)
        self.assertIn(f"session-{identifier}", await self.run_command("capture list"))


if __name__ == "__main__":
    unittest.main()
