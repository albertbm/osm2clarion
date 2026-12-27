#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""settle: the kunta and settlement of a register address, rule by rule, on a made-up tree."""
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'tools' / 'addr'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import addr_links
import addre_io
import clarion_format
import frames
import settle
from test_addr_country import icode

V5 = clarion_format.X08_02
BOUNDS = (4800, 1280, -1200, 4080)
TREE = {
    'LAHTI': ((6, 1, 1), {'LAHTI': 0, 'JALKARANTA': 1}),
    'NASTOLA': ((6, 1, 2), {'NASTOLA': 0, 'UUSIKYLÄ': 1}),          # merged into Lahti in 2016
    'TAMMERFORS': ((6, 1, 3), {'TAMMERFORS': 0, 'HERVANTA': 1}),   # the tree spells it in Swedish
}
CITY, SUBURB, MARKER = (60.98, 25.66), (61.00, 25.60), (60.99, 25.70)
RECORDS = [
    ('LAHTI', 'KAUPPAKATU', 0, *CITY),
    ('LAHTI', 'SALPAUSSELÄNTIE', 0, *CITY),
    ('LAHTI', 'SALPAUSSELÄNTIE', 1, *SUBURB),
    ('LAHTI', 'JALKARANNANTIE', 1, *SUBURB),
    ('LAHTI', 'METSÄTIE', 2, *MARKER),            # only under the no-settlement marker
    ('LAHTI', 'VANHATIE', 1, None, None),         # no parcel position
    ('NASTOLA', 'ASEMATIE', 0, 60.95, 25.93),
    ('NASTOLA', 'KYLÄTIE', 1, 60.97, 26.05),
    ('TAMMERFORS', 'HÄMEENKATU', 0, 61.50, 23.76),
    ('TAMMERFORS', 'HERVANNAN VALTAVÄYLÄ', 1, 61.45, 23.85),
]
MUNICIPALITIES = {398: ['Lahti', 'Lahti', 'Lahtis'], 837: ['Tampere', 'Tampere', 'Tammerfors']}


def row(street, svf, lat, lon, swe=''):
    return dict(street=street, street_swe=swe, svf=svf, lat=lat, lon=lon)



class Spellings(unittest.TestCase):
    def test_suffixes(self):
        self.assertEqual(settle.spellings('gmina Stargard'), ['Stargard (GMINA)', 'Stargard'])
        self.assertEqual(settle.spellings('Aabenraa Kommune'), ['Aabenraa', 'Aabenraa Kommune'])
        self.assertEqual(settle.spellings('Malmö kommun'), ['Malmö'])
        self.assertEqual(settle.spellings('Tierps kommun'), ['Tierps', 'Tierp'])
        self.assertEqual(settle.spellings('Vännäs kommun'), ['Vännäs', 'Vännä'])

    def test_a_swedish_kommun_finds_its_row(self):
        tree = {'TIERP': ((25, 1, 1), {}), 'VÄNNÄS': ((25, 1, 2), {}), 'MALMÖ': ((25, 1, 3), {})}
        S = settle.Settler(tree, [], {'0360': ['Tierps kommun'], '2460': ['Vännäs kommun'], '1280': ['Malmö kommun']},
                           settle.folder(V5))
        self.assertEqual(S.kunta_of, {360: 'TIERP', 2460: 'VÄNNÄS', 1280: 'MALMÖ'})
        settle.enough_named(S)

    def test_names_that_find_no_row_stop_the_build(self):
        tree = {'TIERP': ((25, 1, 1), {}), 'VÄNNÄS': ((25, 1, 2), {}), 'MALMÖ': ((25, 1, 3), {})}
        S = settle.Settler(tree, [], {'0360': ['Tierp municipality'], '1280': ['Malmo stad']}, settle.folder(V5))
        with self.assertRaises(SystemExit):
            settle.enough_named(S)

