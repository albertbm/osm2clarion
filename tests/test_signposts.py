#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Section 4 signposts: the record writer against the measured layout, the G words in the
road-shape record, and the offsets that tie the two together.

    python3 -m unittest tests.test_signposts -v

The factory cases need a tile with section 4; set OSM2CLARION_FACTORY_TILE to one (B48R060R.DAT
is the one the spec was measured on) or they skip. Nothing from it is written anywhere.
"""
import math
import struct
import collections
import json, os, struct, sys, tempfile, unittest, zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import clarion_format, clarion_profile, fa_encode, sec4_write, sec4_check, rd_build, osm_roads

TILE_ENV = 'OSM2CLARION_FACTORY_TILE'


def words(b):
    return list(struct.unpack('>%dH' % (len(b) // 2), b))


class TestRecordLayout(unittest.TestCase):
    """The header, the country record and the signpost record."""

    def test_country_only_record_is_the_factory_56_byte_form(self):
        plain, comp = sec4_write.record(2304, 13326, 352)
        want = bytearray(sec4_write.TEMPLATE)
        struct.pack_into('>HH', want, 0, *sec4_write.parcel_code(2304, 13326))
        struct.pack_into('>H', want, 16, 352)
        self.assertEqual(plain, bytes(want))
        self.assertEqual(zlib.decompress(comp), plain)

    def test_one_junction_record_matches_section_6(self):
        text = '0=REYKJAVÍK\x1fHAFNARFJÖRÐUR;2=41'
        subs = [dict(key=0x1b6, groups=[dict(hdr=0x14, entries=[dict(dir=0x2800, pairs=[(0x0140, 0x253)], text=text)])])]
        plain = sec4_write.encode(dict(code=(0xa40c, 0xd03e), country=352, subs=subs))
        w = words(plain)
        tb = text.encode('utf-8') + b'\0' * (len(text.encode('utf-8')) % 2)
        self.assertEqual(w[:11], [0xa40c, 0xd03e, 9, 37 - 9, 0xffff, 0, 37, len(tb) // 2, 352, 0, 0])
        self.assertEqual(w[11:37], [0xffff, 26, 0xffff, 0, 0xffff, 0, 0x10, 1, 0xffff, 0, 0xffff, 0, 0, 0, 0, 0,
                                    0x1401, 0, 0x4000 | len(tb), 3, 0, 0x2800, 0x0140, 0x253, 0, 0x1b6])
        self.assertEqual(plain[74:], tb)
        self.assertEqual(sec4_write.sub_offsets(subs), [11])

    def test_texts_are_shared_and_sub_records_chained(self):
        e = lambda d, ref, t: dict(dir=d, pairs=[(0x0140, ref)], text=t)
        subs = [dict(key=10, groups=[dict(hdr=0x14, entries=[e(0x2800, 5, '0=A')])]),
                dict(key=20, groups=[dict(hdr=0x18, entries=[e(0x1800, 5, '0=BB'), e(0x2400, 7, '0=A')])])]
        plain = sec4_write.encode(dict(code=(1, 2), country=352, subs=subs))
        w = words(plain)
        self.assertEqual(sec4_write.sub_offsets(subs), [11, 37])
        self.assertEqual(w[11], 37, 'the first link word names the second sub-record')
        self.assertEqual(w[37], 0xffff)
        self.assertEqual(w[38], 26 + 7)
        self.assertEqual(w[6], 37 + 33)
        self.assertEqual(plain[2 * w[6]:], b'0=A\0' + b'0=BB')
        d = sec4_write.decode(plain)
        self.assertEqual([s['key'] for s in d['subs']], [10, 20])
        self.assertEqual([x['text'] for x in d['subs'][1]['groups'][0]['entries']], [b'0=BB', b'0=A\0'])
        self.assertEqual(sec4_write.encode(d), plain)

    def test_sign_text(self):
        f = sec4_write.sign_text
        self.assertEqual(f({'destination': 'Hvalfjörður;Akureyri;Akranes', 'destination:ref': '47'}, upper=True),
                         '0=HVALFJÖRÐUR\x1fAKUREYRI\x1fAKRANES;2=47')
        self.assertEqual(f({'destination:ref': '1', 'destination:ref:to': '54'}), '0=(54);2=1')
        self.assertEqual(f({'junction:ref': '23', 'destination': 'Vík'}), '0=Vík;4=23')
        self.assertEqual(f({'destination': 'a;b;c;d;e;f;g;h'}), '0=a\x1fb\x1fc\x1fd\x1fe', 'the unit addresses five names')
        self.assertIsNone(f({'destination': ' ; '}))

    def test_sign_text_via_road_goes_with_the_places(self):
        f = sec4_write.sign_text
        self.assertEqual(f({'destination': 'Vík', 'destination:ref': '1', 'destination:ref:to': 'E 18;4'}), '0=(4)\x1f(E18)\x1fVík;2=1')
        self.assertEqual(f({'destination:ref:to': '41'}), '0=(41)')
        long = f({'destination': ';'.join('Paikkakunta numero %d on pitkä' % i for i in range(5)), 'destination:ref:to': '4;5'})
        self.assertLessEqual(len(sec4_write.text_bytes(long.encode())), sec4_write.MAX_TEXT)
        self.assertTrue(long.startswith('0=(4)\x1f(5)\x1fPaikkakunta numero 0'), long)
        tight = f({'destination': 'P' * 105, 'destination:ref:to': 'A12345678;B12345678;C12345678'})
        self.assertEqual(tight, '0=(A12345678)\x1f' + 'P' * 105, 'via roads go before the one place does')

    def test_sign_text_leaves_out_osm_words_for_no_name(self):
        f = sec4_write.sign_text
        self.assertIsNone(f({'destination': 'rest_area'}))
        self.assertIsNone(f({'destination:ref': 'none', 'destination:ref:to': 'none'}))
        self.assertEqual(f({'destination': 'Lahti;none', 'destination:ref': 'none;4'}), '0=Lahti;2=4')
        self.assertEqual(f({'destination': 'Bergen|Voss', 'destination:ref': 'E39|E 16'}), '0=Bergen\x1fVoss;2=E39\x1fE16')

    def test_sign_text_road_numbers(self):
        f = sec4_write.sign_text
        self.assertEqual(f({'destination:ref': 'E 75;4'}), '2=4\x1fE75', 'the bare number first, as on the factory card')
        self.assertEqual(f({'destination:ref': '4', 'destination:int_ref': 'E 75'}), '2=4\x1fE75')
        self.assertEqual(f({'destination:ref': '4;E75'}, fmt=clarion_format.X08_02), '2=4:E75')
        self.assertEqual(f({'destination': 'Tampere: keskusta'}, fmt=clarion_format.X08_02), '0=Tampere keskusta')
        # a space, a compass letter Latin capitals lack, and what is no number at all
        self.assertEqual(f({'destination:ref': 'O 2;8Ø;E 45N;Ring 3'}, fmt=clarion_format.X08_02), '2=O2:8:RING3:E45N')
        self.assertEqual(f({'destination': 'Malmö', 'destination:ref': 'E 6.20;Södra länken'}, fmt=clarion_format.X08_02), '0=Malmö')
        self.assertEqual(f({'destination:ref': '4', 'destination:ref:to': 'E 18'}, fmt=clarion_format.X08_02), '0=(E18);2=4')

    def test_the_check_reads_every_text_whole(self):
        import sec4_check
        f, qy7 = sec4_check.text_problems, clarion_format.X08_02
        for good in (b'0=STOCKHOLM:(E18);2=E4', b'2=4:E75\0', b'0=KOLDING;2=E20;4=63', b'0=HELSINKI'):
            self.assertEqual(f(good, qy7), [], good)
        self.assertEqual(f('0=AKUREYRI\x1fMOSFELLSBÆR;2=1'.encode()), [])
        # what the Nordic card had: an OSM keyword, a space in a number, a via road among the numbers
        for bad in (b'0=REST_AREA', b'0=PADBORG;2=401:(E 45)', b'0=X;2=E 18', b'0=BEHRENS? GATE', b'', b'KOLDING', b'0=A;3=B'):
            self.assertTrue(f(bad, qy7), bad)

    def test_sign_text_exit_number_is_one_the_unit_reads(self):
        f = sec4_write.sign_text
        self.assertEqual(f({'junction:ref': '23 A', 'destination': 'x'}), '0=x;4=23 A')
        self.assertEqual(f({'junction:ref': '23;24', 'destination': 'x'}), '0=x;4=23')
        self.assertEqual(f({'junction:ref': 'A23', 'destination': 'x'}), '0=x')

    def test_sign_text_fits_what_the_unit_copies(self):
        t = sec4_write.sign_text({'destination': ';'.join(['Kirkkonummi keskusta'] * 3 + ['Hanko', 'Karjaa', 'Lohja'][:2]),
                                  'destination:ref': '51;E18;50;45;3'})
        self.assertLessEqual(len(sec4_write.text_bytes(t.encode())), sec4_write.MAX_TEXT)
        long = sec4_write.sign_text({'destination': ';'.join('Paikkakunta numero %d on pitkä' % i for i in range(5)), 'destination:ref': '4'})
        self.assertLessEqual(len(sec4_write.text_bytes(long.encode())), sec4_write.MAX_TEXT)
        self.assertTrue(long.endswith(';2=4'), 'names go before the road number does')

    def test_qy7_record_sorts_its_texts_and_pads(self):
        e = lambda t: dict(dir=0x1800, pairs=[], text=t)
        subs = [dict(key=10, groups=[dict(hdr=0x14, entries=[e(b'2=78')])]),
                dict(key=20, groups=[dict(hdr=0x24, entries=[e(b'0=SIIKAK\xc4M\xc4\x00')])])]
        plain = sec4_write.encode(dict(code=(1, 2), country=246, subs=subs), clarion_format.X08_02)
        w = words(plain)
        self.assertEqual(len(plain) % 4, 0)
        self.assertEqual(plain[2 * w[6]:2 * (w[6] + w[7])], b'0=SIIKAK\xc4M\xc4\x002=78')
        self.assertEqual(w[11 + 19], 1, 'an entry without an approach list is one word long')
        d = sec4_write.decode(plain)
        self.assertEqual(sec4_write.encode(d, clarion_format.X08_02), plain)
        # a record without text is padded too, and decodes without taking the pad for data
        bare = sec4_write.encode(dict(code=(1, 2), country=246, subs=[dict(key=5, ext=31)], ext=[0, 0, 7]), clarion_format.X08_02)
        self.assertEqual(len(bare) % 4, 0)
        self.assertEqual(sec4_write.encode(sec4_write.decode(bare), clarion_format.X08_02), bare)

    def test_load_signs_drops_a_null_text_entry(self):
        # an older sidecar can still hold a blank sign written before rd_build skipped them
        side = dict(cell='x', country=352, parcels=[dict(y=0, x=0, row=0, col=0, subs=[
            dict(key=1, groups=[dict(hdr=0x14,
                                      entries=[dict(dir=0x2800, pairs=[[0x0140, 5]], text=None)])])])])
        with tempfile.NamedTemporaryFile('w', suffix='.json', delete=False) as f:
            json.dump(side, f); path = f.name
        try:
            _, out = sec4_write.load_signs(path)
            self.assertEqual(out[(0, 0)][(0, 0)][0]['groups'][0]['entries'], [])
        finally:
            os.unlink(path)


class TestInheritDest(unittest.TestCase):
    """osm_roads.inherit_dest: a feeder joins its dest-tagged link at the right travel end."""

    def way(self, id, nodes, dir=0, dest=None):
        w = dict(id=id, hw='motorway_link', dir=dir, nodes=nodes)
        if dest: w['dest'] = dest
        return w

    def test_oneway_minus_one_looks_up_its_travel_start_not_nodes_zero(self):
        # tagged travels (20,0) -> (10,0) since dir=-1; feeder arrives at (20,0), its travel start
        tagged = self.way(1, [(10, 0), (20, 0)], dir=-1, dest={'destination': 'Akureyri'})
        feeder = self.way(2, [(30, 0), (20, 0)], dir=1)
        ways = [tagged, feeder]
        self.assertEqual(osm_roads.inherit_dest(ways), 1)
        self.assertEqual(feeder['dest'], tagged['dest'])


    def ramp(self):
        tagged = self.way(1, [(20, 0), (30, 0)], dir=1, dest={'destination:ref': '41'})
        feeder = self.way(2, [(10, 0), (20, 0)], dir=1)
        return tagged, feeder

    def test_a_ramp_drawn_as_two_ways_is_signed_from_its_start(self):
        tagged, feeder = self.ramp()
        self.assertEqual(osm_roads.inherit_dest([tagged, feeder]), 1)
        self.assertEqual(feeder['dest'], {'destination:ref': '41'})

    def test_an_exit_ramp_does_not_take_the_on_ramps_sign_across_a_road(self):
        # w29852389 leaves road 41 and ends on Dalvegur, where the on-ramp back to 41 starts
        on_ramp, exit_ramp = self.ramp()
        crossing = dict(id=3, hw='tertiary', dir=0, nodes=[(20, -5), (20, 0), (20, 5)])
        self.assertEqual(osm_roads.inherit_dest([on_ramp, exit_ramp, crossing]), 0)
        self.assertNotIn('dest', exit_ramp)

    def test_a_feeder_stays_bare_at_a_fork(self):
        left, feeder = self.ramp()
        right = self.way(4, [(20, 0), (30, 5)], dir=1, dest={'destination': 'Selfoss'})
        self.assertEqual(osm_roads.inherit_dest([left, right, feeder]), 0)
        self.assertNotIn('dest', feeder)
        untagged = self.way(5, [(20, 0), (30, -5)], dir=1)
        feeder.pop('dest', None)
        self.assertEqual(osm_roads.inherit_dest([left, untagged, feeder]), 0)

    def test_a_sign_does_not_cross_a_merge(self):
        tagged, feeder = self.ramp()
        other = self.way(6, [(10, 5), (20, 0)], dir=1)
        self.assertEqual(osm_roads.inherit_dest([tagged, feeder, other]), 0)

    def test_the_walk_goes_on_up_an_unbroken_ramp_and_stops_at_the_road(self):
        tagged, mid = self.ramp()
        first = self.way(7, [(0, 0), (10, 0)], dir=1)
        road = dict(id=8, hw='trunk', dir=1, nodes=[(-10, 0), (0, 0), (0, 10)])
        self.assertEqual(osm_roads.inherit_dest([tagged, mid, first, road]), 2)
        self.assertEqual(first['dest'], tagged['dest'])
        self.assertNotIn('dest', road)


class TestInteriorNodeMerge(unittest.TestCase):
    """rd_build.build_graphs splits a road at a ramp's merge node on its own node-sharing
    count, even when OSM never split the road's own way there. So find_signposts, which
    runs after that split, does not need the ramp-names fix for unsplit roads (c6c61f9)."""

    def setUp(self):
        rd_build.use_profile(clarion_profile.load(str(ROOT / 'profiles' / 'iceland.toml')))

    def test_road_splits_at_the_ramps_interior_node(self):
        road = dict(id=1, hw='trunk', name='MAIN', ref=None, dir=0,
                    nodes=[(-21.902, 64.130), (-21.900, 64.130), (-21.898, 64.130)])
        ramp = dict(id=2, hw='trunk_link', ref=None, dir=1, dest={'destination': 'Test'},
                    nodes=[(-21.900, 64.130), (-21.900, 64.132)])
        parcels = rd_build.build_graphs([road, ramp], 'B60R080R', 1, True)
        P = next(p for p in parcels.values() if not p['ring'])
        road_links = [l for l in P['links'] if l[3] == 1]
        self.assertEqual(len(road_links), 2, 'one OSM way, unsplit, becomes two links either side of the merge')
        groups = rd_build.link_groups(P['links'], True)
        found = rd_build.find_signposts(P['links'], list(P['order']), P['index'], groups,
                                        {2: ramp['dest']}, upper=True)
        self.assertEqual(len(found), 2, 'the ramp is still signed off the road that OSM left unsplit, from both sides')


class TestFactoryRoundTrip(unittest.TestCase):
    """Decode the factory's own records and write them back byte for byte."""

    @classmethod
    def setUpClass(cls):
        path = os.environ.get(TILE_ENV)
        if not path or not os.path.exists(path):
            raise unittest.SkipTest('set %s to a factory tile with section 4 (B48R060R.DAT)' % TILE_ENV)
        from tile_scan import TileScan
        cls.recs = {}
        with TileScan(path) as t:
            for r in t.records(section=4):
                if r.n > 65536 or not r.is_zlib: continue
                try: p = r.plain()
                except zlib.error: continue
                if len(p) >= 24 and struct.unpack_from('>H', p, 4)[0] == 9:
                    cls.recs[struct.unpack_from('>HH', p, 0)] = p

    def test_the_spec_examples(self):
        for code, nsubs, texts in (((0xa40c, 0xd03e), 3, [b'0=COURTERON;2=D971', b'0=(A5)\x1f(A26)']),
                                   ((0xa41d, 0xd06c), 3, [b'0=CHAUMONT\x1fNANCY\x1fMULHOUSE\x1fDIJON-LYON;2=A5']),
                                   ((0xa50d, 0xd18c), None, [])):
            if code not in self.recs: self.skipTest('%04x %04x is not in this tile' % code)
            p = self.recs[code]
            d = sec4_write.decode(p)
            if nsubs: self.assertEqual(len(d['subs']), nsubs)
            got = [e['text'].rstrip(b'\0') for s in d['subs'] for g in s.get('groups', ()) for e in g['entries']]
            for t in texts: self.assertIn(t, got)
            self.assertEqual(sec4_write.encode(d), p, '%04x %04x' % code)

    def test_every_record(self):
        bad = [code for code, p in self.recs.items() if sec4_write.encode(sec4_write.decode(p)) != p]
        self.assertGreater(len(self.recs), 1000)
        self.assertEqual(bad, [])

    def test_sub_record_sizes_follow_the_layout(self):
        for code, p in list(self.recs.items())[:500]:
            w = words(p); d = sec4_write.decode(p)
            self.assertEqual(sec4_write.sub_offsets(d['subs']), [L for L in walk(w)], '%04x %04x' % code)


