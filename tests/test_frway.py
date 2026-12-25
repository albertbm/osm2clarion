# SPDX-License-Identifier: GPL-3.0-or-later
import os
import struct
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools', 'addr'))
import addre_io
import clarion_bg
import clarion_format
import extract_frway
import frway_io
from addr import build_frway
from addr_resolve import code_rc


deflate = clarion_format.FORMATS['x08-02'].deflate


def template(area=20):
    """What assemble takes of a card's file: the first 0x1100 bytes and the definition region."""
    prefix = bytearray(frway_io.TRIE_AT)
    struct.pack_into('>H', prefix, 0x103a, area)
    return types.SimpleNamespace(prefix=bytes(prefix), df=bytes(frway_io.DF_LEN), area=area)


def ramp(name, levels=(20, 1, 2, 3, 4), attr=frway_io.EXIT, lat=0xa6ee, y=100):
    return frway_io.Ramp(name=name, levels=levels, attr=attr, lat=lat, lon=0xd7ce, xw=0x800 | 77, y=y,
                         refs=((2, 0x40, 8), (2, 0, 10), (3, 0x40, 12)), glat=lat, glon=0xd7ce)


class TestRecords(unittest.TestCase):
    def test_main_record_round_trip(self):
        f = frway_io.Ramp(name=b'WROCLAW POLUDNIE', levels=(20, 2, 22, 6, 16), attr=frway_io.ENTRANCE, index=3,
                          lat=0xa6ee, lon=0xd7ce, xw=0x0e27, y=0x04ef,
                          refs=((2, 0x40, 0x1da), (2, 0, 0x1e0), (3, 0x40, 0x1ec)), glat=0xa6ee, glon=0xd7cf,
                          first=False)
        r = frway_io.main_record(**f)
        self.assertEqual(r[0] >> 3, 0x0d)
        self.assertEqual(frway_io.parse_main(r), f)
        self.assertEqual(frway_io.main_record(**frway_io.numbered(f, 0))[0] >> 3, 0x0c)

    def test_an_odd_name_is_padded(self):
        f = frway_io.parse_main(frway_io.main_record(b'KLAJ 75', (20, 0, 0, 0, 0), frway_io.EXIT, 0, 1, 2, 0x800, 4,
                                                     ((2, 0x40, 8), (3, 0x40, 12))))
        self.assertEqual(f['name'], b'KLAJ 75')

    def test_route_record(self):
        r = frway_io.route_record(b'A12', (20, 4, 5, 4, 8), 100, 2)
        self.assertEqual(r.hex(), 'a00c000000640002050200140004000500040008413132' + '00')
        self.assertEqual(frway_io.parse_route(r), dict(number=b'A12', levels=(20, 4, 5, 4, 8), first=100, count=2))

    def test_keys_are_the_shortest_starts_no_other_route_shares(self):
        got = frway_io.route_keys([b'14', b'5', b'A1', b'A12', b'A15', b'A2', b'E28', b'E30', b'S3'])
        self.assertEqual(got, {b'14': b'1', b'5': b'5', b'A1': b'A1', b'A12': b'A12', b'A15': b'A15', b'A2': b'A2',
                               b'E28': b'E2', b'E30': b'E3', b'S3': b'S'})

    def test_a_key_has_a_space_for_what_is_no_letter_or_digit(self):
        self.assertEqual(frway_io.key_text(b'A1(M)'), b'A1 M ')
        keys = frway_io.content([(b'A1(M)', [ramp(b'X')]), (b'A167(M)', [ramp(b'Y')])])[0]
        self.assertEqual([k for k, _i, _n in keys], [b'A1 ', b'A16'])

    def test_a_row_is_18_bytes_whatever_the_ladder(self):
        for levels in ((3,), (3, 1, 3, 53), (20, 1, 2, 3, 4)):
            rows = frway_io.content([(b'A4', [ramp(b'X', levels)])])[1]
            self.assertEqual(len(rows[0]), frway_io.ROW)
        # as FRWAY004 of the 2011 card has it: four levels, ffff in the fifth place
        self.assertEqual(frway_io.content([(b'12', [ramp(b'X', (3, 1, 3, 53))])])[1][0].hex(),
                         '0003000100030035ffffffff000000000000')

    def test_content_numbers_a_route_and_marks_its_first_record(self):
        rec = frway_io.Ramp(name=b'X', levels=(20, 1, 2, 3, 4), attr=frway_io.EXIT, lat=1, lon=2, xw=0x800, y=0,
                            refs=((2, 0x40, 8), (3, 0x40, 12)))
        keys, rows, rrecs, mrecs = frway_io.content([(b'S3', [rec, rec]), (b'A4', [rec])])
        self.assertEqual(keys, [(b'A', 0, 1), (b'S', 1, 1)])
        self.assertEqual([frway_io.parse_route(r)['first'] for r in rrecs], [0, 1])
        self.assertEqual([(m[0] >> 3, frway_io.parse_main(m).get('index')) for m in mrecs], [(0x0c, 0), (0x0c, 0), (0x0d, 1)])
        self.assertEqual(rows[1][-4:], b'\0\0\0\1')