class RepeatedNames(unittest.TestCase):
    """Two rows of one name (Poland has OSIEK four times): the second's key carries its ladder."""
    SECOND = 'OSIEK' + settle.KUNTA_SEP + '6.2.9'
    TREE = {'OSIEK': ((6, 1, 4), {'OSIEK': 0}), SECOND: ((6, 2, 9), {'OSIEK': 0, 'LIPA': 1}),
            'LAHTI': ((6, 1, 1), {'LAHTI': 0})}
    RECORDS = [('OSIEK', 'POLNA', 0, 50.52, 21.44), (SECOND, 'POLNA', 0, 53.72, 18.49), (SECOND, 'LIPOWA', 1, 53.75, 18.52),
               ('LAHTI', 'KAUPPAKATU', 0, 60.98, 25.66)]
    NUMBERS = {1: ['Osiek'], 2: ['Osiek'], 3: ['Lahti']}

    def test_a_number_finds_its_own_row_of_the_name_by_position(self):
        S = settle.Settler(self.TREE, self.RECORDS, self.NUMBERS, settle.folder(V5))
        self.assertEqual(S.kunta_of, {3: 'LAHTI'}, 'the name alone does not say which OSIEK a number means')
        rows = [row('Polna', '1', 50.521, 21.441), row('Polna', '2', 53.721, 18.491), row('Lipowa', '2', 53.751, 18.521),
                row('Kauppakatu', '3', 60.98, 25.66)]
        out, home = S.assign(rows)
        self.assertEqual(S.among, {1: ['OSIEK', self.SECOND], 2: ['OSIEK', self.SECOND]}, 'both rows stand for either number')
        self.assertEqual(home, {}, 'a row whose name is shared is not one merged away')
        self.assertEqual([(k, s) for k, s, _kh, _h in out], [('OSIEK', 0), (self.SECOND, 0), (self.SECOND, 1), ('LAHTI', 0)])
        self.assertEqual([self.TREE[k][0] for k, *_ in out], [(6, 1, 4), (6, 2, 9), (6, 2, 9), (6, 1, 1)])


class SameNameMerged(unittest.TestCase):
    """Norway 2020: OS in Hordaland went into Bjørnafjorden with FUSA; OS in Hedmark is still there."""
    WEST = 'OS' + settle.KUNTA_SEP + '18.5.20'
    TREE = {'OS': ((18, 4, 12), {'OS': 0}), WEST: ((18, 5, 20), {'OSØYRO': 0}), 'FUSA': ((18, 5, 9), {'EIKELANDSOSEN': 0})}
    RECORDS = [('OS', 'RYTROA', 0, 62.50, 11.22), (WEST, 'BYVEGEN', 0, 60.19, 5.47), ('FUSA', 'LEITET', 0, 60.20, 5.63)]
    NUMBERS = {3430: ['Os'], 4624: ['Bjørnafjorden']}

    def test_the_merged_row_takes_the_addresses_around_it(self):
        S = settle.Settler(self.TREE, self.RECORDS, self.NUMBERS, settle.folder(V5))
        rows = [row('Byvegen', '4624', 60.191, 5.471), row('Leitet', '4624', 60.201, 5.631), row('Rytroa', '3430', 62.501, 11.221)]
        out, home = S.assign(rows)
        self.assertEqual(home, {self.WEST: 4624, 'FUSA': 4624})
        self.assertEqual([k for k, *_ in out], [self.WEST, 'FUSA', 'OS'])

    def test_a_row_with_its_own_number_near_is_not_merged(self):
        S = settle.Settler(self.TREE, self.RECORDS, {3430: ['Os'], 4623: ['Os']}, settle.folder(V5))
        out, home = S.assign([row('Byvegen', '4623', 60.191, 5.471), row('Rytroa', '3430', 62.501, 11.221)])
        self.assertEqual((home, [k for k, *_ in out]), ({'FUSA': 4623}, [self.WEST, 'OS']))


