#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The country of a road, way by way, in a cell that holds the roads of two countries.

    python3 -m unittest tests.test_road_country -v

Measured on the 45 tiles of the 2014 QY7 card: a section-2 record lists every country of its
parcel in rising order (12,390 of 12,390 border records), the road-shape record carries the
first two at words 20 and 21 (956,198 of 956,198 records with both), and each shape's names
item has the country of its own road.
"""
import json
import contextlib, hashlib, io, json, os, struct, sys, tempfile, unittest, warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import addr_resolve, clarion_bg, clarion_profile, clarion_rd, fa_encode, inter_resolve, osm_roads, poi_point
import rd_build, rd_check, rd_encode, roads_join, shape_index

try:
    import osmium, shapely
except ImportError:
    osmium = shapely = None

CELL = 'B60R050R'      # Tornio and Haparanda
FI, SE = 246, 752
# sha256 over every record of ways() at levels 1 and 2, taken with the code before a way could
# name its country
BEFORE = 'bd1bae41bdee93dc104c9c46db0c749fcde654a5336c92f3f4d21d56a6e4a0be'


def ways(fi=None, se=None):
    a = dict(id=1, hw='primary', name='Hallituskatu', ref='29', dir=0, maxspeed='50',
             nodes=[(24.160, 65.846), (24.150, 65.846), (24.146, 65.8465)])
    b = dict(id=2, hw='primary', name='Storgatan', ref='E4', dir=0, maxspeed='50',
             nodes=[(24.146, 65.8465), (24.140, 65.847), (24.130, 65.847)])
    c = dict(id=3, hw='residential', name='Rantakatu', ref=None, dir=0, nodes=[(24.150, 65.846), (24.150, 65.850)])
    if fi: a['country'] = c['country'] = fi
    if se: b['country'] = se
    return [a, b, c]


def encode(w, level):
    return rd_build.encode_parcels(rd_build.build_graphs(w, CELL, level, True), level)


def digest(w):
    h = hashlib.sha256()
    for level in (1, 2):
        recs = encode(w, level)
        for pc in sorted(recs):
            for part in recs[pc]: h.update(repr(part).encode())
    return h.hexdigest()


def item_countries(section):
    """Word 5 of each names item, in shape order."""
    h = struct.unpack_from('>12H', section)
    sub = section[4 * h[4]:]; o = 16; out = []
    for _ in range(struct.unpack_from('>H', sub, 2)[0]):
        it = struct.unpack_from('>9H', sub, o)
        out.append(it[5]); o += 2 * it[1]
    return out


class TestRoadCountry(unittest.TestCase):
    def setUp(self):
        self.was = [(m, k, getattr(m, k)) for m, ks in ((rd_build, ('ORIGIN', 'COUNTRY', 'SPEED_UNIT', 'FMT')), (rd_encode, ('FMT',)),
                                                        (fa_encode, ('FMT', 'LIFT_SECONDARY', 'LIFT_ROUTES'))) for k in ks]
        rd_build.use_profile(clarion_profile.load(str(ROOT / 'profiles' / 'finland.toml')))

    def tearDown(self):
        for m, k, v in self.was: setattr(m, k, v)

    def test_one_country_writes_the_bytes_it_did(self):
        self.assertEqual(digest(ways()), BEFORE)
        self.assertEqual(digest(ways(fi=FI, se=FI)), BEFORE, 'ways that name the profile\'s country change nothing')

    def test_a_border_parcel_lists_both_countries(self):
        recs = encode(ways(FI, SE), 1); alone = encode(ways(), 1)
        seen = {}
        for pc, (graph, _, shapes, _, section) in recs.items():
            rec = clarion_rd.parse_record(graph)
            seen[tuple(rec['countries'])] = pc
            self.assertEqual(rec['pairs'][0][0], 26 + len(rec['countries']), 'unit 0 starts after the list')
            self.assertEqual(rd_check.check(graph, 1), rd_check.check(alone[pc][0], 1), 'the body reads as it did')
            self.assertEqual(graph[54 + 2 * (len(rec['countries']) - 1):], alone[pc][0][54:], 'and is the same body')
            w = struct.unpack_from('>22H', shapes)
            self.assertEqual([c for c in w[20:22] if c], list(rec['countries']))
            self.assertEqual(sorted(set(item_countries(section))), list(rec['countries']))
        self.assertIn((FI, SE), seen)
        self.assertIn((FI,), seen, 'a parcel with one country\'s roads keeps the one-word list')
        _, _, _, _, section = recs[seen[(FI, SE)]]
        self.assertEqual(sorted(item_countries(section)), [FI, FI, SE], 'each shape has its own road\'s country')

    def test_level_2_carries_the_list_in_both_parts(self):
        (graph, partb, shapes, _, section), = encode(ways(FI, SE), 2).values()
        for part in (graph, partb):
            self.assertEqual(struct.unpack_from('>2H', part, 52), (FI, SE))
        self.assertEqual(struct.unpack_from('>II', partb, 20), (28, (len(partb) - 56) // 2))
        self.assertEqual(struct.unpack_from('>22H', shapes)[20:22], (FI, SE))
        self.assertEqual(sorted(item_countries(section)), [FI, FI, SE])

    def test_a_shape_stops_at_the_border(self):
        """One street, same name and class on both sides: one shape in one country, two across a border."""
        def street(se):
            a = dict(id=1, hw='residential', name='Krannikatu', ref=None, dir=0, nodes=[(24.150, 65.846), (24.148, 65.846)])
            b = dict(id=2, hw='residential', name='Krannikatu', ref=None, dir=0, nodes=[(24.148, 65.846), (24.146, 65.846)])
            side = dict(id=3, hw='residential', name='Sivukatu', ref=None, dir=0, nodes=[(24.148, 65.846), (24.148, 65.847)])
            a['country'] = side['country'] = FI; b['country'] = se
            return [a, b, side]
        for se, want in ((FI, [FI, FI]), (SE, [FI, FI, SE])):
            (_, _, _, _, section), = encode(street(se), 1).values()
            self.assertEqual(sorted(item_countries(section)), want)

    def test_a_neighbours_road_takes_its_own_area_codes(self):
        pc = (98, 948, 24, 4)
        old = rd_build.AREA_BASE, dict(rd_build.AREA_OTHER)
        try:
            rd_build.AREA_BASE = {(1,) + pc: (6, 2, 4)}
            rd_build.AREA_OTHER[SE] = {(1,) + pc: (9, 1, 7)}
            rd_build.STATE.area_grid = None; rd_build.STATE.area_grids.clear()
            self.assertEqual(rd_build.area_of(1, pc), (6, 2, 4))
            self.assertEqual(rd_build.area_of(1, pc, country=SE), (9, 1, 7))
            self.assertEqual(rd_build.area_of(1, pc, country=578), (0, 0, 0), 'no codes read for that country')
            recs = encode(ways(FI, SE), 1)
            section = recs[pc][4]
            h = struct.unpack_from('>12H', section); sub = section[4 * h[4]:]
            items = [struct.unpack_from('>9H', sub, 16 + 18 * i) for i in range(struct.unpack_from('>H', sub, 2)[0])]
            self.assertEqual(sorted((it[5], it[6:9]) for it in items), [(FI, (6, 2, 4)), (FI, (6, 2, 4)), (SE, (9, 1, 7))])
        finally:
            rd_build.AREA_BASE = old[0]
            rd_build.AREA_OTHER.clear(); rd_build.AREA_OTHER.update(old[1])
            rd_build.STATE.area_grid = None; rd_build.STATE.area_grids.clear()


    def test_the_source_tiles_countries_join_the_list(self):
        """The factory lists a parcel's countries, with a road there or not (B68R050R: 42 of 134)."""
        pc = (98, 948, 24, 5)      # Finnish roads only
        try:
            rd_build.PARCEL_COUNTRIES = {(1,) + pc: [FI, SE], (1, 98, 948, 24, 4): [FI, 578, SE]}
            recs = encode(ways(FI, SE), 1)
        finally:
            rd_build.PARCEL_COUNTRIES = None
        self.assertEqual(clarion_rd.parse_record(recs[pc][0])['countries'], [FI, SE])
        self.assertEqual(struct.unpack_from('>22H', recs[pc][2])[20:22], (FI, SE))
        self.assertEqual(set(item_countries(recs[pc][4])), {FI})
        graph, _, shapes, _, _ = recs[(98, 948, 24, 4)]
        self.assertEqual(clarion_rd.parse_record(graph)['countries'], [FI, 578, SE])
        self.assertEqual(clarion_rd.parse_record(graph)['pairs'][0][0], 29)

    def test_a_third_country_follows_word_21_and_moves_the_unit(self):
        """B50R058R: 208 616 752 then a zero, unit at dword 12; 208 440 616 752 the same."""
        nodes, chains = [(100, 100), (300, 300)], [[(1, 0, 1, [])]]
        one, _ = fa_encode.build_record(1, 98, 948, 24, 4, nodes, chains, country=FI)
        for codes, extra in (([208, 616, 752], (752, 0)), ([208, 440, 616, 752], (616, 752))):
            plain, _ = fa_encode.build_record(1, 98, 948, 24, 4, nodes, chains, country=codes)
            w = struct.unpack_from('>24H', plain)
            self.assertEqual((w[7], w[20], w[21], w[22:24]), (12, codes[0], codes[1], extra))
            self.assertEqual(plain[48:], one[44:], 'the unit is the same, four bytes on')
            self.assertEqual(fa_encode.LAST.index['unit'], 24)
            self.assertEqual(len(fa_encode.parse_record(plain, 1)[2]), 1)


