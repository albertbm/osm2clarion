#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""How rd_build cuts a way at parcel lines. No card or OSM extract needed."""
import math, os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
import rd_build


class LongSegment(unittest.TestCase):
    def test_a_segment_is_cut_at_every_line_it_crosses(self):
        # one ferry leg in OSM can cross hundreds of parcels
        size = rd_build.PSIZE[1]
        a, b = [-9.01, 48.01], [-1.99, 43.02]     # 224 lines of longitude, 240 of latitude
        for pts in ([a, b], [b, a]):
            for _, run in rd_build.cut(pts):
                for p, q in zip(run, run[1:]):
                    for axis, step in enumerate(size):
                        # a crossing at a corner is moved a unit (1/2048 parcel) off it
                        low, high = sorted((p[axis] / step, q[axis] / step))
                        self.assertLessEqual(math.floor(high - 2 / 2048), math.floor(low + 2 / 2048), (p, q))

if __name__ == '__main__':
    unittest.main()
