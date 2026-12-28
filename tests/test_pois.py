#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Facility icons and POINT search records: the position words, the
mixed 8/10-byte layer-25 group, the multi-parcel nearby tree, the extractor's tag rules and
the poi_point merge.

    python3 -m unittest tests.test_pois -v

The factory cases need OSM2CLARION_FACTORY_TILE (B48R060R.DAT, the tile the draft measured)
and OSM2CLARION_FACTORY_POINT (REFER001/POINT018.DAT inflated, Luxembourg) or they skip.
Nothing from either is written anywhere.
"""
import collections, contextlib, io, json, math, os, struct, sys, unittest, unittest.mock, zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import addre_io, clarion_bg, extract_pois, fa_encode, frames, point_io, poi_point, shape_index  # noqa: E402
from tile_scan import TileScan  # noqa: E402

TILE_ENV, POINT_ENV = 'OSM2CLARION_FACTORY_TILE', 'OSM2CLARION_FACTORY_POINT'


def factory_point():
    path = os.environ.get(POINT_ENV)
    if not path or not os.path.exists(path):
        raise unittest.SkipTest('set %s to an inflated POINT018.DAT' % POINT_ENV)
    return open(path, 'rb').read()


def factory_record(level, code):
    """The inflated section-1 background record with this parcel code, read off the tile
    one 2 KB prefix at a time (never read_tile)."""
    path = os.environ.get(TILE_ENV)
    if not path or not os.path.exists(path):
        raise unittest.SkipTest('set %s to a factory tile' % TILE_ENV)
    with TileScan(path) as t:
        for r in t.records(section=1, level=level):
            if not r.is_zlib or r.n > (4 << 20):
                continue
            head = zlib.decompressobj().decompress(bytes(t.m[r.off:r.off + 2048]))[:6]
            if len(head) == 6 and struct.unpack('>3H', head) == code + (0x19,):
                return r.plain()
    raise unittest.SkipTest('record %04x %04x not in the tile' % code)


def factory_fa_record(level, code):
    """The inflated section-1 0x00fa road-shape record with this parcel code - the plain
    sibling of factory_record's background record, same tile, same code+type scan."""
    path = os.environ.get(TILE_ENV)
    if not path or not os.path.exists(path):
        raise unittest.SkipTest('set %s to a factory tile' % TILE_ENV)
    with TileScan(path) as t:
        for r in t.records(section=1, level=level):
            if not r.is_zlib or r.n > (4 << 20):
                continue
            head = zlib.decompressobj().decompress(bytes(t.m[r.off:r.off + 2048]))[:6]
            if len(head) == 6 and struct.unpack('>3H', head) == code + (0xfa,):
                return r.plain()
    raise unittest.SkipTest('0x00fa record %04x %04x not in the tile' % code)


def latlon(la, lo, x, y):
    row, col = clarion_bg.parcel_rowcol(1, la, lo)
    return (row + y / 2048) / 48, (col + x / 2048) / 32 - 924


def km(a, b):
    import math
    return math.hypot((a[0] - b[0]) * 111.2, (a[1] - b[1]) * 111.2 * math.cos(math.radians(a[0])))


class TestTailTableEnd(unittest.TestCase):
    """A frame's block table is read to its own end, whatever lies behind it."""

    def frame(self, nblocks):
        recs = [struct.pack('>HH', 2, i) for i in range(nblocks)]
        cmp_, tail, blocks = point_io._pack_frame(recs, 1)
        return recs, cmp_, tail

    def read(self, nblocks, behind):
        recs, cmp_, tail = self.frame(nblocks)
        got, blocks, per = point_io._read_frame(cmp_ + tail + behind, 0, len(cmp_))
        self.assertEqual(got, recs)
        self.assertEqual(len(blocks), nblocks)

    def test_a_table_of_512_bytes_with_the_next_table_right_behind_it(self):
        self.assertEqual(len(self.frame(42)[2]), 512)
        self.read(42, self.frame(3)[2])

    def test_a_table_at_the_end_of_the_file(self):
        self.read(42, b'')

    def test_padding_behind_the_table(self):
        self.read(41, bytes(12))
        self.read(0, bytes(12))


class TestFormatCheck(unittest.TestCase):
    """point_io.Point reads the X08-03 layout only."""

    def test_qy7_file_is_refused_by_name(self):
        d = bytearray(0x1100)
        d[0x1032:0x1034] = bytes((6, 1))          # the X08-02 trie: cr 12, kw 1
        struct.pack_into('>I', d, 0x1016, 24 * 100)   # 100 rows of 24 bytes; 0x101a stays 0
        with self.assertRaisesRegex(ValueError, 'point_v5.Point'):
            point_io.Point(bytes(d))


class TestPositionWords(unittest.TestCase):
    """The two words after the parcel code are 0x800 | x, then y."""

    def test_data_record_writes_x_first(self):
        r = point_io.data_record((17, 2, 2, 3, 10), 5, 1564, 5, 3524, lat=0xa53c, lon=0xd11c, x=457, y=1773)
        self.assertEqual(r[18:26], bytes.fromhex('a53cd11c09c906ed'), 'CARLTON, POINT018 record 2747')
        f = point_io.parse_data_record(r)
        self.assertEqual((f['x'], f['y'], f['category'], f['subcategory']), (457, 1773, 5, 3524))

    def test_name_record_round_trip(self):
        nr = point_io.name_record('CLINIQUE SAINTE-THÉRÈSE ZITHA', (17, 2, 2, 3, 10), 5, 11, lat=0xa53c, lon=0xd11c,
                                  x=300, y=2018, address='RUE SAINTE-ZITHE', house='36',
                                  items=bytes.fromhex('075400003a34393a3b3a33393a00'),
                                  refs=((2, 0x40, 1506), (3, 0x40, 1513)), tel_idx=1523)
        self.assertEqual(nr[2:10], bytes.fromhex('a53cd11c092c07e2'))
        f = point_io.parse_name_record(nr)
        self.assertEqual((f['x'], f['y'], f['house'], f['address'], f['tel_idx']), (300, 2018, '36', 'RUE SAINTE-ZITHE', 1523))
        self.assertEqual(point_io.name_record(**f), nr)

    def test_factory_data_records_round_trip(self):
        d = factory_point()
        p = point_io.Point(d)
        for i, x, y in ((2747, 457, 1773), (3385, 300, 2018), (150, 1515, 1920)):   # CARLTON, Zitha, Aire de Berchem
            f = point_io.parse_data_record(p.rec(i))
            self.assertEqual((f['x'], f['y']), (x, y))
            self.assertEqual(point_io.data_record(f['levels'][:p.nlevel], p.nlevel, f['name_idx'], f['category'],
                                                  f['subcategory'], f['lat'], f['lon'], f['x'], f['y'], f['lang'],
                                                  f['flags'], f['data_id']), p.rec(i))

    def test_factory_name_records_round_trip(self):
        p = point_io.Point(factory_point())
        for nr in p.names:
            self.assertEqual(point_io.name_record(**point_io.parse_name_record(nr)), nr)

    def test_factory_settlements_read_x_first(self):
        """Settlement records use the same words: read x first, Luxembourg's towns land on
        their centres; read y first they are a kilometre off."""
        p = point_io.Point(factory_point())
        centres = {'GREVENMACHER': (49.6806, 6.4414), 'REMICH': (49.5450, 6.3669), 'VIANDEN': (49.9347, 6.2061),
                   'ECHTERNACH': (49.8117, 6.4217)}
        seen = 0
        for nr in p.names:
            f = point_io.parse_name_record(nr)
            if f['category'] != point_io.SETTLEMENT or f['name'] not in centres:
                continue
            seen += 1
            self.assertLess(km(latlon(f['lat'], f['lon'], f['x'], f['y']), centres[f['name']]), 0.4, f['name'])
            self.assertGreater(km(latlon(f['lat'], f['lon'], f['y'], f['x']), centres[f['name']]), 0.9, f['name'])
        self.assertEqual(seen, len(centres))