class Gmina(unittest.TestCase):
    """Poland: the boundary of a rural gmina is `gmina X` in OSM, X (GMINA) or X on the card."""
    TREE = {'LIPNO': ((6, 1, 1), {'LIPNO': 0}), 'LIPNO (GMINA)': ((6, 1, 2), {'WOLA': 0}), 'OSIEK': ((6, 1, 3), {'OSIEK': 0}),
            'BRESLAU': ((6, 1, 4), {'WROCLAW': 0})}
    RECORDS = [('LIPNO', 'POLNA', 0, 52.84, 19.17), ('LIPNO (GMINA)', 'POLNA', 0, 52.80, 19.10), ('OSIEK', 'POLNA', 0, 50.52, 21.44),
               ('BRESLAU', 'POLNA', 0, 51.11, 17.03)]
    NAMES = {'Lipno': ['Lipno'], 'gmina Lipno': ['gmina Lipno'], 'gmina Osiek': ['gmina Osiek'], 'Wrocław': ['Wrocław'],
             'gmina Nowa': ['gmina Nowa']}

    def test_the_card_spelling_of_a_gmina(self):
        S = settle.Settler(self.TREE, self.RECORDS, self.NAMES, settle.folder(V5))
        self.assertEqual(S.kunta_of, {'lipno': 'LIPNO', 'gmina osiek': 'OSIEK'})
        self.assertEqual(S.among, {'gmina lipno': ['LIPNO', 'LIPNO (GMINA)']}, 'either spelling may be the row elsewhere')
        out, _ = S.assign([row('Polna', 'gmina Lipno', 52.84, 19.17), row('Polna', 'Lipno', 52.80, 19.10)], boundary_keys=True)
        self.assertEqual([k for k, *_ in out], ['LIPNO (GMINA)', 'LIPNO'], 'the boundary decides, not the nearer record')

    def test_the_same_gmina_name_in_two_parts_of_the_country(self):
        # the card has the far rural gmina as a second LIPNO, with no (GMINA) row beside it
        far = 'LIPNO' + settle.KUNTA_SEP + '6.9.5'
        tree = dict(self.TREE, **{far: ((6, 9, 5), {'RADOMICE': 0})})
        records = self.RECORDS + [(far, 'POLNA', 0, 51.92, 16.57)]
        S = settle.Settler(tree, records, self.NAMES, settle.folder(V5))
        self.assertEqual(S.among['gmina lipno'], sorted(['LIPNO', 'LIPNO (GMINA)', far]))
        out, _ = S.assign([row('Polna', 'gmina Lipno', 51.921, 16.571), row('Polna', 'gmina Lipno', 52.84, 19.17),
                           row('Polna', 'Lipno', 52.841, 19.171)], boundary_keys=True)
        self.assertEqual([k for k, *_ in out], [far, 'LIPNO (GMINA)', 'LIPNO'])

    def test_a_boundary_no_row_is_named_after(self):
        rows = [row('Polna', 'Wrocław', 51.11, 17.03), row('Polna', 'gmina Nowa', 50.53, 21.45)]
        with self.assertRaises(SystemExit):
            settle.Settler(self.TREE, self.RECORDS, {'gmina Nowa': ['gmina Nowa']}, settle.folder(V5)).assign(
                [row('Polna', 'gmina Nowa', 54.5, 18.5)], boundary_keys=True)
        S = settle.Settler(self.TREE, self.RECORDS, self.NAMES, settle.folder(V5), town_first=True)
        out, home = S.assign(rows, boundary_keys=True)
        self.assertEqual(home, {'BRESLAU': 'wrocław'}, 'a row under another name is found as a merged one is: by its records')
        self.assertEqual([(k, kh) for k, _s, kh, _h in out], [('BRESLAU', settle.KUNTA_PATHS[0]), ('OSIEK', settle.KUNTA_PATHS[2])])


