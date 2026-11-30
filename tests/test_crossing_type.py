#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""crossing_type takes headings the way the unit does, growing leftwards, on two crossings
measured from factory tiles."""
import math, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tools' / 'diag'))
import crossing_type, sec4_check
from crossing_type import Row, UNREAD


class TestHeadings(unittest.TestCase):
    def test_a_connector_leaves_to_the_right(self):
        """B48R060R parcel 42031,53277 node 807, 48.2292 N 4.1798 E: three lanes, the factory
        gives the right one (0x2000) to the code-2 link and the other two to the carriageway."""
        kx, ky = math.cos(math.radians(2315 / 48)) / 32, 1 / 48
        node = (1587, 5)
        h = [crossing_type.bearing((x - node[0]) * kx, (y - node[1]) * ky) for x, y in ((1548, 6), (1671, 0), (1608, 0))]
        self.assertEqual(h, [1785, 3566, 3466])
        row = lambda h, cls, code: Row(h, cls, sec4_check.rank_of(cls, 0), False, code, None, True, 0)
        rows = [row((h[0] + 1800) % 3600, 1, 1), row(h[1], 1, 1), row(h[2], 2, 2)]
        self.assertEqual(crossing_type.sides(rows, 900, 15, 1, True), 1, 'the connector is on the right')
        self.assertEqual(sec4_check.fork_pattern([sec4_check.Row(r.h, r.cls, r.rank, False, r.code, 0, 0, 0) for r in rows]), 7)

    def test_north_is_left_of_east(self):
        self.assertEqual(crossing_type.heading((0, 0), (1, 0)), 0)
        self.assertEqual(crossing_type.heading((0, 0), (0, 1)), 900)

    def test_mirrored_headings_change_the_pairing_step(self):
        """B30R070R at 37.11279 N 8.67606 W: a class-9 divided road meets two plain roads."""
        row = lambda h, cls, code: Row(h, cls, sec4_check.rank_of(cls, 0), False, code, None, True, 0)
        rows = [row(1800, 9, 1), row(2991, 9, 1), row(609, 9, 0), row(1583, 8, 0)]
        self.assertEqual(crossing_type.classify(rows), 0x13)
        self.assertEqual(crossing_type.classify([r._replace(h=-r.h % 3600) for r in rows]), UNREAD)


if __name__ == '__main__':
    unittest.main()
