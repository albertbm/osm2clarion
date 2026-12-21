# SPDX-License-Identifier: GPL-3.0-or-later
"""--drop-names: the area boundary the roads and coarse steps leave the card's labels out inside."""
import os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
import lev_add_roads


class DropInside(unittest.TestCase):
    def setUp(self):
        from shapely.geometry import box
        fd, self.path = tempfile.mkstemp(suffix='.wkb')
        with os.fdopen(fd, 'wb') as f:
            f.write(box(17.0, 50.0, 18.0, 51.0).wkb)
        self.gone = lev_add_roads.drop_inside(self.path)

    def tearDown(self):
        os.remove(self.path)

    def test_a_parcel_away_from_the_area_keeps_its_labels(self):
        self.assertIsNone(self.gone(1, 20.0, 50.0, 1 / 32, 1 / 48))

    def test_a_parcel_inside_drops_all(self):
        g = self.gone(1, 17.5, 50.5, 1 / 32, 1 / 48)
        self.assertTrue(g(0, 0) and g(2047, 2047))

    def test_a_parcel_on_the_boundary_drops_by_place(self):
        g = self.gone(3, 16.75, 50.0, 1 / 2, 1 / 3)       # half west of 17.0
        self.assertFalse(g(100, 1000))
        self.assertTrue(g(2000, 1000))

    def test_the_extract_pickle_reads_too(self):
        import pickle
        with open(self.path, 'rb') as f:
            raw = f.read()
        with open(self.path, 'wb') as f:
            pickle.dump({'inside': raw}, f)
        self.assertIsNotNone(lev_add_roads.drop_inside(self.path)(1, 17.5, 50.5, 1 / 32, 1 / 48))


if __name__ == '__main__':
    unittest.main()