class Rules(unittest.TestCase):
    def setUp(self):
        self.fold = settle.folder(V5)
        self.S = settle.Settler(TREE, RECORDS, MUNICIPALITIES, self.fold)

    def assign(self, *rows):
        out, home = self.S.assign(list(rows))
        return out, home

    def test_kunta_by_number_on_any_of_its_names(self):
        self.assertEqual(self.S.kunta_of, {398: 'LAHTI', 837: 'TAMMERFORS'})
        self.assertEqual(self.S.merged, ['NASTOLA'])

    def test_one_factory_settlement_wins_over_position(self):
        out, _ = self.assign(row('Hämeenkatu', '837', 61.45, 23.85))
        self.assertEqual(out, [('TAMMERFORS', 0, 'a: municipality number', 'b: one factory settlement')])

    def test_boundary_name_matches_a_stock_alias_before_position(self):
        municipalities = {398: MUNICIPALITIES[398], 'Tampere': MUNICIPALITIES[837]}
        S = settle.Settler(TREE, RECORDS, municipalities, self.fold)
        out, _ = S.assign([row('Hämeenkatu', 'Tampere', *CITY)], boundary_keys=True)
        self.assertEqual(out[0][:2], ('TAMMERFORS', 0))

    def test_several_settlements_take_the_nearest_record_of_the_name(self):
        out, _ = self.assign(row('Salpausseläntie', '398', 61.001, 25.601), row('Salpausseläntie', '398', 60.979, 25.66))
        self.assertEqual([(k, s, h) for k, s, _, h in out],
                         [('LAHTI', 1, 'c: nearest same-name record'), ('LAHTI', 0, 'c: nearest same-name record')])

    def test_a_new_street_takes_the_nearest_record(self):
        out, _ = self.assign(row('Uusitie', '398', 61.0, 25.61), row('Uusitie', '398', 60.99, 25.69))
        # the marker record is nearer to the second, but d only picks a real settlement
        self.assertEqual([(s, h) for _, s, _, h in out], [(1, 'd: nearest factory record'), (0, 'd: nearest factory record')])

    def test_merged_kunta_by_position(self):
        out, home = self.assign(row('Uusitie', '398', 60.97, 26.04), row('Kauppakatu', '398', 60.981, 25.661))
        self.assertEqual(home, {'NASTOLA': 398})
        self.assertEqual(out, [('NASTOLA', 1, 'a: merged kunta by position', 'd: nearest factory record'),
                               ('LAHTI', 0, 'a: municipality number', 'b: one factory settlement')])

    def test_a_merged_kunta_keeps_the_streets_the_factory_gave_it(self):
        # Asematie is Nastola's, 15 km from this house; Lahti's records are nearer
        near_lahti = (60.96, 25.80)
        out, _ = self.assign(row('Asematie', '398', 60.95, 25.95), row('Uusitie', '398', *near_lahti),
                             row('Asematie', '398', *near_lahti))
        self.assertEqual([o[0] for o in out], ['NASTOLA', 'LAHTI', 'LAHTI'],
                         'the street decides within its reach, position beyond it')
        records = RECORDS + [('NASTOLA', 'RAJATIE', 0, *CITY), ('LAHTI', 'RAJATIE', 0, 60.9, 25.5)]
        S = settle.Settler(TREE, records, MUNICIPALITIES, self.fold)
        out, _ = S.assign([row('Rajatie', '398', 60.981, 25.661), row('Kauppakatu', '398', 60.981, 25.661)])
        self.assertEqual([o[:3] for o in out], [('NASTOLA', 0, 'a: merged kunta by position'),
                                                 ('LAHTI', 0, 'a: municipality number')])

    def test_a_merged_kunta_far_from_every_row_has_no_home(self):
        # rows of Tampere alone, 130 km from Nastola
        out, home = self.assign(row('Hämeenkatu', '837', 61.5, 23.76))
        self.assertEqual((home, out[0][:3]), ({}, ('TAMMERFORS', 0, 'a: municipality number')))

    def test_marker_and_unlocated_records_count_where_the_name_is(self):
        out, _ = self.assign(row('Metsätie', '398', 61.0, 25.6), row('Vanhatie', '398', 61.0, 25.6))
        self.assertEqual([s for _, s, _, _ in out], [2, 1])

    def test_swedish_name_finds_the_street(self):
        out, _ = self.assign(row('Hervantavägen', '837', 61.5, 23.76, swe='Hervannan valtaväylä'))
        self.assertEqual(out[0][1], 1)

    def test_no_number_goes_by_position_alone(self):
        out, _ = self.assign(row('Asematie', '', 60.951, 25.931))
        self.assertEqual(out, [('NASTOLA', 0, 'a: kunta by position only', 'b: one factory settlement')])

    def test_counts(self):
        rows = [row('Hämeenkatu', '837', 61.5, 23.76), row('Hämeenkatu', '837', 61.5, 23.77), row('Uusitie', '398', 61.0, 25.6)]
        out, _ = self.S.assign(rows)
        self.assertEqual(settle.counts(rows, out, self.fold),
                         {'a: municipality number': (3, 2), 'b: one factory settlement': (2, 1),
                          'd: nearest factory record': (1, 1)})


