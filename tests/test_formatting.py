"""Packet tables, encoders, notes, and the output pane."""

import asyncio
import io
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from prompt_toolkit.document import Document
from prompt_toolkit.widgets import TextArea

from ctrfcat import output
from ctrfcat.formatting import (
    CARRIER,
    LEVEL_AFTER,
    Packet,
    PacketTable,
    aligned,
    bullets,
    clock,
    date_and_time,
    decoded,
    encoded,
    packet_line,
    plural,
)
from ctrfcat.options import Encoding, View

MOMENT = datetime(2026, 3, 4, 5, 6, 7, 89_000, timezone.utc).timestamp()


class TextTests(unittest.TestCase):
    """Small helpers that every result uses."""

    def test_times_are_utc(self):
        """Times never depend on the computer's time zone."""
        self.assertEqual(clock(MOMENT), "05:06:07.089")
        moment = datetime.fromisoformat("2026-03-04T06:06:07+01:00")
        self.assertEqual(date_and_time(moment), "2026-03-04 05:06:07")

    def test_plural(self):
        """Only one is singular."""
        self.assertEqual(
            [plural(count, "byte") for count in (0, 1, 2)],
            ["0 bytes", "1 byte", "2 bytes"],
        )

    def test_aligned(self):
        """Values share a column, and empty ones leave no spaces behind."""
        self.assertEqual(aligned([("a", "1"), ("long", "")], "  "), "  a     1\n  long")
        self.assertEqual(aligned([("a", "1\n2"), ("bc", "3")]), "a   1\n    2\nbc  3")
        self.assertEqual(aligned([]), "")

    def test_notes_fit_the_window(self):
        """Notes wrap at the window, but never become long lines."""
        note = "word " * 40
        for columns, limit in ((60, 59), (300, 88)):
            with self.subTest(columns=columns):
                lines = bullets([note], columns).splitlines()
                self.assertTrue(lines[0].startswith("Note: word"))
                self.assertTrue(all(line.startswith("      ") for line in lines[1:]))
                self.assertLessEqual(max(map(len, lines)), limit)
                self.assertGreater(max(map(len, lines)), limit - 10)


class EncoderTests(unittest.TestCase):
    """The encoder that this computer adds and removes."""

    def test_every_encoder_reverses_itself(self):
        """What is sent with an encoder is read back with the same one."""
        data = bytes.fromhex("0001fe5a")
        for option in Encoding.options:
            encoding = Encoding(option.name)
            with self.subTest(encoding=option.name):
                try:
                    sent = encoded(encoding, data)
                except ValueError:
                    self.assertEqual(option.name, "pwm")
                    continue
                self.assertEqual(decoded(encoding, sent), (data, ""))

    def test_invalid_symbols_are_counted(self):
        """A payload that is no valid Manchester code says so."""
        data, note = decoded(Encoding("manchester"), bytes.fromhex("aaaaffaa"))
        self.assertEqual(len(data), 2)
        self.assertEqual(note, "  [4 invalid symbols]")


class PacketTableTests(unittest.TestCase):
    """Rows that stay readable at every width."""

    def rows(self, packets, *args, drate=4800, **kwargs):
        """Return the lines of a table with these packets."""
        table = PacketTable(*args, **kwargs)
        rows = [table.row(packet, drate) for packet in packets]
        return [table.header, *"\n".join(rows).splitlines()]

    def test_brief_rows(self):
        """A long payload takes one line, and says that it goes on."""
        packets = [Packet(bytes(length), MOMENT, "rx", {}, 1) for length in (250, 8)]
        for columns in (80, 100, 160):
            with self.subTest(columns=columns):
                table = {"columns": columns, "extras": (CARRIER,), "brief": True}
                _, long, short = self.rows(packets, **table)
                self.assertRegex(long, r"  250 .*  (00){8,32}  \|\.{8,32}\| \u2026$")
                self.assertLess(len(long), columns)
                self.assertTrue(short.endswith("|........|"))

    def test_columns_line_up(self):
        """Every row puts its values below their titles."""
        packets = [
            Packet(b"\x01HI", MOMENT, "rx", {}, 1),
            Packet(b"\xff", MOMENT + 0.25, "tx", {}, 2),
            Packet(b"", MOMENT + 2000, "rx", {}, 1234),
        ]
        header, first, second, third = self.rows(packets)
        self.assertEqual(header, "   #  Time (UTC)       +ms  Dir  Len  Data")
        self.assertEqual(first, "   1  05:06:07.089          rx     3  014849  |.HI|")
        self.assertEqual(second, "   2  05:06:07.339     250  tx     1  ff  |.|")
        self.assertTrue(third.startswith("1234  05:39:27.089  33:19 min  rx"), third)

    def test_long_payloads_continue_below(self):
        """No line is wider than the window, whatever its width."""
        packet = Packet(bytes(range(100)), MOMENT, "rx", {}, 1)
        for columns in (60, 80, 100, 120, 160, 200):
            for view in ("hex", "bits", "pulses"):
                with self.subTest(columns=columns, view=view):
                    header, *lines = self.rows([packet], View(view), columns=columns)
                    indent = len(header) - len("Data")
                    self.assertLess(max(map(len, lines)), max(columns, 74))
                    self.assertGreater(len(lines), 1)
                    self.assertFalse(
                        "".join(line[:indent] for line in lines[1:]).strip()
                    )

    def test_hex_lines_hold_all_data(self):
        """Joining the lines gives the payload back."""
        data = bytes(range(100))
        header, *lines = self.rows([Packet(data, MOMENT)], columns=100)
        start = len(header) - len("Data")
        text = "".join(line[start:].split("  |")[0] for line in lines)
        self.assertEqual(bytes.fromhex(text), data)

    def test_views(self):
        """Bits and pulses show the same data in other ways."""
        packet = Packet(b"\xf0\x01", MOMENT)
        self.assertTrue(
            self.rows([packet], View("bits"))[1].endswith("  11110000 00000001")
        )
        self.assertTrue(
            self.rows([packet], View("pulses"), drate=1000)[1].endswith(
                "  +4000 -11000 +1000"
            )
        )

    def test_extra_columns(self):
        """Measured values get a column, which is empty without a value."""
        packets = [
            Packet(b"\1", MOMENT, "rx", {"freq": 433.92e6, "rssi_after": -50.5}, 1),
            Packet(b"\2", MOMENT, "tx", {}, 2),
        ]
        header, first, second = self.rows(packets, extras=(CARRIER, LEVEL_AFTER))
        self.assertTrue(header.endswith("     MHz  dBm after  Data"))
        self.assertIn("433.920      -50.5  01", first)
        self.assertEqual(first.index("  01  |"), second.index("  02  |"))

    def test_encoder_applies_to_the_view(self):
        """The table shows decoded data and its length."""
        row = self.rows([Packet(b"\xaa\x55", MOMENT)], None, Encoding("manchester"))[1]
        self.assertTrue(row.endswith("    1  f0  |.|"), row)

    def test_single_packets(self):
        """A packet outside of a table has everything on one line if it fits."""
        packet = Packet(b"HALLO", MOMENT, "tx")
        self.assertEqual(
            packet_line(packet, Encoding("none"), 0.0184),
            "TX 05:06:07.089  5 bytes in 18.4 ms  48414c4c4f  |HALLO|",
        )
        long = packet_line(Packet(bytes(40), MOMENT), Encoding("none"))
        self.assertEqual(len(long.splitlines()), 3)
        self.assertTrue(long.startswith("RX 05:06:07.089  40 bytes\n  0000"))


