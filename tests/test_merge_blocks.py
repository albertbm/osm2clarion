#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""house_encode.merge_blocks shrinks the joined footprints part by part; the blocks and their
order are those of shrinking them all in one call."""
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import house_encode

try:
    import shapely
    from shapely.geometry import box
    from shapely.ops import unary_union
except ImportError:
    shapely = None


def same(p):
    return p


def footprints():
    """Houses on a jittered grid: some touch or stand within the gap, some stand alone."""
    rnd = random.Random(1)
    out = []
    for i in range(12):
        for j in range(12):
            x, y = i * 12 + rnd.uniform(-2, 2), j * 12 + rnd.uniform(-2, 2)
            out.append(box(x, y, x + rnd.uniform(6, 13), y + rnd.uniform(6, 13)))
    return out


@unittest.skipUnless(shapely, 'needs shapely')
class TestMergeBlocks(unittest.TestCase):
    def test_as_one_shrink_of_them_all(self):
        for gap in (0.5, 1.0):
            polys = footprints()
            whole = unary_union([p.buffer(gap / 2) for p in polys]).buffer(-gap / 2)
            want = [p.simplify(2.0, preserve_topology=True) for p in house_encode.polygons(whole)]
            want = [p for p in want if p.area >= 30]
            got = house_encode.merge_blocks(polys, same, same, gap=gap)
            self.assertEqual(len(got), len(want))
            for a, b in zip(got, want):
                self.assertTrue(a.normalize().equals_exact(b.normalize(), 0.01), (a.wkt, b.wkt))

    def test_houses_within_the_gap_are_one_block_and_further_apart_two(self):
        near, far = box(10.4, 0, 20, 10), box(30, 0, 40, 10)
        got = house_encode.merge_blocks([box(0, 0, 10, 10), near, far], same, same)
        self.assertEqual([round(p.bounds[0]) for p in got], [30, 0], 'east first')

    def test_nothing_in_nothing_out(self):
        self.assertEqual(house_encode.merge_blocks([], same, same), [])


if __name__ == '__main__':
    unittest.main()