class Nested(unittest.TestCase):
    """The factory lists a village's links under the town around it as well."""
    RECORDS = [
        ('LAHTI', 'KYLÄTIE', 1, *SUBURB, 'k1'), ('LAHTI', 'KYLÄTIE', 0, *SUBURB, 'k1'),     # one link, under both
        ('LAHTI', 'KYLÄTIE', 0, *CITY, 'k2'),
        ('LAHTI', 'RANTATIE', 1, *SUBURB, 'r1'), ('LAHTI', 'RANTATIE', 0, *SUBURB, 'r1'),
        ('LAHTI', 'KAUPPAKATU', 0, *CITY, 'c1'),
    ]

    def extra(self, *rows):
        S = settle.Settler(TREE, self.RECORDS, MUNICIPALITIES, settle.folder(V5))
        out, _ = S.assign(list(rows))
        return [(s, more) for (_, s, _, _), more in zip(out, S.extra)]

    def test_a_street_the_factory_lists_under_both(self):
        self.assertEqual(self.extra(row('Kylätie', '398', 61.001, 25.601), row('Kylätie', '398', 60.981, 25.661)),
                         [(0, (1,)), (0, ())])

    def test_a_new_street_follows_the_links_around_it(self):
        self.assertEqual(self.extra(row('Uusitie', '398', 61.001, 25.601), row('Uusitie', '398', 60.981, 25.661)),
                         [(0, (1,)), (0, ())])

    def test_a_street_in_one_settlement_stays_there(self):
        self.assertEqual(self.extra(row('Kauppakatu', '398', 61.001, 25.601)), [(0, ())])

    def test_a_street_with_no_located_record_goes_to_both_too(self):
        # Aarhus on the 2014 card: CITY's 348 records have no position, 347 are under AARHUS C as well
        recs = [('LAHTI', 'TORIKATU', 0, None, None, 't1'), ('LAHTI', 'TORIKATU', 1, None, None, 't1'),
                ('LAHTI', 'ASEMAKATU', 0, None, None, 'a1'), ('LAHTI', 'ASEMAKATU', 1, None, None, 'a2')]
        S = settle.Settler(TREE, self.RECORDS + recs, MUNICIPALITIES, settle.folder(V5))
        out, _ = S.assign([row('Torikatu', '398', 60.981, 25.661), row('Asemakatu', '398', 60.981, 25.661)])
        self.assertEqual([(s, more) for (_, s, _, _), more in zip(out, S.extra)], [(0, (1,)), (0, ())])

    def test_records_without_links_add_nothing(self):
        S = settle.Settler(TREE, RECORDS, MUNICIPALITIES, settle.folder(V5))
        S.assign([row('Salpausseläntie', '398', 61.001, 25.601)])
        self.assertEqual(S.extra, [()])


