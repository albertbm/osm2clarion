#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""house_encode.group_bytes: a subgroup is one class of shapes whatever its count. Shipped
HOUSE001 files hold up to 3,858 buildings in one subgroup and never open a second for size."""
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))

import house_encode


def squares(n, cls):
    return [dict(type=cls, pts=[(i, 0), (i + 1, 0), (i + 1, 1), (i, 1), (i, 0)]) for i in range(n)]


class Groups(unittest.TestCase):
    def test_400_buildings_stay_in_one_subgroup(self):
        g = house_encode.group_bytes([(0x80, 1, squares(400, 0x4064))])
        self.assertEqual(struct.unpack_from('>3H', g), (1, 3, 0x8000 | 400))
        self.assertEqual(len(g), 6 + 400 * 22 + 2, 'header, 400 shapes, padding to 8')
        self.assertEqual(struct.unpack_from('>3H', g, 6 + 399 * 22), (5, 0x4064, 1), 'the last shape is in it')

    def test_255_and_fewer_are_unchanged(self):
        g = house_encode.group_bytes([(0x80, 1, squares(255, 0x4064))])
        self.assertEqual(g[:6], bytes.fromhex('00010003 80ff'))

    def test_two_classes_are_two_subgroups(self):
        g = house_encode.group_bytes([(0x80, 0, squares(300, 0x408c)), (0x80, 0, squares(2, 0x40d9))])
        nsub, hw, first, stop, second = struct.unpack_from('>5H', g)
        self.assertEqual((nsub, hw, first, second), (2, 5, 0x8000 | 300, 0x8000 | 2))
        self.assertEqual(stop * 2, 10 + 300 * 22, 'the first subgroup ends where the second starts')

    def test_count_past_any_shipped_one_is_refused(self):
        with self.assertRaises(ValueError):
            house_encode.group_bytes([(0x80, 1, squares(0x1000, 0x4064))])


if __name__ == '__main__':
    unittest.main()
