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

import bg_osm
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

    def test_a_bays_name_may_be_nudged_off_its_shape(self):
        names = self.names([('bay', box(9, 55, 9.1, 55.0001), 'Vig'), ('village', Point(9.0, 55.0), 'By')])
        at = lambda text, typ: label_check.check([(2, 8.996, 55.0, text, typ, 0x2800, None)], names, 'latin-1')[1]
        self.assertEqual(at(b'VIG', 0x5087), [])
        self.assertEqual(len(at(b'VIG', 0x5068)), 1)        # only under a bay's or the sea's code
        self.assertEqual(len(at(b'BY', 0x5087)), 1)         # and only a bay's name

    def test_a_label_far_from_its_shape_is_not_its_name(self):
        names = self.names([('village', Point(11.9, 55.1), 'Væggen')])
        st, bad = label_check.check([(1, 9.0, 57.0, b'V\xc6GGEN')], names, 'latin-1')
        self.assertEqual(st['no shape of that name there'], 1)
        st, bad = label_check.check([(1, 11.9005, 55.1, b'V\xc6GGEN')], names, 'latin-1')
        self.assertEqual(bad, [])


@unittest.skipUnless(HAVE, 'needs shapely')
class TestPlaces(unittest.TestCase):
    """Cities and towns at 64 N; a level-3 parcel is half a degree wide."""
    BIG = ('city', Point(-21.94, 64.146), 'Reykjavík', dict(population=139804, capital=True))
    NEXT = ('town', Point(-21.96, 64.07), 'Hafnarfjörður', dict(population=32398))
    FAR = ('town', Point(-18.09, 65.68), 'Akureyri', dict(population=20067))
    SMALL = ('town', Point(-22.08, 64.317), 'Akranes', dict(population=8429))

    def names(self, items):
        with tempfile.NamedTemporaryFile(suffix='.pickle', delete=False) as f:
            pickle.dump(dict(inside=box(-25, 63, -13, 67).wkb, items=[(k, g.wkb, n, size) for k, g, n, size in items]), f)
        self.addCleanup(os.unlink, f.name)
        return label_check.Names([f.name], 'utf-8')

    def label(self, level, place, typ=0x8068):
        return (level, place[1].x, place[1].y, place[2].upper().encode(), typ, 0x4800, 0x34d9)

    def run_check(self, labels, levels, items=None):
        items = items or [self.BIG, self.NEXT, self.FAR, self.SMALL]
        parcels = {bg_osm.parcel_key(level, it[1].x, it[1].y) for it in items for level in levels}
        return label_check.check_places(labels, parcels, self.names(items), 'utf-8', levels)

    def test_every_city_and_town_named_passes(self):
        st, bad, gave = self.run_check([self.label(3, p) for p in (self.BIG, self.NEXT, self.FAR, self.SMALL)], {3})
        self.assertEqual((bad, st['owed'], st['named']), ([], 4, 4))

    def test_a_town_without_its_label_fails(self):
        st, bad, gave = self.run_check([self.label(3, p) for p in (self.BIG, self.FAR, self.SMALL)], {3})
        self.assertEqual([(b[0], b[2], b[6]) for b in bad], [(3, 'Hafnarfjörður', 'no label')])

    def test_a_label_of_another_kind_or_place_does_not_count(self):
        labels = [self.label(3, self.BIG), self.label(3, self.NEXT, 0x8088), (3, -21.0, 64.07, 'AKUREYRI'.encode(), 0x8068, 0x4800, 0x34d9)]
        st, bad, gave = self.run_check(labels, {3}, [self.BIG, self.NEXT, self.FAR])
        self.assertEqual([b[2] for b in bad], ['Hafnarfjörður', 'Akureyri'])

    def test_a_coarse_level_owes_the_big_places_only(self):
        # level 4: the capital, a city, and towns of 20,000; level 5: the capital and places of 200,000
        st, bad, gave = self.run_check([], {4, 5})
        self.assertEqual(sorted((b[0], b[2]) for b in bad),
                         [(4, 'Akureyri'), (4, 'Hafnarfjörður'), (4, 'Reykjavík'), (5, 'Reykjavík')])
        self.assertEqual(st['gave way to a bigger place'], 0)

    def test_a_place_may_give_way_to_a_bigger_one_beside_it_only(self):
        # on level 4 Hafnarfjörður is 8.5 km from Reykjavík's label, inside its text; Akureyri is not
        st, bad, gave = self.run_check([self.label(4, self.BIG)], {4})
        self.assertEqual(([b[2] for b in bad], st['gave way to a bigger place']), (['Akureyri'], 1))
        self.assertEqual([(g[0], g[2], g[6]) for g in gave], [(4, 'Hafnarfjörður', 'Reykjavík')])
        # a smaller place's label gives no leave
        st, bad, gave = self.run_check([self.label(4, self.NEXT)], {4})
        self.assertEqual([b[2] for b in bad], ['Reykjavík', 'Akureyri'])

    def test_a_bigger_places_text_is_longer_on_the_ground_up_north(self):
        # 9 letters are 0.18 degrees of a level-3 parcel at 52 N and 0.25 at 64 N
        west = ('town', Point(self.BIG[1].x - 0.22, self.BIG[1].y), 'Vestur', dict(population=100))
        st, bad, gave = self.run_check([self.label(3, self.BIG)], {3}, [self.BIG, west])
        self.assertEqual((bad, st['gave way to a bigger place']), ([], 1))

    def test_the_base_cards_own_name_of_it_counts(self):
        island = self.label(3, self.SMALL, 0x8086)
        names = self.names([self.SMALL])
        parcels = {bg_osm.parcel_key(3, self.SMALL[1].x, self.SMALL[1].y)}
        st, bad, _ = label_check.check_places([island], parcels, names, 'utf-8', {3}, base=[island])
        self.assertEqual((bad, st["named by the base card's label"]), ([], 1))
        # one the build wrote, or one no longer on the card, does not
        self.assertEqual(len(label_check.check_places([island], parcels, names, 'utf-8', {3})[1]), 1)
        self.assertEqual(len(label_check.check_places([], parcels, names, 'utf-8', {3}, base=[island])[1]), 1)

    def test_a_level_with_no_record_at_the_place_fails(self):
        st, bad, gave = label_check.check_places([], set(), self.names([self.BIG]), 'utf-8', {5})
        self.assertEqual([b[6] for b in bad], ['no background record read there'])