class FromTheCard(unittest.TestCase):
    def test_area_tree(self):
        tree, labels = settle.area_tree(icode(), 246, 'latin-1')
        self.assertEqual(tree, {'JÄMSÄ': ((1, 1, 0), {}), 'JYVÄSKYLÄ': ((1, 1, 1), {'HAAPANIEMI': 0, 'JYVÄSKYLÄ': 1, 'PALOKKA': 2})})
        self.assertEqual(len(labels), 4)

    def test_factory_records_read_back(self):
        lat, lon = 62.24, 25.753
        la, lo = addre_io.parcel_words(lat, lon)
        ents = [dict(name='KAUPPAKATU', nums=[], ladder=(6, 1, 1, 2), link=dict(la=la, lo=lo, refs=addre_io.street_refs(10, 20))),
                dict(name='KOULUTIE', nums=[], ladder=(6, 1, 1, 3), link=dict(la=la, lo=lo, refs=addre_io.street_refs(10, 20))),
                dict(name='MUU', nums=[], ladder=(6, 1, 9, 0), link=dict(la=la, lo=lo, refs=addre_io.street_refs(10, 20)))]
        out, _, _ = addr_links.addre_mixed(ents, lambda e: e['ladder'], addr_links.word_keys,
                                           frames.addre_prefix(BOUNDS, '14/04/12/01', V5), frames.addre_df(V5),
                                           6, 3, fmt=V5)
        tree = {'JYVÄSKYLÄ': ((6, 1, 1), {'A': 0, 'B': 1, 'C': 2})}
        got = settle.factory_records(addre_io.Addre(out), V5, tree)
        self.assertEqual([g[:3] for g in got], [('JYVÄSKYLÄ', 'KAUPPAKATU', 2), ('JYVÄSKYLÄ', 'KOULUTIE', 3)])
        self.assertEqual({g[5] for g in got}, {(la, lo, ((2, 0x40, 10), (3, 0x40, 20)))})
        for g in got:     # the parcel centre, within half a parcel of the point
            self.assertLess(abs(g[3] - lat), 1 / 96)
            self.assertLess(abs(g[4] - lon), 1 / 64)


class TestNearestOnTheGround(unittest.TestCase):
    """The nearest of two points is the nearer one on the ground, wherever the data lies."""
    PLACES = (('Jyväskylä', 25.75, 62.24), ('Lisbon', -9.14, 38.72), ('Reykjavik', -21.90, 64.10), ('Tromsø', 18.96, 69.65))

    @staticmethod
    def offset(p, east_m, north_m):
        return p[0] + east_m / (111320 * math.cos(math.radians(p[1]))), p[1] + north_m / 111320

    def pairs(self):
        """(place, here, the nearer point, the farther point): 424 m against 566 m, then 400 m against 500 m."""
        for name, lon, lat in self.PLACES:
            here = (lon, lat)
            yield name, here, self.offset(here, 300, 300), self.offset(here, -400, 400)
            yield name, here, self.offset(here, -300, 300), self.offset(here, 400, 400)
            yield name, here, self.offset(here, 0, 400), self.offset(here, 500, 0)
            yield name, here, self.offset(here, 400, 0), self.offset(here, 0, 500)

    def test_addr_links_nearest(self):
        for name, here, a, b in self.pairs():
            got = int(addr_links.nearest([here[0]], [here[1]], [b[0], a[0]], [b[1], a[1]])[0])
            self.assertEqual(got, 1, name)

    def test_settle_centres(self):
        for name, here, a, b in self.pairs():
            cen = settle.Centres([(a[1], a[0], 'near'), (b[1], b[0], 'far')])
            self.assertEqual(cen.nearest([here[1]], [here[0]])[0], 'near', name)

    def test_point_ladders(self):
        import build_point
        for name, here, a, b in self.pairs():
            fields = []
            for (lon, lat), lv in ((a, 'near'), (b, 'far')):
                la, lo, y, x = addre_io.parcel_point(lat, lon)
                fields.append(dict(lat=la, lon=lo, xw=0x800 | x, y=y, levels=lv))
            self.assertEqual(build_point.Ladders(fields)(here[1], here[0]), 'near', name)


if __name__ == '__main__':
    unittest.main()
