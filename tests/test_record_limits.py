#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Limits of a road parcel: a link id has 13 bits."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import rd_encode

NODES = [(100, 100), (300, 300), (500, 300)]
LINKS = [(0, 1, 500), (1, 2, 400)]


class LinkIds(unittest.TestCase):
    def test_the_largest_id_is_written(self):
        rd_encode.build_record(1, 96, 898, 7, 9, NODES, LINKS, country=352, ids=[1, 0x1fff])
        rd_encode.build_record_edges(2, 96, 898, 7, 9, NODES, LINKS, {}, country=352, ids=[1, 0x1fff])

    def test_an_id_past_13_bits_stops_the_build(self):
        # 0x2005 would be written as link 5 with the end flag
        for ids in ([1, 0x2005], [0, 1], [1, 0x2000]):
            with self.assertRaises(SystemExit) as e:
                rd_encode.build_record(1, 96, 898, 7, 9, NODES, LINKS, country=352, ids=ids)
            self.assertIn('13 bits', str(e.exception))
            self.assertIn('(7, 9)', str(e.exception))
            with self.assertRaises(SystemExit):
                rd_encode.build_record_edges(4, 32, 896, 0, 1, NODES, LINKS, {}, compress=False, country=352, ids=ids)


if __name__ == '__main__':
    unittest.main()