class TestRamps(unittest.TestCase):
    def test_exit_and_entrance_take_the_junction_name(self):
        loc = {1: (51.0, 17.0), 2: (51.0, 17.01), 3: (51.0, 17.02), 10: (51.001, 17.011), 11: (51.002, 17.012),
               20: (50.999, 17.0)}
        mains = [(['A4'], [1, 2, 3])]
        links = [([2, 10, 11], '', 100, False), ([20, 1], 'Opole', 101, False), ([11, 10], '', 102, False)]
        out, left = extract_frway.ramps(mains, links, {2: 'Wrocław Południe'}, loc)
        self.assertEqual([(e['route'], e['kind'], e['name']) for e in out],
                         [('A4', 'entrance', 'Wrocław Południe'), ('A4', 'exit', 'Wrocław Południe')])
        ex = out[1]
        self.assertEqual([e['way'] for e in out], [101, 100])
        self.assertAlmostEqual(extract_frway.metres((ex['lat'], ex['lon']), loc[2]), 40, delta=1)
        self.assertEqual(left, {})

    def test_a_ramp_without_a_name_is_counted(self):
        loc = {1: (51.0, 17.0), 2: (51.0, 17.1), 10: (51.001, 17.1)}
        out, left = extract_frway.ramps([(['S8'], [1, 2])], [([2, 10], '', 7, False)], {}, loc)
        self.assertEqual((out, left), ([], {'exit without a name': 1}))

    def test_a_two_way_link_is_an_exit_and_an_entrance_whatever_its_node_order(self):
        loc = {1: (51.0, 17.0), 2: (51.0, 17.01), 3: (51.0, 17.02), 10: (51.001, 17.011), 11: (51.002, 17.012)}
        mains = [(['S8'], [1, 2, 3])]
        for nodes in ([2, 10, 11], [11, 10, 2]):
            out, _left = extract_frway.ramps(mains, [(nodes, '', 5, True)], {2: 'Psie Pole'}, loc)
            self.assertEqual(sorted((e['kind'], e['name'], e['way']) for e in out),
                             [('entrance', 'Psie Pole', 5), ('exit', 'Psie Pole', 5)])
            for e in out:
                self.assertAlmostEqual(extract_frway.metres((e['lat'], e['lon']), loc[2]), 40, delta=1)

    def test_refs(self):
        import re
        p = re.compile('^[AS][0-9]+[a-z]?$')
        self.assertEqual(extract_frway.route_refs('A4; E 40;S8', p), ['A4', 'S8'])
        self.assertEqual(extract_frway.route_refs(None, p), [])

    def test_a_route_number_may_be_the_international_one(self):
        # Finland writes E75 in int_ref beside ref=4; the factory lists the ramps under both
        import re
        p = re.compile('^(E[0-9]+|[0-9]+)$')
        self.assertEqual(extract_frway.route_refs('4', p) + extract_frway.route_refs('E 75', p), ['4', 'E75'])
        self.assertEqual(extract_frway.route_refs('E 08;E 18', p), ['E8', 'E18'])

    ROADS_LOC = {1: (60.0, 25.0), 2: (60.0, 25.01), 3: (60.0, 25.02), 10: (60.001, 25.011), 11: (60.002, 25.012),
                 12: (60.003, 25.013), 20: (59.999, 25.0), 21: (59.998, 25.0)}

    def by_road(self, roads, exits, links=None):
        links = links or [([2, 10, 11], 'Lahti', 100, False), ([20, 1], 'rest_area', 101, False)]
        out, left = extract_frway.ramps([(['4', 'E75'], [1, 2, 3])], links, {2: 'Koivukylän eritasoliittymä'},
                                        self.ROADS_LOC, roads=roads, exits=exits)
        return sorted((e['route'], e['kind'], e['name']) for e in out), left

    def test_a_ramp_is_named_by_the_road_at_its_other_end(self):
        # the factory: exit 49(TRONDHEIMSVEGEN), entrance TRONDHEIMSVEGEN; no junction name, no sign text
        roads = {11: [(3, 'Koivukyläntie', '152', '')], 20: [(2, '', '45', '')]}
        got, left = self.by_road(roads, {2: '7'})
        self.assertEqual(got, [('4', 'entrance', '45'), ('4', 'exit', '7(Koivukyläntie)'),
                               ('E75', 'entrance', '45'), ('E75', 'exit', '7(Koivukyläntie)')])
        self.assertEqual(left, {})

    def test_the_road_may_lie_past_a_second_link(self):
        links = [([2, 10], '', 100, False), ([10, 11, 12], '', 102, False)]
        got, _ = self.by_road({12: [(4, 'Asematie', '', '')]}, {}, links)
        self.assertEqual(got, [('4', 'exit', 'Asematie'), ('E75', 'exit', 'Asematie')])

    def test_an_exit_with_a_number_and_no_road_keeps_the_number(self):
        got, left = self.by_road({}, {2: '7'})
        self.assertEqual(got, [('4', 'exit', '7'), ('E75', 'exit', '7')])
        self.assertEqual(left, {'entrance without a name': 2}, 'rest_area is no name')

    def test_a_road_with_a_name_in_two_languages_is_listed_twice(self):
        # the factory lists KEHÄ I and RING I
        got, _ = self.by_road({11: [(1, 'Kehä I', '101', 'Ring I')]}, {})
        self.assertEqual([n for r, k, n in got if r == '4'], ['Kehä I', 'Ring I'])

    def test_the_route_itself_is_not_the_road_a_ramp_leads_to(self):
        got, _ = self.by_road({11: [(0, '', '4', ''), (3, 'Vanha Lahdentie', '140', '')]}, {})
        self.assertEqual([n for r, k, n in got if r == '4'], ['Vanha Lahdentie'])



