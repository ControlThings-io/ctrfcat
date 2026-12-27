"""Offline analysis, checked against published values and known encodings."""

import random
import unittest

from ctrfcat import bits


class EncodingTests(unittest.TestCase):
    """Whitening and line codes."""

    def test_pn9_matches_the_datasheet(self):
        """TI documents the first bytes of the CC11xx whitening sequence."""
        self.assertEqual(bits.whiten(bytes(8)).hex(), "ffe11d9aed853324")

    def test_whitening_is_its_own_inverse(self):
        """Applying it twice returns the original for every algorithm."""
        data = bytes(range(64))
        for option in bits.Whitening.options:
            with self.subTest(algorithm=option.name):
                choice = bits.Whitening(option.name)
                once = bits.whiten(data, choice, choice.seed)
                self.assertNotEqual(once, data)
                self.assertEqual(bits.whiten(once, choice, choice.seed), data)

    def test_line_codes_round_trip(self):
        """Decoding returns the data, without violations, for each scheme."""
        for option in bits.LineCode.options:
            with self.subTest(scheme=option.name):
                symbols = bits.encode(b"\xa5\x3c", option.name)
                decoded = bits.decode(symbols, option.name)
                self.assertIn(bits.to_bits(b"\xa5\x3c"), decoded.bits)
                self.assertEqual(decoded.errors, 0)

    def test_manchester_polarity(self):
        """The two Manchester conventions are each other's inverse."""
        self.assertEqual(bits.encode(b"\xff", "manchester"), b"\xaa\xaa")
        self.assertEqual(bits.encode(b"\xff", "manchester-ieee"), b"\x55\x55")

    def test_bit_operations(self):
        """Inversion, reversal, shifting, and XOR act on bits."""
        self.assertEqual(bits.invert(b"\x0f"), b"\xf0")
        self.assertEqual(bits.reverse_bytes(b"\x01\x80"), b"\x80\x01")
        self.assertEqual(bits.reverse_all(b"\x01\x02"), b"\x40\x80")
        self.assertEqual(bits.shift_left(b"\x01\x80", 1), b"\x03\x00")
        self.assertEqual(bits.xor(b"\x01\x02\x03", b"\x01"), b"\x00\x03\x02")

    def test_pulse_width_code(self):
        """Long and short pulses decode to ones and zeros, as remotes send them."""
        self.assertEqual(bits.encode(b"\xf0", "pwm"), bytes.fromhex("db6924"))
        with self.assertRaisesRegex(ValueError, "both short and long"):
            bits.decode(b"\xaa", "pwm")
        code = f"{0xA53C:016b}"
        symbols = "".join("1110" if bit == "1" else "1000" for bit in code)
        decoded = bits.decode(bits.from_bits(symbols), "pwm")
        self.assertTrue(decoded.bits.startswith(code[:-1]), decoded)

    def test_balance(self):
        """Idle runs score near zero and even data scores one."""
        self.assertLess(bits.balance(bytes(32)), 0.01)
        self.assertEqual(bits.balance(b"\xaa" * 8), 1)