class TestAirports(unittest.TestCase):
    KEF = ('p_airport', Point(-22.6267, 63.985), 'Keflavíkurflugvöllur')
    STRIP = ('p_airfield', Point(-20.27, 63.85), 'Gunnarsholt')

    def names(self, items):
        with tempfile.NamedTemporaryFile(suffix='.pickle', delete=False) as f:
            pickle.dump(dict(inside=box(-25, 63, -13, 67).wkb, items=[(k, g.wkb, n) for k, g, n in items]), f)
        self.addCleanup(os.unlink, f.name)
        return label_check.Names([f.name], 'utf-8')

    def run_check(self, labels, icons, levels=(1, 2, 3)):
        parcels = {bg_osm.parcel_key(level, self.KEF[1].x, self.KEF[1].y) for level in levels}
        return label_check.check_airports(labels, icons, parcels, self.names([self.KEF, self.STRIP]), 'utf-8', set(levels))

    def entry(self, level, typ):
        x, y = self.KEF[1].x, self.KEF[1].y
        return (level, x, y, 'KEFLAVÍKURFLUGVÖLLUR'.encode(), typ, 0x4800, 0x34d9), (level, x, y, typ & 0xff00 | 0x26)

    def test_name_and_icon_on_every_level_pass(self):
        labels, icons = zip(*(self.entry(level, typ) for level, typ in ((1, 0x8091), (1, 0x4091), (2, 0x4091), (3, 0x8091))))
        st, bad = self.run_check(labels, icons)
        # an airfield with no IATA code is owed nothing; level 2 has the 500 m band alone
        self.assertEqual((bad, st['owed'], st['named'], st['on the near band alone']), ([], 3, 3, 1))

    def test_an_airport_missing_on_a_level_fails(self):
        labels, icons = zip(*(self.entry(level, typ) for level, typ in ((1, 0x8091), (2, 0x1091))))
        st, bad = self.run_check(labels, icons)
        # the wide band alone is not enough on level 2, and level 3 has nothing
        self.assertEqual([(b[0], b[4]) for b in bad], [(2, 'no name'), (3, 'no name')])

    def test_a_field_mapped_twice_needs_one_name(self):
        twin = ('p_airport', Point(self.KEF[1].x + 0.02, self.KEF[1].y), 'Herstöðin')
        far = ('p_airport', Point(self.KEF[1].x + 0.2, self.KEF[1].y), 'Sandgerði')
        label, icon = self.entry(3, 0x8091)
        parcels = {bg_osm.parcel_key(3, self.KEF[1].x, self.KEF[1].y), bg_osm.parcel_key(3, far[1].x, far[1].y)}
        st, bad = label_check.check_airports([label], [icon], parcels, self.names([self.KEF, twin, far]), 'utf-8', {3})
        self.assertEqual(([b[1] for b in bad], st["named by the airfield's other name"]), (['Sandgerði'], 1))

    def test_a_name_without_its_icon_fails(self):
        label, _ = self.entry(3, 0x8091)
        st, bad = self.run_check([label], [], levels=(3,))
        self.assertEqual([(b[0], b[4]) for b in bad], [(3, 'no icon')])


