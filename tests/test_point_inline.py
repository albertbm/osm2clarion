# SPDX-License-Identifier: GPL-3.0-or-later
"""POINT files whose data records carry their text: the layout comes from the file header."""
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import point_io  # noqa: E402


def header(magic, region):
    d = bytearray(0x1100)
    struct.pack_into('>H', d, 0x1010, magic)
    struct.pack_into('>HH', d, 0x1040, 1, region)
    return bytes(d)


class TestLayout(unittest.TestCase):
    def test_the_header_says_whether_records_carry_text(self):
        self.assertFalse(point_io.Layout.of(header(0x4c02, 0xffff)).inline)
        lay = point_io.Layout.of(header(point_io.INLINE, 0x0b))
        self.assertTrue(lay.inline)
        self.assertEqual(lay.region, 0x0b)

    def test_a_record_without_text_is_the_40_bytes_it_was(self):
        r = point_io.data_record((33, 2, 5), 3, 7, 6, 924)
        self.assertEqual(len(r), point_io.REC)
        self.assertEqual(r[36:], b'\0\0\0\0')

    def test_text_follows_as_a_length_and_padded_bytes(self):
        r = point_io.data_record((1, 11, 0, 76), 4, 7, 6, 924, text=b'ALOHA CAFE', flags=0x2000)
        self.assertEqual(struct.unpack_from('>H', r, 36)[0], 10)
        self.assertEqual(r[38:], b'ALOHA CAFE')
        odd = point_io.data_record((1, 11, 0, 76), 4, 7, 6, 924, text=b'ALOHA')
        self.assertEqual(odd[36:], b'\x00\x06ALOHA\0')

    def test_records_of_mixed_length_split_where_their_lengths_say(self):
        recs = [point_io.data_record((1, 11, 0, 0), 4, i, 6, text=t) for i, t in enumerate((b'A', b'KONA COFFEE', b'HILO BAY CAFE'))]
        blob = b''.join(recs)
        self.assertEqual(point_io.split_data(blob, 0, len(blob)), recs)
        self.assertEqual(point_io.offsets_of(recs)[:3], [0, 20, 20 + len(recs[1]) // 2])

    def test_a_short_text_never_makes_a_record_under_40_bytes(self):
        self.assertEqual(len(point_io.data_record((1, 11, 0, 0), 4, 0, 6, text=b'A')), 40)

    def test_flags_count_the_keys_of_the_name(self):
        self.assertEqual([point_io.word_flags(n, False) for n in (1, 2, 3, 5)], [0x1000, 0x2000, 0x3000, 0x3000])
        self.assertEqual(point_io.word_flags(2, True), 0x6000)
        self.assertEqual(point_io.word_flags(4, True), 0x7000)


if __name__ == '__main__':
    unittest.main()
