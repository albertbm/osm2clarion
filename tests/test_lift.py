#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The minor ways rd_build lifts to level 2 so that its net is one piece. No card needed."""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
import fa_encode, rd_build

try:
    import numpy
except ImportError:
    numpy = None

L2 = {'primary', 'secondary', 'tertiary', 'ferry'}


def way(wid, hw, *pts, **tags):
    """A way along the given (x, y) points, in units of about 100 m."""
    return dict(id=wid, hw=hw, nodes=[[-20 + x / 500, 64 + y / 1000] for x, y in pts], **tags)


def lifted(ways):
    return sorted(w['id'] for w in ways if w.get('lift'))


@unittest.skipUnless(numpy, 'needs numpy')
class LiftWays(unittest.TestCase):
    MAIN = [way(1, 'primary', (0, 0), (100, 0), ref='1'), way(2, 'tertiary', (100, 0), (100, 50))]

    def test_a_ferry_that_lands_on_a_harbour_road_is_joined(self):
        ways = self.MAIN + [way(3, 'ferry', (50, -300), (50, -3)), way(4, 'service', (50, -3), (50, 0), (50, 2)),
                            way(5, 'residential', (50, -3), (70, -3))]
        ways[0]['nodes'].insert(1, [-20 + 50 / 500, 64.0])    # the harbour road meets the main road at (50, 0)
        landed = []
        self.assertEqual(rd_build.lift_ways(ways, L2, landed)[:2], (1, 0))
        self.assertEqual(lifted(ways), [4])
        self.assertEqual(len(landed), 2)       # the far end touches nothing in this set
        self.assertAlmostEqual(landed[1], 334, delta=5)

    def test_a_ferry_between_two_harbour_roads_lands_at_both_ends(self):
        # level 2 is one net round the fjord, so no part is cut off and one chain would not do
        ways = self.MAIN + [way(3, 'ferry', (50, 3), (90, 30)), way(4, 'residential', (50, 3), (50, 0)),
                            way(5, 'service', (90, 30), (100, 30)), way(6, 'residential', (90, 30), (90, 90))]
        ways[0]['nodes'].insert(1, [-20 + 50 / 500, 64.0])
        ways[1]['nodes'].insert(1, [-20 + 100 / 500, 64.03])
        landed = []
        rd_build.lift_ways(ways, L2, landed)
        self.assertEqual(lifted(ways), [4, 5])
        self.assertEqual(len(landed), 2)

    def test_the_shortest_street_between_two_pieces_is_lifted(self):
        ways = self.MAIN + [way(6, 'secondary', (0, 20), (0, 60), ref='60'),
                            way(7, 'residential', (0, 0), (0, 20)), way(8, 'unclassified', (0, 60), (100, 60), (100, 50))]
        n, joined, left = rd_build.lift_ways(ways, L2)
        self.assertEqual((n, joined, left, lifted(ways)), (1, 1, [], [7]))

    def test_one_net_lifts_nothing(self):
        ways = self.MAIN + [way(7, 'residential', (0, 0), (0, 20))]
        self.assertEqual(rd_build.lift_ways(ways, L2)[:2], (0, 0))
        self.assertEqual(lifted(ways), [])

    def test_a_piece_no_kept_way_reaches_is_left_and_counted(self):
        ways = self.MAIN + [way(6, 'tertiary', (0, 20), (0, 60))]
        n, joined, left = rd_build.lift_ways(ways, L2)
        self.assertEqual((n, joined, len(left)), (0, 0, 1))
        self.assertAlmostEqual(left[0][0], 4448, delta=10)

    def test_a_small_ring_on_the_chain_goes_up_with_it(self):
        ring = [way(20, 'residential', (0, 20), (2, 22), (0, 24), junction='roundabout'),
                way(21, 'residential', (0, 24), (-2, 22), (0, 20), junction='roundabout')]
        ways = self.MAIN + ring + [way(6, 'secondary', (0, 30), (0, 60), ref='60'),
                                   way(7, 'residential', (0, 0), (0, 20)), way(9, 'residential', (0, 24), (0, 30))]
        self.assertEqual(set(rd_build.ring_kinds(ways, L2).values()), {'ring9'})
        rd_build.lift_ways(ways, L2)
        self.assertEqual(lifted(ways)[:2], [7, 9])
        self.assertEqual(len(lifted(ways)), 3)    # one side of the ring gets through; ring_kinds takes the whole ring up
        self.assertEqual(set(rd_build.ring_kinds(ways, L2).values()), {'ring7'})

    def test_a_lifted_way_is_class_7_on_both_levels(self):
        for hw in ('service', 'residential', 'track'):
            self.assertEqual(fa_encode.layer_class('lift:' + hw, 1), (6, 7))
            self.assertEqual(fa_encode.layer_class('lift:' + hw, 2), (6, 7))
            self.assertEqual(fa_encode.coarse_levels('lift:' + hw), ())


if __name__ == '__main__':
    unittest.main()