@unittest.skipUnless(HAVE, 'needs shapely')
class TestBays(unittest.TestCase):
    SQUARE = [(0, 0), (0, 2047), (2047, 2047), (2047, 0), (0, 0)]
    VIK = Point(-21.9, 64.2)

    def names(self, items, marked=True):
        with tempfile.NamedTemporaryFile(suffix='.pickle', delete=False) as f:
            pickle.dump(dict(inside=box(-25, 63, -13, 67).wkb, items=[(k, g.wkb, n) for k, g, n in items], **({'bays': 1} if marked else {})), f)
        self.addCleanup(os.unlink, f.name)
        return label_check.Names([f.name], 'utf-8')

    def run_check(self, labels, rings=SQUARE, levels=(1, 2), every=True, bay=None):
        bay = bay or ('bay', self.VIK, 'Víkin')
        pt = bay[1].representative_point()
        parcels = {bg_osm.parcel_key(level, pt.x, pt.y) for level in levels}
        seas = {key: ([rings] if rings else None, []) for key in parcels}
        return label_check.check_bays(labels, parcels, seas, self.names([bay]), 'utf-8', levels, every)

    def label(self, level, text='VÍKIN', typ=0x8089, dx=0.0):
        return (level, self.VIK.x + dx, self.VIK.y, text.encode(), typ, 0x2800, None)

    BOTH = [(1, 0x8089), (1, 0x4089), (2, 0x4087), (2, 0x1087)]       # near and wide band of each level

    def test_a_bay_named_under_either_code_passes(self):
        st, bad, _ = self.run_check([self.label(level, typ=typ) for level, typ in self.BOTH])
        self.assertEqual((bad, st['owed'], st['named'], st['on the wide band']), ([], 2, 2, 2))

    def test_with_every_bay_named_one_with_room_is_on_the_wide_band_too(self):
        near = [self.label(1), self.label(2, typ=0x4089)]
        st, bad, _ = self.run_check(near)
        self.assertEqual([(b[0], b[4]) for b in bad], [(1, 'room on the wide band and no name there'), (2, 'room on the wide band and no name there')])
        # stock's rule for the others: a name with one label is on the near band
        self.assertEqual(self.run_check(near, every=False, bay=('bay', Point(-21.9, 64.3).buffer(0.1), 'Víkin'))[1], [])
        # 60 units off land is enough for the near band and not for the wide one
        x = round((self.VIK.x + 924) / bg_osm.PARCEL[1][0] * 2048) % 2048 - 60
        strip = [(x, 0), (x, 2047), (2047, 2047), (2047, 0), (x, 0)]
        st, bad, _ = self.run_check([self.label(1)], rings=strip, levels=(1,))
        self.assertEqual((bad, st['near band alone']), ([], 1))
        # a town's name on that band beside it has the place
        st, bad, _ = self.run_check([self.label(1), self.label(1, 'REYKJAVÍK', 0x4068, dx=0.0005)], levels=(1,))
        self.assertEqual((bad, st['near band alone']), ([], 1))

    def test_a_bay_without_its_name_fails(self):
        level1 = [self.label(1), self.label(1, typ=0x4089)]
        st, bad, _ = self.run_check(level1)
        self.assertEqual([(b[0], b[1], b[4]) for b in bad], [(2, 'Víkin', 'no name')])
        # the sea's own name there is no reason: it gives way
        st, bad, _ = self.run_check(level1 + [self.label(2, 'ATLANTSHAF', 0x4089)])
        self.assertEqual(st['missing'], 1)

    def test_the_base_cards_name_in_the_next_parcel_stands(self):
        pt = self.VIK
        labels = [self.label(1), self.label(1, typ=0x4089), self.label(2, dx=bg_osm.PARCEL[2][0])]
        parcels = {bg_osm.parcel_key(level, pt.x, pt.y) for level in (1, 2)}
        seas = {key: ([self.SQUARE], []) for key in parcels}
        names = self.names([('bay', pt, 'Víkin')])
        st, bad, _ = label_check.check_bays(labels, parcels, seas, names, 'utf-8', (1, 2), True, base=labels[2:])
        self.assertEqual((bad, st["named by the base card's label"]), ([], 1))
        self.assertEqual(label_check.check_bays(labels, parcels, seas, names, 'utf-8', (1, 2), True)[0]['missing'], 1)

    def test_one_with_no_water_or_beside_another_name_is_counted(self):
        st, bad, _ = self.run_check([], rings=None)
        self.assertEqual((bad, st['no water wide enough']), ([], 2))
        st, bad, gave = self.run_check([self.label(1, 'REYKJAVÍK', 0x8068, dx=0.0005), self.label(2, typ=0x4089), self.label(2, typ=0x1089)])
        self.assertEqual((bad, gave), ([], [(1, 'Víkin', 'REYKJAVÍK')]))

    def test_stock_names_the_long_ones_only(self):
        st, bad, _ = self.run_check([], every=False)
        self.assertEqual((bad, st['owed']), ([], 0))
        fjord = ('bay', Point(-21.9, 64.3).buffer(0.1), 'Fjörðurinn')
        st, bad, _ = self.run_check([], every=False, bay=fjord)
        self.assertEqual(sorted(b[0] for b in bad), [1, 2])

    def test_an_extract_from_before_bays_were_read_is_told_apart(self):
        self.assertEqual(self.names([], marked=True).no_bays, [])
        self.assertEqual(len(self.names([], marked=False).no_bays), 1)