class TestResolve(unittest.TestCase):
    """frway_resolve.py: a record's references are one link of the card's roads, end to end."""
    SHAPES = [dict(at=16, length=20, points={20: ('start', 1), 22: ('vertex', 1), 24: ('end', 1), 26: ('vertex', 2),
                                             28: ('end', 2)})]

    def problems(self, refs, attr=frway_io.EXIT):
        import frway_resolve
        return frway_resolve.link_problems(dict(attr=attr, refs=refs), 16, self.SHAPES)

    def test_a_whole_link_passes(self):
        self.assertEqual(self.problems(((2, 0x40, 4), (2, 0, 6), (3, 0x40, 8))), [])
        self.assertEqual(self.problems(((4, 0x40, 8), (4, 0, 6), (5, 0x40, 4))), [])

    def test_a_record_that_points_at_no_road_fails(self):
        # the card's own records after their roads were replaced: words that are no point of a shape
        self.assertTrue(self.problems(((2, 0x40, 5), (3, 0x40, 9))))
        self.assertTrue(self.problems(((2, 0x40, 400), (3, 0x40, 404))))

    def test_half_a_link_or_two_links_fail(self):
        self.assertIn('the references are not one link from end to end', self.problems(((2, 0x40, 4), (3, 0x40, 6))))
        self.assertIn('the references are not one link from end to end', self.problems(((2, 0x40, 4), (3, 0x40, 12))))

    def test_tags_flags_and_kind(self):
        self.assertIn('order does not match the tags', self.problems(((4, 0x40, 4), (4, 0, 6), (5, 0x40, 8))))
        self.assertIn('flags are not 0x40 at the two ends alone', self.problems(((2, 0x40, 4), (2, 0x40, 6), (3, 0x40, 8))))
        self.assertIn('attribute 0x0800', self.problems(((2, 0x40, 4), (2, 0, 6), (3, 0x40, 8)), 0x800))


class TestNordicProfiles(unittest.TestCase):
    def test_the_route_pattern_takes_the_roads_the_card_lists(self):
        import re
        import clarion_profile
        want = {'finland': ['4', 'E75', '3495'], 'sweden': ['E4', '73', '229'], 'norway': ['E6', '159'],
                'denmark': ['E45', 'O4', '21']}
        for name, routes in want.items():
            B = clarion_profile.load(name).raw['build']
            self.assertTrue(B.get('frway'), name)
            self.assertEqual(B.get('frway_names'), 'road', name)
            p = re.compile(B['frway_refs'])
            self.assertEqual([r for r in routes if p.match(r)], routes, name)
            self.assertFalse(p.match('E4.04') or p.match('Ring 3'), name)