class OutputPaneTests(unittest.IsolatedAsyncioTestCase):
    """Background output with a stream, a window, or neither."""

    def windowed(self, text=""):
        """Return a pane whose window contains text."""
        field = TextArea(text=text, read_only=True)

        def set_output(content):
            """Replace the text and scroll to its end, like ctui."""
            document = Document(content, len(content))
            field.buffer.set_document(document, bypass_readonly=True)

        layout = SimpleNamespace(output_field=field, set_output=set_output)
        app = SimpleNamespace(output_text=text, layout=layout, app=None)
        return output.OutputPane(app), app, field

    async def test_without_an_interface(self):
        """Text collects in output_text after a short delay."""
        app = SimpleNamespace(output_text="old\n")
        pane = output.OutputPane(app)
        pane.append("one")
        pane.append("two")
        self.assertEqual(app.output_text, "old\n")
        await asyncio.sleep(output.FLUSH_DELAY * 2)
        self.assertEqual(app.output_text, "old\none\ntwo")
        self.assertEqual((pane.columns, pane.rows), (160, 30))

    async def test_a_stream_gets_text_at_once(self):
        """The command line prints immediately, and charts do not appear there."""
        app = SimpleNamespace(output_text="")
        pane = output.OutputPane(app)
        target = io.StringIO()
        pane.start_stream(target)
        pane.append("packet")
        pane.draw("chart")
        self.assertEqual(target.getvalue(), "packet\n")
        self.assertEqual(app.output_text, "")
        self.assertEqual(pane.columns, 160)

    async def test_the_window_follows_new_text(self):
        """New text scrolls into view while the end is visible."""
        pane, app, field = self.windowed("a\nb")
        field.buffer.cursor_position = 3
        pane.append("c")
        pane.flush()
        self.assertEqual(field.text, "a\nb\nc")
        self.assertEqual(app.output_text, "a\nb\nc")
        self.assertEqual(field.document.cursor_position, 5)

    async def test_reading_back_is_not_disturbed(self):
        """The window stays where the user scrolled, also when old lines go."""
        pane, _, field = self.windowed("\n".join(f"line {n}" for n in range(20)))
        field.buffer.cursor_position = field.text.index("line 7")
        pane.append("new")
        pane.flush()
        self.assertEqual(field.document.current_line, "line 7")
        lines = [f"line {number}" for number in range(output.MAX_LINES)]
        pane, _, field = self.windowed("\n".join(lines))
        field.buffer.cursor_position = field.text.index("line 2000")
        pane.append("new\nand more")
        pane.flush()
        self.assertEqual(field.document.current_line, "line 2000")
        self.assertEqual(field.document.line_count, output.KEEP_LINES)
        self.assertTrue(field.text.endswith("and more"))

    async def test_charts_cover_the_text_for_a_while(self):
        """A chart gives the text back, with everything added meanwhile."""
        pane, app, field = self.windowed("before")
        pane.draw("chart 1")
        self.assertEqual(field.text, "chart 1")
        pane.append("a packet")
        pane.flush()
        self.assertEqual(field.text, "chart 1")
        app.layout.set_output("chart 1\nresult of a command")
        pane.draw("chart 2")
        self.assertEqual(field.text, "chart 2")
        pane.restore()
        self.assertEqual(field.text, "before\na packet\nresult of a command")
        self.assertEqual(app.output_text, field.text)
        pane.restore()
        self.assertEqual(field.text, app.output_text)


if __name__ == "__main__":
    unittest.main()