@unittest.skipUnless(HAVE, 'needs shapely')
class TestSea(unittest.TestCase):
    SQUARE = [(0, 0), (0, 2047), (2047, 2047), (2047, 0), (0, 0)]
    EAST = [(1024, 0), (1024, 2047), (2047, 2047), (2047, 0), (1024, 0)]        # the west half is land

    def name(self, x, y, typ=0x8089):
        return (x, y, typ, 0.0, 0.0, b'HAF')

    def test_names_clear_of_land_and_no_more_than_stock_pass(self):
        seas = {(4, 0, 0): ([self.EAST], [self.name(1024 + 115, 1000)]), (4, 1, 0): ([self.SQUARE], []),
                (4, 2, 0): ([self.SQUARE], []), (4, 3, 0): ([self.SQUARE], [])}
        st, bad = label_check.check_sea(seas)
        self.assertEqual((bad, st['level 4 names'], st['level 4 parcels with water']), ([], 1, 4))

    def test_a_name_at_the_coast_fails(self):
        seas = {(4, 0, 0): ([self.EAST], [self.name(1024 + 100, 1000)]), (4, 1, 0): ([self.SQUARE], [])}
        st, bad = label_check.check_sea(seas)
        self.assertEqual(len(bad), 1)
        self.assertIn('under 115 units from land', bad[0])
        # land in the parcel beside it counts too, and a parcel with no sea polygon is all land
        seas = {(3, 0, 0): ([self.SQUARE], [self.name(30, 1000)]), (3, -1, 0): (None, [])}
        self.assertIn('under 40 units', label_check.check_sea(seas)[1][0])
        # the wider band keeps twice as far off
        seas = {(3, 0, 0): ([self.EAST], [self.name(1024 + 60, 1000), self.name(1024 + 60, 1000, 0x2089)])}
        self.assertEqual(['2089' in b for b in label_check.check_sea(seas)[1]], [True])

    def test_a_name_in_every_parcel_fails(self):
        seas = {(4, col, 0): ([self.SQUARE], [self.name(1000, 1000)]) for col in range(8)}
        st, bad = label_check.check_sea(seas)
        self.assertEqual(bad, ['level 4: 8 names on band 8000 in 8 parcels with water, stock has 3 at the most'])

    def test_the_base_cards_own_names_are_left_out(self):
        seas = {(4, 0, 0): ([self.EAST], [self.name(1024 + 10, 1000)])}
        self.assertEqual(label_check.check_sea(seas, [(4, 0.0, 0.0, b'HAF')])[1], [])