class TestWholeFile(unittest.TestCase):
    ROUTES = [(b'A4', [ramp(b'BALICE', y=10), ramp(b'WIELICZKA', attr=frway_io.ENTRANCE, y=20)]),
              (b'S52', [ramp(b'MODLNICZKA', (20, 7, 9, 2))]),            # a four-level ladder first
              (b'S7', [ramp(b'RYBITWY %d' % i, y=i) for i in range(1500)])]   # more than one block of records

    def test_a_whole_file_reads_back_and_assembles_to_itself(self):
        d = frway_io.assemble(template(), self.ROUTES, deflate)
        back = frway_io.Frway(d)
        self.assertEqual(back.area, 20)
        self.assertEqual(back.routes, [(n, [frway_io.numbered(f, j) for j, f in enumerate(recs)])
                                       for n, recs in self.ROUTES])
        self.assertEqual([frway_io.parse_route(r)['count'] for r in back.route_recs], [2, 1, 1500])
        self.assertEqual(frway_io.assemble(back, back.routes, deflate), d)

    def test_the_trie_finds_each_route_by_its_key(self):
        back = frway_io.Frway(frway_io.assemble(template(), self.ROUTES, deflate))
        self.assertEqual(sorted(k[0] for k in back.keys), [b'A', b'S5', b'S7'])


class TestPlacement(unittest.TestCase):
    """A parcel with a ramp (way 100, link 1 of class 8) and a frontage road (way 200, link 2)
    two metres from the ramp's point."""
    LAT, LON = 51.0104, 17.0156

    def setUp(self):
        self.la, self.lo, self.y, self.x = addre_io.parcel_point(self.LAT, self.LON)
        self.code = (self.la, self.lo)
        w = [0] * 64
        for q, (dx, dy) in {20: (-40, 30), 22: (0, 30), 24: (40, 30),      # the ramp, 30 units off
                            30: (-40, 1), 32: (0, 1), 34: (40, 1)}.items():  # the frontage road, 1 unit off
            w[q], w[q + 1] = self.x + dx, self.y + dy
        plain = struct.pack('>64H', *w)
        shapes = [dict(cls=8, points={20: ('start', 1), 22: ('vertex', 1), 24: ('end', 1)}),
                  dict(cls=8, points={30: ('start', 2), 32: ('vertex', 2), 34: ('end', 2)})]
        self.tiles = {self.code: (plain, None)}
        p = mock.patch.object(build_frway.shape_index, 'shapes_of', lambda plain, bg: (self.code, 16, shapes))
        p.start()
        self.addCleanup(p.stop)
        self.side = dict(records=[dict(code=list(self.code), shapes=[
            dict(cls=8, links=[dict(id=1, way=100)]), dict(cls=8, links=[dict(id=2, way=200)])])])

    def ramp(self, **more):
        return dict(dict(route='A4', kind='exit', name='Bielany', way=100, lat=self.LAT, lon=self.LON), **more)

    def test_the_sidecar_names_the_links_of_a_way(self):
        self.assertEqual(build_frway.way_links([self.side], {100}), {100: {(self.code, 8, 1)}})

    def test_a_ramp_on_the_neighbours_road_is_not_this_countrys(self):
        # Sweden's extract reaches Tornio: its ramps are on the card, as Finland's roads
        side = dict(records=[dict(code=list(self.code), shapes=[
            dict(cls=8, country=246, links=[dict(id=1, way=100)]), dict(cls=8, country=752, links=[dict(id=2, way=200)]),
            dict(cls=8, links=[dict(id=3, way=300)])])])
        self.assertEqual(sorted(build_frway.way_links([side], {100, 200, 300}, 752)), [200, 300])
        self.assertEqual(sorted(build_frway.way_links([side], {100, 200, 300})), [100, 200, 300])

    def test_a_ramp_lands_on_its_own_way_not_on_the_nearer_road(self):
        links = build_frway.way_links([self.side], {100})
        routes, st, skipped = build_frway.build([self.ramp()], lambda lat, lon: (20, 1, 2, 3, 4), self.tiles, links)
        (route, (f,)), = routes
        self.assertEqual((route, f['name'], f['attr']), (b'A4', b'BIELANY', frway_io.EXIT))
        self.assertEqual(f['refs'], ((2, 0x40, 4), (2, 0, 6), (3, 0x40, 8)))       # words 20, 22, 24 from unit 16
        self.assertEqual((f.get('glat'), f.get('glon')), self.code)
        self.assertEqual(skipped, [])

    def test_a_ramp_whose_way_is_not_on_the_card_is_left_out(self):
        links = build_frway.way_links([self.side], {300})
        routes, st, skipped = build_frway.build([self.ramp(way=300)], lambda lat, lon: (20,), self.tiles, links)
        self.assertEqual(routes, [])
        self.assertEqual([s['why'] for s in skipped], ['its way is not a road of the card'])

    def test_a_name_is_cut_to_what_the_cards_definition_allows(self):
        # the Danish and Norwegian files allow 14 words, the Polish 19
        links = build_frway.way_links([self.side], {100})
        long = dict(self.ramp(), name='45(TRONDHEIMSVEGEN-JESSHEIM VEST INDUSTRI)')
        routes, _, _ = build_frway.build([long], lambda lat, lon: (20, 1), self.tiles, links, limit=28)
        self.assertEqual([f['name'] for _, recs in routes for f in recs], [b'45(TRONDHEIMSVEGEN-JESSHEIM'])
        df = bytearray(frway_io.DF_LEN)
        self.assertEqual(frway_io.name_limit(df), 38, 'a file that names no limit: the Polish one')
        df[0xfd] = 14
        self.assertEqual(frway_io.name_limit(df), 28)

    def test_the_cards_records_outside_the_rebuilt_cells_stay(self):
        rc = code_rc(*self.code)
        assert rc is not None
        row, col = rc
        far = clarion_bg.parcel_code(1, row, col + 32 * 20)        # twenty degrees east
        inside = ramp(b'OLD HERE', y=5)
        inside['lat'], inside['lon'] = self.code
        outside = ramp(b'OLD THERE', y=6)
        outside['lat'], outside['lon'] = far
        old = [(b'A4', [frway_io.numbered(inside, 0), frway_io.numbered(outside, 1)]),
               (b'A18', [frway_io.numbered(outside, 0)])]
        box = (int(self.LON) - 1, int(self.LAT) - 1, int(self.LON) + 2, int(self.LAT) + 2)
        links = build_frway.way_links([self.side], {100})
        routes, st, _ = build_frway.build([self.ramp()], lambda lat, lon: (20, 1), self.tiles, links, old, [box])
        self.assertEqual([(n, sorted(f['name'] for f in recs)) for n, recs in routes],
                         [(b'A18', [b'OLD THERE']), (b'A4', [b'BIELANY', b'OLD THERE'])])
        self.assertEqual(st["the card's records in the rebuilt cells, replaced"], 1)
        d = frway_io.assemble(template(), routes, deflate)
        self.assertEqual([(n, len(recs)) for n, recs in frway_io.Frway(d).routes], [(b'A18', 1), (b'A4', 2)])