@unittest.skipUnless(shapely, 'needs shapely')
class TestCutAtBorder(unittest.TestCase):
    def setUp(self):
        self.inside, self.cross = osm_roads.predicates(shapely.box(0, 0, 1, 1))

    def runs(self, pts, tags=None, hw='primary', at_border=True):
        return osm_roads.way_runs(pts, tags or {}, hw, self.inside, self.cross, shapely.box(0, 0, 1, 1), at_border=at_border)

    def test_a_bridge_and_a_ferry_end_at_the_border(self):
        pts = [(0.5, 0.5), (0.9, 0.5), (1.3, 0.5)]
        for tags, hw in (({'bridge': 'yes'}, 'motorway'), ({'tunnel': 'yes'}, 'primary'), ({}, 'ferry')):
            self.assertEqual(self.runs(pts, tags, hw, at_border=False), ([pts], hw == 'ferry' and 'ferry kept whole' or 'tunnel or bridge kept whole'))
            self.assertEqual(self.runs(pts, tags, hw), ([[(0.5, 0.5), (0.9, 0.5), (1.0, 0.5)]], 'cut at the border'))

    def test_a_way_that_leaves_and_comes_back_is_cut_both_times(self):
        pts = [(0.5, 0.2), (1.2, 0.2), (1.2, 0.8), (0.5, 0.8)]
        self.assertEqual(self.runs(pts, at_border=False)[0], [pts])
        self.assertEqual(self.runs(pts)[0], [[(0.5, 0.2), (1.0, 0.2)], [(1.0, 0.8), (0.5, 0.8)]])

    def test_a_point_on_the_border_is_not_doubled(self):
        self.assertEqual(self.runs([(0.5, 0.5), (1.0, 0.5), (1.5, 0.5)])[0], [[(0.5, 0.5), (1.0, 0.5)]])
        self.assertEqual(self.runs([(1.5, 0.5), (1.0, 0.5), (0.5, 0.5)])[0], [[(1.0, 0.5), (0.5, 0.5)]])

    def test_a_way_inside_is_whole(self):
        pts = [(0.1, 0.1), (0.9, 0.9)]
        self.assertEqual(self.runs(pts), ([pts], None))
        self.assertEqual(self.runs([(1.5, 0.5), (1.8, 0.5)]), ([], 'outside'))

    @unittest.skipUnless(osmium, 'needs pyosmium')
    def test_the_tool_stamps_the_country_and_cuts(self):
        with tempfile.TemporaryDirectory() as d:
            pbf, out = os.path.join(d, 'x.osm.pbf'), os.path.join(d, 'roads.json')
            with osmium.SimpleWriter(pbf) as w:
                for i, lon in enumerate((24.10, 24.14, 24.18), 1):
                    w.add_node(osmium.osm.mutable.Node(id=i, location=(lon, 65.85)))
                w.add_way(osmium.osm.mutable.Way(id=7, nodes=[1, 2, 3], tags={'highway': 'primary', 'bridge': 'yes', 'name': 'Silta'}))
            args = [pbf, out, '--public', '--box', '24.0,65.0,24.15,66.0']
            def run(more=()):
                with contextlib.redirect_stdout(io.StringIO()), warnings.catch_warnings():
                    warnings.simplefilter('ignore', ResourceWarning)
                    osm_roads.main(args + list(more))
                with open(out) as f: return json.load(f)
            plain = run()
            self.assertEqual([(len(w['nodes']), 'country' in w) for w in plain], [(3, False)], 'as before: whole, no country')
            (way,) = run(['--country', str(SE), '--cut-at-border'])
            self.assertEqual(way['country'], SE)
            self.assertEqual([round(x, 6) for x, _ in way['nodes']], [24.10, 24.14, 24.15])