def walk(w):
    L = 11
    while True:
        yield L
        if w[L] == 0xffff: return
        L = w[L]


class TestGuidanceWords(unittest.TestCase):
    """G in the 0x00fa record: shape_words places it, the offsets follow it."""

    NODES = [(100, 200), (900, 240), (1500, 1800), (900, 1000)]
    CHAIN = [(1, 0, 1, [(300, 210), (600, 225)]), (2, 1, 2, [(1100, 900)])]

    def test_shape_words_with_g(self):
        plain = fa_encode.shape_words(self.CHAIN, self.NODES, styles=[0x101e, 0x101e])
        withg = fa_encode.shape_words(self.CHAIN, self.NODES, styles=[0x101e, 0x101e], gs={1: 37, 2: 63})
        self.assertEqual(len(withg), len(plain) + 2)
        self.assertEqual(withg[0], plain[0] + 2, 'the length word counts the two G words')
        self.assertEqual(withg[1], plain[1], 'the point count does not')
        self.assertEqual(withg[:7], [withg[0]] + plain[1:7])
        # occurrence 1 = the end of link 1, where link 2's header starts: y gets 0x1000, G after the key
        p = 7 + 2 + 3 + 2 * 3                     # start point, link-1 header, three points
        self.assertEqual(plain[p - 1] & 0x1000, 0)
        self.assertEqual(withg[p - 1] & 0x1000, 0x1000)
        self.assertEqual(withg[p:p + 3], [0xffff, 37, 2], 'key, G, link id (no fresh style word)')
        self.assertEqual(withg[-3] & 0x1000, 0x1000, "the last point's y announces a G in the tail")
        self.assertEqual(withg[-2:], [0xffff, 63], 'tail: key then G')
        self.assertEqual(plain[-1], 0xffff)

    def test_shape_words_with_upper_link(self):
        plain = fa_encode.shape_words(self.CHAIN, self.NODES, styles=[0x101e, 0x101e])
        up = fa_encode.shape_words(self.CHAIN, self.NODES, styles=[0x101e, 0x101e], upper=[0x2007])
        self.assertEqual(up[0], 0x2000 | plain[0] + 1, 'count in bits 13-15, length one word more')
        self.assertEqual(up[1:6], plain[1:6])
        self.assertEqual(up[6:8], [0x2007, 0x0000], 'before the last header word')
        self.assertEqual(up[8:], plain[7:])
        pts = fa_encode.point_words(self.CHAIN, 1, [0x101e, 0x101e], head=1)
        self.assertEqual([o for o, _, _ in pts], [o + 1 for o, _, _ in fa_encode.point_words(self.CHAIN, 1, [0x101e, 0x101e])])
        for slot, xoff, nid in fa_encode.key_slots(self.CHAIN, [0x101e, 0x101e], head=1):
            self.assertEqual(up[xoff] & 0x7ff, self.NODES[nid][0])
            self.assertEqual(up[slot], 0xffff)
        rec, _ = fa_encode.build_record(1, 96, 898, 7, 9, self.NODES, [self.CHAIN, [(3, 2, 3, [])]], hws=['primary', 'primary'],
                                        styles=[[0x101e, 0x101e], [0x101e]], country=352, uppers=[[0x2007], []])
        strings = fa_encode.link_strings(rec)
        self.assertEqual([s['typ'] for s in strings], [2, 0])
        self.assertEqual([[p[1] for p in s['pts']] for s in strings], [[100, 300, 600, 900, 1100, 1500], [1500, 900]])
        shapes = fa_encode.parse_record(rec, 1)[2]
        self.assertTrue(all(S['ok'] for S in shapes))
        self.assertEqual([S['links'] for S in shapes], [[1, 2], [3]])

    def test_coarse_words_are_filled_in_place(self):
        self.assertEqual(fa_encode.coarse_words('primary', '1'), [0x8000, 0x6000], 'highest level first, ids left for lev_graph')
        self.assertEqual(fa_encode.coarse_words('tertiary', '1'), [], 'class 7 stays at level 2')
        self.assertEqual(fa_encode.coarse_words('ferry'), [0x8000, 0x6000])
        self.assertEqual(fa_encode.coarse_words('primary'), [], 'a primary with no number stays off')
        self.assertEqual(fa_encode.coarse_words('primary', None, 'roundabout'), [0x8000, 0x6000], 'its roundabout joins numbered roads')
        self.assertEqual(fa_encode.coarse_words('trunk_link'), [0x8000, 0x6000])
        self.assertEqual(fa_encode.coarse_words('secondary_unnumbered', None, 'roundabout'), [], 'class 6 stays off')
        rec, _ = fa_encode.build_record(1, 96, 898, 7, 9, self.NODES, [self.CHAIN], hws=['primary'], styles=[[0x101e, 0x101e]],
                                        country=352, uppers=[fa_encode.coarse_words('primary', '1') + [0x2007]])
        import lev_graph
        pc = (96 * 32 + 7, 898 * 32 + 9)
        buf = bytearray(rec); st = collections.Counter()
        upper = {((pc[0] // 4, pc[1] // 4), 4, 7): {4: 21, 5: 3}}
        self.assertTrue(lev_graph.fill_record(buf, 1, upper, st))
        S = fa_encode.parse_record(bytes(buf), 1)[2][0]
        w = struct.unpack('>%dH' % (len(buf) // 2), buf)
        self.assertTrue(S['ok'])
        self.assertEqual(w[S['at'] + 6:S['at'] + 9], (0x8003, 0x6015, 0x2007))
        self.assertEqual(len(buf), len(rec), 'the record keeps its size')

    def test_level5_takes_whole_routes_by_tier(self):
        road = lambda i, ref, x, hw='primary': dict(id=i, hw=hw, ref=ref, nodes=[[x, 64.0], [x, 64.1]])
        piece = lambda i, hw, *pts: dict(id=i, hw=hw, nodes=[list(p) for p in pts])
        ways = [road(1, 'E8;8', 0), road(2, '8', 0.01), road(3, '12', 0.02), road(4, '345', 0.03), road(5, '346', 0.04),
                piece(10, 'primary', (0, 64.1), (0.005, 64.1)), piece(11, 'primary', (0.005, 64.1), (0.01, 64.1)),
                piece(12, 'trunk_link', (0.03, 64.0), (0.04, 64.0)),
                piece(13, 'primary', (0.04, 64.1), (0.05, 64.2)), piece(14, 'primary', (0.05, 64.2), (0.06, 64.2))]
        try:
            km5, km4 = fa_encode.pick_level5(ways, share=0.35)
            self.assertEqual(fa_encode.LEVEL5_ROUTES, {'E8', '8'}, 'the E-road, then its number, whole')
            self.assertTrue(0.35 <= km5 / km4 < 0.45)
            self.assertEqual(fa_encode.coarse_levels('primary', '345'), (4,))
            self.assertEqual(fa_encode.coarse_levels('primary', '12;8'), (5, 4))
            self.assertEqual([fa_encode.coarse_levels(w['hw'], None, None, w['id']) for w in ways[5:]],
                             [(5, 4), (5, 4), (4,), (), ()], 'a chain between level-5 roads, a ramp between level-4 ones, a dead end')
            self.assertEqual(fa_encode.coarse_levels('ferry', '345'), (4,), 'a numbered ferry goes with its route')
            self.assertEqual(fa_encode.coarse_levels('ferry'), (5, 4))
        finally:
            fa_encode.LEVEL5_ROUTES = fa_encode.PIECES = None

    def test_level5_takes_lettered_motorways_before_plain_numbers(self):
        road = lambda i, ref, x, hw='primary': dict(id=i, hw=hw, ref=ref, nodes=[[x, 52.0], [x, 52.1]])
        ways = [road(1, '7', 0), road(2, '8', 0.01), road(3, 'A4', 0.02, 'motorway'), road(4, 'S7', 0.03, 'motorway'),
                road(5, '1234K', 0.04), road(6, 'B2', 0.05)]
        try:
            fa_encode.pick_level5(ways, share=0.3)
            self.assertEqual(fa_encode.LEVEL5_ROUTES, {'A4', 'S7'})
            fa_encode.pick_level5(ways, share=0.6)
            self.assertEqual(fa_encode.LEVEL5_ROUTES, {'A4', 'S7', '7', '8'}, 'a lettered road that is no motorway stays last')
        finally:
            fa_encode.LEVEL5_ROUTES = fa_encode.PIECES = None

    def test_a_roundabout_is_held_at_two_points(self):
        ring = dict(id=1, hw='primary', nodes=[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]])
        self.assertEqual(fa_encode.bridging([ring], [dict(nodes=[[1, 0], [5, 0]]), dict(nodes=[[0, 1], [0, 5]])]), [ring])
        self.assertEqual(fa_encode.bridging([ring], [dict(nodes=[[1, 0], [5, 0]])]), [], 'held at one point it goes nowhere')

    def test_pin_crossings_and_forced_nodes(self):
        # a way over the level-2 parcel line at lon -22.0: the crossing becomes a point of the way
        w = dict(id=1, hw='primary', nodes=[[-22.001, 64.01], [-21.999, 64.0105]])
        pinned = rd_build.pin_crossings([w])
        self.assertEqual(len(pinned), 1)
        self.assertEqual(len(w['nodes']), 3)
        self.assertAlmostEqual(w['nodes'][1][0], -22.0, places=9)
        self.assertEqual([len(run) for _, run in rd_build.cut(w['nodes'], 2)], [2, 2], 'not cut a second time')
        self.assertEqual(rd_build.pin_crossings([w]), pinned, 'a second pass adds nothing')
        self.assertEqual(len(w['nodes']), 3)

    def test_coarse_runs_end_at_junctions(self):
        link = lambda a, b, chain, d=0: (a, b, 10.0, 1, None, 'primary', '1', None, [], chain, d, None)
        L = [link(0, 1, 0), link(1, 2, 0), link(2, 3, 0), link(3, 4, 0, 1), link(2, 9, 1)]
        runs = rd_build.coarse_runs({'p': dict(links=L)})['p']
        self.assertEqual(runs, [0, 0, 2, 3, 4], 'a new run past the junction at node 2 and where the one-way sense changes')
        self.assertEqual(rd_build.levels_above(L[:2], 2, None), [2, 2], 'a primary link is at levels 4 and 5 too')
        self.assertEqual(rd_build.levels_above(L[:2], 1, [7, None]), [3, 0], 'at level 1 only under a level-2 link')
        ring = (1, 2, 10.0, 1, None, 'primary', '1', None, [], 0, 0, 'roundabout')
        self.assertEqual(rd_build.coarse_runs({'p': dict(links=[link(0, 1, 0), ring, link(2, 3, 0)])})['p'], [0, 1, 2],
                         'and where the link code changes')
        loop = [link(7, 1, 0), link(1, 2, 0), link(2, 3, 0), link(3, 1, 0)]
        self.assertEqual(rd_build.coarse_runs({'p': dict(links=loop)})['p'], [0, 1, 2, 3],
                         'a loop is not closed inside one run, nor left as two runs between one pair of nodes')

    def test_coarse_runs_leave_one_run_between_a_pair_of_nodes(self):
        # the two sides of a split road between junctions 1 and 3: whole, they would be two
        # level-4 links between one pair of nodes, which the stock card never has
        link = lambda a, b, chain, hw='primary': (a, b, 10.0, 1, None, hw, '1', None, [], chain, 1, None)
        sides = lambda hw: [link(0, 1, 0, hw), link(1, 2, 0, hw), link(2, 3, 0, hw), link(3, 4, 0, hw),
                            link(3, 7, 1, hw), link(7, 8, 1, hw), link(8, 1, 1, hw)]
        self.assertEqual(rd_build.coarse_runs({'p': dict(links=sides('primary'))})['p'], [0, 1, 1, 3, 4, 5, 5],
                         'the side of fewer links stays whole, the other is cut in the middle')
        self.assertEqual(rd_build.coarse_runs({'p': dict(links=sides('residential'))})['p'], [0, 1, 1, 3, 4, 4, 4],
                         'a road off the coarse levels is left alone')

    def test_link_groups_break_where_the_upper_link_changes(self):
        link = lambda a, b: (a, b, 10.0, 1, None, 'primary', None, None, [], 0, 0, None)
        L = [link(0, 1), link(1, 2), link(2, 3)]
        self.assertEqual(rd_build.link_groups(L, True), [[0, 1, 2]])
        self.assertEqual(rd_build.link_groups(L, True, [7, 7, 8]), [[0, 1], [2]])
        self.assertEqual(rd_build.link_groups(L, True, [None, None, None]), [[0, 1, 2]])

    def test_follow_upper_turns_links_against_their_upper_link(self):
        link = lambda a, b, way, chain, d=0: (a, b, 10.0, way, None, 'primary', None, None, ['%d.1' % a, '%d.2' % a], chain, d, None)
        L = [link(0, 1, 1, 0), link(1, 2, 1, 0, 1), link(2, 3, 1, 0), link(5, 6, 2, 1)]
        parcels = {'p': {'links': list(L)}}
        n = rd_build.follow_upper(parcels, {'p': [7, 7, 8, None]}, {'p': [True, True, False, True]})
        self.assertEqual(n, 2)
        got = parcels['p']['links']
        self.assertEqual([(l[0], l[1]) for l in got], [(2, 1), (1, 0), (2, 3), (5, 6)])
        self.assertEqual(got[0][10], -1, 'a one-way link keeps its sense when turned')
        self.assertEqual(got[0][8], ['1.2', '1.1'], 'inner points turn with the link')
        self.assertEqual(got[2:], L[2:], 'a link that runs with its upper link, or has none, stays')

    def test_way_line_span(self):
        line = rd_build.WayLine([(0.0, 64.0), (0.001, 64.0), (0.001, 64.001), (0.0, 64.0)])
        off, lo, hi, fwd = line.span((0.0005, 64.0), (0.001, 64.0005), 80)
        self.assertTrue(fwd)
        self.assertFalse(line.span((0.001, 64.0005), (0.0005, 64.0), 80)[3])
        self.assertLess(off, 0.01)
        self.assertAlmostEqual(lo, rd_build.dist((0.0, 64.0), (0.0005, 64.0)), 3)
        self.assertGreater(hi, lo)
        total = line.cum[-1]
        _, lo, hi, _ = line.span((0.001, 64.001), (0.0, 64.0), total - line.cum[2])
        self.assertEqual((lo, hi), (line.cum[2], total), 'the closing node counts as the end, not the start')

    def test_way_line_span_on_a_ring_of_two_like_halves(self):
        # Storuman, E12: a ring closed at N; the level-2 link from S back to N is as long as the way N to S
        m, lat = 1 / (111320 * math.cos(math.radians(65.0))), 1 / 111320
        N, W, S, E = (0.0, 65.0 + 9 * lat), (-9 * m, 65.0), (0.0, 65.0 - 9 * lat), (9 * m, 65.0)
        line = rd_build.WayLine([N, W, S, E, N])
        half = line.cum[2]
        near_e = (8.5 * m, 65.0 + 0.5 * lat)       # a thinned point, a unit off the way
        self.assertEqual(line.span(S, N, half - 2)[1:3], (0.0, half), 'by length alone the first half wins the tie')
        self.assertEqual(line.span(S, N, half - 2, [near_e])[1:], (half, line.cum[-1], True))
        self.assertEqual(line.span(N, S, half - 2, [(-8.5 * m, 65.0)])[1:], (0.0, half, True))
        self.assertEqual(line.span(W, S, line.cum[2] - line.cum[1], [near_e])[1:3], (line.cum[1], half), 'one stretch fits: nothing to decide')

    def test_point_and_key_slots_shift_with_g(self):
        gs = {0: 11, 1: 37, 2: 63}
        pts = fa_encode.point_words(self.CHAIN, 1, [0x101e, 0x101e], gs)
        slots = fa_encode.key_slots(self.CHAIN, [0x101e, 0x101e], gs)
        sw = fa_encode.shape_words(self.CHAIN, self.NODES, styles=[0x101e, 0x101e], gs=gs)
        for off, lid, role in pts:
            self.assertEqual(sw[off] & 0x7ff, [x for x, y in self.coords()][[o for o, _, _ in pts].index(off)])
        for slot, xoff, nid in slots:
            self.assertEqual(sw[xoff] & 0x7ff, self.NODES[nid][0], 'x word of occurrence')
            self.assertEqual(sw[slot], 0xffff, 'the key placeholder')
            self.assertIn(sw[slot + 1], gs.values(), 'G follows the key')
        plain, _ = fa_encode.build_record(1, 96, 898, 7, 9, self.NODES, [self.CHAIN], hws=['primary'],
                                          styles=[[0x101e, 0x101e]], country=352, gs={0: gs})
        self.assertEqual(fa_encode.link_strings(plain)[0]['pts'][0][5]['G'], 11)

    def coords(self):
        out = [self.NODES[self.CHAIN[0][1]]]
        for lid, a, b, inner in self.CHAIN: out += inner + [self.NODES[b]]
        return out

    def test_link_strings_reads_back_what_build_record_wrote(self):
        gs = {0: {1: 37}}
        plain, _ = fa_encode.build_record(1, 96, 898, 7, 9, self.NODES, [self.CHAIN], hws=['primary'],
                                          styles=[[0x101e, 0x101e]], country=352, gs=gs)
        S = fa_encode.link_strings(plain)
        self.assertEqual(len(S), 1)
        nodes = [(pt[0], pt[1], pt[2], pt[5]) for pt in S[0]['pts'] if pt[5] is not None]
        self.assertEqual([(x, y) for _, x, y, _ in nodes], [self.NODES[0], self.NODES[1], self.NODES[2]])
        self.assertEqual([n['G'] for _, _, _, n in nodes], [None, 37, None])
        occ = fa_encode.occurrence_words(fa_encode.LAST.index)
        self.assertEqual(occ[0], [o for o, _, _, _ in nodes], 'occurrence_words names the x words')
        self.assertEqual(sec4_check.key_base(plain), 22)

    def test_without_gs_nothing_changes(self):
        a = fa_encode.build_record(1, 96, 898, 7, 9, self.NODES, [self.CHAIN], hws=['primary'],
                                   styles=[[0x101e, 0x101e]], country=352)
        b = fa_encode.build_record(1, 96, 898, 7, 9, self.NODES, [self.CHAIN], hws=['primary'],
                                   styles=[[0x101e, 0x101e]], country=352, gs={})
        self.assertEqual(a, b)
        c = fa_encode.build_record(2, 96, 898, 7, 9, self.NODES, [self.CHAIN], hws=['primary'], country=352, gs={0: {1: 5}})
        d = fa_encode.build_record(2, 96, 898, 7, 9, self.NODES, [self.CHAIN], hws=['primary'], country=352)
        self.assertEqual(c, d, 'level 2 ignores gs')


class TestParcelInvariants(unittest.TestCase):
    """A synthetic parcel: a two-way road through a junction, a one-way ramp leaving it, a
    crossing road, built the way rd_build does it, then checked the way sec4_check does."""

    def parcel(self):
        # nodes: 0 road start, 1 junction, 2 road end, 3 ramp end, 4 crossing road end, 5 the other
        nodes = [(100, 1000), (1000, 1000), (1900, 1000), (1700, 1300), (1000, 100), (1000, 1900)]
        idx = {n: i for i, n in enumerate(nodes)}
        # (from, to, length, way, name, hw, ref, maxspeed, inner, chain id, dir, junction)
        L = [(nodes[0], nodes[1], 900, 10, 'VESTURLANDSVEGUR', 'trunk', '1', None, [(500, 1000)], 0, 0, None),
             (nodes[1], nodes[2], 900, 10, 'VESTURLANDSVEGUR', 'trunk', '1', None, [], 0, 0, None),
             (nodes[1], nodes[3], 800, 20, None, 'trunk_link', None, None, [(1300, 1100)], 1, 1, None),
             (nodes[4], nodes[1], 900, 30, 'X', 'secondary', None, None, [], 2, 0, None),
             (nodes[1], nodes[5], 900, 30, 'X', 'secondary', None, None, [], 2, 0, None)]
        groups = rd_build.link_groups(L, True)
        ids = rd_build.link_ids(L, 1)
        chains = rd_build.chains_of(L, idx, True, ids, groups)
        return nodes, idx, L, groups, chains

    def build(self, signs):
        nodes, idx, L, groups, chains = self.parcel()
        found = rd_build.find_signposts(L, nodes, idx, groups, signs, upper=True)
        styles = [[0x101e] * len(c) for c in chains]; hws = [L[g[0]][5] for g in groups]
        dirs = [[L[k][10] for k in g] for g in groups]
        gs = {}
        for s in found: gs.setdefault(s['exit'][0], {})[s['exit'][1]] = 0
        fa0, _ = fa_encode.build_record(1, 96, 898, 7, 9, nodes, chains, hws=hws, styles=styles, country=352, dirs=dirs, gs=gs)
        occ = fa_encode.occurrence_words(fa_encode.LAST.index)
        subs = rd_build.signpost_subs(found, occ, rd_build.ring_hops(fa0))
        for s, Lw in zip(subs, sec4_write.sub_offsets(subs)):
            for i, o in gs.items():
                for n in o:
                    if occ[i][n] - 22 == s['key']: o[n] = Lw
        fa, _ = fa_encode.build_record(1, 96, 898, 7, 9, nodes, chains, hws=hws, styles=styles, country=352, dirs=dirs, gs=gs)
        s4 = sec4_write.encode(dict(code=struct.unpack_from('>HH', fa, 0), country=352, subs=subs))
        return found, subs, fa, s4

    def test_the_ramp_is_signed_from_the_west_first(self):
        found, subs, fa, s4 = self.build({20: {'destination': 'Akranes', 'destination:ref': '47'}})
        self.assertEqual([f['approach'] for f in found], [(0, 0), (2, 0), (2, 2)], 'west at 18 degrees, then the crossing road at 72 and 108')
        s = found[0]
        self.assertEqual(s['text'], '0=AKRANES;2=47')
        self.assertEqual(s['bits'], sec4_write.APPROACH_FWD, 'the road link runs west to east into the junction')
        self.assertEqual(len(subs), 1)
        e = subs[0]['groups'][0]['entries'][0]
        self.assertEqual(subs[0]['groups'][0]['hdr'], 0x11, 'the ramp leaves forward in storage order, heading east-north-east')
        self.assertEqual(e['dir'] & 0x0fff, 0x0800)
        self.assertEqual(e['pairs'][0][0], 0x0140)
        S = fa_encode.link_strings(fa)
        nodes = sec4_check.nodes_of(S)
        J = nodes[subs[0]['key'] + 22]; R = nodes[e['pairs'][0][1] + 22]
        # dir counts the ring steps from the ramp's node record to the road's
        cur = subs[0]['key'] + 22
        for _ in range(e['dir'] >> 12): cur = S[nodes[cur][0]]['pts'][nodes[cur][1]][5]['key'] + 22
        self.assertEqual(nodes[cur][0], R[0], 'the steps end on the approach road\'s own record of the junction')
        road = struct.unpack('>%dH' % (len(fa) // 2 - 22), fa[44:]); rec = struct.unpack('>%dH' % (len(s4) // 2), s4)
        self.assertEqual(sec4_check.read_sign(road, rec, cur - 22, 0, subs[0]['key'], 0)[:2], (0, b'0=AKRANES;2=47'))
        self.assertEqual(sec4_check.read_sign(road, rec, cur - 22, 1, subs[0]['key'], 0)[1], None, 'not from the east')
        self.assertEqual(S[J[0]]['pts'][J[1]][1:3], (1000, 1000), 'the key names the junction')
        self.assertEqual(S[R[0]]['pts'][R[1]][1:3], (100, 1000), 'the ref names the far end of the approach link')
        self.assertEqual(S[J[0]]['pts'][J[1]][5]['G'], 11)
        self.assertEqual(sec4_check.check_pair(fa, s4), [])
        self.assertEqual(sec4_check.check_pair(fa, s4, subs), [])

    def test_two_way_ramp_of_two_links_signs_only_the_entrance(self):
        # Way 20 is split into two links by node M. L1 leaves Grove; L2's far end only
        # reaches Vesturlandsvegur, the road the ramp is signed for, and must stay unsigned.
        nodes = [(-1000, 1000), (0, 1000), (500, 1000), (1000, 1000), (1500, 1000), (0, 2000)]
        idx = {n: i for i, n in enumerate(nodes)}
        L = [(nodes[0], nodes[1], 1000, 1, 'Grove', 'secondary', None, None, [], 10, 0, None),
             (nodes[1], nodes[2], 500, 20, None, 'trunk_link', None, None, [], 11, 0, None),
             (nodes[2], nodes[3], 500, 20, None, 'trunk_link', None, None, [], 11, 0, None),
             (nodes[3], nodes[4], 500, 2, 'Vesturlandsvegur', 'trunk', None, None, [], 12, 0, None),
             (nodes[5], nodes[1], 1000, 3, 'Grove', 'secondary', None, None, [], 13, 0, None)]
        groups = rd_build.link_groups(L, True)
        found = rd_build.find_signposts(L, nodes, idx, groups, {20: {'destination': 'Vesturlandsvegur'}}, upper=True)
        self.assertEqual({s['exit'] for s in found}, {(1, 0)}, 'signed where the ramp leaves Grove')
        self.assertEqual(found[0]['approach'], (0, 0), 'the approach is Grove, not the ramp\'s own destination road')

    def test_a_wrong_dir_or_header_is_caught(self):
        _, subs, fa, _ = self.build({20: {'destination': 'Akranes'}})
        code = struct.unpack_from('>HH', fa, 0)
        e = subs[0]['groups'][0]['entries'][0]
        for change in (dict(dir=e['dir'] ^ 0x1000), dict(dir=e['dir'] ^ 0x0c00)):
            bad = [dict(key=subs[0]['key'], groups=[dict(hdr=0x11, entries=[dict(e, **change)])])]
            self.assertTrue(sec4_check.check_pair(fa, sec4_write.encode(dict(code=code, country=352, subs=bad))), change)
        bad = [dict(key=subs[0]['key'], groups=[dict(hdr=0x21, entries=[e])])]
        probs = sec4_check.check_pair(fa, sec4_write.encode(dict(code=code, country=352, subs=bad)))
        self.assertTrue(any('cannot leave on side' in p for p in probs), probs)

    def test_a_second_sign_for_one_in_link_is_dropped(self):
        nodes, idx, L, groups, chains = self.parcel()
        found = rd_build.find_signposts(L, nodes, idx, groups, {20: {'destination': 'Akranes'}}, upper=True)
        rd_build.STATE.signpost_dropped.clear()
        subs = rd_build.signpost_subs(found[:1] + [dict(found[0], text='0=BORGARNES')], {i: list(range(0, 400, 20)) for i in range(3)},
                                      lambda a, b: 1)
        self.assertEqual(len(subs[0]['groups'][0]['entries']), 1)
        self.assertEqual(rd_build.STATE.signpost_dropped['second sign for one in link'], 1)

    def test_rings_survive_the_g_words(self):
        _, _, fa, _ = self.build({20: {'destination': 'Akranes'}})
        S = fa_encode.link_strings(fa)
        nodes = sec4_check.nodes_of(S)
        at_junction = [off for off, (si, k) in nodes.items() if S[si]['pts'][k][1:3] == (1000, 1000)]
        self.assertEqual(len(at_junction), 3, 'the junction appears once per chain through it')
        self.assertEqual(sec4_check.ring_problems(S, nodes, 22), [])
        for off in at_junction:
            si, k = nodes[off]
            self.assertIn(S[si]['pts'][k][5]['key'] + 22, at_junction)

    def test_a_wrong_offset_is_caught(self):
        _, subs, fa, s4 = self.build({20: {'destination': 'Akranes'}})
        broken = dict(code=struct.unpack_from('>HH', fa, 0), country=352,
                      subs=[dict(key=subs[0]['key'] + 1, groups=subs[0]['groups'])])
        probs = sec4_check.check_pair(fa, sec4_write.encode(broken))
        self.assertTrue(any('is not a node record' in p or 'whose G' in p for p in probs), probs)
        w = bytearray(fa)
        S = fa_encode.link_strings(fa)
        off = [pt[0] for s in S for pt in s['pts'] if pt[5] and pt[5]['G'] is not None][0]
        struct.pack_into('>H', w, 2 * (off + 3), 99)   # the G word of a node with a style word
        probs = sec4_check.check_pair(bytes(w), s4)
        self.assertTrue(probs)

    def test_blank_destination_tags_produce_no_sign(self):
        # a destination tag that trims to nothing must never reach a sub-record as a null
        nodes, idx, L, groups, chains = self.parcel()
        found = rd_build.find_signposts(L, nodes, idx, groups, {20: {'destination': ' ; '}}, upper=True)
        self.assertEqual(found, [])

    def test_without_signs_the_record_is_unchanged(self):
        nodes, idx, L, groups, chains = self.parcel()
        styles = [[0x101e] * len(c) for c in chains]; hws = [L[g[0]][5] for g in groups]
        a = fa_encode.build_record(1, 96, 898, 7, 9, nodes, chains, hws=hws, styles=styles, country=352)
        self.assertEqual(rd_build.find_signposts(L, nodes, idx, groups, {}, True), [])
        b = fa_encode.build_record(1, 96, 898, 7, 9, nodes, chains, hws=hws, styles=styles, country=352, gs={})
        self.assertEqual(a, b)
        self.assertEqual(sec4_check.check_pair(a[0], None), [])


class TestApproachInTrueAngles(unittest.TestCase):
    """A level-1 parcel unit is about 0.66 as wide as it is tall at 64 N, so the approach
    is picked on headings scaled by kx. The junctions are from Iceland parcel (96, 902, 5, 6)
    and (96, 902, 4, 3)."""
    KX = 0.655

    def found(self, J, ends, ramp_to, kx):
        nodes = [J, ramp_to] + [e for e, _ in ends]
        idx = {n: i for i, n in enumerate(nodes)}
        L = [(J, ramp_to, 100, 20, None, 'trunk_link', None, None, [], 0, 1, None)]
        L += [(e, J, 30, 30 + i, 'X', 'tertiary', None, None, [], 1 + i, d, None) for i, (e, d) in enumerate(ends)]
        return L, rd_build.find_signposts(L, nodes, idx, rd_build.link_groups(L, True), {20: {'destination:ref': '49'}}, True, kx)

    def test_the_straighter_approach_is_the_one_in_true_angles(self):
        # Viðarhöfði, 64.12474 N 21.79749 W: 75 against 86 degrees in parcel units, 87 against 80 on the ground
        args = (984, 2022), [((993, 2001), 0), ((982, 2047), 0)], (844, 2001)
        L, f = self.found(*args, 1.0)
        self.assertEqual(f[0]['approach'][0], 1, 'parcel units pick the arm from the south')
        L, f = self.found(*args, self.KX)
        self.assertEqual([x['approach'][0] for x in f], [2, 1], 'the arm from the north turns less; the other is under 110 and signed too')

    def test_no_departure_limit(self):
        # Fífuhvammsvegur: the ramp's one approach turns 100.2 degrees on the ground; the road runs on one-way
        args = (1957, 1702), [((1949, 1708), 1), ((1965, 1696), -1)], (1968, 1711)
        self.assertEqual(len(self.found(*args, self.KX)[1]), 1)


class TestFactoryApproach(unittest.TestCase):
    """The approach the factory signed at four junctions of the 2017 European QY8 card
    (218-120), points as stored. An arm is (next point, highway, sense, way): sense 'in'
    arrives one-way, 'out' leaves one-way, 'both' is two-way."""
    SIGN = {'destination': 'X'}

    def found(self, J, arms, kx, signs):
        nodes = [J] + [p for p, _, _, _ in arms]
        idx = {n: i for i, n in enumerate(nodes)}
        L = [((J, p) if sense == 'out' else (p, J)) + (30, way, None, hw, None, None, [], i, int(sense != 'both'), None)
             for i, (p, hw, sense, way) in enumerate(arms)]
        return rd_build.find_signposts(L, nodes, idx, rd_build.link_groups(L, True), signs, True, kx)

    def test_an_exit_signed_at_124_degrees(self):
        # B38R070R 9f6f ca4d, 0=BENAVENTE;2=A-52: off a roundabout, signed from the ring
        f = self.found((1693, 1575), [((1703, 1563), 'trunk', 'in', 1), ((1679, 1578), 'trunk', 'out', 2),
                                      ((1711, 1578), 'trunk_link', 'out', 3)], 1.1164, {3: self.SIGN})
        self.assertEqual([x['approach'] for x in f], [(0, 0)])

    def test_the_straighter_of_two_arms(self):
        # B48R060R a45e d11f, 2=N57: 72 degrees from the east, 108 from the west, signed from the east
        arms = [((1979, 1021), 'tertiary', 'both', 1), ((1920, 1016), 'tertiary', 'both', 2), ((1942, 993), 'tertiary_link', 'out', 3)]
        f = self.found((1948, 1018), arms, 0.9945, {3: self.SIGN})
        self.assertEqual(f[0]['approach'], (0, 0))
        self.assertEqual(len(f), 2, 'the factory left the second arm out here; under 110 degrees it signs it on 2 exits in 3')

    def test_a_second_arm_past_110_degrees_is_not_signed(self):
        # B48R060R a41d d06d, 0=REIMS;2=A5: 8 degrees from one side, 171 from the other
        f = self.found((211, 938), [((249, 1006), 'secondary', 'both', 1), ((187, 892), 'secondary', 'both', 2),
                                    ((173, 887), 'secondary_link', 'out', 3)], 1.0015, {3: self.SIGN})
        self.assertEqual([x['approach'] for x in f], [(0, 0)])

    def test_a_fork_is_signed_from_the_ramp(self):
        # B48R060R a43f d00c, 0=LA CHAPELLE-SAINT-LUC: one ramp in, two out
        arms = [((2047, 1476), 'primary_link', 'in', 1), ((2003, 1477), 'primary_link', 'out', 2), ((2006, 1479), 'primary_link', 'out', 3)]
        f = self.found((2025, 1477), arms, 0.9974, {2: self.SIGN})
        self.assertEqual([x['approach'] for x in f], [(0, 0)])
        self.assertEqual(self.found((2025, 1477), arms, 0.9974, {1: self.SIGN, 2: self.SIGN}), [], 'the sign came with the ramp')

    def test_a_side_road_joining_a_ramp_adds_no_sign(self):
        # B48R060R a44f d01c: the ramp is signed where it starts; the factory has no sign here
        arms = [((1310, 1464), 'primary_link', 'in', 1), ((1310, 1585), 'primary_link', 'out', 1), ((1288, 1499), 'service', 'in', 2)]
        self.assertEqual(self.found((1309, 1513), arms, 0.9958, {1: self.SIGN}), [])
        arms[1] = ((1310, 1585), 'primary_link', 'out', 3)
        f = self.found((1309, 1513), arms, 0.9958, {3: self.SIGN})
        self.assertEqual([x['approach'] for x in f], [(2, 0)], 'a ramp signed from here on takes the side road, not the ramp before it')

    def test_a_ramp_merging_from_the_far_side_does_not_take_the_sign_away(self):
        # Iceland, 64.09789 N 21.79318 W: two ramps both tagged 2=413 meet the road at one node
        arms = [((900, 1000), 'secondary', 'both', 1), ((1100, 1000), 'secondary', 'both', 2),
                ((1090, 1040), 'secondary_link', 'in', 3), ((1100, 1030), 'secondary_link', 'out', 4)]
        f = self.found((1000, 1000), arms, 0.655, {3: self.SIGN, 4: self.SIGN})
        self.assertEqual([x['approach'] for x in f], [(0, 0)])


if __name__ == '__main__':
    unittest.main()