class TestBuildSteps(unittest.TestCase):
    """The frway step reads the roads step's shape sidecars, so the roads step writes them for it."""

    def roads_runs(self, frway, addr):
        import tempfile
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
        import build
        import clarion_profile
        P = clarion_profile.load('finland')
        P.build['frway'] = frway
        if not addr:
            P.raw.pop('addr', None)
        with tempfile.TemporaryDirectory() as d:
            plan = dict(build.area_steps(P, P.path, '/b.img', os.path.join(d, 'o.img'), d, 'jyvaskyla', None))
            seen = []
            def many(cmds, *_a, **_kw):      # the cells' runs, side by side; each reads its own ways file
                for c in cmds:
                    seen.append(c)
                    open(c[-1], 'w').close()
            with mock.patch.object(build, 'run', lambda *args, **kw: seen.append(args)), \
                    mock.patch.object(build, 'run_many', many):
                plan['roads']()
            cells = P.areas['jyvaskyla']['cells']
            runs = [a for a in seen if a[0].endswith('rd_build.py') and '--split' not in a]
            self.assertEqual(len(runs), len(cells))
            return [os.path.basename(a[a.index('--shape-index') + 1]) if '--shape-index' in a else None for a in runs], cells

    def test_frway_without_addresses_still_gets_the_sidecars(self):
        got, cells = self.roads_runs(frway=True, addr=False)
        self.assertEqual(got, [c + '.shapes.json' for c in cells])

    def test_neither_addresses_nor_frway_writes_none(self):
        got, cells = self.roads_runs(frway=False, addr=False)
        self.assertEqual(got, [None] * len(cells))

    def test_addresses_alone_write_them_as_before(self):
        got, cells = self.roads_runs(frway=False, addr=True)
        self.assertEqual(got, [c + '.shapes.json' for c in cells])


if __name__ == '__main__':
    unittest.main()
