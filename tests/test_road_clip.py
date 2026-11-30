#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""How osm_roads cuts a way at the region edge. No card or OSM extract needed."""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
import osm_roads

try:
    import shapely
except ImportError:
    shapely = None


@unittest.skipUnless(shapely, 'needs shapely')
class RoadClip(unittest.TestCase):
    def setUp(self):
        # two shores with a fjord 0.2 wide between them
        self.g = shapely.union(shapely.box(0, 0, 1, 1), shapely.box(1.2, 0, 2, 1))
        self.inside, self.cross = osm_roads.predicates(self.g)

    def runs(self, pts, tags=None, hw='primary'):
        return osm_roads.way_runs(pts, tags or {}, hw, self.inside, self.cross, self.g)

    def test_causeway_across_the_fjord_stays_whole(self):
        pts = [(0.5, 0.5), (0.9, 0.5), (1.1, 0.5), (1.5, 0.5)]
        self.assertEqual(osm_roads.clip(pts, self.inside, self.cross), [pts])
        self.assertEqual(self.runs(pts), ([pts], None))

    def test_causeway_with_no_point_over_the_water(self):
        pts = [(0.5, 0.5), (1.5, 0.5)]
        self.assertEqual(osm_roads.clip(pts, self.inside, self.cross), [pts])

    def test_two_crossings_in_one_way(self):
        g = shapely.union_all([shapely.box(0, 0, 1, 1), shapely.box(1.2, 0, 2, 1), shapely.box(2.2, 0, 3, 1)])
        inside, cross = osm_roads.predicates(g)
        pts = [(0.5, 0.5), (1.1, 0.5), (1.5, 0.5), (2.1, 0.5), (2.5, 0.5)]
        self.assertEqual(osm_roads.clip(pts, inside, cross), [pts])

    def test_end_that_leaves_the_region_is_still_cut(self):
        pts = [(1.5, 0.5), (1.9, 0.5), (2.5, 0.5), (3.0, 0.5)]
        runs, note = self.runs(pts)
        self.assertEqual(note, 'clipped at the boundary')
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0][:2], pts[:2])
        self.assertAlmostEqual(runs[0][2][0], 2.0)
        self.assertEqual(len(runs[0]), 3)

    def test_way_that_starts_outside_and_crosses_the_fjord(self):
        pts = [(-0.5, 0.5), (0.5, 0.5), (1.1, 0.5), (1.5, 0.5)]
        (run,), note = self.runs(pts)
        self.assertAlmostEqual(run[0][0], 0.0)
        self.assertEqual(run[1:], pts[1:])

    def test_way_outside_is_dropped(self):
        self.assertEqual(self.runs([(1.05, 0.5), (1.15, 0.5)]), ([], 'outside'))
        self.assertEqual(self.runs([(5, 5), (6, 5)], {'bridge': 'yes'}), ([], 'outside'))

    def test_way_between_two_edge_points_is_kept(self):
        # a short bridge whose ends are coastline nodes on the region edge
        pts = [(1.0, 0.5), (1.2, 0.5)]
        self.assertTrue(self.inside(pts[0]))
        self.assertEqual(self.runs(pts, {'bridge': 'yes'}), ([pts], None))

    def test_bridge_that_ends_outside_stays_whole(self):
        pts = [(0.5, 0.5), (1.05, 0.5), (1.1, 0.5)]
        self.assertEqual(self.runs(pts, {'bridge': 'yes'}), ([pts], 'tunnel or bridge kept whole'))

    def test_ferry_from_a_harbour_on_the_edge_stays_whole(self):
        pts = [(1.0, 0.5), (1.1, 0.5), (1.1, 5.0)]
        self.assertEqual(self.runs(pts, {'route': 'ferry'}, 'ferry'), ([pts], 'ferry kept whole'))


if __name__ == '__main__':
    unittest.main()
