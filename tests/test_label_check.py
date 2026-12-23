#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""label_check.py: a drawn label against the OSM name it came from, and card_check's rule that
level 5 crosses the borders the base card's level 5 crosses."""
import os
import pickle
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))

import card_check
import label_check

try:
    from shapely.geometry import Point, box
    HAVE = True
except ImportError:
    HAVE = False


class TestSpelling(unittest.TestCase):
    def test_latin1_letters_stay(self):
        for name in ('Væggen', 'Øresund', 'Åbenrå', 'Jyväskylä', 'Vuohppejávri'):
            self.assertEqual(label_check.spelling(name), name.upper())

    def test_letters_latin1_lacks(self):
        self.assertEqual(label_check.spelling('Białystok'), 'BIALYSTOK')
        self.assertEqual(label_check.spelling('Győr'), 'GYÔR')
        self.assertEqual(label_check.spelling('Čunojohka'), 'CUNOJOHKA')
        self.assertEqual(label_check.spelling('Ruŋgu'), 'RUNGU')
        self.assertEqual(label_check.spelling('Weißensee'), 'WEISSENSEE')
        self.assertEqual(label_check.spelling('Pasvikelva Патсойоки'), 'PASVIKELVA')

    def test_a_utf8_card_keeps_every_letter(self):
        self.assertEqual(label_check.spelling('Łódź', 'utf-8'), 'ŁÓDŹ')

    def test_the_background_step_spells_the_same(self):
        import bg_osm
        for name in ('Væggen', 'Kárášjohka', 'Ađevuopmi', 'Łódź', 'Győr', 'Ruŋgu', 'Weißensee', 'Þingvellir'):
            self.assertEqual(bg_osm.fold(name).decode('latin-1'), label_check.spelling(name), name)
            self.assertEqual(bg_osm.fold(name, True).decode('utf-8'), label_check.spelling(name, 'utf-8'), name)


@unittest.skipUnless(HAVE, 'needs shapely')
class TestLabels(unittest.TestCase):
    def names(self, items):
        with tempfile.NamedTemporaryFile(suffix='.pickle', delete=False) as f:
            pickle.dump(dict(inside=box(8, 54, 13, 58).wkb, items=[(k, g.wkb, n) for k, g, n in items]), f)
        self.addCleanup(os.unlink, f.name)
        return label_check.Names([f.name], 'latin-1')

    def test_a_label_that_lost_a_letter_fails(self):
        names = self.names([('village', Point(11.9, 55.1), 'Væggen'), ('lake', box(9, 55, 9.1, 55.1), 'Arresø'),
                            ('forest', box(9, 55, 9.1, 55.1), 'Not a label kind')])
        labels = [(1, 11.9, 55.1, b'VGGEN'), (2, 9.05, 55.05, b'ARRES\xd8'), (1, 20.0, 55.0, b'KALININGRAD'),
                  (1, 10.0, 56.0, b'KATTEGAT'), (1, 10.5, 56.5, b'SAMS\xd8')]
        st, bad = label_check.check(labels, names, 'latin-1', base=[(1, 10.5, 56.5, b'SAMS\xd8')])
        self.assertEqual(bad, [(1, 11.9, 55.1, 'VGGEN', 'Væggen'), (1, 10.0, 56.0, 'KATTEGAT', None)])
        self.assertEqual((st['spelt as their name'], st['letters lost or changed'], st['no shape of that name there']), (1, 1, 1))
        self.assertEqual((st['outside the built countries'], st["the base card's own"]), (1, 1))

    def test_a_label_far_from_its_shape_is_not_its_name(self):
        names = self.names([('village', Point(11.9, 55.1), 'Væggen')])
        st, bad = label_check.check([(1, 9.0, 57.0, b'V\xc6GGEN')], names, 'latin-1')
        self.assertEqual(st['no shape of that name there'], 1)
        st, bad = label_check.check([(1, 11.9005, 55.1, b'V\xc6GGEN')], names, 'latin-1')
        self.assertEqual(bad, [])


@unittest.skipUnless(HAVE, 'needs shapely')
class TestBorderLevel5(unittest.TestCase):
    """Two countries side by side at 60 N, the border at 11 E; a unit is 0.001 degrees."""
    A, B = box(10, 60, 11, 61), box(11, 60, 12, 61)

    def level(self, *links):
        roads = [card_check.Road(label, cls, [(round((lon + 924) * 1000), round(lat * 1000)) for lon, lat in pts], None, ())
                 for label, cls, pts in links]
        return dict(scale=(0.001, 0.001), roads=roads, parcels=set(), base=(0, 0), long=0)

    west, east = ('2=29:E4', 3, [(10.5, 60.5), (11, 60.5)]), ('2=E4', 3, [(11, 60.5), (11.5, 60.5)])

    def run_check(self, card, base, outlines=None):
        return card_check.check_border_level5(self.level(*card), self.level(*base), outlines or dict(a=self.A, b=self.B))

    def test_level_5_across_as_on_the_base_card_passes(self):
        c = self.run_check([self.west, self.east], [self.west, self.east])
        self.assertTrue(c['passed'], c['notes'])
        self.assertEqual((c['counts']['crossings'], c['counts']['ours across']), (1, 1))

    def test_a_side_on_level_4_alone_fails(self):
        # level 5 stops 20 km short of the border on one side, as E4 did between Keminmaa and Tornio
        c = self.run_check([('2=29', 3, [(10.2, 60.5), (10.6, 60.5)]), self.east], [self.west, self.east])
        self.assertFalse(c['passed'])
        self.assertIn('does not reach the border in a', c['notes'][0])
        self.assertIn('E4 across it', c['notes'][0])

    def test_two_roads_that_do_not_meet_at_the_border_fail(self):
        c = self.run_check([self.west, ('2=E4', 3, [(11, 60.52), (11.5, 60.52)])], [self.west, self.east])
        self.assertFalse(c['passed'])

    def test_a_road_along_the_border_is_no_crossing(self):
        along = ('2=21', 3, [(11.002, 60.2), (10.998, 60.4), (11.002, 60.6)])
        c = self.run_check([], [along])
        self.assertTrue(c['passed'])
        self.assertEqual(c['counts']['crossings'], 0)

    def test_a_ferry_is_no_crossing(self):
        c = self.run_check([], [('', card_check.FERRY_CLASS, [(10.5, 60.5), (11.5, 60.5)])])
        self.assertEqual(c['counts']['crossings'], 0)

    def test_an_outer_border_needs_the_built_side_alone(self):
        c = self.run_check([self.west], [self.west, self.east], dict(a=self.A))
        self.assertTrue(c['passed'], c['notes'])
        self.assertEqual(c['counts']['ours to an outer border'], 1)
        c = self.run_check([self.east], [self.west, self.east], dict(a=self.A))
        self.assertFalse(c['passed'])


if __name__ == '__main__':
    unittest.main()