@unittest.skipUnless(HAVE, 'needs shapely')
class TestForms(unittest.TestCase):
    STOCK = {1: ({(0x8068, 0x4800), (0x4068, 0x4800), (0x8088, 0x2800)}, {0x34d9}), 3: ({(0x8083, 0x2800)}, set())}

    def test_stock_forms_pass(self):
        labels = [(1, 1.0, 2.0, b'A', 0x8068, 0x4800, 0x34d9), (1, 1.0, 2.0, b'B', 0x8088, 0x2800, None), (3, 1.0, 2.0, b'C', 0x8083, 0x2800, None)]
        st, bad = label_check.check_forms(labels, self.STOCK)
        self.assertEqual((bad, st['labels']), ({}, 3))

    def test_a_type_word_stock_lacks_on_that_level_fails(self):
        labels = [(1, 1.0, 2.0, b'A', 0xc068, 0x4800, 0x34d9), (1, 1.5, 2.5, b'B', 0xc068, 0x4800, 0x34d9), (3, 1.0, 2.0, b'C', 0x8088, 0x2800, None)]
        st, bad = label_check.check_forms(labels, self.STOCK)
        self.assertEqual(bad, {(1, 'type c068 flags 4800'): (2, (1.0, 2.0, b'A')), (3, 'type 8088 flags 2800'): (1, (1.0, 2.0, b'C'))})

    def test_an_offset_word_stock_lacks_fails(self):
        st, bad = label_check.check_forms([(1, 1.0, 2.0, b'A', 0x8068, 0x4800, 0x0c00)], self.STOCK)
        self.assertEqual(list(bad), [(1, 'offset word 0c00')])

    def test_the_base_cards_own_labels_are_left_out(self):
        odd = (1, 1.0, 2.0, b'A', 0xc168, 0x4800, 0x0c00)
        st, bad = label_check.check_forms([odd], self.STOCK, base=[odd])
        self.assertEqual((bad, st['labels']), ({}, 0))

    def test_the_table_holds_both_unit_families(self):
        for name, level, form in (('x08-03', 4, (0x8068, 0x4800)), ('x08-02', 1, (0xc068, 0x4800))):
            self.assertIn(form, label_check.stock_forms(name)[level][0])
        self.assertNotIn((0xc068, 0x4800), label_check.stock_forms('x08-03')[1][0])
        self.assertIsNone(label_check.stock_forms('x99'))

    def test_scan_gives_the_table_form(self):
        got = label_check.scan_forms([(2, 0.0, 0.0, b'A', 0x4068, 0x4800, 0x34d9), (2, 0.0, 0.0, b'B', 0x1088, 0x2800, None)])
        self.assertEqual(got, {'2': dict(forms=['1088:2800', '4068:4800'], offsets=['34d9'])})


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
