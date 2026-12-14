# SPDX-License-Identifier: GPL-3.0-or-later
"""cells: the cell list from an extract's bbox and a card's tiles, and the neighbour report."""
import os
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'tools'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cells
import clarion_profile
import geofab
from test_doctor import pbf

FEATURES = geofab.load_index(os.path.join(ROOT, 'tests', 'fixtures', 'geofabrik-index.json'))
# A European card ships a tile every 8 degrees by 5 1/3; this grid spans the cells both profiles use.
TILES = ['B%02XR%03XR' % (b, r) for b in range(0x28, 0x78, 8) for r in range(0x30, 0x88, 8)]


def own(code):
    return geofab.find(FEATURES, code)


class TestCellList(unittest.TestCase):
    def test_iceland_reproduces_the_profile(self):
        P = clarion_profile.load('iceland')
        got = cells.cells_for_bbox((-25.0, 63.0, -12.5, 67.0), TILES)
        self.assertEqual(got, P.cells)

    def test_iceland_from_a_pbf_header(self):
        P = clarion_profile.load('iceland')
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'iceland-latest.osm.pbf')
            pbf(p, bbox=(-25.0, 63.0, -12.5, 67.0))
            self.assertEqual(cells.cells_for_bbox(cells.bbox_of(p), TILES), P.cells)

    def test_finland_with_the_profiles_boxes_reproduces_its_cells(self):
        P = clarion_profile.load('finland')
        want = ['B58R048R', 'B58R050R', 'B58R058R', 'B60R048R', 'B60R050R', 'B68R048R', 'B68R050R']
        self.assertEqual(P.raw['areas']['finland']['cells'], want)
        self.assertEqual(cells.cells_for_bbox(None, TILES, P.boxes), want)

    def test_finland_from_the_bbox_alone_adds_two_sea_cells(self):
        # The profile's boxes leave out the cells west of 20 E that hold no Finnish land (the
        # Gulf of Bothnia and the Norwegian Sea). A bbox cannot know that; `trim` drops them.
        P = clarion_profile.load('finland')
        want = P.raw['areas']['finland']['cells']
        got = cells.cells_for_bbox((19.0, 59.7, 31.6, 70.1), TILES)
        self.assertEqual(sorted(set(got) - set(want)), ['B60R058R', 'B68R058R'])
        self.assertEqual(sorted(set(want) - set(got)), [])
        self.assertEqual(cells.trim(got, ['B60R058R', 'B68R058R']), want)

    def test_only_cells_on_the_card_are_listed(self):
        self.assertEqual(cells.cells_for_bbox((19.0, 59.7, 31.6, 70.1), ['B58R050R']), ['B58R050R'])

    def test_header_without_a_bbox_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'x.osm.pbf')
            pbf(p)
            with self.assertRaises(ValueError):
                cells.bbox_of(p)


class TestLandCells(unittest.TestCase):
    def test_the_polygon_drops_the_two_cells_a_bbox_adds_and_gives_the_profile_list(self):
        want = clarion_profile.load('finland').raw['areas']['finland']['cells']
        got = cells.cells_for_bbox((19.0, 59.7, 31.6, 70.1), TILES)
        self.assertEqual(cells.land_cells(got, own('FI')), want)


class TestGeometry(unittest.TestCase):
    SQUARE = [(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)]

    def test_overlap_cases(self):
        r = cells.rect_hits_ring
        self.assertTrue(r((2, 2, 4, 4), self.SQUARE))          # rectangle inside
        self.assertTrue(r((-5, -5, 15, 15), self.SQUARE))      # ring inside the rectangle
        self.assertTrue(r((8, 8, 14, 14), self.SQUARE))        # a corner
        self.assertTrue(r((-5, 4, 15, 6), self.SQUARE))        # a bar across, no vertex inside
        self.assertFalse(r((11, 0, 14, 10), self.SQUARE))
        self.assertFalse(r((10, 0, 14, 10), self.SQUARE))      # touching an edge is not sharing

    def test_a_triangle_cuts_a_corner(self):
        tri = [(0, 0), (10, 0), (0, 10), (0, 0)]
        self.assertTrue(cells.rect_hits_ring((4, 4, 8, 8), tri))
        self.assertFalse(cells.rect_hits_ring((8, 8, 9, 9), tri))


class TestNeighbours(unittest.TestCase):
    def names(self, code, cl):
        return set(cells.neighbours(cl, FEATURES, own(code)))

    def test_finland_shares_cells_with_four_countries(self):
        cl = clarion_profile.load('finland').raw['areas']['finland']['cells']
        self.assertEqual(self.names('FI', cl), {'sweden', 'norway', 'russia', 'estonia'})

    def test_the_jyvaskyla_cell_reaches_the_neighbours_too(self):
        # Finland's profile says every Finnish tile on the card is shared
        self.assertGreaterEqual(self.names('FI', ['B58R050R']), {'estonia', 'russia', 'sweden'})

    def test_iceland_reports_greenland(self):
        # Greenland's extract area reaches the two northern cells over open sea. The report is
        # a prompt to look, not proof of shared roads.
        P = clarion_profile.load('iceland')
        got = cells.neighbours(P.cells, FEATURES, own('IS'))
        self.assertEqual(list(got), ['greenland'])
        self.assertEqual(got['greenland']['cells'], ['B60R078R', 'B60R080R'])

    def test_a_regional_extract_around_the_country_is_not_a_neighbour(self):
        self.assertNotIn('britain-and-ireland', self.names('IE', ['B48R070R', 'B50R070R']))

    def test_a_country_is_not_its_own_neighbour(self):
        self.assertNotIn('finland', self.names('FI', ['B58R050R']))

    def test_luxembourg_lists_all_three(self):
        self.assertEqual(self.names('LU', ['B48R060R']), {'belgium', 'france', 'germany'})


if __name__ == '__main__':
    unittest.main()


class TestNeighbourNames(unittest.TestCase):
    def test_html_breaks_go_and_the_parent_is_kept(self):
        region = {'type': 'Feature', 'geometry': own('NO')['geometry'],
                  'properties': {'id': 'nord-norge', 'name': 'Nord-Norge<br />(Northern Norway)', 'parent': 'norway'}}
        got = cells.neighbours(['B68R050R'], FEATURES + [region], own('FI'))
        self.assertEqual(got['nord-norge']['name'], 'Nord-Norge (Northern Norway)')
        self.assertEqual(got['nord-norge']['parent'], 'norway')