class TestJoin(unittest.TestCase):
    def test_two_sets_meet_at_the_border_point(self):
        fi = [dict(id=7, hw='primary', country=FI, nodes=[[24.15, 65.85], [24.18, 65.85]]),
              dict(id=8, hw='residential', country=FI, nodes=[[24.18, 65.85], [24.18, 65.86]])]
        se = [dict(id=7, hw='primary', country=SE, nodes=[[24.10, 65.85], [24.15, 65.85]])]
        ways, report = roads_join.join([fi, se])
        self.assertEqual([(w['id'], w['country']) for w in ways], [(7, FI), (8, FI), (7, SE)])
        self.assertIn('1 ways lie in more than one country, 1 border points where their pieces meet', report)
        again, report = roads_join.join([fi, se, fi])
        self.assertEqual(len(again), 3)
        self.assertIn('2 pieces left out, already in an earlier set', report)

    def test_a_way_without_a_country_is_refused(self):
        with self.assertRaises(SystemExit):
            roads_join.join([[dict(id=1, hw='primary', nodes=[[0, 0], [1, 1]])]])


class TestSearchKeepsToItsCountry(unittest.TestCase):
    """A country's search files point only at its own roads in a cell it shares."""
    PC = (98, 948, 24, 4)

    class Card:
        def __init__(self, recs, country=None):
            self.recs, self.codec, self.styled, self.country = recs, {'T': 'latin-1'}, {'T': False}, country

        def records(self, row, col):
            return 'T', self.recs

    def setUp(self):
        self.was = [(m, k, getattr(m, k)) for m, ks in ((rd_build, ('ORIGIN', 'COUNTRY', 'SPEED_UNIT', 'FMT')), (rd_encode, ('FMT',)),
                                                        (fa_encode, ('FMT', 'LIFT_SECONDARY', 'LIFT_ROUTES'))) for k in ks]
        rd_build.use_profile(clarion_profile.load(str(ROOT / 'profiles' / 'finland.toml')))
        _, _, self.plain, _, section = encode(ways(FI, SE), 1)[self.PC]
        # a background record with nothing but the names section, as place_shapes leaves it
        self.bg = struct.pack('>22H', *[0, 0, 0xfa0, 0, 0, 0, 0, 0xffff, 0, 0xffff, 0, 11, len(section) // 4] + [0xffff, 0] * 3 + [0, FI, SE]) + section
        self.code, self.unit, self.shapes = shape_index.shapes_of(self.plain, self.bg, 'latin-1')
        self.recs = {self.code: (self.plain, self.bg)}

    def tearDown(self):
        for m, k, v in self.was: setattr(m, k, v)
        poi_point.OWN = None; poi_point._SEGMENTS.clear()

    def test_each_shape_reads_its_country_off_the_tile(self):
        self.assertEqual(sorted(s['country'] for s in self.shapes), [FI, FI, SE])
        self.assertEqual({s['country'] for s in shape_index.own(self.shapes, FI)}, {FI})
        self.assertEqual(len(shape_index.own(self.shapes, None)), 3)
        self.assertEqual([s['country'] for s in shape_index.shapes_of(self.plain, None)[2]], [None] * 3)
        self.assertEqual(len(shape_index.own(shape_index.shapes_of(self.plain, None)[2], FI)), 3, 'no country named: its own')

    def groups(self, country):
        s = next(s for s in self.shapes if s['country'] == country)
        a, b = sorted(s['points'])[:2]
        return [(2, 0x40, a - self.unit), (3, 0x40 if s['points'][b][0] != 'vertex' else 0, b - self.unit)]

    def test_an_address_on_the_neighbours_road_fails(self):
        def bad(country, land):
            rec = dict(lat=self.code[0], lon=self.code[1], refs=self.groups(country))
            return [b for b in addr_resolve.resolve(self.Card(self.recs, land), rec, 'X')[1] if 'country' in b]
        self.assertEqual(bad(FI, FI), [])
        self.assertEqual(len(bad(SE, FI)), 2)
        self.assertEqual(bad(SE, None), [], 'without --country the check is as it was')

    def test_a_crossing_counts_only_the_countrys_streets(self):
        every = inter_resolve.Nodes(self.Card(self.recs))(*self.code)
        own = inter_resolve.Nodes(self.Card(self.recs, FI))(*self.code)
        self.assertIn('STORGATAN', set().union(*every.values()))
        self.assertEqual(set().union(*own.values()), {'HALLITUSKATU', 'RANTAKATU'})

    def test_a_place_takes_the_nearest_road_of_its_country(self):
        se = next(s for s in self.shapes if s['country'] == SE)
        w = struct.unpack('>%dH' % (len(self.plain) // 2), self.plain)
        a, b = sorted(se['points'])[:2]
        x, y = ((w[a] & 0x7ff) + (w[b] & 0x7ff)) / 2, ((w[a + 1] & 0x7ff) + (w[b + 1] & 0x7ff)) / 2     # on the Swedish road
        def shape_at():
            poi_point._SEGMENTS.clear()
            refs, _ = poi_point.nearest_link_refs(self.plain, self.bg, x, y, 65.85)
            at = self.unit + refs[0][2]
            return next(s['country'] for s in self.shapes if s['at'] <= at < s['at'] + s['length'])
        self.assertEqual(shape_at(), SE)
        poi_point.OWN = FI
        self.assertEqual(shape_at(), FI)

    def test_a_folder_stands_in_for_a_card(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, 'REFER001'))
            with open(os.path.join(d, 'REFER001', 'INTER007.DAT'), 'wb') as f: f.write(b'abc')
            card = addr_resolve.Card(d, FI)
            self.assertEqual((sorted(card.files), card.read('REFER001/INTER007.DAT'), card.country), (['REFER001/INTER007.DAT'], b'abc', FI))


if __name__ == '__main__':
    unittest.main()


class TestPoisKeepToTheCountry(unittest.TestCase):
    """The point step hands the POI extract its area's relations, on a one-country build too."""

    def test_point_step_passes_the_relations(self):
        import tempfile
        from unittest import mock
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
        import build
        import clarion_profile
        P = clarion_profile.load('finland')
        P.build['point'] = True
        with tempfile.TemporaryDirectory() as d:
            base, osm = os.path.join(d, 'b.img'), os.path.join(d, 'x.osm.pbf')
            for f in (base, osm):
                open(f, 'wb').close()
            plan = dict(build.area_steps(P, P.path, base, os.path.join(d, 'o.img'), d, 'finland', osm))
            os.makedirs(os.path.join(d, 'factory'))
            st = os.stat(base)
            with open(os.path.join(d, 'factory', '.base'), 'w') as f:
                f.write('%s %d %d' % (base, st.st_size, st.st_mtime_ns))
            seen = []
            with mock.patch.object(build, 'run', lambda *args, **kw: seen.append(args)):
                plan['point']()
        runs = [a for a in seen if a[0].endswith('extract_pois.py')]
        self.assertEqual(len(runs), 1)
        want = ','.join(map(str, P.areas['finland']['relations']))
        self.assertEqual(runs[0][runs[0].index('--relations') + 1], want)


class TestFerryWater(unittest.TestCase):
    """A ferry through waters no listed country owns stays whole between two listed pieces."""

    def way(self, wid, nodes, country=None, hw='ferry'):
        w = dict(id=wid, hw=hw, nodes=[list(p) for p in nodes])
        w.update(dict(country=country) if country else dict(water=True))
        return w

    def quay(self, wid, p, country):
        """A road that ends where a ferry lands."""
        return self.way(wid, [p, (p[0], p[1] + 0.01)], country, hw='primary')

    def ferries(self, ways):
        return [w for w in ways if w['hw'] == 'ferry']

    def test_stretches_past_the_edge_are_what_cut_leaves(self):
        inside = lambda p: p[0] <= 1
        cross = lambda a, b: (1.0, 0.0)
        pts = [(0.0, 0.0), (0.5, 0.0), (2.0, 0.0), (3.0, 0.0)]
        self.assertEqual(osm_roads.cut(pts, inside, cross), [[(0.0, 0.0), (0.5, 0.0), (1.0, 0.0)]])
        self.assertEqual(osm_roads.water_runs(pts, inside, cross), [[(1.0, 0.0), (2.0, 0.0), (3.0, 0.0)]])

    def test_the_middle_stays_and_the_tail_to_an_unlisted_shore_goes(self):
        line = [(float(x), 60.0) for x in range(7)]
        fi = [self.quay(8, line[0], 246), self.way(1, line[:2], 246), self.way(1, line[1:])]
        se = [self.quay(9, (4.5, 60.0), 752), self.way(1, [(3.5, 60.0), (4.0, 60.0), (4.5, 60.0)], 752),
              self.way(1, line[:4] + [(3.5, 60.0)]), self.way(1, [(4.5, 60.0)] + line[5:])]
        ways, report = roads_join.join([fi, se])
        self.assertFalse([w for w in ways if w.get('water')])
        got = sorted((w['country'], [tuple(p) for p in w['nodes']]) for w in self.ferries(ways))
        self.assertEqual(got, [(246, line[:2]), (752, line[1:4] + [(3.5, 60.0)]),
                               (752, [(3.5, 60.0), (4.0, 60.0), (4.5, 60.0)])])
        self.assertIn('ferry water: 2 stretches in no listed country, 1 kept (1 to country 752), 1 dropped', report)

    def test_the_nearer_shore_names_the_country(self):
        line = [(20.0, 60.0), (20.1, 60.0), (22.0, 60.0), (23.0, 60.0)]
        fi = [self.quay(8, line[-1], 246), self.way(1, line[2:], 246), self.way(1, line[:3])]
        se = [self.way(1, line[:1] + [(19.0, 60.0)], 752, hw='primary')]
        ways, _ = roads_join.join([se, fi])
        self.assertEqual([w['country'] for w in ways if w['hw'] == 'ferry' and len(w['nodes']) == 3], [752])

    def test_a_ferry_to_an_unlisted_country_is_dropped(self):
        fi = [self.quay(8, (24.0, 60.0), 246), self.way(1, [(24.0, 60.0), (24.0, 59.9)], 246),
              self.way(1, [(24.0, 59.9), (24.5, 59.5)])]
        ways, report = roads_join.join([fi])
        self.assertEqual([w['id'] for w in ways], [8], 'its piece from the quay to the border leads nowhere')
        self.assertIn('ferry water: 1 stretches in no listed country, 0 kept (none), 1 dropped', report)
        self.assertIn('ferry: 1 pieces left out, on no line from road to road', report)

    def test_a_ferry_stays_only_from_road_to_road(self):
        # SCAN-004: Klaipeda to Kiel past Bornholm, Vuosaari's two lines on one pier, Helsinki to the border
        a, b, c, d = (24.0, 60.0), (24.5, 60.0), (25.0, 60.0), (25.5, 60.0)
        roads = [self.quay(1, a, 246), self.quay(2, b, 246)]
        crossing, call = self.way(10, [a, b], 246), self.way(11, [b, c], 246)
        through = self.way(12, [(14.5, 54.9), (15.5, 55.0)], 208)
        pier = [self.way(13, [d, (25.4, 59.9)], 246), self.way(14, [(25.6, 59.9), d], 246)]
        e, f, g = (26.0, 60.0), (26.5, 60.0), (26.2, 59.9)
        ring = [self.way(15, [e, f], 246), self.way(16, [f, g], 246), self.way(17, [g, e], 246)]    # they hold only each other
        ways, report = roads_join.join([roads + [crossing, call, through] + pier + ring])
        self.assertEqual([w['id'] for w in self.ferries(ways)], [10])
        self.assertIn('ferry: 7 pieces left out, on no line from road to road', report)
        plan = {}
        roads_join.join([roads + [crossing, call, through] + pier + ring], decided=plan)
        self.assertEqual(sorted(k[0] for k in plan['gone']), [11, 12, 13, 14, 15, 16, 17])

    def test_a_ferry_between_two_quays_by_way_of_another_stays(self):
        a, b, c = (24.0, 60.0), (24.5, 60.0), (25.0, 60.0)
        ways = [self.quay(1, a, 246), self.quay(2, c, 246), self.way(10, [a, b], 246), self.way(11, [b, c], 246)]
        self.assertEqual(roads_join.adrift(ways), set())
        self.assertEqual(roads_join.adrift(ways[1:]), {1, 2}, 'with one quay gone neither runs from road to road')

    def test_a_stretch_through_a_cell_that_is_not_built_goes_with_what_it_strands(self):
        # Travemünde to Helsinki: Finnish waters, open sea across B50R050R, Swedish waters, open sea, Swedish waters
        line = [(23.0, 59.6), (21.0, 58.7), (19.4, 57.5), (18.1, 56.7), (16.8, 56.1), (15.7, 55.7)]
        quay = self.way(9, [(25.0, 60.2), (25.1, 60.2)], 246, hw='primary')
        fi = [quay, self.way(1, [(25.0, 60.2), line[0]], 246), self.way(1, line)]
        se = [self.quay(8, line[-1], 752), self.way(1, line[2:4], 752), self.way(1, line[4:], 752),
              self.way(1, [(25.0, 60.2)] + line[:3]), self.way(1, line[3:5])]
        ways, report = roads_join.join([fi, se])
        self.assertEqual(len([w for w in ways if w['id'] == 1]), 5, 'with no cells named the crossing is whole')
        ways, report = roads_join.join([fi, se], ['B58R050R', 'B50R058R'])
        self.assertEqual([w for w in ways if w['id'] == 1], [])
        self.assertIn('ferry water: 1 ferries with a stretch through a cell that is not built, left out', report)
        self.assertIn('ferry: 4 pieces left out, on no line from road to road', report)
        ways, _ = roads_join.join([fi, se], ['B58R050R', 'B50R058R', 'B50R050R'])
        self.assertEqual(len([w for w in ways if w['id'] == 1]), 5, 'every cell on its way is built')

    def test_a_cell_of_one_country_drops_what_the_whole_join_dropped(self):
        line = [(23.0, 59.6), (21.0, 58.7), (19.4, 57.5), (18.1, 56.7), (16.8, 56.1), (15.7, 55.7)]
        quay = self.way(9, [(25.0, 60.2), (25.1, 60.2)], 246, hw='primary')
        fi = [quay, self.way(1, [(25.0, 60.2), line[0]], 246), self.way(1, line)]
        se = [self.quay(8, line[-1], 752), self.way(1, line[2:4], 752), self.way(1, line[4:], 752),
              self.way(1, [(25.0, 60.2)] + line[:3]), self.way(1, line[3:5])]
        plan = {}
        roads_join.join([fi, se], ['B58R050R', 'B50R058R'], decided=plan)
        self.assertEqual(len(plan['gone']), 4)
        alone, _ = roads_join.join([se], plan=dict(water=[], gone=[]))
        self.assertEqual(len([w for w in alone if w['id'] == 1]), 2, 'a cell\'s join decides nothing about a ferry')
        part = roads_join.near(json.loads(json.dumps(plan)), (15.0, 55.0, 20.0, 58.0), 1.0)
        ways, report = roads_join.join([se], plan=part)
        self.assertEqual([w for w in ways if w['id'] == 1], [])
        self.assertIn('ferry water: 3 pieces the whole join dropped are left out', report)

    def test_a_ferry_drawn_twice_is_one_crossing(self):
        a = self.way(1, [(5.0, 59.0), (5.05, 59.02), (5.1, 59.0)], 578)
        b = self.way(2, [(5.1, 59.0), (5.05, 59.03), (5.0, 59.0)], 578)
        c = self.way(3, [(5.0, 59.0), (5.2, 59.1)], 578)
        quays = [self.quay(7 + k, q, 578) for k, q in enumerate([(5.0, 59.0), (5.1, 59.0), (5.2, 59.1)])]
        ways, report = roads_join.join([[a, b, c] + quays])
        self.assertEqual(sorted(w['id'] for w in self.ferries(ways)), [1, 3])
        self.assertIn('1 ferry pieces left out, between the same two points as another ferry way', report)

    def test_a_crowded_quay_keeps_its_shortest_legs(self):
        hub = (5.88, 59.17)
        legs = [self.way(10 + k, [hub, (5.88 + 0.01 * (k + 1), 59.2 + 0.01 * k)], 578) for k in range(8)]
        legs += [self.quay(20 + k, w['nodes'][1], 578) for k, w in enumerate(legs)] + [self.quay(30, hub, 578)]
        ways, report = roads_join.join([legs])
        self.assertEqual(sorted(w['id'] for w in self.ferries(ways)), list(range(10, 16)))
        self.assertIn('ferry: 2 ways left out at quays with more than 6 ferry ends', report)
        plan = {}
        roads_join.join([legs], decided=plan)
        self.assertEqual(sorted(k[0] for k in plan['gone']), [16, 17])

    def test_a_set_without_water_joins_as_before(self):
        a = [self.way(1, [(0.0, 0.0), (1.0, 0.0)], 246, hw='primary')]
        self.assertEqual(roads_join.join([a])[1], ['country 246: 1 pieces',
                                                   '0 ways lie in more than one country, 0 border points where their pieces meet'])


class TestFerryChangesWayAtSea(TestFerryWater):
    def test_two_ways_meeting_off_a_listed_shore_are_dropped(self):
        out = [self.way(1, [(24.0, 60.0), (24.0, 59.9)], 246), self.way(1, [(24.0, 59.9), (24.5, 59.5)])]
        back = [self.way(2, [(24.01, 59.9), (24.01, 60.0)], 246), self.way(2, [(24.5, 59.5), (24.01, 59.9)])]
        quays = [self.quay(8, (24.0, 60.0), 246), self.quay(9, (24.01, 60.0), 246)]
        ways, report = roads_join.join([out + back + quays])
        self.assertEqual(self.ferries(ways), [])
        self.assertIn('ferry water: 2 stretches in no listed country, 0 kept (none), 2 dropped', report)
        self.assertIn('ferry: 2 pieces left out, on no line from road to road', report)


class TestJoinedBuild(unittest.TestCase):
    """build.py --join: one card from the roads of two countries."""

    def plan(self, d):
        sys.path.insert(0, str(ROOT))
        import build
        fi, se = clarion_profile.load('finland'), clarion_profile.load('sweden')
        plan = build.area_steps(fi, fi.path, '/b.img', os.path.join(d, 'o.img'), d, 'finland', '/fi.pbf',
                                partners=[(se, se.path, '/se.pbf', None, {})])
        return build, fi, se, plan

    def runs(self, build, step):
        from unittest import mock
        seen = []
        with mock.patch.object(build, 'run', lambda *a, **kw: seen.append([str(x) for x in a])), \
                mock.patch.object(os.path, 'exists', lambda p: True):
            step()
        return seen

    def test_each_country_keeps_its_search_steps(self):
        with tempfile.TemporaryDirectory() as d:
            names = [n for n, _ in self.plan(d)[3]]
        at = names.index
        self.assertLess(at('frway'), at('sweden.addr'))
        self.assertLess(at('sweden.point'), at('master'))
        self.assertEqual(names[at('card') + 1], 'neighbours')

    def test_roads_are_cut_named_and_joined(self):
        with tempfile.TemporaryDirectory() as d:
            build, fi, se, plan = self.plan(d)
            seen = self.runs(build, dict(plan)['osm'])
        roads = [a for a in seen if a[0].endswith('osm_roads.py')]
        self.assertEqual([(a[1], a[a.index('--country') + 1], a[a.index('--relations') + 1]) for a in roads],
                         [('/fi.pbf', '246', '54224'), ('/se.pbf', '752', '52822')])
        self.assertTrue(all('--cut-at-border' in a and '--ferry-water' in a for a in roads))
        joins = [a for a in seen if a[0].endswith('roads_join.py')]
        self.assertEqual(joins[0][1], '--cells')
        self.assertEqual([os.path.basename(x) for x in joins[0][3:]], ['roads.json', 'roads.finland.json', 'roads.sweden.json'])

    def test_one_profile_alone_reads_its_extract_as_before(self):
        sys.path.insert(0, str(ROOT))
        import build
        from unittest import mock
        fi = clarion_profile.load('finland')
        with tempfile.TemporaryDirectory() as d:
            plan = dict(build.area_steps(fi, fi.path, '/b.img', os.path.join(d, 'o.img'), d, 'finland', '/fi.pbf'))
            seen = []
            with mock.patch.object(build, 'run', lambda *a, **kw: seen.append([str(x) for x in a])), \
                    mock.patch.object(os.path, 'exists', lambda p: True):
                plan['osm']()
        self.assertIn('neighbours', plan, 'one country alone also empties the cells it shares')
        self.assertEqual([os.path.basename(a[0]) for a in seen], ['osm_turns.py', 'osm_roads.py'])
        self.assertNotIn('--country', seen[1])

    def test_the_sec4_step_asks_for_each_parcels_country(self):
        with tempfile.TemporaryDirectory() as d:
            build, fi, se, plan = self.plan(d)
            from unittest import mock
            seen = []
            with mock.patch.object(build, 'run', lambda *a, **kw: seen.append([str(x) for x in a])), \
                    mock.patch.object(build.shutil, 'copyfile', lambda *a: None):
                dict(plan)['sec4']()
        writes = [a for a in seen if a[0].endswith('sec4_write.py')]
        cells = list(dict.fromkeys(fi.areas['finland']['cells'] + se.areas['sweden']['cells']))
        self.assertEqual(len(writes), len(cells))
        self.assertTrue(all('--parcel-countries' in a for a in writes))


class TestStaleSearch(unittest.TestCase):
    def test_only_the_road_bound_files_of_the_countries_go(self):
        import stale_search
        names = ['ADDRE006.DAT.cmp', 'ADDRE006.DAT.ind', 'ADDRE007.DAT.cmp', 'POINT006.DAT.cmp', 'ICADM006.DAT.cmp',
                 'ZCODE006.DAT.cmp', 'FRWAY006.DAT.cmp', 'INTER006.DAT.ind', 'ICODE001.DAT']
        self.assertEqual(stale_search.stale_files(names, {5: 233}),
                         ['ADDRE006.DAT.cmp', 'ADDRE006.DAT.ind', 'FRWAY006.DAT.cmp', 'INTER006.DAT.ind', 'POINT006.DAT.cmp'])


    def test_a_parcel_of_ferry_lines_names_no_country(self):
        import stale_search
        words = (0,) * 7 + (11,) + (0,) * 12 + (428, 752, 0, 0)
        self.assertEqual(stale_search.lands(words, [10, 10]), set(), 'the sea off Ventspils names Latvia')
        self.assertEqual(stale_search.lands(words, [10, 4]), {428, 752})
        self.assertEqual(stale_search.lands(words[:7] + (12,) + words[8:22] + (276, 0), [4]), {428, 752, 276})


class TestSignpostCountry(unittest.TestCase):
    def test_a_record_takes_its_parcels_first_country(self):
        import clarion_format, sec4_write
        fmt = clarion_format.X08_02
        D = sec4_write.make_dir(0x68, 0xffb8, 246, {(2, 1): None, (2, 3): None}, fmt, lands={(0x68, 0xffb8): {(2, 3): 752}})
        got = {r['k']: struct.unpack_from('>H', fmt.inflate(r['raw']), 16)[0] for r in D['slots'][2]['recs']}
        self.assertEqual(got, {1: 246, 3: 752})