class TestNearbyTree(unittest.TestCase):
    """The slot-15 frame with many parcels per category."""

    def items(self):
        return [(10, 11, 0xffff, 0xb01e, 0xc31c, 0x800 | 1000, 500, 63, 'A'),
                (11, 11, 0xffff, 0xb01e, 0xc31c, 0x800 | 1000, 500, 63, 'B'),
                (12, 11, 0xffff, 0xb01e, 0xc31d, 0x800 | 7, 9, 63, 'C'),
                (13, 11, 0xffff, 0xb000, 0xc380, 0x800 | 1, 2, 63, 'D')]

    def test_layout(self):
        b = point_io.nearby_frame(self.items())
        # level 1: (b000, c300) and (b000, c380) ... the two level-1 keys cover la & 0xff80, lo & 0xff80
        l1 = [struct.unpack_from('>HIHHHHH', b, 16 * i) for i in range(2)]
        self.assertEqual([(e[3], e[4]) for e in l1], [(0xb000, 0xc300), (0xb000, 0xc380)])
        self.assertEqual(struct.unpack_from('>HHHI', b, 32), (5, 0xffff, 0xffff, 0xffffffff))
        self.assertEqual(l1[0][1], 0x80, 'the first child block follows at +0x100, in halfwords')
        self.assertEqual(l1[0][2], 8 * 1 + 5, 'and holds one entry')
        # depth first: L2, L3 and the two leaves of the first subtree, then the second subtree
        l3 = [struct.unpack_from('>HIHHHHH', b, 0x200 + 16 * i) for i in range(2)]
        self.assertEqual([(e[3], e[4], e[1], e[2]) for e in l3], [(0xb01e, 0xc31c, 0x180, 8 * 2 + 5), (0xb01e, 0xc31d, 0x200, 8 + 5)])
        self.assertEqual(struct.unpack_from('>HIHHHHH', b, 0x300), (8, 10, 0, 0, 0x0011, 0x8000 | 0x800 | 1000, 0x1f << 11 | 500))
        self.assertEqual(struct.unpack_from('>HHHI', b, 0x300 + 32), (5, 0xffff, 0xffff, 0x200 // 2), 'the leaf points back at its L3')
        self.assertEqual(len(b), 8 * 256)
        items, sub = point_io.parse_nearby(b, 0, 2)
        self.assertFalse(sub)
        self.assertEqual(sorted(it[:8] for it in items), sorted(it[:8] for it in self.items()))

    def test_sub_category_level(self):
        its = [(1, 5, 3524, 0xb01e, 0xc31c, 0x800 | 3, 4, 63, 'CARLTON'), (2, 5, 3500, 0xb01e, 0xc31c, 0x800 | 3, 4, 63, 'INN')]
        b = point_io.nearby_frame(its, sub=True)
        l4 = struct.unpack_from('>HIHHHHH', b, 0x300)
        self.assertEqual(l4[3:5], (0, 5), 'one entry keyed (0, category) under the parcel')
        leaf = [struct.unpack_from('>HIHHHHH', b, 0x400 + 16 * i) for i in range(2)]
        self.assertEqual([e[4] for e in leaf], [0x3500, 0x3524], 'items carry the sub-category as BCD, sorted')
        items, sub = point_io.parse_nearby(b, 0, 1)
        self.assertTrue(sub)
        self.assertEqual(sorted(it[:8] for it in items), sorted(it[:8] for it in its))

    def test_leaf_order_collates_accents(self):
        self.assertLess(point_io.collate('NÁRODNÉ'), point_io.collate('NEMZETI'))
        self.assertGreater(point_io.collate('LÜKSEMBURG'), point_io.collate('LUXENBORG'))

    def test_factory_frames_round_trip(self):
        d = factory_point()
        p = point_io.Point(d)
        a, n = struct.unpack_from('>IH', d, 0x800 + 6 * 15)
        t15 = addre_io.unaddr(a)
        codes = []
        for e in range(1000):
            w = struct.unpack_from('>HIIHHHHHHHHH', d, t15 + 28 * e)
            base, size, nl1 = addre_io.unaddr(w[1]), 2 * w[2], (w[5] - 5) // 8
            items, sub = point_io.parse_nearby(d, base, nl1, p.names)
            self.assertEqual(point_io.nearby_frame(items, sub), d[base:base + size], 'category %d' % w[11])
            self.assertEqual(w[6:11], (0x8000, 8, e, 0, 1))
            codes.append(w[11])
            if w[0] == 0xffff:
                break
        self.assertEqual(len(codes), 56)
        self.assertTrue({5, 6, 11, 30} <= set(codes))

    def test_category_frames_table(self):
        names = [point_io.name_record('ZITHA', (0, 0, 0), 3, 11, lat=0xb01e, lon=0xc31c, x=300, y=2018)]
        recs = [point_io.data_record((0, 0, 0), 3, 0, 11, lat=0xb01e, lon=0xc31c, x=300, y=2018)]
        blob, s15, s278 = point_io.category_frames(0x3300, 0, [(11, [(b'Z\0I\0', 0, 1)], recs)], names)
        w = struct.unpack_from('>HIIHHHHHHHHH', blob, 0)
        self.assertEqual(w[0], 0xffff)
        self.assertEqual(addre_io.unaddr(w[1]), 0x3400, 'the nearby block follows the one-entry table')
        self.assertEqual(w[2], 4 * 256 // 2, 'four blocks: three levels and a leaf')
        self.assertEqual(w[5:], (8 * 1 + 5, 0x8000, 8, 0, 0, 1, 11))
        items, sub = point_io.parse_nearby(blob, 0x100, 1, names)
        self.assertEqual(items[0][:8], (0, 11, 0xffff, 0xb01e, 0xc31c, 0x800 | 300, 2018, 63))


class TestIconGroups(unittest.TestCase):
    """Layer-25 points of 8 and 10 bytes in one sub-group, and the side section."""

    def check_icons(self, plain, npoints, nicons):
        rec = clarion_bg.parse_record(plain)
        g = rec['layers'][25]
        self.assertNotIn('raw', g, g.get('note'))
        shapes = [s for sub in [g] + g.get('more', []) for s in sub['shapes']]
        self.assertEqual(len(shapes), npoints)
        icons = [s for s in shapes if s['type'] == clarion_bg.ICON]
        self.assertEqual(len(icons), nicons)
        side = rec['sections']['points']
        for s in icons:
            self.assertEqual(s['idx'] % 6, 0)
            e = struct.unpack_from('>6H', side, 2 * s['idx'])
            self.assertEqual(e[:4] + (e[4] & 0xf000, e[5]), (0, 0, 0xffff, 0, 0x2000, 0))
        self.assertEqual(clarion_bg.build_record(rec), plain)
        return rec, icons, side

    def test_factory_level1_record(self):
        plain = factory_record(1, (0xa53c, 0xd11c))        # Luxembourg Gare
        rec, icons, side = self.check_icons(plain, 178, 166)
        self.assertEqual(len(side), 166 * 12)
        zitha = [s for s in icons if s['pts'][0] == (288, 2002)]
        self.assertEqual(struct.unpack_from('>6H', side, 2 * zitha[0]['idx'])[4], 0x2000 | 2000)

    def test_factory_level2_record(self):
        plain = factory_record(2, (0xa53f, 0xd112))
        rec, icons, side = self.check_icons(plain, 553, 521)
        self.assertEqual(len(rec['layers'][25]['shapes']), 553, 'one sub-group counts past 255: the count word is 16 bits')

    def test_synthetic_record_round_trip(self):
        pts = [(100, 200, 2000), (1500, 300, 3272), (7, 2047, 907), (7, 2047, 3524)]
        labels = [dict(type=0x806c, ref=0xffff, pts=[(50, 60)])]
        w = [0] * 22
        w[0], w[1] = clarion_bg.parcel_code(1, 3078, 28866)
        w[2] = 0x19
        w[7], w[8] = 0xffff, 0
        rec = dict(hdr=w, nlayers=26, layers={25: clarion_bg.icon_layer(pts, labels)},
                   sections={'points': clarion_bg.icon_side(pts)})
        plain = clarion_bg.build_record(rec)
        back, icons, side = self.check_icons(plain, 5, 4)
        self.assertEqual([struct.unpack_from('>6H', side, 2 * s['idx'])[4] & 0xfff for s in icons], [2000, 3272, 907, 3524])
        self.assertEqual(back['layers'][25]['shapes'][0], labels[0], 'the typed label keeps its 8-byte form')
        self.assertEqual(struct.unpack_from('>22H', plain, 0)[15:17], (len(plain) // 4 - 48 // 4, 4 * 12 // 4))

    def test_count_word_is_16_bits(self):
        g = dict(kind=0, shapes=[dict(type=0x100c, ref=0xffff, pts=[(i, i)]) for i in range(300)])
        raw = clarion_bg.build_group(g)
        self.assertEqual(struct.unpack_from('>HHH', raw, 0), (1, 3, 300))
        back = clarion_bg.parse_group(raw, 0, len(raw))
        self.assertEqual(len(back['shapes']), 300)
        self.assertEqual(clarion_bg.build_group(dict(kind=0x80, shapes=[]))[4:6], b'\x80\x00')


class TestParcels(unittest.TestCase):
    def test_parcel_of_matches_parcel_point(self):
        for lat, lon in ((64.1466, -21.9426), (63.4, -24.53), (66.65, -13.41), (49.6, 6.13)):
            row, col, x, y = clarion_bg.parcel_of(1, lat, lon)
            la, lo, py, px = addre_io.parcel_point(lat, lon)
            self.assertEqual((la, lo, px, py), clarion_bg.parcel_code(1, row, col) + (x, y))
            self.assertEqual(clarion_bg.parcel_rowcol(1, la, lo), (row, col))
            r2, c2, x2, y2 = clarion_bg.parcel_of(2, lat, lon)
            X, Y = col * 2048 + x, row * 2048 + y
            self.assertEqual((r2, c2, x2, y2), (Y // 8192, X // 8192, (X // 4) % 2048, (Y // 4) % 2048),
                             'the level-2 position follows from the level-1 words')
            self.assertEqual(clarion_bg.parcel_rowcol(2, *clarion_bg.parcel_code(2, r2, c2)), (r2, c2))


class TestExtract(unittest.TestCase):
    def test_classify(self):
        c = extract_pois.classify
        self.assertEqual(c({'amenity': 'restaurant', 'cuisine': 'pizza;italian'}), (6, 910))
        self.assertEqual(c({'amenity': 'restaurant', 'cuisine': 'icelandic'}), (6, 924))
        self.assertEqual(c({'amenity': 'fast_food', 'cuisine': 'burger'}), (6, 906))
        self.assertEqual(c({'amenity': 'cafe'}), (6, 924))
        self.assertEqual(c({'tourism': 'hotel', 'brand': 'Hilton'}), (5, 3511))
        self.assertEqual(c({'tourism': 'hotel', 'brand': 'Radisson Blu'}), (5, 3520))
        self.assertEqual(c({'tourism': 'guest_house'}), (5, 3500))
        self.assertEqual(c({'amenity': 'hospital'}), (11, 0xffff))
        self.assertEqual(c({'healthcare': 'hospital'}), (11, 0xffff))
        self.assertEqual(c({'highway': 'rest_area'}), (30, 0xffff))
        self.assertIsNone(c({'amenity': 'fuel'}))
        self.assertIsNone(c({'tourism': 'camp_site'}))


class TestPoiPoint(unittest.TestCase):
    """poi_point.merge on a POINT file built here: nothing added gives the file back, and
    facilities come out with x-first positions, their nearest town's ladder and frames."""

    TOWNS = [('REYKJAVÍK', (0, 0, 0), 64.1466, -21.9426), ('AKUREYRI', (0, 3, 0), 65.6835, -18.1002)]
    FOLD = {'Þ': 'TH', 'þ': 'th', 'Ð': 'D', 'ð': 'd'}

    def base_file(self):
        kw, cr = 2, 14
        names, hits = [], {}
        for i, (name, lv, lat, lon) in enumerate(self.TOWNS):
            la, lo, y, x = addre_io.parcel_point(lat, lon)
            names.append(point_io.name_record(name, lv, 3, point_io.SETTLEMENT, lat=la, lon=lo, x=x, y=y,
                                              refs=((2, 0x40, 0x8000 + 4 * i), (3, 0x40, 0x8001 + 4 * i))))
            for u, later in poi_point.word_keys(name, kw, self.FOLD):
                hits.setdefault(u, []).append(point_io.data_record(lv, 3, i, point_io.SETTLEMENT, lat=la, lon=lo, x=x, y=y,
                                                                   flags=0x4000 if later else 0))
        keys, recs = [], []
        for u in sorted(hits):
            keys.append((u, len(recs), len(hits[u])))
            recs += hits[u]
        out, _, _ = point_io.assemble(frames.point_prefix((4800, 1280, -1680, 3600), '14/11/17/01'), bytes(frames.POINT_DF),
                                      keys, recs, names, [], cr, kw, 0, 3, maxkey_hint=frames.point_d(names))
        at = frames.up(len(out))
        frame, h, dfo = poi_point.adm_frame(at, point_io.Point(out), self.FOLD, 20)
        out = bytearray(out) + b'\0' * (at - len(out)) + frame
        struct.pack_into('>IH', out, 0x800 + 6 * 280, addre_io.addr(h), 1)
        struct.pack_into('>IH', out, 0x800 + 6 * 287, addre_io.addr(dfo), 1)
        return bytes(out)

    def test_nothing_added_still_lists_and_numbers_the_settlements(self):
        out, cats = poi_point.merge(self.base_file(), [], self.FOLD)
        self.assertEqual([c for c, _, _ in cats], [31])
        q = point_io.Point(out)
        ids = {(r['name_idx'], r['data_id']) for r in map(point_io.parse_data_record, q.recs)}
        self.assertEqual(ids, {(0, 1), (1, 2)})
        self.assertEqual([e['tail'] for e in point_io.category_table(out, 278)], [(0, 0xffff, 31)])
        self.assertEqual(point_io.category_table(out, 279), [])
        self.assertEqual(poi_point.merge(out, [], self.FOLD)[0], out, 'a second run changes nothing')

    def test_check_wants_the_settlements_numbered_and_listed(self):
        import poi_check

        def check(d):
            problems = []
            poi_check.check_point(d, self.FOLD, problems, collections.Counter())
            return problems
        bare = check(self.base_file())
        self.assertTrue(any('no data id' in p for p in bare), bare)
        self.assertTrue(any(p.startswith('slot 278:') for p in bare), bare)
        self.assertEqual(check(poi_point.merge(self.base_file(), [], self.FOLD)[0]), [])

    def test_rebuild_lists_the_settlements(self):
        stock = poi_point.merge(self.base_file(), [], self.FOLD)[0]
        la, lo, y, x = addre_io.parcel_point(64.1466, -21.9426)
        near = (0.0, (la, lo), ((2, 0x40, 1), (3, 0x40, 2)), x, y, False)
        with unittest.mock.patch.object(poi_point, 'near_refs', return_value=near), \
                unittest.mock.patch.object(poi_point, 'road_tile_records', return_value={}):
            out = poi_point.rebuild(stock, [], [], self.FOLD)
        self.assertEqual([e['tail'][2] for e in point_io.category_table(out, 278)], [31])
        self.assertEqual({point_io.parse_data_record(r)['data_id'] for r in point_io.Point(out).recs}, {1, 2})

    def test_facilities(self):
        d = self.base_file()
        pois = [dict(name='Landspítali', cat=11, sub=0xffff, lat=64.1340, lon=-21.9260),
                dict(name='Hótel Kea', cat=5, sub=3500, lat=65.6815, lon=-18.0900),
                dict(name='Þrír Frakkar', cat=6, sub=924, lat=64.1440, lon=-21.9300)]
        out, cats = poi_point.merge(d, pois, self.FOLD, allow_placeholder_refs=True)
        q = point_io.Point(out)
        self.assertEqual(len(q.names), 5)
        self.assertEqual([c for c, _, _ in cats], [5, 6, 11, 31])
        f = point_io.parse_name_record(q.names[2])
        la, lo, y, x = addre_io.parcel_point(64.1340, -21.9260)
        self.assertEqual((f['name'], f['category'], f['lat'], f['lon'], f['x'], f['y'], f['levels']),
                         ('Landspítali', 11, la, lo, x, y, (0, 0, 0)))
        self.assertEqual(point_io.parse_name_record(q.names[3])['levels'], (0, 3, 0), 'Akureyri is the nearest town')
        recs = [point_io.parse_data_record(q.rec(i)) for i in range(q.nrec)]
        mine = [r for r in recs if r['name_idx'] == 4]
        self.assertEqual(sorted(r['flags'] for r in mine), [0, 0x4000], 'one record per word, the later word flagged')
        self.assertEqual({(r['x'], r['y'], r['data_id']) for r in mine}, {addre_io.parcel_point(64.1440, -21.9300)[3:1:-1] + (3,)})
        # the frames: slot 15 names three categories whose nearby trees give the facilities back
        a, n = struct.unpack_from('>IH', out, 0x800 + 6 * 15)
        t15 = addre_io.unaddr(a)
        for e, code in enumerate((5, 6, 11, 31)):
            w = struct.unpack_from('>HIIHHHHHHHHH', out, t15 + 28 * e)
            self.assertEqual(w[11], code)
            items, sub = point_io.parse_nearby(out, addre_io.unaddr(w[1]), (w[5] - 5) // 8, q.names)
            self.assertEqual(sub, code in (5, 6))
            self.assertEqual({it[1] for it in items}, {code})
        frame = poi_point.adm_frame(q.extra_off, q, self.FOLD, 20)[0]
        self.assertEqual(out[q.extra_off:q.extra_off + len(frame)], frame, 'the ADM frame is rebuilt where the tails end')
        # slot 279: one SUB-CATEGORY entry per (category, sub) pair, its run the facilities' records
        table = point_io.category_table(out, 279)
        self.assertEqual([e['tail'] for e in table], [(0, 0xffff, 5, 3500), (0, 0xffff, 6, 924)])
        self.assertEqual([(e['cr'], e['kw'], e['nrec']) for e in table], [(12, 1, 2), (12, 1, 2)])
        keys = point_io.trie_keys(out, table[1]['trie_at'], 12, 1)
        self.assertEqual([k for k, s, n in keys], [b'FRAKKAR', b'THRIR FRAKKAR'], 'one-byte key units, the fold applied')
        self.assertEqual({point_io.parse_data_record(out[table[1]['rec_at'] + 40 * i:][:40])['name_idx'] for i in range(2)}, {4})
        import poi_check
        problems, stats = [], {}
        poi_check.check_point(out, self.FOLD, problems, stats)
        self.assertEqual(problems, [])
        self.assertEqual((stats['facilities'], stats['slot 278 entries'], stats['slot 279 entries']), (3, 4, 2))

    def test_phones(self):
        import poi_check
        pois = [dict(name='Landspítali', cat=11, sub=0xffff, lat=64.1340, lon=-21.9260, phone='543 1000'),
                dict(name='Hótel Kea', cat=5, sub=3500, lat=65.6815, lon=-18.0900),
                dict(name='Þrír Frakkar', cat=6, sub=924, lat=64.1440, lon=-21.9300, phone='+354 552 3939')]
        out, _ = poi_point.merge(self.base_file(), pois, self.FOLD, allow_placeholder_refs=True, calling_code=354)
        q = point_io.Point(out)
        self.assertEqual([point_io.parse_name_record(r)['tel_idx'] for r in q.names], [None, None, 0, None, 1])
        self.assertEqual([t[4:].rstrip(b'\0') for t in q.tels], [b'+(354)-5431000', b'+(354)-5523939'])
        # the longest record and number in halfwords; POINT016 of the stock card has the same two
        self.assertEqual(struct.unpack_from('>H', q.df, 0x112) + struct.unpack_from('>H', q.df, 0x130), (9, 7))
        fac = {i: f for i, f in enumerate(map(point_io.parse_name_record, q.names)) if f['category'] != point_io.SETTLEMENT}

        def check(p=q, pois=pois, asked=2):
            problems = []
            with contextlib.redirect_stdout(io.StringIO()):
                poi_check.check_phones(p, fac, pois, asked, problems)
            return problems
        self.assertEqual(check(), [])
        self.assertEqual(len(check(asked=3)), 1, 'two of three')
        self.assertEqual(len(check(pois=[dict(pois[0], phone='543 1001'), *pois[1:]])), 1, "another place's number")
        bare = point_io.Point(poi_point.merge(self.base_file(), [{k: v for k, v in x.items() if k != 'phone'} for x in pois],
                                              self.FOLD, allow_placeholder_refs=True)[0])
        self.assertEqual(bare.tels, [])
        q.tels[0] = point_io.tel_record('543 1000')
        self.assertEqual(len(check()), 1, 'not the way the card writes it')

    def test_phone_text(self):
        from phone_number import phone_text
        for tag, want in (('+354 444 3001', b'+(354)-4443001'), ('(+354) 444-3001', b'+(354)-4443001'),
                          ('444 3001', b'+(354)-4443001'), ('00354 444 3001', b'+(354)-4443001'),
                          ('3544443001', b'+(354)-4443001'), ('+45 33 12 34 56', b'+(45)-33123456'),
                          ('0045 33 12 34 56', b'+(45)-33123456'), ('354 1234', b'+(354)-3541234'), ('112', None), ('', None)):
            self.assertEqual(phone_text(tag, 354), want, tag)
        self.assertIsNone(phone_text('444 3001'))

    def test_sub_category_frame_missing_is_reported(self):
        out, _cats = poi_point.merge(self.base_file(), [dict(name='Hótel Kea', cat=5, sub=3500, lat=65.6815, lon=-18.0900)], self.FOLD,
                                     allow_placeholder_refs=True)
        import poi_check
        problems = []
        poi_check.check_point(out, self.FOLD, problems, {})
        self.assertEqual(problems, [])
        broken = bytearray(out)
        struct.pack_into('>IH', broken, 0x800 + 6 * 279, 0xffffffff, 0)
        problems = []
        poi_check.check_point(bytes(broken), self.FOLD, problems, {})
        self.assertTrue(any(p.startswith('slot 279:') for p in problems), problems)

    def test_hint_guard(self):
        """A facility record with a third ref would raise the +0x3c hint merge does not recompute."""
        d = self.base_file()
        real = point_io.name_record

        def three_refs(*a, **kw):
            kw['refs'] = kw['refs'] + ((2, 0x40, 1),)
            return real(*a, **kw)
        with unittest.mock.patch.object(poi_point.point_io, 'name_record', three_refs):
            with self.assertRaises(AssertionError):
                poi_point.merge(d, [dict(name='Hótel Kea', cat=5, sub=3500, lat=65.6815, lon=-18.0900)], self.FOLD,
                                allow_placeholder_refs=True)

    def test_word_keys_cut_like_the_factory(self):
        def keys(name):
            return [u.replace(b'\0', b'').decode() for u, later in poi_point.word_keys(name, 2, self.FOLD)]
        self.assertEqual(keys("PLACE D'ARMES"), ["PLACE D'ARMES", "D'ARMES", 'ARMES'])
        self.assertEqual(keys("BAMBERG'S"), ["BAMBERG'S"])
        self.assertEqual(keys('AUTOPOLIS S.A.'), ['AUTOPOLIS S A'])
        self.assertEqual(keys('4 SAISONS'), ['4 SAISONS', 'SAISONS'])
        self.assertEqual(keys('GARÐABÆR (ÁLFTANES)'), ['GARDABAR ALFTANES', 'ALFTANES'], 'as the factory keys TARNÓW (GMINA)')
        self.assertEqual(keys('ADRIANO & CO'), ['ADRIANO & CO', 'CO'])
        self.assertEqual(keys('Daddi’s Pizza'), ["DADDI'S PIZZA", 'PIZZA'])


class TestSettlementRefs(unittest.TestCase):
    """CITY CENTER is a destination: a settlement's refs name points of a road."""

    def tile_recs(self):
        """The same road in every town's parcel."""
        plain = TestFacilityRefs().record()
        return {addre_io.parcel_point(lat, lon)[:2]: (plain, None) for _n, _lv, lat, lon in TestPoiPoint.TOWNS}

    def merged(self):
        base = TestPoiPoint().base_file()
        with unittest.mock.patch.object(poi_point, 'road_tile_records', return_value=self.tile_recs()):
            return base, poi_point.merge(base, [], TestPoiPoint.FOLD, road_tiles=['B60R080R.DAT'])[0]

    def test_refs_move_onto_the_road(self):
        _base, out = self.merged()
        recs = self.tile_recs()
        q = point_io.Point(out)
        fields = [point_io.parse_name_record(nr) for nr in q.names]
        self.assertTrue(all(all(poi_point.on_road(recs, f)) for f in fields))
        for r in map(point_io.parse_data_record, q.recs):
            f = fields[r['name_idx']]
            self.assertEqual((r['lat'], r['lon'], r['x'], r['y']), (f['lat'], f['lon'], f['x'], f['y']))
        with unittest.mock.patch.object(poi_point, 'road_tile_records', return_value=recs):
            self.assertEqual(poi_point.merge(out, [], TestPoiPoint.FOLD, road_tiles=['B60R080R.DAT'])[0], out)

    def test_check_wants_refs_on_a_road(self):
        import poi_check
        base, out = self.merged()
        _c, g, shapes = shape_index.shapes_of(TestFacilityRefs().record(), None)
        points = {code: {q - g for s in shapes for q in s['points']} for code in self.tile_recs()}

        def check(d):
            problems = []
            with unittest.mock.patch.object(poi_check, 'tile_road_points', return_value=points):
                poi_check.check_place_refs(['B60R080R.DAT'], point_io.Point(d), problems, collections.Counter())
            return problems
        self.assertEqual(check(out), [])
        self.assertEqual(len(check(base)), 2)


class TestOrphanLadder(unittest.TestCase):
    """A POI moved to the nearest town moves in the category search too."""

    def test_the_category_records_take_the_new_ladder(self):
        self.check(0)

    def test_a_longer_base_structure_moves_the_search_frames_with_it(self):
        self.check(256)

    def test_a_settlement_moved_onto_a_road_keeps_its_municipality(self):
        la, lo, y, x = addre_io.parcel_point(65.85, -18.19)      # in Hörgársveit
        near = (0.0, (la, lo), ((2, 0x40, 1), (3, 0x40, 2)), x, y, False)
        with unittest.mock.patch.object(poi_point, 'near_refs', return_value=near), \
                unittest.mock.patch.object(poi_point, 'road_tile_records', return_value={}):
            self.check(0, road_tiles=['B60R080R.DAT'])

    def check(self, grow, road_tiles=None):
        import contextlib, io
        import shapely
        from shapely.geometry import box
        import build_poicap
        for name, mod in (('point_io', point_io), ('cb', clarion_bg), ('poi_point', poi_point)):
            self.addCleanup(setattr, build_poicap, name, getattr(build_poicap, name, None))
            setattr(build_poicap, name, mod)
        munis = {'Reykjavíkurborg': box(-22.1, 64.0, -21.6, 64.3), 'Akureyrarbær': box(-18.3, 65.6, -18.0, 65.75),
                 'Hörgársveit': box(-18.6, 65.76, -18.0, 65.95)}     # no settlement point of its own
        for g in munis.values():
            shapely.prepare(g)
        pois = [dict(name='Hótel Hjalteyri', cat=5, sub=3500, lat=65.85, lon=-18.19, muni='Hörgársveit')]
        with contextlib.redirect_stdout(io.StringIO()):
            base = TestPoiPoint().base_file()
            merged, _ = poi_point.merge(base, pois, TestPoiPoint.FOLD, road_tiles=road_tiles,
                                        municipalities=list(munis.items()), allow_placeholder_refs=True,
                                        allow_missing_ladder=True)
            real = point_io.assemble
            point_io.assemble = lambda *a, **k: (lambda r: (r[0] + b'\0' * grow,) + tuple(r[1:]))(real(*a, **k))
            self.addCleanup(setattr, point_io, 'assemble', real)
            final = build_poicap.fix_orphan_ladders(merged, munis, pois, TestPoiPoint.FOLD, before=base)
        p = point_io.Point(final)
        hotel = len(p.names) - 1
        akureyri = (0, 3, 0)
        self.assertEqual(tuple(point_io.parse_name_record(p.names[hotel])['levels'][:3]), akureyri)
        for slot in (278, 279):
            runs = point_io.category_table(final, slot)
            self.assertTrue(runs, slot)
            for e in runs:
                if e['tail'][2] == point_io.SETTLEMENT:
                    continue
                recs = [point_io.parse_data_record(final[e['rec_at'] + 40 * i:e['rec_at'] + 40 * i + 40]) for i in range(e['nrec'])]
                mine = [r for r in recs if r['name_idx'] == hotel]
                self.assertTrue(mine, slot)
                self.assertEqual({tuple(r['levels'][:3]) for r in mine}, {akureyri}, slot)


class TestNonLatinKeys(unittest.TestCase):
    """QY8 keys keep Greek and Cyrillic letters, folded as the 2017 card's facility keys are."""

    def keys(self, name):
        return [(b''.join(u[i:i + 2].rstrip(b'\0') for i in range(0, len(u), 2)).decode(), later)
                for u, later in poi_point.word_keys(name, 2)]

    def test_factory_samples(self):
        for name, whole in (('ЦЕНТРАЛНА КООПЕРАТИВНА БАНКА', 'ЦЕНТРАЛНА КООПЕРАТИВНА БАНКА'),
                            ('АЎТАСЭРВАЛЮКС', 'АУТАСЭРВАЛЮКС'), ('КАЗАНЦІП', 'КАЗАНЦИП'),
                            ('ГЕЙТ 01', 'ГЕЙТ 01'), ('ΑΛΣΟΣ ΚΑΤΣΙΜΠΑΛΗ-ΜΟΡΕΛΛΑ', 'ΑΛΣΟΣ ΚΑΤΣΙΜΠΑΛΗ ΜΟΡΕΛΛΑ'),
                            ('ΕΘΝ. ΠΑΡΚ. ΘΡΑΚΗΣ', 'ΕΘΝ ΠΑΡΚ ΘΡΑΚΗΣ'), ('ΚΑΪΚΙ', 'ΚΑΙΚΙ'),
                            ('ЇЖАК ЄВРО', 'ИЖАК ЕВРО'), ('Пятёрочка', 'ПЯТЕРОЧКА')):
            self.assertEqual(self.keys(name)[0], (whole, False), name)
        self.assertEqual(self.keys('ГЕЙТ 01'), [('ГЕЙТ 01', False), ('01', True)])

    def test_later_word_any_start(self):
        self.assertEqual(self.keys('ENZA &FAMIGLIA'), [('ENZA &FAMIGLIA', False), ('&FAMIGLIA', True)])
        self.assertEqual(self.keys("AL '1"), [("AL '1", False), ("'1", True)])
        self.assertEqual(self.keys('WETTERI OY /KEMI'), [('WETTERI OY /KEMI', False), ('OY /KEMI', True), ('/KEMI', True)])
        self.assertEqual(self.keys('PIOLETS & SPA'), [('PIOLETS & SPA', False), ('SPA', True)])

    def test_brackets_fold_to_space(self):
        self.assertEqual(self.keys('HUNG(A)RY'), [('HUNG A RY', False), ('RY', True)])
        self.assertEqual(self.keys('TARNÓW (GMINA)'), [('TARNOW GMINA', False), ('GMINA', True)])

    def test_oe_mirrors_qy7(self):
        self.assertEqual(self.keys('Sacré-Cœur'), [('SACRE COEUR', False), ('COEUR', True)])

    def test_unmeasured_letters_still_dropped(self):
        poi_point.unfolded.clear()
        self.assertEqual(self.keys('Sushi 寿司'), [('SUSHI', False)])
        self.assertEqual(self.keys('ҐАНОК')[0], ('АНОК', False))
        self.assertEqual(sorted(poi_point.unfolded), ['Ґ', '司', '寿'])


class TestNameIndexWords(unittest.TestCase):
    """A data record holds its name index in words 14 and 15, high word first."""
    # a 2017-card Greek record; name 95,745 is the one its key '90 is cut from
    GREEK = bytes.fromhex('000a00020000003b0000ffff40000014ffff9c8fd9ee08e403d73f00000176010050ebe100000000')

    def test_factory_record(self):
        f = point_io.parse_data_record(self.GREEK)
        self.assertEqual(f['name_idx'], 95745)
        self.assertEqual(point_io.data_record(nlevel=5, **dict(f, levels=f['levels'][:5])), self.GREEK)

    def test_round_trip(self):
        for idx in (0, 0xffff, 0x10000, 70000, 0x123456):
            r = point_io.data_record((1, 2), 2, idx, 24, lat=5, lon=6, x=7, y=8)
            self.assertEqual(point_io.parse_data_record(r)['name_idx'], idx)
            self.assertEqual(struct.unpack_from('>I', r, 28)[0], idx)


class TestTrieRootLeaf(unittest.TestCase):
    """A root leaf at record 0 has a zero pointer; the readers end the root at its all-ones key."""

    def test_round_trip(self):
        import poi_check
        for keys in ([(b'A', 0, 1), (b'BC', 1, 1)], [(b'7', 0, 2), (b'AB', 2, 1), (b'AC', 3, 1)],
                     [(b'AB', 0, 1), (b'AC', 1, 2)]):
            node, _first, _n = addre_io.build_trie(keys, 12, 1, 20)
            d = bytes(0x1100) + node + bytes(64)
            self.assertEqual(point_io.trie_keys(d, 0x1100, 12, 1), keys)
            self.assertEqual(poi_check.walk_trie(d, 0x1100, 12, 1), keys)

    def test_factory_root(self):
        d = factory_point()
        o, n = 0x1100, 0
        while struct.unpack_from('>I', d, o)[0]:
            o, n = o + d[0x1032] * 2, n + 1
        self.assertEqual(point_io.Point(d).nroot, n, 'factory roots open on nodes, so both ends agree')


class TestFacilityRefs(unittest.TestCase):
    """poi_point.facility_refs / nearest_link_refs: real refs into a facility's own parcel,
    read from our own built tiles (never a factory one)."""

    NODES = [(100, 200), (900, 240), (1500, 1800)]

    def record(self):
        chains = fa_encode.chains_from_links([(0, 1, 850), (1, 2, 1600)], {1: 10, 2: 11})
        plain, _ = fa_encode.build_record(1, 96, 898, 7, 9, self.NODES, chains,
                                          hws=['motorway', 'residential'], country=352)
        return plain

    def test_nearest_link_picks_the_near_node(self):
        plain = self.record()
        w = struct.unpack('>%dH' % (len(plain) // 2), plain)
        g = 2 * w[7]
        refs, foot = poi_point.nearest_link_refs(plain, None, 105, 205, 64.0)   # beside NODES[0]
        self.assertEqual(len(refs), 2)
        pts = [(w[g + v] & 0x7ff, w[g + v + 1] & 0x7ff) for _tag, _fl, v in refs]
        self.assertIn(self.NODES[0], pts, 'one ref lands on the node the facility sits beside')
        self.assertIn(self.NODES[1], pts, "the link's other end is the shared node")
        self.assertTrue(all(fl == 0x40 for _tag, fl, _v in refs), 'both refs are graph nodes')
        self.assertLess(math.hypot(foot[0] - 105, foot[1] - 205), 10, 'the foot point lands near the facility')

    def test_nearest_link_is_a_segment_not_a_vertex(self):
        """Near the middle of link 850's span but past node1's y, so node1 (which also
        bounds link 1600) is the nearest VERTEX overall; the nearest SEGMENT is still
        850's own interior, closer than node1 itself - the regression note 1 fixes."""
        plain = self.record()
        w = struct.unpack('>%dH' % (len(plain) // 2), plain)
        g = 2 * w[7]
        refs, _foot = poi_point.nearest_link_refs(plain, None, 850, 241, 64.0)
        pts = {(w[g + v] & 0x7ff, w[g + v + 1] & 0x7ff) for _tag, _fl, v in refs}
        self.assertEqual(pts, {self.NODES[0], self.NODES[1]}, "850's own link, not node1's other link (1600)")

    def test_nearest_link_is_the_one_a_plain_loop_finds(self):
        """The segments of a record are kept as arrays; every point of a grid gets the link
        and foot point the segment-by-segment loop gives, on the first call and from the
        kept arrays."""
        plain = self.record()
        w = struct.unpack('>%dH' % (len(plain) // 2), plain)
        _code, _g, shapes = shape_index.shapes_of(plain, None)
        mx, my = poi_point.parcel_metres(64.0)

        def loop(x, y):
            best = None
            for shape, lid, qs in poi_point.shape_links(shapes):
                for a, b in zip(qs, qs[1:]):
                    d, fx, fy = poi_point.seg_dist(x * mx, y * my, (w[a] & 0x7ff) * mx, (w[a + 1] & 0x7ff) * my,
                                                   (w[b] & 0x7ff) * mx, (w[b + 1] & 0x7ff) * my)
                    if best is None or d < best[0]:
                        best = (d, lid, fx / mx, fy / my)
            assert best is not None
            return best[1:]

        poi_point._SEGMENTS.clear()
        for _again in range(2):
            for x in range(0, 2048, 97):
                for y in range(0, 2048, 89):
                    got = poi_point.nearest_link_refs(plain, None, x, y, 64.0)
                    assert got is not None
                    _lid, fx, fy = loop(x, y)
                    self.assertAlmostEqual(got[1][0], fx, places=6)
                    self.assertAlmostEqual(got[1][1], fy, places=6)
        self.assertEqual(len(poi_point._SEGMENTS), 1)

    def test_facility_refs_reports_a_parcel_with_no_road(self):
        problems = []
        la, lo = clarion_bg.parcel_code(1, 96 * 32 + 7, 898 * 32 + 9)
        tile_recs = {(la, lo): (self.record(), None)}
        other_la, other_lo = clarion_bg.parcel_code(1, 96 * 32 + 8, 898 * 32 + 9)
        refs = poi_point.facility_refs(tile_recs, other_la, other_lo, 100, 100, 64.0, problems, 'LONE FACILITY')
        self.assertIsNone(refs)
        self.assertEqual(len(problems), 1)
        self.assertIn('LONE FACILITY', problems[0])
        self.assertIn('no street', problems[0])


class TestFactoryNearestLink(unittest.TestCase):
    """nearest_link_refs against POINT018's own facilities, parcel a52c:d0ff of
    B48R060R.DAT: the segment rule reproduces the factory's referenced link; a nearest-
    vertex rule, re-implemented here only to show the contrast, does not."""

    CODE = (0xa52c, 0xd0ff)

    def test_matches_factory_refs_over_the_parcel(self):
        d = factory_point()
        plain = factory_fa_record(1, self.CODE)
        bg = factory_record(1, self.CODE)
        row, _col = clarion_bg.parcel_rowcol(1, *self.CODE)
        lat = row / 48
        p = point_io.Point(d)
        fac = [f for f in (point_io.parse_name_record(nr) for nr in p.names)
               if f['category'] != point_io.SETTLEMENT and (f['lat'], f['lon']) == self.CODE
               and len(f['refs']) == 2 and all(r[1] == 0x40 for r in f['refs'])]
        self.assertGreater(len(fac), 20, 'enough facilities in this parcel to mean something')

        def vertex_refs(x, y):
            """The pre-fix rule: nearest point over every shape, then that link's bounds."""
            _code, g, shapes = shape_index.shapes_of(plain, bg)
            w = struct.unpack('>%dH' % (len(plain) // 2), plain)
            best = None
            for s in shapes:
                for q, (role, lid) in s['points'].items():
                    dist = math.hypot((w[q] & 0x7ff) - x, (w[q + 1] & 0x7ff) - y)
                    if best is None or dist < best[0]:
                        best = (dist, q, lid, s)
            _dist, _q, lid, shape = best
            pts = sorted(shape['points'].items())
            idxs = [i for i, (pq, (prole, plid)) in enumerate(pts) if plid == lid]
            i0, i1 = idxs[0], idxs[-1]
            end_q = pts[i1][0]
            start_q = pts[i0][0] if pts[i0][1][0] == 'start' else pts[i0 - 1][0]
            sv, ev = start_q - g, end_q - g
            tags = (2, 3) if sv < ev else (4, 5)
            return ((tags[0], 0x40, sv), (tags[1], 0x40, ev))

        segment_hits = vertex_hits = 0
        for f in fac:
            refs, _foot = poi_point.nearest_link_refs(plain, bg, f['x'], f['y'], lat)
            segment_hits += refs == f['refs']
            vertex_hits += vertex_refs(f['x'], f['y']) == f['refs']
        # measured: 2,607/2,636 (98.9%) over the whole tile this way, 1,371/2,636
        # (52%) by nearest vertex; a few ties between two overlapping links (opposite
        # carriageways sharing both nodes) still pick the wrong direction tag either way.
        self.assertGreaterEqual(segment_hits / len(fac), 0.9, 'matches most of this parcel\'s facilities')
        self.assertLess(vertex_hits, segment_hits, 'the vertex rule does markedly worse on the same facilities')

    def test_snaps_near_the_factory_position(self):
        """The factory's own facilities sit close to their referenced link already
        (median 0, 0-2 m on the factory data); the foot point nearest_link_refs returns
        should land close to the recorded position for most of them."""
        d = factory_point()
        plain = factory_fa_record(1, self.CODE)
        bg = factory_record(1, self.CODE)
        row, _col = clarion_bg.parcel_rowcol(1, *self.CODE)
        lat = row / 48
        mx, my = poi_point.parcel_metres(lat)
        p = point_io.Point(d)
        fac = [f for f in (point_io.parse_name_record(nr) for nr in p.names)
               if f['category'] != point_io.SETTLEMENT and (f['lat'], f['lon']) == self.CODE
               and len(f['refs']) == 2 and all(r[1] == 0x40 for r in f['refs'])]
        dists = []
        for f in fac:
            refs, (fx, fy) = poi_point.nearest_link_refs(plain, bg, f['x'], f['y'], lat)
            if refs != f['refs']:
                continue   # only meaningful where the chosen link is the factory's own
            dists.append(math.hypot((f['x'] - fx) * mx, (f['y'] - fy) * my))
        dists.sort()
        self.assertLess(dists[len(dists) // 2], 2, 'median distance to the foot point, metres')
        self.assertLess(dists[int(0.9 * len(dists))], 10, '90th percentile, metres')


class TestLadderConvention(unittest.TestCase):
    """merge()'s ladder() reads x before y; --settlements-yfirst undoes a POINT file whose
    settlements were written the other way (older builds)."""

    FOLD = {'Þ': 'TH', 'þ': 'th', 'Ð': 'D', 'ð': 'd'}
    # the 8 capital-area towns, positions read off an older card's own POINT001
    # as they were written (swapped); real municipality centroids, not
    # geographic centres, which is why GRINDAVÍK round-trips through here too
    TOWNS = [
        ('REYKJAVÍK', (0, 0, 0), (64.133311, -21.851959)),
        ('GARÐABÆR', (0, 3, 0), (64.087596, -21.915512)),
        ('GARÐABÆR (ÁLFTANES)', (0, 4, 0), (64.104818, -22.019180)),
        ('GRINDAVÍK', (0, 6, 0), (63.884603, -22.056854)),
        ('HAFNARFJÖRÐUR', (0, 7, 0), (64.056844, -21.961670)),
        ('KÓPAVOGUR', (0, 11, 0), (64.102122, -21.868851)),
        ('MOSFELLSBÆR', (0, 12, 0), (64.163605, -21.677338)),
        ('SELTJARNARNES', (0, 16, 0), (64.153381, -21.994125)),
    ]

    def base_file_yfirst(self):
        """A POINT file with the capital's settlements written with position words swapped,
        as older address builds wrote them."""
        kw, cr = 2, 14
        names, hits = [], {}
        for i, (name, lv, (lat, lon)) in enumerate(self.TOWNS):
            la, lo, y, x = addre_io.parcel_point(lat, lon)
            names.append(point_io.name_record(name, lv, 3, point_io.SETTLEMENT, lat=la, lon=lo, x=y, y=x,
                                              refs=((2, 0x40, 0x8000 + 4 * i), (3, 0x40, 0x8001 + 4 * i))))
            for u, later in poi_point.word_keys(name, kw, self.FOLD):
                hits.setdefault(u, []).append(point_io.data_record(lv, 3, i, point_io.SETTLEMENT, lat=la, lon=lo,
                                                                   x=y, y=x, flags=0x4000 if later else 0))
        keys, recs = [], []
        for u in sorted(hits):
            keys.append((u, len(recs), len(hits[u])))
            recs += hits[u]
        out, _, _ = point_io.assemble(frames.point_prefix((4800, 1280, -1680, 3600), '14/11/17/01'), bytes(frames.POINT_DF),
                                      keys, recs, names, [], cr, kw, 0, 3, maxkey_hint=frames.point_d(names))
        at = frames.up(len(out))
        frame, h, dfo = poi_point.adm_frame(at, point_io.Point(out), self.FOLD, 20)
        out = bytearray(out) + b'\0' * (at - len(out)) + frame
        struct.pack_into('>IH', out, 0x800 + 6 * 280, addre_io.addr(h), 1)
        struct.pack_into('>IH', out, 0x800 + 6 * 287, addre_io.addr(dfo), 1)
        return bytes(out)

    def test_yfirst_file_mirrors_without_the_flag(self):
        """The 032 bug, reproduced: a hospital at (64.1410, -21.7590) reads
        nearer Mosfellsbær when the file's settlements decode x-first, because they were
        written the other way; --settlements-yfirst reads them as written and finds
        Reykjavík, the real nearest town (CARDS.md row 032: 0.0413 against 0.0422)."""
        d = self.base_file_yfirst()
        hospital = dict(name='TEST SPITALI', cat=11, sub=0xffff, lat=64.1410, lon=-21.7590)
        out, _cats = poi_point.merge(d, [hospital], self.FOLD, allow_placeholder_refs=True)
        self.assertEqual(point_io.parse_name_record(point_io.Point(out).names[-1])['levels'], (0, 12, 0),
                         'mirrored: picks Mosfellsbær over the much nearer Reykjavík')
        out, _cats = poi_point.merge(d, [hospital], self.FOLD, settlements_yfirst=True, allow_placeholder_refs=True)
        self.assertEqual(point_io.parse_name_record(point_io.Point(out).names[-1])['levels'], (0, 0, 0),
                         'read the way they were written: Reykjavík, the real nearest town')


class TestLadderByContainment(unittest.TestCase):
    """merge()'s ladder() with --municipalities: point-in-polygon against OSM admin
    boundaries, mapped to the POINT settlement row of the same name - note 3's fix for
    nearest-settlement, which the factory data disagrees with 39% of the time
    Needs shapely; skips without it, same as the extractor tests."""

    FOLD = {'Þ': 'TH', 'þ': 'th', 'Ð': 'D', 'ð': 'd'}
    TOWNS = [('REYKJAVÍK', (0, 0, 0), 64.1466, -21.9426),
             ('GARÐABÆR', (0, 3, 0), 64.0876, -21.9155),
             ('GARÐABÆR (ÁLFTANES)', (0, 4, 0), 64.1048, -22.0192)]

    def setUp(self):
        try:
            import shapely  # noqa: F401
        except ImportError:
            raise unittest.SkipTest('shapely not installed')

    def base_file(self):
        kw, cr = 2, 14
        names, hits = [], {}
        for i, (name, lv, lat, lon) in enumerate(self.TOWNS):
            la, lo, y, x = addre_io.parcel_point(lat, lon)
            names.append(point_io.name_record(name, lv, 3, point_io.SETTLEMENT, lat=la, lon=lo, x=x, y=y,
                                              refs=((2, 0x40, 0x8000 + 4 * i), (3, 0x40, 0x8001 + 4 * i))))
            for u, later in poi_point.word_keys(name, kw, self.FOLD):
                hits.setdefault(u, []).append(point_io.data_record(lv, 3, i, point_io.SETTLEMENT, lat=la, lon=lo, x=x, y=y,
                                                                   flags=0x4000 if later else 0))
        keys, recs = [], []
        for u in sorted(hits):
            keys.append((u, len(recs), len(hits[u])))
            recs += hits[u]
        out, _, _ = point_io.assemble(frames.point_prefix((4800, 1280, -1680, 3600), '14/11/17/01'), bytes(frames.POINT_DF),
                                      keys, recs, names, [], cr, kw, 0, 3, maxkey_hint=frames.point_d(names))
        at = frames.up(len(out))
        frame, h, dfo = poi_point.adm_frame(at, point_io.Point(out), self.FOLD, 20)
        out = bytearray(out) + b'\0' * (at - len(out)) + frame
        struct.pack_into('>IH', out, 0x800 + 6 * 280, addre_io.addr(h), 1)
        struct.pack_into('>IH', out, 0x800 + 6 * 287, addre_io.addr(dfo), 1)
        return bytes(out)

    def garðabær_box(self):
        """Covers both the Garðabær centre and the Álftanes point, not Reykjavík - today's
        single municipality, which merged the two in real life."""
        import shapely
        box = shapely.box(-22.05, 64.06, -21.88, 64.12)
        shapely.prepare(box)
        return [('Garðabær', box)]

    def test_point_in_one_municipality_picks_the_nearer_leaf(self):
        d = self.base_file()
        municipalities = self.garðabær_box()
        near_alftanes = dict(name='TEST STOFA', cat=11, sub=0xffff, lat=64.1040, lon=-22.0150)
        out, _cats = poi_point.merge(d, [near_alftanes], self.FOLD, municipalities=municipalities, allow_placeholder_refs=True)
        self.assertEqual(point_io.parse_name_record(point_io.Point(out).names[-1])['levels'], (0, 4, 0))
        near_centre = dict(name='TEST STOFA 2', cat=11, sub=0xffff, lat=64.0880, lon=-21.9100)
        out2, _c2 = poi_point.merge(d, [near_centre], self.FOLD, municipalities=municipalities, allow_placeholder_refs=True)
        self.assertEqual(point_io.parse_name_record(point_io.Point(out2).names[-1])['levels'], (0, 3, 0))

    def test_grouping_is_by_the_towns_own_position_not_their_name(self):
        """town_municipalities groups by where each settlement row's own coordinates
        land, not by matching its name against the OSM relation's: a real admin name
        (Hafnarfjarðarkaupstaður, Seltjarnarnesbær) doesn't fold onto the plain town name
        the POINT file carries, so name matching would silently find nothing here."""
        d = self.base_file()
        box = self.garðabær_box()[0][1]
        municipalities = [('Sveitarfélagið Álftanes og Garðabær', box)]   # deliberately unlike either town's own name
        poi = dict(name='TEST STOFA', cat=11, sub=0xffff, lat=64.1040, lon=-22.0150)
        out, _cats = poi_point.merge(d, [poi], self.FOLD, municipalities=municipalities, allow_placeholder_refs=True)
        self.assertEqual(point_io.parse_name_record(point_io.Point(out).names[-1])['levels'], (0, 4, 0))

    def test_outside_every_municipality_is_reported_and_fails(self):
        d = self.base_file()
        municipalities = self.garðabær_box()
        far_away = dict(name='FAR AWAY', cat=11, sub=0xffff, lat=65.5, lon=-19.0)
        problems = []
        with self.assertRaises(SystemExit):
            poi_point.merge(d, [far_away], self.FOLD, problems=problems, municipalities=municipalities, allow_placeholder_refs=True)
        self.assertTrue(any('municipality' in p for p in problems), problems)
        out, _cats = poi_point.merge(d, [far_away], self.FOLD, municipalities=municipalities, allow_placeholder_refs=True,
                                     allow_missing_ladder=True)
        self.assertEqual(point_io.parse_name_record(point_io.Point(out).names[-1])['levels'], (0, 0, 0),
                         "the override keeps the country's root ladder, not a far settlement")


class TestPlaceholderRefsFail(unittest.TestCase):
    """merge() exits non-zero on a placeholder ref unless --allow-placeholder-refs - note
    4. test_facilities and friends already cover the override path."""

    FOLD = TestPoiPoint.FOLD

    def test_no_road_tile_at_all_fails(self):
        d = TestPoiPoint().base_file()
        poi = dict(name='Landspítali', cat=11, sub=0xffff, lat=64.1340, lon=-21.9260)
        problems = []
        with self.assertRaises(SystemExit):
            poi_point.merge(d, [poi], self.FOLD, problems=problems)
        self.assertTrue(any('no --road-tile' in p for p in problems), problems)
        out, _cats = poi_point.merge(d, [poi], self.FOLD, allow_placeholder_refs=True)
        self.assertEqual(len(point_io.Point(out).names), 3)

    def test_parcel_without_a_road_record_fails(self):
        d = TestPoiPoint().base_file()
        poi = dict(name='Landspítali', cat=11, sub=0xffff, lat=64.1340, lon=-21.9260)
        with self.assertRaises(SystemExit):
            poi_point.merge(d, [poi], self.FOLD, road_tiles=())
        # road_tiles=() is falsy, same as None at the call site; exercise a real (empty) tile_recs map
        with unittest.mock.patch.object(poi_point, 'road_tile_records', lambda paths: {}):
            with self.assertRaises(SystemExit):
                poi_point.merge(d, [poi], self.FOLD, road_tiles=['dummy.DAT'])
            out, _cats = poi_point.merge(d, [poi], self.FOLD, road_tiles=['dummy.DAT'], allow_placeholder_refs=True)
            self.assertEqual(len(point_io.Point(out).names), 3)


class TestSubCategory(unittest.TestCase):
    """Slot 279, the SUB-CATEGORY table: the frame decoded off POINT018."""

    def test_entry_layout(self):
        e = point_io.subcategory_entry(1, 17, 2, 403, 0x697400, 0x18, 0xc, 0x714800, 5)
        self.assertEqual(len(e), 78)
        self.assertEqual(struct.unpack_from('>H', e, 0)[0], 78, 'next entry, in halfwords from the table start')
        self.assertEqual(struct.unpack_from('>H', e, 0x30)[0], 39)
        self.assertEqual((e[0x32], e[0x33]), (6, 1), 'cr 12, one-byte key units')
        self.assertEqual(struct.unpack_from('>HHH', e, 0x34), (1, 0x0c00, 4))
        self.assertEqual(e[0x3a:0x46], b'SUB-CATEGORY')
        self.assertEqual(struct.unpack_from('>HHHH', e, 0x46), (17, 0xffff, 2, 403))
        self.assertEqual(struct.unpack_from('>H', point_io.subcategory_entry(0, 17, 2, 403, 0, 0, 0, 0, 0, last=True), 0)[0], 0xffff)

    def test_record_order(self):
        """Inside one key: whole-name hits first, then the name, the ladder, the position."""
        names = [point_io.name_record(n, (0, 0, 0), 3, 6, 924) for n in ('ROMA', 'ANTICA ROMA', 'ROMA')]
        r = [point_io.data_record((0, 0, 0), 3, 0, 6, 924, lat=5, lon=5, flags=0),
             point_io.data_record((0, 0, 0), 3, 1, 6, 924, lat=1, lon=1, flags=0x4000),
             point_io.data_record((0, 0, 0), 3, 2, 6, 924, lat=4, lon=4, flags=0),
             point_io.data_record((0, 1, 0), 3, 2, 6, 924, lat=3, lon=3, flags=0)]
        self.assertEqual(point_io.record_order([r[1], r[3], r[0], r[2]], names), [r[2], r[0], r[3], r[1]])

    def test_factory_slot279_round_trip(self):
        d = factory_point()
        p = point_io.Point(d)
        recs = p.records()
        table = point_io.category_table(d, 279)
        self.assertEqual(len(table), 42)
        self.assertEqual(sorted({e['tail'][2] for e in table}), [2, 5, 6])
        subs = [e['tail'][2:] + point_io.select_records(p.keys, recs, p.names, lambda r, t=e['tail'][2:]: struct.unpack_from('>HH', r, 14) == t)
                for e in table]
        a, nb = struct.unpack_from('>IH', d, 0x800 + 6 * 279)
        at = addre_io.unaddr(a)
        blob, s279 = point_io.subcategory_frames(at, p.area, subs, p.kw)
        self.assertEqual(s279, (a, nb))
        self.assertEqual(blob, d[at:at + len(blob)], 'table, 42 tries and 42 record runs')
        self.assertEqual(len(blob), 712192)

    def test_factory_category_record_order(self):
        """The same within-key order gives 52 of the 56 CATEGORY runs (main order gives 35)."""
        d = factory_point()
        p = point_io.Point(d)
        recs = p.records()
        table = point_io.category_table(d, 278)
        self.assertEqual(len(table), 56)
        same = main = 0
        for e in table:
            fact = d[e['rec_at']:e['rec_at'] + 40 * e['nrec']]
            pred = lambda r, c=e['tail'][2]: struct.unpack_from('>H', r, 14)[0] == c
            _k, ordered = point_io.select_records(p.keys, recs, p.names, pred)
            same += b''.join(ordered) == fact
            main += b''.join(r for _u, s, n in p.keys for r in recs[s:s + n] if pred(r)) == fact
        self.assertEqual((same, main), (52, 35))


class TestCollation(unittest.TestCase):
    FOLD = {'Þ': 'TH', 'þ': 'th', 'Ð': 'D', 'ð': 'd'}

    def test_case_and_icelandic_letters(self):
        c = point_io.collate
        self.assertEqual(c('þórshöfn', self.FOLD), c('ÞÓRSHÖFN', self.FOLD))
        self.assertLess(c('reykjavík'), c('SELFOSS'), 'lower case does not sort after upper case')
        names = ['Ægissíða', 'Þórshöfn', 'Ðalvík', 'Tálknafjörður', 'Vík', 'Dalvík', 'Akureyri', 'Ísafjörður', 'Blönduós']
        self.assertEqual(sorted(names, key=lambda n: c(n, self.FOLD)),
                         ['Akureyri', 'Ægissíða', 'Blönduós', 'Dalvík', 'Ðalvík', 'Ísafjörður', 'Tálknafjörður', 'Þórshöfn', 'Vík'])
        self.assertEqual(c('Þ', self.FOLD), (('T', 'Þ'), ('H', '')))

    def test_leaf_sorted_case_insensitively(self):
        its = [(1, 11, 0xffff, 0xb01e, 0xc31c, 0x800 | 3, 4, 63, 'landspítali'), (2, 11, 0xffff, 0xb01e, 0xc31c, 0x800 | 3, 4, 63, 'KRISTNES')]
        b = point_io.nearby_frame(its, fold=self.FOLD)
        leaf = [struct.unpack_from('>HIHHHHH', b, 0x300 + 16 * i) for i in range(2)]
        self.assertEqual([e[1] for e in leaf], [2, 1])


class TestDedupe(unittest.TestCase):
    def poi(self, oid, name, lat, lon, cat=5, sub=3500):
        return dict(id=oid, name=name, cat=cat, sub=sub, lat=lat, lon=lon)

    def test_node_wins_over_area(self):
        node = self.poi('n6381120324', 'Lilja Guesthouse', 63.9000, -21.0000)
        area = self.poi('w742911004', 'Lilja Guesthouse', 63.90002, -21.00002)
        kept, dropped = extract_pois.dedupe([area, node])
        self.assertEqual(kept, [node])
        self.assertEqual(dropped, [(area, node)])

    def test_name_inside_the_other(self):
        a = self.poi('n1', 'Drangshlíð', 63.5, -19.5)
        b = self.poi('w2', 'Guesthouse Drangshlíð - Main building', 63.5002, -19.5003)
        self.assertEqual(extract_pois.dedupe([a, b])[0], [a])

    def test_kept_apart(self):
        a = self.poi('n1', 'Hótel Kea', 65.68, -18.09)
        far = self.poi('n2', 'Hótel Kea', 65.681, -18.09)                 # 111 m north
        other = self.poi('n3', 'Hótel Kea', 65.68, -18.09, cat=6, sub=924)   # a restaurant of the same name
        unrelated = self.poi('n4', 'Bautinn', 65.68001, -18.09001)
        self.assertEqual(len(extract_pois.dedupe([a, far, other, unrelated])[0]), 4)

    def test_clean_name(self):
        self.assertEqual(extract_pois.clean_name('Daddi’s  Pizza'), "Daddi's Pizza")
        self.assertEqual(extract_pois.clean_name('​Svarta Fjaran'), 'Svarta Fjaran')
        self.assertEqual(extract_pois.clean_name('Guesthouse 1×6'), 'Guesthouse 1x6')
        self.assertEqual(extract_pois.clean_name('Iceland´s Guesthouse'), "Iceland's Guesthouse")


class TestDealerStreet(unittest.TestCase):
    """point_add.py finds the dealer's street through addre_io, by its whole name."""

    def names(self):
        # ADDRE names are in key order, so BARMAHLÍÐ comes before HLÍÐ
        return [addre_io.name_record('BARMAHLÍÐ', 0xb01f, 0xc30d, (0, 0, 1), refs=((2, 0x40, 10), (3, 0x40, 20))),
                addre_io.name_record('HLÍÐ', 0xb01f, 0xc30d, (0, 0, 1), refs=((2, 0x40, 300), (3, 0x40, 320)))]

    def test_a_street_that_ends_like_it_is_not_taken(self):
        rec = addre_io.street_name_record(self.names(), 'HLÍÐ')
        self.assertEqual(addre_io.parse_name_record(rec)['refs'], [(2, 0x40, 300), (3, 0x40, 320)])

    def test_a_street_that_is_not_there_is_named(self):
        with self.assertRaises(SystemExit) as e:
            addre_io.street_name_record(self.names(), 'MAHLÍÐ')
        self.assertIn('MAHLÍÐ', str(e.exception))


class TestAddPoint(unittest.TestCase):
    """clarion_bg.add_point: the dealer and camera points join a record's icons."""

    def record(self):
        pts = [(100, 200, 2000), (1500, 300, 3272), (7, 2047, 907)]
        w = [0] * 22
        w[0], w[1] = clarion_bg.parcel_code(1, 3078, 28866)
        w[2] = 0x19
        w[7], w[8] = 0xffff, 0
        return dict(hdr=w, nlayers=26, layers={25: clarion_bg.icon_layer(pts)}, sections={'points': clarion_bg.icon_side(pts)})

    def test_dealer_and_camera_join_the_icons(self):
        rec = self.record()
        clarion_bg.add_point(rec, 0x806c, 348, 32)
        cam = clarion_bg.camera_service_record(52, 17, 1)
        s = clarion_bg.add_point(rec, 0x0050, 137, 412, side=cam)
        self.assertEqual(s['idx'], 3 * 12 // 2, 'the camera entry follows the three icon entries')
        back = clarion_bg.parse_record(clarion_bg.build_record(rec))
        shapes = back['layers'][25]['shapes']
        self.assertEqual([sh['type'] for sh in shapes], [0x806c, 0xff, 0xff, 0xff, 0x50])
        self.assertEqual([sh.get('idx') for sh in shapes], [None, 0, 6, 12, 18])
        side = back['sections']['points']
        self.assertEqual(len(side), 36 + 20)
        self.assertEqual([struct.unpack_from('>6H', side, 2 * i)[4] & 0xfff for i in (0, 6, 12)], [2000, 3272, 907])
        self.assertEqual(side[36:], cam)
        self.assertEqual(clarion_bg.build_record(back), clarion_bg.build_record(rec))

    def test_empty_record(self):
        w = [0] * 22
        w[2] = 0x19
        w[7], w[8] = 0xffff, 0
        rec = dict(hdr=w, nlayers=0, layers={}, sections={})
        clarion_bg.add_point(rec, 0x0050, 1, 2, side=clarion_bg.camera_service_record(20, 17, 2))
        back = clarion_bg.parse_record(clarion_bg.build_record(rec))
        self.assertEqual(back['nlayers'], 26)
        self.assertEqual(back['layers'][25]['shapes'][0], dict(type=0x50, ref=0xffff, pts=[(1, 2)], idx=0))

    def test_refuses_an_unparsed_layer(self):
        rec = self.record()
        rec['layers'][25] = dict(raw=b'\0' * 8)
        with self.assertRaises(AssertionError):
            clarion_bg.add_point(rec, 0x806c, 1, 1)


class TestPoiCheck(unittest.TestCase):
    def test_parcel_arithmetic_agrees_with_the_writer(self):
        import poi_check
        for level, rows, cols in ((1, range(2800, 3300, 37), range(28000, 29000, 53)), (2, range(700, 820, 7), range(7000, 7250, 11))):
            for row in rows:
                for col in cols:
                    self.assertEqual(poi_check.rowcol(level, *clarion_bg.parcel_code(level, row, col)), (row, col))
        self.assertEqual(poi_check.tile_box('B48R060R'), (48.0, 160 / 3, 4, 12))
        self.assertEqual(poi_check.tile_box('B60R080R'), (64.0, 208 / 3, -28, -20))

    def test_folded_words(self):
        import poi_check
        self.assertEqual(poi_check.folded_words("PLACE D'ARMES", None), ("PLACE D'ARMES", [0, 6, 8]))
        self.assertEqual(poi_check.folded_words('Þrír Frakkar', TestPoiPoint.FOLD), ('THRIR FRAKKAR', [0, 6]))

    def test_icon_after_20_byte_camera_side_entry(self):
        import poi_check
        w = [0] * 22
        w[0], w[1] = clarion_bg.parcel_code(1, 3078, 28866)
        w[2], w[7], w[8] = 0x19, 0xffff, 0
        rec = dict(hdr=w, nlayers=0, layers={}, sections={})
        clarion_bg.add_point(rec, 0x0050, 10, 20, side=clarion_bg.camera_service_record(20, 17, 2))
        clarion_bg.add_point(rec, clarion_bg.ICON, 30, 40, side=clarion_bg.emblem_entry(924))
        icons, problems = [], []
        poi_check.check_record(clarion_bg.build_record(rec), 1, icons, problems, 'TEST')
        self.assertEqual(problems, [])
        self.assertEqual(icons[0][:3], (924, 30, 40))


class TestPoiCheckTolerance(unittest.TestCase):
    """icon_targets/match_icons: the icon stays at the OSM position while poi_point snaps
    the facility's own search position onto the nearest street link, so a correctly-snapped
    pair sits TOLERANCE_M apart, not at the same position - poi_check must match the two by
    code and distance, not by exact equality."""

    def icon_record(self, w0, w1, code, x, y):
        w = [0] * 22
        w[0], w[1] = w0, w1
        w[2] = 0x19
        w[7], w[8] = 0xffff, 0
        pts = [(x, y, code)]
        rec = dict(hdr=w, nlayers=26, layers={25: clarion_bg.icon_layer(pts)},
                   sections={'points': clarion_bg.icon_side(pts)})
        return clarion_bg.build_record(rec)

    def check(self, fac, plain, level=1):
        import poi_check
        icons, problems, stats = [], [], collections.Counter()
        poi_check.check_record(plain, level, icons, problems, 'TEST')
        want = poi_check.icon_targets(fac)
        used = poi_check.match_icons(icons, want[level], level, stats, problems)
        return problems, stats, used

    def offset_facility(self, lat, lon, metres_east, code=6, sub=924):
        """A facility of the given code, metres_east of (lat, lon) at the same latitude."""
        dlon = metres_east / (111320 * math.cos(math.radians(lat)))
        la, lo, y, x = addre_io.parcel_point(lat, lon + dlon)
        return {'category': code, 'subcategory': sub, 'lat': la, 'lon': lo, 'x': x, 'y': y}

    def test_correctly_snapped_pair_matches(self):
        """A restaurant icon at the OSM position and its facility 20 m east, snapped onto a
        street link - a plausible distance on the factory data (median 22 m, max 25.5 m
        on the factory pair). Must match with no 'no facility' or 'wrong code' problem."""
        lat, lon = 64.1340, -21.9260
        la, lo, y, x = addre_io.parcel_point(lat, lon)
        fac = {0: self.offset_facility(lat, lon, 20)}
        self.assertEqual((fac[0]['lat'], fac[0]['lon']), (la, lo), 'the offset must stay in the icon\'s own parcel')
        plain = self.icon_record(la, lo, 924, x, y)
        problems, stats, used = self.check(fac, plain)
        self.assertEqual(problems, [])
        self.assertEqual(stats[(1, 'matched')], 1)
        self.assertEqual(used, {0})

    def test_pois_json_uses_unsnapped_position_beyond_fallback_tolerance(self):
        import poi_check
        lat, lon = 64.1340, -21.9260
        la, lo, y, x = addre_io.parcel_point(lat, lon)
        fac = {7: dict(self.offset_facility(lat, lon, 135), name='Far Snap')}
        plain = self.icon_record(la, lo, 924, x, y)
        problems = []
        originals = poi_check.source_positions(
            fac, [dict(name='Far Snap', cat=6, sub=924, lat=lat, lon=lon)], problems)
        icons, stats = [], collections.Counter()
        poi_check.check_record(plain, 1, icons, problems, 'TEST')
        used = poi_check.match_icons(icons, poi_check.icon_targets(fac, originals)[1], 1, stats, problems)
        self.assertEqual(problems, [])
        self.assertEqual(used, {0})

    def test_icon_500m_from_its_facility_still_fails(self):
        """A real defect - the facility is nowhere near the icon - must still be reported;
        the tolerance is for the factory's own snap distance, not a licence to ignore
        anything within reach."""
        lat, lon = 64.1340, -21.9260
        la, lo, y, x = addre_io.parcel_point(lat, lon)
        fac = {0: self.offset_facility(lat, lon, 500)}
        plain = self.icon_record(la, lo, 924, x, y)
        problems, stats, used = self.check(fac, plain)
        self.assertEqual(stats[(1, 'matched')], 0)
        self.assertEqual(used, set())
        self.assertEqual(len(problems), 1)
        self.assertIn('nearest code-924 facility', problems[0])
        self.assertIn('m away', problems[0])
        dist = float(problems[0].split('is ')[1].split(' m away')[0])
        self.assertGreater(dist, 400)

    def test_wrong_code_within_tolerance_is_still_flagged(self):
        """A facility of a different code sitting within tolerance is a real defect (the
        exact-position check's old 'wrong code' case) and must stay flagged, not be waved
        through because some other-coded thing happens to be nearby."""
        lat, lon = 64.1340, -21.9260
        la, lo, y, x = addre_io.parcel_point(lat, lon)
        fac = {0: self.offset_facility(lat, lon, 20, code=6, sub=906)}   # fast food, not 924
        plain = self.icon_record(la, lo, 924, x, y)
        problems, stats, used = self.check(fac, plain)
        self.assertEqual(stats[(1, 'matched')], 0)
        self.assertEqual(stats[(1, 'wrong code')], 1)
        self.assertEqual(used, set())
        self.assertTrue(any('is code 906' in p for p in problems), problems)


class TestPoiCheckFactoryTolerance(unittest.TestCase):
    """The control track: poi_check's tolerance against the real factory pair, not a
    synthetic one. factory_point()/TILE_ENV skip without the env vars (see module
    docstring)."""

    def test_factory_pairs_match_within_tolerance(self):
        d = factory_point()
        path = os.environ.get(TILE_ENV)
        if not path or not os.path.exists(path):
            raise unittest.SkipTest('set %s to a factory tile' % TILE_ENV)
        import poi_check
        problems, stats = [], collections.Counter()
        fac = poi_check.check_point(d, None, problems, stats)
        want = poi_check.icon_targets(fac)
        icons = []
        with TileScan(path) as t:
            for r in t.records(section=1, level=1):
                if not r.is_zlib:
                    continue
                try:
                    plain = r.plain()
                except zlib.error:
                    continue
                if len(plain) < 44 or struct.unpack_from('>H', plain, 4)[0] != 0x19:
                    continue
                poi_check.check_record(plain, 1, icons, [], 'FACTORY')
        match_problems = []
        poi_check.match_icons(icons, want[1], 1, stats, match_problems)
        # measured on this same pair: 878 icons have a same-code facility
        # within 100 m, median 21.96 m, p90 23.93 m, p99 25.13 m, max 25.51 m - all inside
        # TOLERANCE_M (30 m), so the snap itself should cost the one-to-one assignment no
        # more than a handful of matches
        self.assertGreaterEqual(stats[(1, 'matched')], 850, 'the factory pairs should match within tolerance')
        self.assertEqual(stats[(1, 'wrong code')], 0, 'nothing should sit closer by code mismatch at level 1')



OSM = """<?xml version='1.0' encoding='UTF-8'?>
<osm version="0.6" generator="test">
 <node id="1" version="1" lat="51.10" lon="17.03"><tag k="amenity" v="restaurant"/><tag k="name" v="Pod Papugami"/><tag k="cuisine" v="pizza"/></node>
 <node id="2" version="1" lat="51.11" lon="17.04"><tag k="healthcare" v="hospital"/><tag k="name" v="Szpital"/></node>
 <node id="3" version="1" lat="51.12" lon="17.05"><tag k="tourism" v="hotel"/><tag k="name" v="Monopol"/></node>
 <node id="4" version="1" lat="51.13" lon="17.06"><tag k="amenity" v="fast_food"/></node>
 <node id="5" version="1" lat="51.14" lon="17.07"><tag k="name" v="Nothing a card lists"/><tag k="natural" v="tree"/></node>
 <node id="6" version="1" lat="51.15" lon="17.08"><tag k="shop" v="supermarket"/><tag k="name" v="Sklep"/></node>
 <node id="7" version="1" lat="51.16" lon="17.09"><tag k="amenity" v="fuel"/><tag k="brand" v="Orlen"/></node>
 <node id="10" version="1" lat="51.200" lon="17.100"/>
 <node id="11" version="1" lat="51.200" lon="17.101"/>
 <node id="12" version="1" lat="51.201" lon="17.101"/>
 <node id="13" version="1" lat="51.201" lon="17.100"/>
 <node id="20" version="1" lat="51.300" lon="17.200"/>
 <node id="21" version="1" lat="51.300" lon="17.201"/>
 <node id="22" version="1" lat="51.301" lon="17.201"/>
 <way id="100" version="1"><nd ref="10"/><nd ref="11"/><nd ref="12"/><nd ref="13"/><nd ref="10"/>
  <tag k="highway" v="rest_area"/><tag k="name" v="MOP Krajkow"/></way>
 <way id="101" version="1"><nd ref="20"/><nd ref="21"/><nd ref="22"/><nd ref="20"/>
  <tag k="building" v="yes"/><tag k="name" v="A house"/></way>
 <way id="102" version="1"><nd ref="20"/><nd ref="21"/><nd ref="22"/><nd ref="20"/>
  <tag k="amenity" v="hospital"/><tag k="name" v="Klinika"/></way>
</osm>
"""


class TestExtractFilter(unittest.TestCase):
    """The reader hands Python only the objects with one of KEYS; what comes out must be what
    reading every object gives."""

    def run_extract(self, tmp, name, *args):
        import contextlib, io, json
        dest = os.path.join(tmp, name)
        with contextlib.redirect_stdout(io.StringIO()):
            extract_pois.main([os.path.join(tmp, 'in.osm'), dest, *args])
        with open(dest) as f:
            return json.load(f)

    def setUp(self):
        try:
            import osmium, shapely  # noqa: F401
        except ImportError:
            raise unittest.SkipTest('needs osmium and shapely')
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(setattr, extract_pois, '_more', None)
        Path(self.tmp.name, 'in.osm').write_text(OSM)

    def test_the_default_output_is_the_same_with_and_without_the_key_filter(self):
        fast = self.run_extract(self.tmp.name, 'fast.json')
        with unittest.mock.patch.object(extract_pois, 'KEYS', None):
            slow = self.run_extract(self.tmp.name, 'slow.json')
        self.assertEqual(fast, slow)
        self.assertEqual(sorted(p['name'] for p in fast), ['Klinika', 'MOP Krajkow', 'Monopol', 'Pod Papugami', 'Szpital'])

    def test_the_wider_genres_are_the_same_too_and_only_on_request(self):
        fast = self.run_extract(self.tmp.name, 'fast.json', '--genres', 'eu2011')
        with unittest.mock.patch.object(extract_pois, 'KEYS', None):
            slow = self.run_extract(self.tmp.name, 'slow.json', '--genres', 'eu2011')
        self.assertEqual(fast, slow)
        self.assertEqual(sorted(p['name'] for p in fast),
                         ['Klinika', 'MOP Krajkow', 'Monopol', 'Orlen', 'Pod Papugami', 'Sklep', 'Szpital'])

    def test_every_key_the_rules_read_is_a_key_the_reader_lets_through(self):
        yes = [{'amenity': 'restaurant'}, {'amenity': 'cafe'}, {'amenity': 'fast_food'}, {'tourism': 'hotel'},
               {'amenity': 'hospital'}, {'healthcare': 'hospital'}, {'highway': 'rest_area'}, {'highway': 'services'},
               {'amenity': 'fuel'}, {'amenity': 'bank'}, {'shop': 'mall'}, {'tourism': 'museum'}, {'railway': 'station'}]
        for tags in yes:
            self.assertIsNotNone(extract_pois.classify_base(tags) or extract_pois.classify_eu2011(tags), tags)
            self.assertTrue(set(tags) & set(extract_pois.KEYS), tags)

    def test_nordic_fuel_brands_have_the_cards_codes(self):
        # sub-codes read off the names in the 2014 card's POINT files: TEBOIL 474, OKQ8 458, UNO-X 479
        for brand, code in (('Teboil', 474), ('OKQ8', 458), ('Preem', 463), ('Uno-X', 479), ('OK', 457), ('Q8', 427),
                            ('Esso', 407), ('Shell', 414), ('St1', 400)):
            self.assertEqual(extract_pois.classify_eu2011({'amenity': 'fuel', 'brand': brand}), (2, code), brand)
        self.assertEqual(extract_pois.classify_eu2011({'amenity': 'fuel', 'name': 'OK Plus'}), (2, 457))

    def test_every_profile_with_a_poi_search_asks_for_the_wider_genres(self):
        # the 2014 card lists 58 to 61 categories a country; the four base genres alone leave it 5
        import clarion_profile
        for path in sorted((ROOT / 'profiles').glob('*.toml')):
            profile = clarion_profile.load(str(path))
            build = profile.raw.get('build', {})
            if build.get('mode') == 'generate' or build.get('point') and build.get('mode') == 'area':
                # a North American card has a list of its own
                self.assertEqual(build.get('poi_genres'), 'na2014' if profile.market == 'usa' else 'eu2011', path.name)


def genre_file(rows, countries=1):
    """An ICODE file of one genre list: rows {category: [sub-categories]}, every mask bit set."""
    import icode_io
    ones = b'\xff' * 12

    def row(code, off, cnt, extra=b''):
        r = icode_io.pack_row('X', off, cnt, code, leaf=not cnt) + extra + ones
        return struct.pack('>H', struct.unpack_from('>H', r)[0] + (len(extra) + 12) // 2) + r[2:]
    end = icode_io.pack_list([], 0xffffffff)
    subs = {c: b''.join(row(s, 0, 0) for s in v) + end for c, v in rows.items() if v}
    at = len(b''.join(row(c, 0, 0, b'\0\0') for c in rows) + end)
    top = b''
    for c in rows:
        n = len(subs.get(c, b''))
        top += row(c, at // 2, n // 2, struct.pack('>H', c))
        at += n
    d = bytearray(0x5d00)
    struct.pack_into('>HH', d, icode_io.ISO_TABLE, 0, countries)
    struct.pack_into('>IH', d, 0x800 + 6 * 13, addre_io.addr(0x5c00), 1)
    struct.pack_into('>HIIIHHBBH', d, 0x5c00, 0xffff, addre_io.addr(0x5d00), at // 2, 0, 0, 0x186, 2, 0, 99)
    return bytes(d) + top + end + b''.join(subs.values())


class TestGenres(unittest.TestCase):
    """What the card offers under POI search: the genre list's country marks, the kinds the
    profile asks for, and the icons that go with them."""

    ROWS = {31: [], 2: [400, 403], 72: []}

    def point(self):
        out, _ = poi_point.merge(TestPoiPoint.base_file(TestPoiPoint()), [
            dict(name='N1', cat=2, sub=400, lat=65.6815, lon=-18.0900)], TestPoiPoint.FOLD, allow_placeholder_refs=True)
        return point_io.Point(out)

    def test_a_row_is_marked_for_a_country_that_has_it_and_for_no_other(self):
        import icode_io
        p = self.point()
        d = icode_io.set_genre_countries(genre_file(self.ROWS), {0: point_io.category_counts(p.names)})
        got = {(c, s): icode_io.genre_masks(d, at) for c, s, at in icode_io.genre_rows(d)}
        first = 1 << 47
        self.assertEqual(got, {(31, None): (first, 0), (2, None): (first, 0), (2, 400): (first, 0), (2, 403): (0, 0), (72, None): (0, 0)})

    def test_the_second_mask_starts_at_250(self):
        import icode_io
        for n, want in ((249, 0), (250, 1 << 46)):
            d = icode_io.set_genre_countries(genre_file(self.ROWS), {1: {(72, 0xffff): n}})
            self.assertEqual([icode_io.genre_masks(d, at) for c, _, at in icode_io.genre_rows(d) if c == 72], [(1 << 46, want)])

    def test_the_check_refuses_another_countrys_marks(self):
        import icode_io, poi_check
        p, copied = self.point(), genre_file(self.ROWS)
        problems = []
        poi_check.check_genre_list(copied, p, problems, {})
        text = '\n'.join(problems)
        self.assertIn('category 72 is marked as having at least 1 places here, the file has 0', text)
        self.assertIn('category 2 brand 403 is marked', text)
        self.assertIn('name countries past the 1 the file lists', text)
        problems = []
        poi_check.check_genre_list(icode_io.set_genre_countries(copied, {0: point_io.category_counts(p.names)}), p, problems, {})
        self.assertEqual(problems, [])

    BRANDS = {'N1': 444, 'ÓB': 427, 'ORKAN': 428}

    def test_the_brand_list_is_replaced_and_the_rest_stays(self):
        import icode_io
        old = genre_file({31: [], 5: [3500, 3501], 2: [400, 401, 403, 407, 410, 414], 72: []})
        new = icode_io.set_genre_brands(old, 2, 400, self.BRANDS)
        self.assertEqual(icode_io.genre_brands(new, 2), [[('N1', 444), ('ORKAN', 428), ('ÓB', 427), ('X', 400)]])
        self.assertEqual(icode_io.genre_brands(new, 5), icode_io.genre_brands(old, 5))
        self.assertEqual(len(new), len(old), 'nothing on the card moves')
        row = next(r for r in icode_io.read_list(new, 0x5d00) if r.idx == 2)
        total, longest = struct.unpack_from('>I', new, 0x5c06)[0], struct.unpack_from('>H', new, 0x5c14)[0]
        self.assertIn(total - row.roff - row.cnt, (0, 1), 'the frame ends with the list')
        self.assertEqual(longest, 15, 'ORKAN: a 6-word head, 3 words of name, 6 of marks')
        self.assertFalse(any(new[0x5d00 + total * 2:]), 'nothing of the old list is left')
        last = 0x5d00 + (row.roff + row.cnt) * 2
        self.assertEqual(new[last - 12:last], bytes.fromhex('00060000ffffffff00000000'))
        self.assertEqual({m for c, s, at in icode_io.genre_rows(new) if c == 2 and s for m in icode_io.genre_masks(new, at)}, {0})

    def test_an_accented_letter_sorts_after_its_plain_one(self):
        import icode_io
        names = ['E. LECLERC', 'EKO', 'EXEL', 'ÉCOMARCHÉ', 'FINA', 'PREMIER INN', 'PREMIÈRE CLASSE']
        self.assertEqual(sorted(reversed(names), key=icode_io.brand_order), names)

    def test_a_station_goes_under_its_chain(self):
        brands = {extract_pois.fold(n): c for n, c in dict(self.BRANDS, **{'OLÍS': 413}).items()}
        for want, tags in ((444, dict(name='N1 Hringbraut')), (444, dict(name='Knútsstöð', brand='N1')),
                           (444, dict(operator='N1')), (427, dict(name='ÓB', brand='ÓB', operator='Olís')),
                           (427, dict(name='OB Akureyri', operator='Olís')), (413, dict(name='Olis Verslun')),
                           (413, dict(name='Olís', brand='Olís', operator='ÓB')), (428, dict(name='orkan')),
                           (400, dict(name='N10')), (400, dict(name='Orkanes')), (400, dict(name='Obs')),
                           (400, dict(name='N1', brand='Costco')), (400, {})):
            self.assertEqual(extract_pois.fuel_brand(tags, brands), want, tags)

    def test_the_cards_own_brands_stay_without_the_setting(self):
        self.addCleanup(extract_pois.set_fuel_brands, None)
        shell = dict(amenity='fuel', brand='Shell')
        self.assertEqual(extract_pois.classify_eu2011(shell), (2, 414))
        extract_pois.set_fuel_brands(self.BRANDS)
        self.assertEqual(extract_pois.classify_eu2011(shell), (2, 400))
        self.assertEqual(extract_pois.classify_eu2011(dict(amenity='fuel', brand='ÓB')), (2, 427))

    def test_the_check_holds_the_petrol_list_to_the_profile(self):
        import contextlib, io
        import icode_io, poi_check
        stock = genre_file({2: [400, 401, 403, 407, 410, 414]})
        ours = icode_io.set_genre_brands(stock, 2, 400, self.BRANDS)
        full = {i: dict(category=2, subcategory=c) for i, c in enumerate((444, 427, 428, 400))}

        def problems(icode, fac, codes=(400, 403)):
            bicon = bytearray(0x1200)
            struct.pack_into('>H', bicon, 0x100a, len(codes))
            for c in codes:
                bicon += struct.pack('>4H', 30, 30, 0x1108, c) + b'\x89PNG'
            out = []
            with contextlib.redirect_stdout(io.StringIO()):
                poi_check.check_fuel_brands(self.BRANDS, icode, fac, bytes(bicon), out)
            return '\n'.join(out)
        self.assertEqual(problems(ours, full), '')
        self.assertIn('6 rows, the profile has 4', problems(stock, full))
        self.assertIn('1 petrol stations carry code 403', problems(ours, {**full, 9: dict(category=2, subcategory=403)}))
        self.assertIn('petrol chain ÓB has no station', problems(ours, {i: f for i, f in full.items() if i != 1}))
        self.assertIn("petrol chain N1: code 444 draws another chain's logo", problems(ours, full, (400, 444)))

    def test_a_brand_table_the_list_cannot_carry_is_refused(self):
        import build
        good = dict(poi_genres='eu2011', fuel_brands=self.BRANDS)
        self.assertEqual(build.fuel_brands(good), self.BRANDS)
        self.assertIsNone(build.fuel_brands(dict(poi_genres='eu2011')))
        for bad in (dict(good, poi_genres=None), dict(good, fuel_brands={'N1': 400}), dict(good, fuel_brands={'n1': 444}),
                    dict(good, fuel_brands={'N1': 444, 'ÓB': 444})):
            with self.assertRaises(SystemExit):
                build.fuel_brands(bad)

    def test_only_iceland_replaces_the_petrol_chains(self):
        import tomllib
        have = {p.stem: tomllib.loads(p.read_text())['build'].get('fuel_brands') for p in (ROOT / 'profiles').glob('*.toml')}
        self.assertEqual({k: sorted(v) for k, v in have.items() if v}, {'iceland': ['ATLANTSOLÍA', 'N1', 'OLÍS', 'ORKAN', 'ÓB']})

    def test_a_kind_osm_has_must_be_on_the_card(self):
        import contextlib, io
        import poi_check

        def problems(have, osm):
            out = []
            with contextlib.redirect_stdout(io.StringIO()):
                poi_check.check_asked({i: {'category': 2} for i in range(have)}, {2: osm}, out)
            return out
        self.assertTrue(problems(0, 256))
        self.assertTrue(problems(0, 1), 'a kind with one place, and that one missing')
        self.assertTrue(problems(220, 256))
        self.assertEqual(problems(250, 256), [])
        self.assertEqual(problems(4, 5), [], 'one lost to a twin')

    def test_osm_places_are_counted_by_the_rules_of_the_search(self):
        import tempfile
        try:
            import osmium, shapely
        except ImportError:
            raise unittest.SkipTest('needs osmium and shapely')
        import osm_roads, poi_check
        with tempfile.TemporaryDirectory() as tmp, \
                unittest.mock.patch.object(osm_roads, 'region', lambda *a: shapely.box(17, 51, 17.15, 51.4)):
            src = os.path.join(tmp, 'in.osm')
            Path(src).write_text(OSM)
            wide = dict(poi_check.osm_places(src, [1], 'eu2011'))
            base = dict(poi_check.osm_places(src, [1], None))
        self.assertEqual(wide, {2: 1, 5: 1, 6: 1, 11: 1, 30: 1, 35: 1}, 'the hospital building lies outside')
        self.assertEqual(base, {5: 1, 6: 1, 11: 1, 30: 1})

    def test_only_kinds_with_a_factory_icon_get_one(self):
        import tempfile
        import build_poicap
        self.addCleanup(setattr, build_poicap, 'cb', getattr(build_poicap, 'cb', None))
        build_poicap.cb = clarion_bg
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'pois.json')

            def icons(cat, sub):
                Path(path).write_text(json.dumps([dict(name='X', cat=cat, sub=sub, lat=64.1, lon=-21.9)]))
                return build_poicap.add_icons({}, path)
            self.assertEqual(icons(14, 0xffff), {}, 'a bank asks for no parcel')
            for cat, sub in ((2, 400), (11, 0xffff)):
                with self.assertRaises(SystemExit):
                    icons(cat, sub)     # no tile given, so an icon has nowhere to go

    def test_the_generate_build_asks_for_the_profiles_genres(self):
        import build, build_poicap
        seen = []

        def run(cmd, **_):
            seen.append(cmd)
            raise InterruptedError
        cfg = build_poicap.Settings('', '', 'x.pbf', 'tools', '', 'python', None, {}, {}, '', None, [], 'eu2011')
        with unittest.mock.patch.object(build_poicap.subprocess, 'run', run), self.assertRaises(InterruptedError):
            build_poicap.extract_and_filter('w', ['capital'], cfg)
        self.assertEqual(seen[0][-2:], ['--genres', 'eu2011'])
        conf = dict(areas={'a': dict(relations=[7, 5])}, road_tiles=['B60R080R'], poicap={'fold': 'Ð=D'}, poi_genres='eu2011',
                    fuel_brands=self.BRANDS, data={'pbf': 'x.pbf'})
        args = build.poi_check_args('c.img', conf, ['a'], 'w', 's')
        self.assertNotIn('--calling-code', args)
        self.assertEqual(args[args.index('--genres') + 1], 'eu2011')
        self.assertEqual(args[args.index('--relations') + 1], '5,7')
        self.assertEqual(json.loads(args[args.index('--fuel-brands') + 1]), self.BRANDS)


if __name__ == '__main__':
    unittest.main()