class SearchTests(unittest.TestCase):
    """Searches that turn raw captures into settings."""

    def test_sync_word_after_a_preamble(self):
        """The word after 1010 is found at any bit position."""
        for word in (0xD391, 0x2DD4):
            for shift in range(8):
                stream = "0" * shift + "10" * 16 + f"{word:016b}" + "0110" * 8
                with self.subTest(word=hex(word), shift=shift):
                    found = bits.find_sync_words(bits.from_bits(stream))
                    self.assertIn(word, found)

    def test_doubled_sync_word(self):
        """A word sent twice is certain, so it is the only result."""
        stream = "10" * 16 + f"{0xD391:016b}" * 2 + "0110" * 8
        self.assertEqual(bits.find_doubled_sync_words(bits.from_bits(stream)), [0xD391])

    def test_noise_has_no_doubled_sync_word(self):
        """Random data rarely looks like a preamble with a doubled word."""
        noise = random.Random(7).randbytes(400)
        self.assertEqual(bits.find_doubled_sync_words(noise), [])

    def test_repeats_and_manchester(self):
        """Repeated frames and Manchester sections are located."""
        frame = random.Random(3).randbytes(12)
        self.assertTrue(bits.find_repeats(frame + bytes(3) + frame))
        coded = bits.encode(random.Random(4).randbytes(16), "manchester")
        self.assertTrue(bits.find_manchester(b"\x00\x00" + coded))

    def test_crc_catalogue(self):
        """Every algorithm gives its published result for 123456789."""
        published = {
            "CRC-16/CC11xx": 0xAEE7,
            "CRC-16/MODBUS": 0x4B37,
            "CRC-16/XMODEM": 0x31C3,
            "CRC-16/KERMIT": 0x2189,
            "CRC-16/ARC": 0xBB3D,
            "CRC-16/X-25": 0x906E,
        }
        results = {crc.name: crc.compute(b"123456789") for crc in bits.CRCS}
        for name, value in published.items():
            with self.subTest(crc=name):
                self.assertIn(name, results)
                self.assertEqual(results[name], value)

    def test_checksum_search(self):
        """A trailing CRC or sum is recognized, with skipped leading bytes."""
        body = bytes.fromhex("0721071000020873")
        crc = next(item for item in bits.CRCS if item.name == "CRC-16/CC11xx")
        found = bits.find_checksums(body + crc.compute(body).to_bytes(2, "big"))
        self.assertTrue(any("CC11xx" in item.name for item in found))
        total = bytes([sum(body) & 0xFF])
        self.assertTrue(bits.find_checksums(b"\x99" + body + total))

    def test_frames(self):
        """Frames are cut where the signal pauses, wherever a payload begins."""
        frame = "1110100010001110111010001"
        signal = (frame + "0" * 31) * 4
        for start in range(0, 40, 7):
            with self.subTest(start=start):
                data = bits.from_bits(signal[start:])
                gap = bits.find_gap([data])
                self.assertEqual(gap, 31)
                found = bits.split_frames(data, gap)
                self.assertEqual([item.bits for item in found[-3:]], [frame] * 3)
                self.assertEqual(found[-1].start, 3 * 56 - start)

    def test_frames_of_a_button_that_is_pressed_twice(self):
        """The long silence in between is not taken for the pause between frames."""
        frame = "1110100010001110111010001"
        pressed = (frame + "0" * 31) * 4
        data = bits.from_bits(pressed + "0" * 500 + pressed)
        self.assertEqual(bits.find_gap([data]), 31)
        found = bits.split_frames(data, 31)
        self.assertEqual([item.bits for item in found], [frame] * 8)

    def test_frames_between_noise(self):
        """Noise before and after the signal adds silences of every length."""
        frame = "1110100010001110111010001"
        noise = "1".join("0" * length for length in range(1, 60))
        data = bits.from_bits(noise + (frame + "0" * 31) * 10 + noise)
        frames = bits.split_frames(data, bits.find_gap([data]))
        self.assertGreaterEqual([item.bits for item in frames].count(frame), 9)

    def test_no_frames(self):
        """Without a pause that stands out, nothing is cut."""
        noise = random.Random(7).randbytes(400)
        for data in (noise, b"", bytes(20), b"\xff" * 20, b"\xaa" * 20, b"\x81"):
            with self.subTest(data=data[:4]):
                self.assertEqual(bits.find_gap([data]), 0)
        self.assertEqual(bits.split_frames(bytes(4), 8), [])
        (frame,) = bits.split_frames(b"\1\0\0\x80", 10**12)
        self.assertEqual((frame.start, len(frame.bits)), (7, 18))

    def test_uneven_pulses(self):
        """Durations that vary by a symbol do not hide the pauses."""
        signal = "111000000111110001100000011111000" * 3 + "0" * 40
        data = bits.from_bits(signal * 2 + "1")
        self.assertEqual(bits.find_gap([data]), 43)
        self.assertEqual(len(bits.split_frames(data, 43)), 3)

    def test_pulse_width_bits(self):
        """Only frames that spend the same time on every bit are decoded."""
        self.assertEqual(bits.pulse_width_bits("11101000" * 4 + "1"), "101010100")
        # The same with a symbol more or less per pulse, at three times the rate.
        self.assertEqual(
            bits.pulse_width_bits("11111111000011100000000" * 5 + "111"), "10101010100"
        )
        manchester = bits.to_bits(bits.encode(b"\xa5\x3c\x77", "manchester"))
        for frame in (manchester, "10" * 20, "1110" * 12, "11101000", "1", ""):
            with self.subTest(frame=frame):
                self.assertEqual(bits.pulse_width_bits(frame), "")

    def test_pulse_text(self):
        """Runs of equal bits become durations at the data rate."""
        text = bits.pulse_text(b"\xf0", 1000)
        self.assertIn("4000", text)


if __name__ == "__main__":
    unittest.main()
