#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""house_encode.simplify_apart gives what one simplify call over all the parts gives."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))

try:
    import shapely
    from shapely.geometry import LineString, Point, Polygon
    import house_encode
except ImportError:
    house_encode = None


@unittest.skipUnless(house_encode, 'needs shapely')
class SimplifyApart(unittest.TestCase):
    def check(self, *geoms):
        g = shapely.geometrycollections(list(geoms))
        out = house_encode.simplify_apart(g, 3.0)
        whole = g.simplify(3.0, preserve_topology=True)
        self.assertEqual([shapely.to_wkb(p) for p in house_encode.parts(out)],
                         [shapely.to_wkb(p) for p in house_encode.parts(whole)])
        return house_encode.parts(out)

    def test_close_parts_are_simplified_together(self):
        # alone, the dent in the big one flattens over the small one sitting above it
        big = Polygon([(0, 0), (100, 0), (100, 10), (50, 8), (0, 10)])
        small = Polygon([(49, 9), (51, 9), (50, 9.8)])
        a, b = self.check(big, small)
        self.assertFalse(a.intersects(b))

    def test_order_holes_and_lines_are_kept(self):
        def blob(x, y, r):
            return Point(x, y).buffer(r, quad_segs=32)
        sea = blob(0, 0, 500).difference(blob(0, 0, 400))
        lakes = [blob(x, 0, 20) for x in (900, -100, 100, 530)]
        out = self.check(lakes[0], sea, lakes[1], LineString([(0, 600), (50, 601), (100, 600)]), *lakes[2:])
        self.assertEqual(len(out), 6)


if __name__ == '__main__':
    unittest.main()
