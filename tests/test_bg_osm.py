# SPDX-License-Identifier: GPL-3.0-or-later
"""bg_osm: classes of a background record redrawn from OSM inside a boundary."""
import os
import pickle
import struct
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import bg_osm

try:
    from shapely import wkb
    from shapely.geometry import box, LineString, Point, Polygon
except ImportError:
    raise unittest.SkipTest('needs shapely')
HAVE = True


def some[T](x: T | None) -> T:
    """x, which the test expects to be there."""
    assert x is not None
    return x


def parsed(plain) -> bg_osm.Record:
    return bg_osm.parse_whole(plain)[0]

W, H = bg_osm.PARCEL[1]
LON, LAT = 17.0, 51.0


def sq(x0, y0, x1, y1, typ):
    import bg_encode
    import clarion_bg
    return clarion_bg.Shape(type=typ, ref=0xffff, pts=bg_encode.densify([(x0, y0), (x0, y1), (x1, y1), (x1, y0), (x0, y0)]))


def geo(x0, y0, x1, y1):
    return box(LON + x0 / 2048 * W, LAT + y0 / 2048 * H, LON + x1 / 2048 * W, LAT + y1 / 2048 * H)


def areas_of(case, items, inside=None, themes=bg_osm.THEMES):
    """Areas of [(kind, geometry)] or [(kind, geometry, name)] inside a boundary."""
    with tempfile.NamedTemporaryFile(suffix='.pickle', delete=False) as f:
        pickle.dump(dict(inside=(inside or box(16, 50, 18, 52)).wkb,
                         items=[(it[0], it[1].wkb) + tuple(it[2:]) for it in items]), f)
    case.addCleanup(os.unlink, f.name)
    return bg_osm.Areas(f.name, themes)


def names_section(entries):
    """A names section of [(type, flags, x, y, text)], with the offset word where flags ask for it."""
    body = b''.join(bg_osm.entry_bytes(*e) for e in entries)
    return struct.pack('>HH', 6, len(entries)) + b'\xff\xff\0\0' * 5 + body + b'\0' * (-len(body) % 4)


def record(layers, names=None, row=3, col=4):
    """A level-1 background record of parcel (row, col) of the directory at mesh 76, 941."""
    import bg_encode
    import clarion_bg
    plain, _ = bg_encode.build_parcel_record(1, 76, 941, row, col, [], [], [], extra_layers=layers)
    if names:
        rec = parsed(plain)
        rec['sections'] = dict(rec['sections'], names=names_section(names))
        plain = clarion_bg.build_record(rec)
    return plain


def tile(records, fmt=None):
    """A tile whose one level-1 directory holds these background records {(row, col): plain}."""
    import clarion_format
    import clarion_profile
    import clarion_tile
    import tile_header
    fmt = fmt or clarion_format.X08_02
    typ = dict(fmt.levels[1])[1]
    size = clarion_format.slot_body(1, typ)
    slots = {}
    for (row, col), plain in sorted(records.items()):
        raw = fmt.deflate(plain)
        slots.setdefault(row, dict(tag=0, recs=[]))['recs'].append(dict(k=2 * col + 1, raw=raw, words=len(plain) // 2))
    for s in slots.values():
        body = bytearray(b'\xff' * size)
        for r in s['recs']:
            struct.pack_into('>II', body, 8 * r['k'], len(r['raw']) // 2, r['words'])
        s['body'] = bytes(body)
    D = dict(kind=0x2046, ab=(0x20, 0x20), y=76, x=(941 - fmt.x_base) & 0xffff, typ=typ, box=(1, 2, 3, 4), body=size,
             slots=slots, nslots=32)
    t: dict[str, Any] = dict(sections=[dict(id=1, levels=[dict(level=l, typ=ty, dirs=[D] if l == 1 else []) for l, ty in fmt.levels[1]]),
                       dict(id=2, levels=[dict(level=l, typ=ty, dirs=[]) for l, ty in fmt.levels[2]])])
    for sec in t['sections']:
        sec['count'] = -(-2 * clarion_tile.table_words(sec)[0] // 256)
    t['header'] = tile_header.author(tile_header.level_groups(t, fmt), [(1, [(1, 0, (1, 2, 3, 4))]), (2, [])],
                                     clarion_profile.EUROPE_BOUNDS, '14/04/12/01', fmt=fmt)
    return clarion_tile.write_tile(t)


@unittest.skipUnless(HAVE, 'needs shapely')
class TestWholeFile(unittest.TestCase):
    """A tile of two parcels side by side: (3, 4) at 17.125 E, 50.729 N and (3, 5) east of it."""
    def setUp(self):
        import clarion_bg
        import clarion_format
        self.fmt = clarion_format.X08_02
        self.geo = {c: clarion_bg.parcel_geo(1, 76, 941, 3, c) for c in (4, 5)}
        self.d = tile({(3, 4): record({3: [sq(5, 5, 300, 300, 0xc11a)]}, [(0xc068, 0x4800, 1900, 1000, b'STARE MIASTO')]),
                       (3, 5): record({3: [sq(5, 5, 300, 300, 0xc11a)], 7: [sq(900, 900, 1200, 1200, 0xc115)]})})

    def wood(self, col):
        lon0, lat0, w, h = self.geo[col]
        return 'forest', box(lon0 + 0.5 * w, lat0 + 0.5 * h, lon0 + 0.9 * w, lat0 + 0.9 * h)

    def records(self, d):
        import clarion_tile
        return {geo[0]: plain for _level, geo, plain, _store in bg_osm.tile_parcels(clarion_tile.read_tile(d), self.fmt)}

    def test_a_file_outside_the_boundary_comes_back_byte_for_byte(self):
        a = areas_of(self, [self.wood(4), self.wood(5)], inside=box(10, 40, 11, 41))
        out, st = bg_osm.apply_file(a, self.d, self.fmt)
        self.assertEqual(out, self.d)
        self.assertEqual((st['records'], st['outside'], st['redrawn']), (2, 2, 0))

    def test_only_the_parcel_inside_the_boundary_changes(self):
        lon0, lat0, w, h = self.geo[5]
        a = areas_of(self, [self.wood(4), self.wood(5)], inside=box(lon0, lat0 - 1, lon0 + 1, lat0 + 1), themes=('green',))
        out, st = bg_osm.apply_file(a, self.d, self.fmt)
        self.assertEqual((st['outside'], st['redrawn']), (1, 1))
        before, after = self.records(self.d), self.records(out)
        self.assertEqual(after[self.geo[4][0]], before[self.geo[4][0]])
        self.assertNotEqual(after[self.geo[5][0]], before[self.geo[5][0]])
        # and the file reads back to the same bytes when written again
        import clarion_tile
        self.assertEqual(clarion_tile.write_tile(clarion_tile.read_tile(out)), out)

    def test_drawing_ahead_in_two_processes_gives_the_same_file(self):
        lon0, lat0, w, h = self.geo[4]
        def areas(): return areas_of(self, [self.wood(4), self.wood(5)], inside=box(lon0 - 1, lat0 - 1, lon0 + 1, lat0 + 1))
        one, st1 = bg_osm.apply_file(areas(), self.d, self.fmt)
        two, st2 = bg_osm.apply_file(areas(), self.d, self.fmt, jobs=2)
        self.assertEqual(st1['redrawn'], 2)
        self.assertEqual(two, one)
        self.assertEqual(st2, st1)

    def test_a_record_drawn_ahead_redraws_like_one_drawn_in_place(self):
        import clarion_tile
        lon0, lat0, w, h = self.geo[4]
        a = areas_of(self, [self.wood(4)], inside=box(lon0 - 1, lat0 - 1, lon0 + 1, lat0 + 1))
        a.border = True
        card = [(lv, g, p) for lv, g, p, _s in bg_osm.tile_parcels(clarion_tile.read_tile(self.d), self.fmt)][0]
        ahead = bg_osm.redraw(a, card[2], card[0], *card[1], bg_osm.new_stats(), draw_only=True)
        self.assertEqual(len(some(ahead)), 6)
        got = bg_osm.redraw(a, card[2], card[0], *card[1], bg_osm.new_stats(), ahead)
        a2 = areas_of(self, [self.wood(4)], inside=box(lon0 - 1, lat0 - 1, lon0 + 1, lat0 + 1))
        a2.border = True
        self.assertEqual(got, bg_osm.redraw(a2, card[2], card[0], *card[1], bg_osm.new_stats()))

    def test_the_middle_of_a_named_shape_is_worked_out_once(self):
        from shapely.geometry import Polygon
        bow = Polygon([(0, 0), (2, 2), (2, 0), (0, 2)])
        a = areas_of(self, [])
        with mock.patch.object(bg_osm, 'valid', wraps=bg_osm.valid) as v:
            first, second = a.middle(bow), a.middle(bow)
        self.assertEqual(v.call_count, 1)
        self.assertEqual((first.x, first.y), (second.x, second.y))
        want = bg_osm.valid(bow).representative_point()
        self.assertEqual((first.x, first.y), (want.x, want.y))

    def test_a_new_name_keeps_clear_of_the_label_the_next_parcel_has(self):
        from shapely.geometry import Point
        lon0, lat0, w, h = self.geo[5]
        # a museum at the west edge of parcel 5, where the label of parcel 4 (x 1900 of 2048) runs over the line
        museum = ('p_museum', Point(lon0 + 0.02 * w, lat0 + 1000 / 2048 * h), 'Muzeum')
        a = areas_of(self, [museum], themes=('names',))
        _out, st = bg_osm.apply_file(a, self.d, self.fmt)
        self.assertEqual(st['names_added'], 1)                 # parcel 5 alone knows nothing of its neighbour's label
        a = areas_of(self, [museum], themes=('names',))
        bg_osm.note_file(a, self.d, self.fmt)
        out, st = bg_osm.apply_file(a, self.d, self.fmt)
        self.assertEqual(st['names_added'], 0)
        self.assertEqual(out, self.d)


@unittest.skipUnless(HAVE, 'needs shapely')
class TestBays(unittest.TestCase):
    """Parcel (3, 4) is inside the boundary, (3, 5) east of it is off the shore."""
    SEA = {1: [sq(0, 0, 2047, 2047, 0xc112)]}

    def setUp(self):
        import clarion_bg
        import clarion_format
        self.fmt = clarion_format.X08_02
        self.geo = {c: clarion_bg.parcel_geo(1, 76, 941, 3, c) for c in (4, 5)}

    def at(self, x, y, col=5):
        lon0, lat0, w, h = self.geo[col]
        return Point(lon0 + x / 2048 * w, lat0 + y / 2048 * h)

    def apply(self, offshore, bays, every=True, names=None):
        lon0, lat0, w, h = self.geo[4]
        a = areas_of(self, bays, inside=box(lon0, lat0, lon0 + w, lat0 + h), themes=('names',))
        a.bays = 'all' if every else None
        d = tile({(3, 4): record({}), (3, 5): record(offshore, names)})
        bg_osm.note_file(a, d, self.fmt)
        bg_osm.plan_labels(a)
        out, st = bg_osm.apply_file(a, d, self.fmt)
        import clarion_tile
        recs = {geo[0]: plain for _level, geo, plain, _store in bg_osm.tile_parcels(clarion_tile.read_tile(out), self.fmt)}
        return bg_osm.record_labels(recs[self.geo[5][0]]), st

    def test_a_bay_off_the_boundary_is_named_under_the_seas_code(self):
        labels, st = self.apply(self.SEA, [('bay', self.at(1000, 1000), 'Víkin')])
        self.assertEqual([(l[0], l[1], l[2], l[3], l[5]) for l in labels], [(0xc189, 0x2800, 1000, 1000, 'VÍKIN'.encode('latin-1'))])
        self.assertEqual(st['offshore'], 1)

    def test_a_fjord_with_its_own_shape_takes_the_bay_code(self):
        layers = {1: [sq(0, 0, 2047, 900, 0xc112)], 7: [sq(0, 900, 2047, 2047, 0xc114)]}
        labels, _ = self.apply(layers, [('bay', self.at(1000, 1500), 'Fjorden'), ('bay', self.at(1000, 400), 'Vika')])
        self.assertEqual(sorted((l[0], l[5]) for l in labels), [(0xc187, b'FJORDEN'), (0xc189, b'VIKA')])

    def test_a_name_keeps_to_the_water_and_off_the_shore(self):
        east = {1: [sq(1024, 0, 2047, 2047, 0xc112)]}       # the west half is land
        labels, _ = self.apply(east, [('bay', self.at(500, 1000), 'On land'), ('bay', self.at(1024 + 20, 1000), 'Near')])
        # the one at the shore moves out to stock's distance; the one on land has no water in reach
        self.assertEqual([l[5] for l in labels], [b'NEAR'])
        self.assertGreaterEqual(labels[0][2] - 1024, bg_osm.BAY_CLEAR)

    def test_the_seas_name_gives_its_place_to_a_bays(self):
        sea_names = [(0xc189, 0x2800, 1000, 1000, b'HAF'), (0xc189, 0x2800, 1000, 1900, b'HAF')]
        labels, st = self.apply(self.SEA, [('bay', self.at(1000, 1000), 'Vika')], names=sea_names)
        self.assertEqual(sorted((l[5], l[3]) for l in labels), [(b'HAF', 1900), (b'VIKA', 1000)])
        self.assertEqual(st['names_dropped'], 1)

    def test_a_bay_takes_another_place_where_a_town_has_its_first(self):
        town = ('town', self.at(2000, 1000, col=4), 'Reykjavikurborg', dict(population=5000))
        labels, _ = self.apply(self.SEA, [('bay', self.at(100, 1000), 'Vika'), town])
        self.assertEqual([l[5] for l in labels], [b'VIKA'])
        self.assertNotEqual((labels[0][2], labels[0][3]), (100, 1000))
        alone, _ = self.apply(self.SEA, [('bay', self.at(100, 1000), 'Vika')])
        self.assertEqual((alone[0][2], alone[0][3]), (100, 1000))

    def test_a_small_bay_is_named_only_when_the_build_asks_for_every_bay(self):
        lon0, lat0, w, h = self.geo[5]
        long = LineString([(lon0 + 0.5 * w - 0.1, lat0 + 0.3 * h), (lon0 + 0.5 * w + 0.1, lat0 + 0.3 * h)])    # 14 km, its middle here
        bays = [('bay', self.at(1000, 1000), 'Vika'), ('bay', long, 'Fjorden')]
        self.assertEqual([l[5] for l in self.apply(self.SEA, bays, every=False)[0]], [b'FJORDEN'])
        self.assertEqual(bg_osm.label_row('bay', 4), None)

    def test_an_area_repeats_its_name_and_a_cove_inside_keeps_its_own(self):
        import clarion_format
        self.fmt = clarion_format.X08_03
        lon0, lat0, w, h = self.geo[5]
        fjord = box(lon0, lat0, lon0 + w, lat0 + h)
        cove = box(lon0, lat0, lon0 + 0.4 * w, lat0 + 0.4 * h)
        a = areas_of(self, [('bay', fjord, 'Fjorden'), ('bay', cove, 'Vika')], inside=box(0, 0, 1, 1), themes=('names',))
        a.fmt, a.unicode, a.bays = bg_osm.QY8, True, 'all'
        d = tile({(3, 5): record(self.SEA)}, self.fmt)
        bg_osm.note_file(a, d, self.fmt)
        got = bg_osm.bay_candidates(a, 1)
        names = [c[7] for c in got]
        self.assertGreater(names.count('Fjorden'), 1)
        self.assertIn('Vika', names)
        self.assertFalse(any(c[7] == 'Fjorden' and cove.contains(c[6]) for c in got))
        # the form is stock's: no offset word, the wide band's entry first, near band alone on level 3
        row = bg_osm.label_row('bay', 1)
        self.assertEqual(bg_osm.label_entries(bg_osm.QY8, 1, row, b'VIKA', True), ([(0x4087, 0x2800, None), (0x8087, 0x2800, None)], []))
        self.assertEqual(bg_osm.label_entries(bg_osm.QY8, 3, row, b'VIKA', True), ([(0x8087, 0x2800, None)], []))
        self.assertEqual(bg_osm.label_entries('x08-02', 2, row, b'VIKA', True), ([(0x5087, 0x2800, None)], []))

    def test_with_every_bay_named_a_one_label_name_is_on_the_wide_band_too(self):
        import clarion_format
        self.fmt = clarion_format.X08_03
        cove = ('bay', self.at(1000, 1300), 'Vika')
        got = {}
        for every in (True, False):
            a = areas_of(self, [cove, ('bay', self.at(1000, 175), 'Near')], inside=box(0, 0, 1, 1), themes=('names',))
            a.fmt, a.unicode, a.bays = bg_osm.QY8, True, 'all' if every else None
            d = tile({(3, 5): record({1: [sq(0, 100, 2047, 250, 0xc112), sq(0, 600, 2047, 2047, 0xc112)]})}, self.fmt)
            bg_osm.note_file(a, d, self.fmt)
            bg_osm.BAY_KM[1], km = 0, bg_osm.BAY_KM[1]
            try:
                bg_osm.plan_labels(a)
            finally:
                bg_osm.BAY_KM[1] = km
            got[every] = sorted((l[4].decode(), l[0]) for labs in a.plan.values() for l, _ in labs if l)
        # the one in a sound 150 units across has room on the near band alone
        self.assertEqual(got[True], [('NEAR', 0x8089), ('VIKA', 0x4089), ('VIKA', 0x8089)])
        self.assertEqual(got[False], [('NEAR', 0x8089), ('VIKA', 0x8089)])

    def test_extract_keeps_the_bays_off_the_shore(self):
        try:
            import osmium
        except ImportError:
            self.skipTest('needs pyosmium')
        node, way, rel = osmium.osm.mutable.Node, osmium.osm.mutable.Way, osmium.osm.mutable.Relation
        with tempfile.TemporaryDirectory() as d:
            src, dest = os.path.join(d, 'a.osm.pbf'), os.path.join(d, 'a.pickle')
            with osmium.SimpleWriter(src) as w:
                for i, (x, y) in enumerate(((16, 50), (16, 52), (18, 52), (18, 50), (18.1, 51), (18.1, 51.1), (18.2, 51.1), (18.2, 51)), 1):
                    w.add_node(node(id=i, location=(x, y)))
                w.add_node(node(id=10, location=(18.5, 51.0), tags={'natural': 'bay', 'name': 'Vika'}))
                w.add_node(node(id=11, location=(21.0, 51.0), tags={'natural': 'bay', 'name': 'Far off'}))
                w.add_node(node(id=12, location=(18.5, 51.5), tags={'natural': 'bay'}))
                w.add_way(way(id=1, nodes=[1, 2, 3, 4, 1]))
                w.add_way(way(id=2, nodes=[5, 6, 7, 8, 5], tags={'natural': 'strait', 'name': 'Sundet'}))
                w.add_way(way(id=3, nodes=[5, 6, 7], tags={'natural': 'bay', 'name': 'Fjorden'}))
                w.add_relation(rel(id=1, members=[('w', 1, 'outer')], tags={'type': 'boundary', 'boundary': 'administrative'}))
            with mock.patch('builtins.print'):
                bg_osm.extract([src, dest, '--relation', '1', '--clip'])
            with open(dest, 'rb') as f:
                got = pickle.load(f)
            bays = {it[2]: wkb.loads(it[1]).geom_type for it in got['items'] if it[0] == 'bay'}
            self.assertEqual(bays, {'Vika': 'Point', 'Sundet': 'Polygon', 'Fjorden': 'LineString'})
            self.assertEqual(got['bays'], 3)


@unittest.skipUnless(HAVE, 'needs shapely')
class TestLabelOrder(unittest.TestCase):
    """Parcel (3, 4) is redrawn before (3, 5); a level's names are decided before either."""
    setUp = TestWholeFile.setUp

    def at(self, col, x, y):
        from shapely.geometry import Point
        lon0, lat0, w, h = self.geo[col]
        return Point(lon0 + x / 2048 * w, lat0 + y / 2048 * h)

    def added(self, items, d=None):
        """{parcel column: the texts the record has after the run}."""
        d = d or self.d
        a = areas_of(self, items, themes=('names',))
        bg_osm.note_file(a, d, self.fmt)
        bg_osm.plan_labels(a)
        out, _st = bg_osm.apply_file(a, d, self.fmt)
        import clarion_tile
        got = {round((geo[0] - self.geo[4][0]) / W) + 4: [e[5] for e in bg_osm.record_labels(plain)]
               for _level, geo, plain, _store in bg_osm.tile_parcels(clarion_tile.read_tile(out), self.fmt)}
        return {col: [t for t in texts if t != b'STARE MIASTO'] for col, texts in got.items()}

    def test_a_town_is_named_before_the_museum_of_the_parcel_redrawn_first(self):
        # the museum's text runs over the parcel line onto the town's
        items = [('p_museum', self.at(4, 1990, 400), 'Muzeum Miasta'), ('town', self.at(5, 60, 400), 'Akureyri', {})]
        self.assertEqual(self.added(items), {4: [], 5: [b'AKUREYRI']})
        self.assertEqual(self.added(items[:1]), {4: [b'MUZEUM MIASTA'], 5: []})

    def test_the_place_with_more_people_is_named(self):
        small = ('town', self.at(5, 1000, 1500), 'Abakow', dict(population=500))
        big = ('town', self.at(5, 1050, 1520), 'Zabrze', dict(population=40000))
        self.assertEqual(self.added([small, big]), {4: [], 5: [b'ZABRZE']})
        # a capital before any size, and a town before the village beside it whatever their sizes
        capital = ('town', self.at(5, 1000, 1500), 'Abakow', dict(population=500, capital=True))
        self.assertEqual(self.added([capital, big]), {4: [], 5: [b'ABAKOW']})
        village = ('village', self.at(5, 1050, 1520), 'Zabrze', dict(population=40000))
        self.assertEqual(self.added([small, village]), {4: [], 5: [b'ABAKOW']})

    def test_a_place_gives_way_to_no_lower_kind_and_not_to_the_sea(self):
        # the cards step's sea name, and a lake name the record kept
        d = tile({(3, 5): record({}, [(0xc189, 0x2800, 1000, 1000, b'BALTYK'), (0xc188, 0x2800, 1000, 500, b'WIELKIE')], col=5)})
        towns = [('town', self.at(5, 1000, 1000), 'Hel', {}), ('village', self.at(5, 1000, 500), 'Lipa', {})]
        self.assertEqual(self.added(towns, d)[5], [b'BALTYK', b'WIELKIE', b'HEL', b'LIPA'])
        # a museum gives way to the lake's name, and to the sea's it does not
        museums = [('p_museum', self.at(5, 1000, 1000), 'Muzeum Morza'), ('p_museum', self.at(5, 1000, 500), 'Muzeum Wsi')]
        self.assertEqual(self.added(museums, d)[5], [b'BALTYK', b'WIELKIE', b'MUZEUM MORZA'])

    def test_a_town_and_an_airport_name_cross_as_on_the_stock_qy7_card(self):
        airport = ('p_airport', self.at(5, 700, 1000), 'Lotnisko Bardzo Dlugie')
        town = ('town', self.at(5, 1000, 1000), 'Malmo', {})
        self.assertEqual(self.added([airport, town])[5], [b'LOTNISKO BARDZO DLUGIE', b'MALMO'])
        village = ('village', self.at(5, 1000, 1000), 'Wioska', {})
        self.assertEqual(self.added([airport, village])[5], [b'LOTNISKO BARDZO DLUGIE'])

    def test_a_town_is_not_left_out_for_a_village_the_card_names(self):
        d = tile({(3, 5): record({}, [(0x5068, 0x4800, 1000, 1000, b'BREIDMOEN')], col=5)})
        town = ('town', self.at(5, 1000, 1000), 'Rognan', {})
        village = ('village', self.at(5, 1000, 1000), 'Kalmo', {})
        self.assertEqual(self.added([town], d)[5], [b'BREIDMOEN', b'ROGNAN'])
        self.assertEqual(self.added([village], d)[5], [b'BREIDMOEN'])

    def test_a_place_of_another_file_counts(self):
        # only parcel (3, 4) is in the file; the town across the line is planned all the same
        d = tile({(3, 4): record({})})
        near = ('town', self.at(4, 1990, 400), 'Mala', dict(population=100))
        across = ('town', self.at(5, 60, 400), 'Wielka', dict(population=50000))
        self.assertEqual(self.added([near, across], d), {4: []})
        self.assertEqual(self.added([near, ('town', across[1], 'Wielka', dict(population=50))], d), {4: [b'MALA']})

    def test_level_5_parcels_side_by_side_have_their_own_key(self):
        # 8 degrees wide from 20 W and from 12 W: round(lon / 8) gave both -2
        west, east = bg_osm.parcel_key(5, -20.0, 64.0), bg_osm.parcel_key(5, -12.0, 64.0)
        self.assertEqual((east[1] - west[1], east[2] - west[2]), (1, 0))
        self.assertEqual(bg_osm.parcel_key(5, -12.5, 66.0), west)

    def test_a_utf8_label_is_as_wide_as_its_letters(self):
        text = 'HAFNARFJÖRÐUR'.encode()
        box8 = bg_osm.label_box(1000, 1000, text, None, True)
        self.assertEqual(box8[2] - box8[0], 13 * bg_osm.CHAR_W)
        self.assertEqual(bg_osm.label_box(1000, 1000, 'HAFNARFJÖRÐUR'.encode('latin-1')), box8)


class TestBoundary(unittest.TestCase):
    @unittest.skipUnless(HAVE, 'needs shapely')
    def test_every_relation_asked_for_must_assemble(self):
        found = {49715: box(14, 49, 24, 55)}
        self.assertTrue(bg_osm.boundary({49715}, found).equals(found[49715]))
        with self.assertRaises(SystemExit) as e:
            bg_osm.boundary({49715, 51477}, found)
        self.assertIn('51477', str(e.exception))


class TestClassify(unittest.TestCase):
    def test_a_glacier_is_not_drawn(self):
        # stock draws no shape and no name on the ice of Norway or the Alps
        tags = {'natural': 'glacier', 'name': 'Vatnajökull'}
        self.assertEqual((bg_osm.classify(tags), bg_osm.poi_kind(tags), bg_osm.classify_way(tags)), ((), None, None))

    def test_areas(self):
        c = bg_osm.classify
        self.assertEqual(c({'landuse': 'forest'}), ('forest',))
        self.assertEqual(c({'landuse': 'residential'}), ('built',))
        self.assertEqual(c({'landuse': 'industrial'}), ('built', 'industrial'))
        self.assertEqual(c({'landuse': 'retail'}), ('built', 'retail'))
        self.assertEqual(c({'shop': 'mall'}), ('retail',))
        self.assertEqual(c({'natural': 'water'}), ('lake',))
        self.assertEqual(c({'natural': 'water', 'water': 'river'}), ('riverarea',))
        self.assertEqual(c({'natural': 'water', 'water': 'canal'}), ('canalarea',))
        self.assertEqual(c({'natural': 'water', 'water': 'ditch'}), ())
        self.assertEqual(c({'landuse': 'cemetery'}), ('cemetery',))
        self.assertEqual(c({'aeroway': 'aerodrome'}), ('airport',))
        self.assertEqual(c({'amenity': 'hospital'}), ('hospital',))
        self.assertEqual(c({'leisure': 'golf_course'}), ('golf',))
        self.assertEqual(c({'landuse': 'meadow'}), ())

    def test_lines(self):
        c = bg_osm.classify_way
        self.assertEqual(c({'waterway': 'river'}), 'river')
        self.assertEqual(c({'waterway': 'stream', 'name': 'Struga'}), 'stream')
        self.assertIsNone(c({'waterway': 'stream'}))
        self.assertIsNone(c({'waterway': 'river', 'tunnel': 'culvert'}))
        self.assertEqual(c({'railway': 'rail'}), 'rail')
        self.assertIsNone(c({'railway': 'rail', 'service': 'siding'}))
        self.assertIsNone(c({'railway': 'tram'}))


@unittest.skipUnless(HAVE, 'needs shapely')
class TestRedraw(unittest.TestCase):
    def areas(self, items, inside=None, themes=bg_osm.THEMES):
        with tempfile.NamedTemporaryFile(suffix='.pickle', delete=False) as f:
            pickle.dump(dict(inside=(inside or box(16, 50, 18, 52)).wkb, items=[(k, g.wkb) for k, g in items]), f)
        self.addCleanup(os.unlink, f.name)
        return bg_osm.Areas(f.name, themes)

    def record(self, layers):
        import bg_encode
        plain, _ = bg_encode.build_parcel_record(1, 76, 941, 3, 4, [], [], [], extra_layers=layers)
        return plain

    def layers(self, plain):
        import clarion_bg
        rec = parsed(plain)
        return {li: [(g['kind'], [s['type'] for s in g['shapes']]) for g in bg_osm.subs_of(L)]
                for li, L in rec['layers'].items()}

    def test_inside_swaps_the_class_and_keeps_the_rest(self):
        plain = self.record({3: [sq(5, 5, 300, 300, 0xc11a), sq(900, 900, 1200, 1200, 0xc11c)],
                             4: [sq(10, 10, 90, 90, 0xc12a)]})
        a = self.areas([('forest', geo(1000, 100, 1800, 700)), ('lake', geo(100, 1500, 400, 1900))])
        st = bg_osm.new_stats()
        new = bg_osm.redraw(a, plain, 1, LON, LAT, W, H, st)
        got = self.layers(new)
        self.assertEqual(got[3], [(0x80, [0xc11c, 0xc11a])])      # the card's other class, then OSM's wood
        self.assertNotIn(4, got)                                   # the card's runway goes: OSM has none here
        self.assertEqual(got[7], [(0x80, [0xc115])])
        self.assertEqual((st['redrawn'], st['mixed'], st['shapes_in'], st['shapes_out']), (1, 0, 2, 2))

    def test_lines_come_before_polygons(self):
        plain = self.record({3: [sq(5, 5, 300, 300, 0xc11a)]})
        river = LineString([(LON + 0.1 * W, LAT - H), (LON + 0.2 * W, LAT + 2 * H)])
        a = self.areas([('river', river), ('riverarea', geo(600, 600, 900, 1900))])
        new = bg_osm.redraw(a, plain, 1, LON, LAT, W, H, bg_osm.new_stats())
        got = self.layers(new)
        self.assertEqual(got[8], [(0x40, [0xc110]), (0x80, [0xc110])])
        self.assertNotIn(3, got)                                    # no OSM wood here: the card's is gone

    def test_boundary_parcel_keeps_the_card_outside(self):
        half = box(16, 50, LON + W / 2, 52)                         # the boundary cuts the parcel in two
        plain = self.record({3: [sq(100, 100, 1900, 600, 0xc11a)]})
        a = self.areas([('forest', geo(100, 1200, 1900, 1800))], inside=half)
        st = bg_osm.new_stats()
        got = bg_osm.redraw(a, plain, 1, LON, LAT, W, H, st)
        import clarion_bg
        shapes = bg_osm.subs_of(parsed(got)['layers'][3])[0]['shapes']
        self.assertEqual(st['mixed'], 1)
        self.assertEqual(len(shapes), 2)
        card, osm = sorted(shapes, key=lambda s: min(y for _, y in s['pts']))
        self.assertGreaterEqual(min(x for x, _ in card['pts']), 1023)   # the card's wood, east of the line
        self.assertLessEqual(max(x for x, _ in osm['pts']), 1025)       # OSM's, west of it

    def test_outside_and_untouched(self):
        plain = self.record({3: [sq(5, 5, 300, 300, 0xc11a)]})
        a = self.areas([('forest', geo(5, 5, 300, 300))], inside=box(10, 40, 11, 41))
        st = bg_osm.new_stats()
        self.assertIsNone(bg_osm.redraw(a, plain, 1, LON, LAT, W, H, st))
        self.assertEqual(st['outside'], 1)

    def test_theme_choice(self):
        plain = self.record({3: [sq(5, 5, 300, 300, 0xc11a)]})
        a = self.areas([('lake', geo(100, 1500, 400, 1900))], themes=('water',))
        got = self.layers(bg_osm.redraw(a, plain, 1, LON, LAT, W, H, bg_osm.new_stats()))
        self.assertEqual(got[3], [(0x80, [0xc11a])])
        self.assertIn(7, got)

    def test_bare_land_gets_a_layer_table(self):
        plain = self.record({})
        a = self.areas([('forest', geo(100, 100, 900, 900))])
        got = self.layers(bg_osm.redraw(a, plain, 1, LON, LAT, W, H, bg_osm.new_stats()))
        self.assertEqual(got[3], [(0x80, [0xc11a])])

    def test_built_up_blocks_close_over_a_street(self):
        w = W / 2048
        blocks = [('built', box(LON + 200 * w, LAT + 0.2 * H, LON + 260 * w, LAT + 0.4 * H)),
                  ('built', box(LON + 268 * w, LAT + 0.2 * H, LON + 330 * w, LAT + 0.4 * H))]   # 8 units apart: about 8 m
        plain = self.record({})
        got = self.layers(bg_osm.redraw(self.areas(blocks), plain, 1, LON, LAT, W, H, bg_osm.new_stats()))
        self.assertEqual(got[0], [(0x80, [0xc12b])])

    def test_format_table_leaves_qy7_alone(self):
        self.assertEqual(bg_osm.FORMAT_PREFIX, {'x08-03': {1: 0xc000}})
        self.assertEqual(bg_osm.FORMAT_MIN_AREA, {'x08-03': {1: 450, 2: 70}})
        a = self.areas([('forest', geo(100, 100, 900, 900))])
        self.assertEqual((a.prefix, a.min_area), (bg_osm.PREFIX, bg_osm.MIN_AREA))   # no format named: QY7
        self.assertEqual(bg_osm.format_specs(a.specs, 'x08-02'), a.specs)
        got = self.layers(bg_osm.redraw(a, self.record({}), 1, LON, LAT, W, H, bg_osm.new_stats()))
        self.assertEqual(got[3], [(0x80, [0xc11a])])

    def test_qy8_has_no_built_up_land_on_levels_1_2_and_5(self):
        specs = bg_osm.format_specs(bg_osm.SPECS, 'x08-03')
        built = [s for s in specs if s[4] == ('built',)]
        self.assertEqual(built[0][5], (3, 4))
        self.assertEqual(len(specs), len(bg_osm.SPECS))
        self.assertEqual([s for s in bg_osm.SPECS if s[4] == ('built',)][0][5], (1, 2, 3, 4, 5))
        blocks = [('built', box(LON + 200 * W / 2048, LAT + 0.2 * H, LON + 260 * W / 2048, LAT + 0.4 * H))]
        a = self.areas(blocks)
        a.specs = specs
        a.prefix = {**bg_osm.PREFIX, **bg_osm.FORMAT_PREFIX['x08-03']}
        self.assertEqual(bg_osm.redraw(a, self.record({}), 1, LON, LAT, W, H, bg_osm.new_stats()), None)

    def test_qy8_draws_a_small_park_qy7_drops(self):
        w = W / 2048
        park = [('park', box(LON + 200 * w, LAT + 0.2 * H, LON + 230 * w, LAT + 0.2 * H + 30 * H / 2048))]   # 900 square units
        a = self.areas(park)
        before = self.layers(bg_osm.redraw(a, self.record({}), 1, LON, LAT, W, H, bg_osm.new_stats()) or self.record({}))
        a.min_area = {**bg_osm.MIN_AREA, **bg_osm.FORMAT_MIN_AREA['x08-03']}
        a.prefix = {**bg_osm.PREFIX, **bg_osm.FORMAT_PREFIX['x08-03']}
        got = self.layers(bg_osm.redraw(a, self.record({}), 1, LON, LAT, W, H, bg_osm.new_stats()))
        self.assertNotIn(3, before)
        self.assertEqual(got[3], [(0x80, [0xc01d])])


    def test_qy8_thinning_stops_with_the_site_kinds_left(self):
        # each level's limit is the stock card's largest record of that level
        self.assertEqual(bg_osm.FORMAT_MAX_PLAIN, {'x08-03': {1: 82000, 2: 170000, 3: 249000, 4: 262000, 5: 181000, 6: 43000},
                                                   'x08-02': {3: 216000, 4: 256000, 5: 178000}})
        w = W / 2048
        a = self.areas([('sports', box(LON + 200 * w, LAT + 0.2 * H, LON + 900 * w, LAT + 0.4 * H)),
                        ('park', box(LON + 200 * w, LAT + 0.5 * H, LON + 260 * w, LAT + 0.5 * H + 40 * H / 2048))])
        a.sites_stay, a.max_plain = True, {1: 1}
        st = bg_osm.new_stats()
        self.assertIsNone(bg_osm.redraw(a, self.record({}), 1, LON, LAT, W, H, st))
        self.assertEqual(st['kept_big'], 1)
        self.assertGreater(st['thinned'], 0)


class TestRecordForms(unittest.TestCase):
    def test_extra_units_in_front_of_the_table(self):
        import bg_encode
        plain, _ = bg_encode.build_parcel_record(1, 76, 941, 3, 4, [], [], [], extra_layers={3: [sq(5, 5, 9, 9, 0xc11a)]})
        w = list(struct.unpack_from('>22H', plain))
        w[9] += 1
        padded = struct.pack('>22H', *w) + b'\x02\xf0\0\0' + plain[44:]
        norm, extra = bg_osm.split_extra(padded)
        self.assertEqual((norm, extra), (plain, b'\x02\xf0\0\0'))
        self.assertEqual(bg_osm.join_extra(norm, extra), padded)
        self.assertEqual(bg_osm.split_extra(plain), (plain, b''))

    def test_section_length_past_16_bits(self):
        import bg_encode, clarion_bg
        plain, _ = bg_encode.build_parcel_record(1, 76, 941, 3, 4, [], [], [], extra_layers={3: [sq(5, 5, 9, 9, 0xc11a)]})
        w = list(struct.unpack_from('>22H', plain))
        names = bytes(range(256)) * 1100                # 281,600 bytes: 0x11300 units
        w[11], w[12] = len(plain) // 4, (len(names) // 4) & 0xffff
        long = struct.pack('>22H', *w) + plain[44:] + names
        rec, fix = bg_osm.parse_whole(long)
        self.assertEqual(fix, (12, 0x1300))
        self.assertEqual(bg_osm.build_whole(rec, fix), long)
        bg_osm.subs_of(rec['layers'][3])[0]['shapes'].append(sq(50, 50, 90, 90, 0xc11a))
        again, fix2 = bg_osm.parse_whole(bg_osm.build_whole(rec, fix))
        self.assertEqual(again['sections']['names'], names)
        self.assertEqual(len(bg_osm.subs_of(again['layers'][3])[0]['shapes']), 2)

    @unittest.skipUnless(HAVE, 'needs shapely')
    def test_a_record_already_over_the_limit_is_redrawn_and_the_thinning_ends(self):
        import bg_encode
        plain, _ = bg_encode.build_parcel_record(1, 76, 941, 3, 4, [], [], [], extra_layers={3: [sq(5, 5, 9, 9, 0xc11a)]})
        w = list(struct.unpack_from('>22H', plain))
        names = bytes(range(256)) * 1100                # 281,600 bytes, above MAX_PLAIN on its own
        w[11], w[12] = len(plain) // 4, (len(names) // 4) & 0xffff
        long = struct.pack('>22H', *w) + plain[44:] + names
        woods = [('forest', geo(100 * i, 100 * j, 100 * i + 80, 100 * j + 80)) for i in range(20) for j in range(20)]
        a = areas_of(self, woods, themes=('green',))
        st = bg_osm.new_stats()
        new = bg_osm.redraw(a, long, 1, LON, LAT, W, H, st)
        rec, _fix = bg_osm.parse_whole(new)
        self.assertEqual(rec['sections']['names'], names)
        self.assertLessEqual(len(new), len(long))
        self.assertGreater(st['thinned'], 0)
        # every wood too small for the thinned record: the card's own shape of the class is gone, the rest is kept
        self.assertNotIn(3, rec['layers'])

    @unittest.skipUnless(HAVE, 'needs shapely')
    def test_what_cannot_be_thinned_below_the_limit_stays_as_it_is(self):
        import bg_encode
        plain, _ = bg_encode.build_parcel_record(1, 76, 941, 3, 4, [], [], [], extra_layers={
            3: [sq(5, 5, 1000, 1000, 0xc11a)], 7: [sq(1100, 1100, 1900, 1900, 0xc115)]})
        # the boundary runs through the card's wood: its cut pieces alone are more than the record was
        a = areas_of(self, [], inside=box(LON + W * 0.2, LAT - 1, LON + W * 0.21, LAT + 1), themes=('green',))
        st = bg_osm.new_stats()
        with mock.patch.object(bg_osm, 'MAX_PLAIN', 10):
            self.assertIsNone(bg_osm.redraw(a, plain, 1, LON, LAT, W, H, st))
        self.assertEqual(st['kept_big'], 1)



class TestNames(unittest.TestCase):
    ROAD = struct.pack('>HHHHH', 0x00ff, 0x2800, 0, 0, 10) + b'1=ULICA AB'
    LAKE = struct.pack('>HHHHH', 0xc188, 0x2800, 5, 6, 6) + b'BAJKAL'
    CITY = struct.pack('>HHHHHH', 0xc068, 0x4800, 7, 8, 0x0c00, 8) + b'WROCLAW\0'

    def section(self, sub=True):
        body = self.LAKE + self.CITY + self.ROAD
        body += b'\0' * (-len(body) % 4)
        if not sub:
            return struct.pack('>HH', 6, 3) + b'\xff\xff\0\0' * 5 + body
        table = struct.pack('>HH', 8, 1) + b'\xff\xff\0\0' * 3 + struct.pack('>9H', *range(9)) + b'\0\0'
        return (struct.pack('>HH', 6, 3) + b'\xff\xff\0\0' + struct.pack('>HH', (24 + len(body)) // 4, 1)
                + b'\xff\xff\0\0' * 3 + body + table)

    def test_read(self):
        ents, end, sub = some(bg_osm.read_names(self.section()))
        self.assertEqual([e[5] for e in ents], [b'BAJKAL', b'WROCLAW\0', b'1=ULICA AB'])
        self.assertEqual(ents[1][4], 0x0c00)
        self.assertEqual(sub, 24 + len(self.LAKE + self.CITY + self.ROAD))
        self.assertIsNone(bg_osm.read_names(b'\0' * 30))

    def test_added_names_leave_the_road_labels_where_they_were(self):
        for sub in (True, False):
            old = self.section(sub)
            new = some(bg_osm.add_names(old, [(0xc188, 0x2800, 100, 200, b'MORSKIE OKO'), (0xc0ce, 0x4800, 9, 9, b'PARK')]))
            at = old.index(b'1=ULICA AB')
            self.assertEqual(new[:2] + new[4:8], old[:2] + old[4:8])
            self.assertEqual(new[24:at + 10], old[24:at + 10])          # every old entry, byte for byte, same offset
            ents, end, s2 = some(bg_osm.read_names(new))
            self.assertEqual([e[5] for e in ents][3:], [b'MORSKIE OKO\0', b'PARK'])
            self.assertEqual(ents[4][4], bg_osm.LABEL_OFFSET)
            if sub:
                self.assertEqual(new[s2:], old[some(bg_osm.read_names(old))[2]:])   # the sub-table moved, unchanged
            self.assertEqual(len(new) % 4, 0)

    def test_new_section(self):
        new = bg_osm.add_names(None, [(0xc188, 0x2800, 1, 2, b'STAW')])
        ents, end, sub = some(bg_osm.read_names(new))
        self.assertEqual((len(ents), sub, ents[0][:4]), (1, None, (0xc188, 0x2800, 1, 2)))

    def test_fold(self):
        self.assertEqual(bg_osm.fold('Jezioro Śniardwy'), b'JEZIORO SNIARDWY')
        self.assertEqual(bg_osm.fold('Białystok'), b'BIALYSTOK')
        self.assertEqual(bg_osm.fold('Łódź'), b'L\xd3DZ')        # Ó is Latin-1's own, as in a road name (Format.text)

    def test_fold_keeps_latin1_letters(self):
        # the 2014 QY7 card: SÆRSLEV, RØDBYHAVN, ÅGEBY Å, JYVÄSKYLÄ, GÖTEBORG, LINNÉPARKEN, VUOHPPEJÁVRI
        for name in ('Væggen', 'Øresund', 'Åbenrå', 'Jyväskylä', 'Göteborg', 'Linnéparken', 'Vuohppejávri', 'Þingvellir', 'Æðey'):
            self.assertEqual(bg_osm.fold(name), name.upper().encode('latin-1'))
        self.assertEqual(bg_osm.fold('Kárášjohka'), b'K\xc1R\xc1SJOHKA')
        self.assertEqual(bg_osm.fold('Weißensee'), b'WEISSENSEE')

    def test_fold_spells_a_letter_latin1_lacks_as_a_road_name_does(self):
        # the 2014 card's own labels: GYÔR, HÓDMEZÔVÁSÁRHELY, LODZ; CUNOJOHKA for Čunojohka
        self.assertEqual(bg_osm.fold('Győr'), b'GY\xd4R')
        self.assertEqual(bg_osm.fold('Čunojohka'), b'CUNOJOHKA')
        self.assertEqual(bg_osm.fold('Ruŋgu'), b'RUNGU')               # no letter is dropped
        self.assertEqual(bg_osm.fold('Ađevuopmi'), bg_osm.clarion_format.X08_02.text('AĐEVUOPMI'))
        self.assertEqual(bg_osm.fold('Pasvikelva Патсойоки'), b'PASVIKELVA')

    def test_fold_keeps_every_letter_on_a_utf8_format(self):
        self.assertEqual(bg_osm.fold('Glæsibær', unicode=True), 'GLÆSIBÆR'.encode('utf-8'))
        self.assertEqual(bg_osm.fold('Grundargerðisgarður', unicode=True), 'GRUNDARGERÐISGARÐUR'.encode('utf-8'))
        self.assertEqual(bg_osm.fold('Łódź', unicode=True), 'ŁÓDŹ'.encode('utf-8'))
        self.assertEqual(bg_osm.clarion_format.X08_03.codec, 'utf-8')


@unittest.skipUnless(HAVE, 'needs shapely')
class TestNewLabels(unittest.TestCase):
    def areas(self, items):
        with tempfile.NamedTemporaryFile(suffix='.pickle', delete=False) as f:
            pickle.dump(dict(inside=box(16, 50, 18, 52).wkb, items=[(k, g.wkb, n) for k, g, n in items]), f)
        self.addCleanup(os.unlink, f.name)
        return bg_osm.Areas(f.name, ('names',))

    def test_names_once_and_only_new_ones(self):
        from shapely.geometry import Point
        a = self.areas([('lake', geo(200, 200, 500, 500), 'Staw Górny'), ('lake', geo(900, 900, 1300, 1300), 'Jezioro Bajkał'),
                        ('lake', geo(10, 10, 30, 30), 'Oczko'),
                        ('river', LineString([(LON + 0.1 * W, LAT - H), (LON + 0.2 * W, LAT + 2 * H)]), 'Widawa'),
                        ('village', Point(LON + 0.5 * W, LAT + 0.25 * H), 'Żerniki'),
                        ('village', Point(LON + 5 * W, LAT), 'Daleko')])
        import bg_encode, clarion_bg
        plain, _ = bg_encode.build_parcel_record(1, 76, 941, 3, 4, [], [], [(0xc188, 0x2800, 1000, 1000, 'BAJKAL')])
        st = bg_osm.new_stats()
        new = bg_osm.redraw(a, plain, 1, LON, LAT, W, H, st)
        ents, _, _ = some(bg_osm.read_names(parsed(new)['sections']['names']))
        got = {e[5].rstrip(b'\0'): (e[0], e[1]) for e in ents}
        self.assertEqual(got, {b'BAJKAL': (0xc188, 0x2800), b'STAW G\xd3RNY': (0xc188, 0x2800),
                               b'WIDAWA': (0xc182, 0x2800), b'ZERNIKI': (0xc068, 0x4800)})
        self.assertEqual(st['names_added'], 3)
        self.assertIsNone(bg_osm.redraw(a, new, 1, LON, LAT, W, H, bg_osm.new_stats()))   # a second pass adds nothing

    def test_a_thinned_record_keeps_its_names(self):
        from shapely.geometry import Point
        plain = record({7: [sq(10, 10, 100, 100, 0xc115)]})
        items = [('p_museum', Point(LON + 0.5 * W, LAT + 0.5 * H), 'Muzeum'), ('village', Point(LON + 0.5 * W, LAT + 0.8 * H), 'Lipa')]
        woods = [('forest', geo(200 + 300 * i, 200, 400 + 300 * i, 400)) for i in range(4)]
        a = areas_of(self, items + woods, themes=('green', 'names'))
        full = some(bg_osm.redraw(a, plain, 1, LON, LAT, W, H, bg_osm.new_stats()))
        a = areas_of(self, items + woods, themes=('green', 'names'))
        st = bg_osm.new_stats()
        with mock.patch.object(bg_osm, 'MAX_PLAIN', len(full) - 8):
            new = some(bg_osm.redraw(a, plain, 1, LON, LAT, W, H, st))
        self.assertGreater(st['thinned'], 0)
        self.assertLess(len(new), len(full))
        self.assertEqual([e[5] for e in bg_osm.record_labels(new)], [b'LIPA', b'MUZEUM'])
        self.assertEqual((st['names_added'], st['icons_added'], st['kept_big']), (2, 2, 0))

    def test_names_of_a_record_that_stays_are_not_counted_or_reserved(self):
        from shapely.geometry import Point
        plain = record({7: [sq(10, 10, 100, 100, 0xc115)]})
        a = areas_of(self, [('p_museum', Point(LON + 0.9 * W, LAT + 0.5 * H), 'Muzeum'),
                            ('p_museum', Point(LON + 1.1 * W, LAT + 0.5 * H), 'Muzeum')], themes=('green', 'names'))
        st = bg_osm.new_stats()
        with mock.patch.object(bg_osm, 'MAX_PLAIN', len(plain)):
            # nothing of ours to thin: the record stays the card's, without the name
            self.assertIsNone(bg_osm.redraw(a, plain, 1, LON, LAT, W, H, st))
        self.assertEqual((st['kept_big'], st['thinned'], st['names_added'], st['icons_added']), (1, 0, 0, 0))
        # the same name in the next parcel is still free
        rect = box(LON + W, LAT, LON + 2 * W, LAT + H)
        labels, icons = bg_osm.new_labels(a, 1, rect, rect, LON + W, LAT, W, H, set())
        self.assertEqual(([label[4] for label in labels], len(icons)), ([b'MUZEUM'], 1))

    def test_wood_is_thinned_before_water(self):
        plain = record({})
        shapes = [('forest', geo(200, 200, 400, 400)), ('forest', geo(600, 200, 900, 500)), ('lake', geo(200, 1000, 300, 1100)),
                  ('lake', geo(600, 1000, 900, 1300))]
        a = areas_of(self, shapes, themes=('green', 'water'))
        full = some(bg_osm.redraw(a, plain, 1, LON, LAT, W, H, bg_osm.new_stats()))
        count = lambda rec, li: sum(len(g['shapes']) for g in bg_osm.subs_of(parsed(rec)['layers'].get(li)))
        self.assertEqual((count(full, 3), count(full, 7)), (2, 2))
        a = areas_of(self, shapes, themes=('green', 'water'))
        st = bg_osm.new_stats()
        with mock.patch.object(bg_osm, 'MAX_PLAIN', len(full) - 8):
            new = some(bg_osm.redraw(a, plain, 1, LON, LAT, W, H, st))
        # the small wood went, both lakes are there
        self.assertEqual((count(new, 3), count(new, 7)), (1, 2))

    def test_a_coarse_level_names_the_big_places(self):
        from shapely.geometry import Point
        places = [('city', Point(17.3, 51.2), 'Miasto', dict(population=20067)),
                  ('town', Point(17.3, 51.6), 'Duze', dict(population=22697)),
                  ('town', Point(17.3, 51.9), 'Male', dict(population=8429)),
                  ('town', Point(17.7, 51.9), 'Stolica', dict(population=900, capital=True))]
        a = areas_of(self, places, themes=('names',))
        for level, want in ((3, [b'DUZE', b'MALE', b'MIASTO', b'STOLICA']), (4, [b'DUZE', b'MIASTO', b'STOLICA']), (5, [b'STOLICA'])):
            w, h = bg_osm.PARCEL[level]
            got = []
            for key in sorted({bg_osm.parcel_key(level, p[1].x, p[1].y) for p in places}):
                lon0, lat0 = key[1] * w - 924, key[2] * h
                rect = box(lon0, lat0, lon0 + w, lat0 + h)
                got += [l[4] for l in bg_osm.new_labels(a, level, rect, rect, lon0, lat0, w, h, set())[0]]
            self.assertEqual(sorted(got), want, level)

    def test_a_waterway_is_as_long_as_its_joined_ways(self):
        from shapely.geometry import Point
        a, b = LineString([(17, 51), (17.5, 51)]), LineString([(17.5, 51), (18, 51)])
        far = LineString([(20, 51), (20.1, 51)])
        got = bg_osm.whole_lengths([(a, 'Odra'), (b, 'Odra'), (far, 'Odra'), (Point(17, 51), 'Odra')])
        self.assertAlmostEqual(some(got[0][2]), 70.0, delta=1)
        self.assertEqual(got[0][2], got[1][2])
        self.assertAlmostEqual(some(got[2][2]), 7.0, delta=0.2)
        self.assertIsNone(got[3][2])

    def test_a_short_stream_is_not_named_on_a_coarse_level(self):
        w, h = bg_osm.PARCEL[2]
        line = LineString([(17.0 + 0.1 * w, 51.0 + 0.1 * h), (17.0 + 0.9 * w, 51.0 + 0.9 * h)])
        a = self.areas([('stream', line, 'Młynówka')])
        rect = box(17.0, 51.0, 17.0 + w, 51.0 + h)
        self.assertEqual(bg_osm.new_labels(a, 2, rect, rect, 17.0, 51.0, w, h, set()), ([], []))
        self.assertEqual(len(bg_osm.new_labels(a, 1, rect, rect, 17.0, 51.0, w, h, set())[0]), 1)

    def icon_record(self, names):
        import bg_encode
        import clarion_bg
        pt = lambda t, x, y: clarion_bg.Shape(type=t, ref=0xffff, pts=[(x, y)])
        plain, _ = bg_encode.build_parcel_record(1, 76, 941, 3, 4, [], [], names)
        rec = parsed(plain)
        # the card's point groups: one group of kind 0, the classes rising
        rec['nlayers'] = 26
        rec['layers'][25] = clarion_bg.Sub(kind=0, shapes=[pt(0xc00c, 100, 100), pt(0xc023, 500, 500), pt(0xc050, 300, 300)])
        return clarion_bg.build_record(rec)

    def icons(self, plain):
        import clarion_bg
        return [(s['type'], s['pts'][0]) for s in bg_osm.subs_of(parsed(plain)['layers'][25])[0]['shapes']]

    def test_a_name_brings_its_icon_and_stale_icons_go(self):
        from shapely.geometry import Point
        a = self.areas([('village', Point(LON + 0.5 * W, LAT + 0.25 * H), 'Żerniki'),
                        ('p_museum', Point(LON + 0.25 * W, LAT + 0.5 * H), 'Muzeum Wsi'),
                        ('suburb', Point(LON + 0.75 * W, LAT + 0.75 * H), 'Osiedle')])
        st = bg_osm.new_stats()
        new = bg_osm.redraw(a, self.icon_record([]), 1, LON, LAT, W, H, st)
        # the card's place and castle icons had no name left; class 0x50 is not a named one
        self.assertEqual(self.icons(new), [(0xc00c, (1024, 512)), (0xc050, (300, 300)), (0xc064, (512, 1024))])
        self.assertEqual(st['icons_odd'], 0)
        self.assertEqual((st['names_added'], st['icons_added']), (3, 2))
        import clarion_bg
        ents, _, _ = some(bg_osm.read_names(parsed(new)['sections']['names']))
        self.assertEqual({e[5].rstrip(b'\0'): (e[0], e[4]) for e in ents},
                         {b'ZERNIKI': (0xc068, 0x0c00), b'MUZEUM WSI': (0xc0d1, 0x2d00), b'OSIEDLE': (0xc169, 0x2d00)})

    def test_a_qy8_name_has_an_entry_and_an_icon_for_each_band(self):
        from shapely.geometry import Point
        a = self.areas([('village', Point(LON + 0.5 * W, LAT + 0.25 * H), 'Þórshöfn'),
                        ('suburb', Point(LON + 0.75 * W, LAT + 0.75 * H), 'Hlíðar')])
        a.fmt, a.unicode = 'x08-03', True
        new = bg_osm.redraw(a, self.icon_record([]), 1, LON, LAT, W, H, bg_osm.new_stats())
        self.assertEqual([(e[0], e[1], e[4], e[5].rstrip(b'\0').decode()) for e in some(bg_osm.read_names(parsed(new)['sections']['names']))[0]],
                         [(0x4068, 0x4800, 0x34d9, 'ÞÓRSHÖFN'), (0x8068, 0x4800, 0x34d9, 'ÞÓRSHÖFN'), (0x8069, 0x4800, 0xb2d9, 'HLÍÐAR')])
        self.assertEqual(self.icons(new), [(0x400c, (1024, 512)), (0x800c, (1024, 512)), (0xc050, (300, 300))])

    def test_icons_stay_where_the_card_kept_its_names(self):
        from shapely.geometry import Point
        a = self.areas([('village', Point(LON + 0.5 * W, LAT + 0.25 * H), 'Żerniki')])
        new = bg_osm.redraw(a, self.icon_record([(0xc068, 0x4800, 100, 100, 'STARE')]), 1, LON, LAT, W, H, bg_osm.new_stats())
        # the card's icon at its kept label stays, its icon with no label goes (0xc023), a class
        # the background step does not write stays (0xc050)
        self.assertEqual(self.icons(new)[0], (0xc00c, (100, 100)))
        self.assertEqual([t for t, _ in self.icons(new)], [0xc00c, 0xc00c, 0xc050])


    def test_a_name_that_would_run_into_another_is_left_out(self):
        from shapely.geometry import Point
        w, h = bg_osm.PARCEL[1]
        rect = box(17.0, 51.0, 17.0 + w, 51.0 + h)
        at = lambda x, y: Point(17.0 + x / 2048 * w, 51.0 + y / 2048 * h)
        a = self.areas([('hamlet', at(1000, 1000), 'Kolonia'), ('village', at(1100, 1040), 'Wielka Wies'),
                        ('p_museum', at(1000, 1300), 'Muzeum')])
        labels, icons = bg_osm.new_labels(a, 1, rect, rect, 17.0, 51.0, w, h, set())
        self.assertEqual([l[4] for l in labels], [b'WIELKA WIES', b'MUZEUM'])       # the village before the hamlet
        self.assertEqual(len(icons), 2)
        a.placed.clear()
        taken = [bg_osm.label_box(1000, 1290, b'STARY NAPIS')]
        self.assertEqual([l[4] for l in bg_osm.new_labels(a, 1, rect, rect, 17.0, 51.0, w, h, set(), (), taken)[0]], [b'WIELKA WIES'])

    def qy8(self, items):
        a = self.areas(items)
        a.fmt, a.unicode = bg_osm.QY8, True
        return a

    def test_qy8_gives_each_band_its_own_place(self):
        from shapely.geometry import Point
        w, h = bg_osm.PARCEL[2]
        rect = box(17.0, 51.0, 17.0 + w, 51.0 + h)
        at = lambda x, y: Point(17.0 + x / 2048 * w, 51.0 + y / 2048 * h)
        # the airport's text beside its icon would run over the town 600 units east on the wide band
        a = self.qy8([('town', at(900, 1000), 'Bær'), ('p_airport', at(300, 1000), 'Flugvöllur'), ('p_golf', at(300, 1010), 'Golfvöllur')])
        labels, icons = bg_osm.new_labels(a, 2, rect, rect, 17.0, 51.0, w, h, set())
        got = {(l[4].decode(), l[0]): l[5] for l in labels}
        self.assertEqual(got[('FLUGVÖLLUR', 0x1091)], 0x34d9)       # the airport first
        self.assertEqual(got[('BÆR', 0x1068)], 0xe68a)              # the town under its icon at 1 km
        self.assertEqual(got[('BÆR', 0x4068)], 0x34d9)              # and beside it at 500 m
        self.assertEqual(got[('GOLFVÖLLUR', 0x1090)], 0xe627)       # under is the town's, so over
        self.assertEqual(sorted(t for t, _, _ in icons), [0x100c, 0x101e, 0x1026, 0x400c, 0x401e, 0x4026])

    def test_qy8_leaves_out_a_name_longer_than_any_on_stock(self):
        from shapely.geometry import Point
        w, h = bg_osm.PARCEL[1]
        rect = box(17.0, 51.0, 17.0 + w, 51.0 + h)
        a = self.qy8([('p_museum', Point(17.0 + w / 2, 51.0 + h / 2), 'M' * 37), ('p_museum', Point(17.0 + w / 2, 51.0 + h / 4), 'M' * 36)])
        labels, _ = bg_osm.new_labels(a, 1, rect, rect, 17.0, 51.0, w, h, set())
        self.assertEqual({len(l[4]) for l in labels}, {36})

    def test_a_long_qy8_suburb_name_carries_its_scale_in_the_x_word(self):
        from shapely.geometry import Point
        w, h = bg_osm.PARCEL[1]
        rect = box(17.0, 51.0, 17.0 + w, 51.0 + h)
        a = self.qy8([('suburb', Point(17.0 + w / 2, 51.0 + h / 2), 'Norðurbærinn')])
        labels, _ = bg_osm.new_labels(a, 1, rect, rect, 17.0, 51.0, w, h, set())
        self.assertEqual([(l[2], l[3], l[5]) for l in labels], [(1024 | 1 << 12, 1024, bg_osm.centred_offset(12))])

    def test_a_name_is_not_written_again_in_the_next_parcel(self):
        from shapely.geometry import Point
        w, h = bg_osm.PARCEL[1]
        a = self.areas([('p_museum', Point(17.0 + 0.9 * w, 51.0 + 0.5 * h), 'Muzeum'), ('p_museum', Point(17.0 + 1.1 * w, 51.0 + 0.5 * h), 'Muzeum'),
                        ('p_castle', Point(17.0 + 1.05 * w, 51.0 + 0.5 * h), 'Zamek')])
        left, right = box(17.0, 51.0, 17.0 + w, 51.0 + h), box(17.0 + w, 51.0, 17.0 + 2 * w, 51.0 + h)
        self.assertEqual([l[4] for l in bg_osm.new_labels(a, 1, left, left, 17.0, 51.0, w, h, set())[0]], [b'MUZEUM'])
        # the museum's text runs over the line onto the castle's place, and its name is taken
        self.assertEqual(bg_osm.new_labels(a, 1, right, right, 17.0 + w, 51.0, w, h, set())[0], [])

    def test_a_section_of_a_sub_table_alone_takes_names(self):
        sub = bytes(range(8))
        sec = struct.pack('>HH', 0xffff, 0) + b'\xff\xff\0\0' + struct.pack('>HH', 6, 2) + b'\xff\xff\0\0' * 3 + sub
        self.assertEqual(some(bg_osm.read_names(sec)), ([], 24, 24))
        new = some(bg_osm.add_names(sec, [(0xc068, 0x4800, 5, 6, b'WIES', 0x0c00)]))
        ents, p, at = some(bg_osm.read_names(new))
        self.assertEqual((struct.unpack_from('>HH', new, 0), [e[5] for e in ents], new[at:]), ((6, 1), [b'WIES'], sub))

@unittest.skipUnless(HAVE, 'needs shapely')
class TestLabelForms(unittest.TestCase):
    def row(self, kind):
        return next(r for r in bg_osm.LABELS if kind in r[0])

    def forms(self, fmt, level, kind, text=b'NAFN', wide=True):
        return bg_osm.label_entries(fmt, level, self.row(kind), text, wide)

    def test_qy7_as_the_2014_card(self):
        f = lambda *a, **k: self.forms('x08-02', *a, **k)
        # bit 0x100 on level 1 only
        self.assertEqual([f(level, 'lake')[0][0][0] for level in (1, 2, 3)], [0xc188, 0x5088, 0xa088])
        # a river is 0x83 on level 3
        self.assertEqual([f(level, 'river')[0][0][0] for level in (1, 2, 3)], [0xc182, 0x5082, 0xa083])
        # beside its icon: 0x2d00 on level 1, 0x2c00 above
        self.assertEqual([f(level, 'p_fun') for level in (1, 2)], [([(0xc09d, 0x4800, 0x2d00)], [0xc024]), ([(0x509d, 0x4800, 0x2c00)], [0x5024])])
        self.assertEqual(f(1, 'village'), ([(0xc068, 0x4800, 0x0c00)], [0xc00c]))
        # a small town is on the near band of level 3 alone
        self.assertEqual((f(3, 'town'), f(3, 'town', wide=False)), (([(0xa068, 0x4800, 0x0c00)], [0xa00c]), ([(0x8068, 0x4800, 0x0c00)], [0x800c])))
        self.assertEqual(f(4, 'city'), ([(0x8068, 0x4800, 0x0c00)], [0x800c]))

    def test_qy8_as_the_2017_card(self):
        f = lambda *a, **k: self.forms('x08-03', *a, **k)
        self.assertEqual(f(1, 'town'), ([(0x4068, 0x4800, 0x34d9), (0x8068, 0x4800, 0x34d9)], [0x400c, 0x800c]))
        self.assertEqual(f(2, 'town'), ([(0x1068, 0x4800, 0x34d9), (0x4068, 0x4800, 0x34d9)], [0x100c, 0x400c]))
        self.assertEqual(f(3, 'town'), ([(0x2068, 0x4800, 0x34d9), (0x8068, 0x4800, 0x34d9)], [0x200c, 0x800c]))
        self.assertEqual(f(3, 'town', wide=False), ([(0x8068, 0x4800, 0x34d9)], [0x800c]))
        self.assertEqual((f(4, 'city'), f(5, 'city')), (([(0x8068, 0x4800, 0x33da)], [0x800c]),) * 2)
        # water: no offset word, no bit 0x100; a small lake and every level-3 lake on the near band alone
        self.assertEqual(f(1, 'lake'), ([(0x4088, 0x2800, None), (0x8088, 0x2800, None)], []))
        self.assertEqual(f(1, 'lake', wide=False), ([(0x8088, 0x2800, None)], []))
        self.assertEqual(f(3, 'lake'), ([(0x8088, 0x2800, None)], []))
        self.assertEqual(f(3, 'river'), ([(0x2083, 0x2800, None), (0x8083, 0x2800, None)], []))
        self.assertEqual(f(2, 'river')[0][0][0], 0x1082)
        # no icon: one near entry, the text centred by its letters
        self.assertEqual(f(1, 'suburb', 'HLÍÐAR'.encode()), ([(0x8069, 0x4800, 0xb2d9)], []))

    def test_centred_offsets_are_the_stock_ones(self):
        # the commonest words of the stock suburb labels of 3, 8, 9, 10 and 19 letters
        self.assertEqual([bg_osm.centred_offset(n) for n in (3, 8, 9, 10, 19)], [0xd9d9, 0x97d9, 0x8ad9, 0xbfed, 0x84ed])

    def test_every_form_written_is_one_the_stock_card_has(self):
        import label_check
        for fmt in ('x08-02', 'x08-03'):
            stock = label_check.stock_forms(fmt)
            for row in bg_osm.LABELS:
                for level in row[4]:
                    for wide in (True, False):
                        entries, _icons = bg_osm.label_entries(fmt, level, row, b'ABCDEFG', wide)
                        for typ, flags, off in entries:
                            with self.subTest(fmt=fmt, level=level, kind=row[0][0], wide=wide):
                                self.assertIn((typ, flags), stock[level][0])
                                if off is not None:
                                    self.assertIn(off, stock[level][1])

    def test_a_long_centred_name_scales_its_offset(self):
        # stock: 0x9ef7 with k = 3 for 30 letters, 0xa9f3 with k = 2 for 20
        self.assertEqual([bg_osm.offset_scale(n) for n in (9, 10, 20, 30)], [0, 1, 2, 3])
        self.assertEqual([bg_osm.centred_offset(n) for n in (20, 30)], [0xa9f3, 0x9ef7])
        text = b'A' * 20
        whole = bg_osm.label_box(1000 | 2 << bg_osm.X_SCALE, 1000, text, 0xa9f3, True)
        self.assertEqual((round(whole[0]), round(whole[2])), (206, 1806))       # centred on 1000 whatever k

    def test_an_airport_is_on_level_3_on_the_near_band_alone(self):
        for fmt, off in (('x08-03', 0x34d9), ('x08-02', 0x2c00)):
            self.assertEqual(self.forms(fmt, 3, 'p_airport'), ([(0x8091, 0x4800, off)], [0x8026]))

    def test_a_qy8_name_goes_under_or_over_its_icon_where_beside_is_taken(self):
        row = self.row('p_golf')
        self.assertEqual(bg_osm.positions('x08-03', 2, row, 0x34d9), [0x34d9, 0xe68a, 0xe627])
        self.assertEqual(bg_osm.positions('x08-03', 4, self.row('town'), 0x33da), [0x33da, 0xe68d, 0xe627])
        self.assertEqual(bg_osm.positions('x08-02', 2, row, 0x2c00), [0x2c00])
        self.assertEqual(bg_osm.positions('x08-03', 1, self.row('suburb'), 0xb2d9), [0xb2d9])
        beside, under, over = (bg_osm.label_box(1000, 1000, b'ABCD', off, True) for off in (0x34d9, 0xe68a, 0xe627))
        self.assertEqual([round(b[1] + b[3]) // 2 for b in (beside, under, over)], [1000, 870, 1128])
        self.assertLess(under[0], 1000)
        # the near band shows at half the scale, so its letters take half the parcel units
        near = bg_osm.label_box(1000, 1000, b'ABCD', 0x34d9, True, bg_osm.band_scale(2, 0x4000))
        self.assertEqual(round(near[2] - near[0]), 160)
        self.assertEqual((bg_osm.band_scale(2, 0x1000), bg_osm.band_scale(4, 0x8000)), (1.0, 1.0))

    def test_a_letter_is_wider_in_parcel_units_further_north(self):
        south, north = (bg_osm.label_box(1000, 1000, b'ABCD', None, True, 1.0, lat) for lat in (52, 64))
        self.assertEqual(round(south[2] - south[0]), 320)
        self.assertEqual(round(north[2] - north[0]), 449)

    def test_a_qy8_box_starts_where_the_offset_word_puts_the_text(self):
        # beside the icon: two letters east of the point; centred: half the text west of it
        beside = bg_osm.label_box(1000, 1000, b'ABCD', 0x34d9, True)
        self.assertEqual((round(beside[0]), round(beside[2] - beside[0])), (1158, 320))
        centred = bg_osm.label_box(1000, 1000, b'ABCD', bg_osm.centred_offset(4), True)
        self.assertEqual((round(centred[0]), round(centred[2])), (842, 1162))
        self.assertEqual(bg_osm.label_box(1000, 1000, b'ABCD', None, True)[:3:2], (840.0, 1160.0))


class TestBorders(unittest.TestCase):
    def test_each_stretch_once_under_the_highest_unit(self):
        land = box(0, 0, 2, 2)
        from shapely.geometry import Polygon
        west = Polygon([(0, 0), (1, 0), (1, 1), (1, 2), (0, 2), (0, 1)])      # neighbours share their points, as in OSM
        east = Polygon([(1, 0), (2, 0), (2, 2), (1, 2), (1, 1)])
        polys = {'4': [west, east], '6': [box(0, 0, 1, 1), box(0, 1, 1, 2), east]}
        got = bg_osm.border_lines(polys, land)
        self.assertAlmostEqual(sum(l.length for l in got['adm4']), 2.0, delta=0.01)    # the line between the regions
        self.assertAlmostEqual(sum(l.length for l in got['adm6']), 1.0, delta=0.01)    # the one county line inside a region
        self.assertNotIn('adm8', got)



def _die(i):
    os._exit(9)


class TestDrawAhead(unittest.TestCase):
    def test_a_process_that_dies_stops_the_step(self):
        from concurrent.futures.process import BrokenProcessPool
        with mock.patch.object(bg_osm, '_draw', _die):
            with self.assertRaises(BrokenProcessPool):
                list(bg_osm.drawn_ahead(None, [None] * 40, 2))
        self.assertIsNone(bg_osm._AHEAD)


class TestBuildStep(unittest.TestCase):
    """The background step reads the extract once for the same extract, request and tool."""

    def test_a_repeated_step_reads_the_extract_once(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        import build
        import clarion_profile
        P = clarion_profile.load('finland')
        P.build['background'] = 'green'
        with tempfile.TemporaryDirectory() as d:
            osm = os.path.join(d, 'x.osm.pbf')
            Path(osm).write_bytes(b'osm')
            plan = dict(build.area_steps(P, P.path, '/b.img', os.path.join(d, 'o.img'), d, 'jyvaskyla', osm))
            os.makedirs(os.path.join(d, 'MAPAL001'))
            for c in P.areas['jyvaskyla']['cells']:
                Path(d, c + '.sec4.DAT').write_bytes(b'tile')
            Path(d, 'LEV3456R.roads.DAT').write_bytes(b'lev')
            seen = []

            def run(*args, **_kw):
                seen.append(args[1])
                if args[1] == 'extract':
                    Path(args[3]).write_bytes(b'shapes')
            with mock.patch.object(build, 'run', run):
                plan['background']()
                plan['background']()
                self.assertEqual(seen, ['extract', 'apply', 'apply'])
                # another request of the extract reads it again
                P.build['background_admin'] = '4,6'
                plan['background']()
                self.assertEqual(seen[3:], ['extract', 'apply'])
                # and so does another extract
                Path(osm).write_bytes(b'osm of another day')
                plan['background']()
                self.assertEqual(seen[5:], ['extract', 'apply'])
                # a shapes file with no stamp beside it (an interrupted extract) is not trusted
                os.remove(os.path.join(d, 'bg.pickle.stamp'))
                plan['background']()
                self.assertEqual(seen[7:], ['extract', 'apply'])


class TestLevel5Record(unittest.TestCase):
    """A level-5 record carries its roads (w7/w8) ahead of the background layers (w9/w10)."""

    def test_roads_block_is_kept_ahead_of_the_layers(self):
        import clarion_bg
        hdr = [0] * 22
        hdr[2] = 0xfa
        for i in (11, 13, 15, 17):
            hdr[i] = 0xffff
        roads = bytes(range(8))
        rec: clarion_bg.Record = {'hdr': hdr, 'nlayers': 2, 'gi': 9,
               'layers': {1: {'raw': b'\x00\x00\x00\x00\x11\x22\x33\x44'}},
               'sections': {'roads': roads}}
        b = clarion_bg.build_record(rec)
        w = struct.unpack_from('>22H', b)
        self.assertEqual((w[7], w[8]), (11, 2))
        self.assertEqual((w[9], w[10]), (13, 4))
        self.assertEqual(b[44:52], roads)
        back = clarion_bg.parse_record(b)
        self.assertEqual(back['sections']['roads'], roads)
        self.assertEqual(clarion_bg.build_record(back), b)

    def test_lev_parcels_reads_level_5_one_record_a_parcel(self):
        lev = {'sections': [{'id': 1, 'levels': [{'level': 5, 'dirs': [
            {'y': 32, 'x': 65416, 'cols': 2, 'pairs': 2,
             'rows': [[{'plain': bytes(4) + b'\x00\xfa' + bytes(38)}, {'plain': bytes(4) + b'\x00\xfa' + bytes(38)}]]}]}]}]}
        import clarion_format
        got = [(lv, geo[0]) for lv, geo, _, _ in bg_osm.lev_parcels(lev, clarion_format.get('x08-02'))]
        self.assertEqual([g[0] for g in got], [5, 5])
        self.assertEqual(got[1][1] - got[0][1], 8.0)




class TestLevel5Record(unittest.TestCase):
    """A level-5 record carries its roads (w7/w8) ahead of the background layers (w9/w10)."""

    def test_roads_block_is_kept_ahead_of_the_layers(self):
        import clarion_bg
        hdr = [0] * 22
        hdr[2] = 0xfa
        for i in (11, 13, 15, 17):
            hdr[i] = 0xffff
        roads = bytes(range(8))
        rec: clarion_bg.Record = {'hdr': hdr, 'nlayers': 2, 'gi': 9,
               'layers': {1: {'raw': b'\x00\x00\x00\x00\x11\x22\x33\x44'}},
               'sections': {'roads': roads}}
        b = clarion_bg.build_record(rec)
        w = struct.unpack_from('>22H', b)
        self.assertEqual((w[7], w[8]), (11, 2))
        self.assertEqual((w[9], w[10]), (13, 4))
        self.assertEqual(b[44:52], roads)
        back = clarion_bg.parse_record(b)
        self.assertEqual(back['sections']['roads'], roads)
        self.assertEqual(clarion_bg.build_record(back), b)

    def test_lev_parcels_reads_level_5_one_record_a_parcel(self):
        lev = {'sections': [{'id': 1, 'levels': [{'level': 5, 'dirs': [
            {'y': 32, 'x': 65416, 'cols': 2, 'pairs': 2,
             'rows': [[{'plain': bytes(4) + b'\x00\xfa' + bytes(38)}, {'plain': bytes(4) + b'\x00\xfa' + bytes(38)}]]}]}]}]}
        import clarion_format
        got = [(lv, geo[0]) for lv, geo, _, _ in bg_osm.lev_parcels(lev, clarion_format.get('x08-02'))]
        self.assertEqual([g[0] for g in got], [5, 5])
        self.assertEqual(got[1][1] - got[0][1], 8.0)


class TestOldNames(unittest.TestCase):
    def test_tombstone_keeps_every_offset(self):
        sec = bg_osm.add_names(None, [(0xa068, 0x4800, 100, 100, b'ZAKOPANE'), (0xa088, 0x4000 | 0x100, 900, 900, b'JEZIORO X')])
        sec = bg_osm.add_names(sec, [(bg_osm.ROAD_LABEL, 0x2000, 0, 0, b'2=A4')])
        new, n = bg_osm.tombstone_labels(sec, lambda x, y: x < 500)
        self.assertEqual((len(new), n), (len(sec), 1))
        ents = bg_osm.read_names(new)[0]
        self.assertEqual([e[0] for e in ents], [bg_osm.ROAD_LABEL, 0xa088, bg_osm.ROAD_LABEL])
        self.assertEqual(ents[2][5], b'2=A4')
        self.assertEqual(ents[0][5].strip(b'\0'), b'')


@unittest.skipUnless(HAVE, 'needs shapely')
class TestCoarseShapes(unittest.TestCase):
    """What apply loads for the coarse file, and the shapes it builds before the workers fork."""

    def items(self):
        wood = [('forest', box(17 + i * 0.001, 51, 17 + i * 0.001 + 0.0009, 51.01)) for i in range(1200)]
        big = ('lake', box(17.2, 51.2, 17.4, 51.4), 'Jezioro')
        bow = ('lake', Polygon([(17.5, 51.5), (17.7, 51.7), (17.7, 51.5), (17.5, 51.7)]))     # crosses itself
        river = ('river', LineString([(17, 51.1), (18, 51.1005), (19.5, 51.1)]), 'Odra')
        stream = ('stream', LineString([(17, 51.3), (17.5, 51.3)]), 'Struga')
        village = ('village', Point(17.3, 51.6), 'Wola')
        return wood + [big, bow, river, stream, village]

    def path(self):
        with tempfile.NamedTemporaryFile(suffix='.pickle', delete=False) as f:
            pickle.dump(dict(inside=box(16, 50, 20, 52).wkb,
                             items=[(it[0], it[1].wkb) + tuple(it[2:]) for it in self.items()]), f)
        self.addCleanup(os.unlink, f.name)
        return f.name

    def test_what_no_coarse_level_draws_or_names_is_not_loaded(self):
        a = bg_osm.Areas(self.path(), bg_osm.THEMES, {3, 4, 5})
        self.assertEqual(sorted(a.base), ['forest', 'lake', 'river'])
        self.assertEqual(sorted(a.named), ['lake', 'river'])
        a = bg_osm.Areas(self.path())
        self.assertEqual(sorted(a.base), ['forest', 'lake', 'river', 'stream'])
        self.assertEqual(sorted(a.named), ['lake', 'river', 'stream', 'village'])

    def test_a_coarse_tree_is_each_shape_simplified_on_its_own(self):
        a = bg_osm.Areas(self.path())
        unit = bg_osm.PARCEL[3][0] / bg_osm.UNITS
        floor = bg_osm.MIN_AREA[3] * unit * (bg_osm.PARCEL[3][1] / bg_osm.UNITS) / bg_osm.SPECK[3]
        want = [bg_osm.valid(g.simplify(unit * 0.4)) for g in a.base['forest'][0] if g.area >= floor]
        self.assertGreater(len(want), 1000)                     # enough to go to the threads
        self.assertEqual([g.wkb for g in a.tree('forest', 3)[0]], [g.wkb for g in want])
        self.assertTrue(all(g.is_valid for g in a.tree('lake', 3)[0]))

    def test_shapes_built_ahead_are_those_built_when_asked(self):
        lazy, ahead = bg_osm.Areas(self.path()), bg_osm.Areas(self.path())
        ahead.coarse_only = True
        ahead.coarsen({3, 4, 5, 6})
        ahead.forget_names()
        self.assertEqual((ahead.base, ahead.named, ahead.river_km), ({}, {}, []))
        for level in (3, 4, 5, 6):
            for s in bg_osm.SPECS:
                for kind in s[4]:
                    if level in s[5] and level in bg_osm.LINE_LEVELS.get(kind, s[5]):
                        self.assertEqual([g.wkb for g in ahead.tree(kind, level)[0]],
                                         [g.wkb for g in lazy.tree(kind, level)[0]], (kind, level))


class TestLevel6(unittest.TestCase):
    def test_level_6_box_is_a_parcel_size(self):
        self.assertEqual(bg_osm.PARCEL[6], (88, 176 / 3))
        self.assertIn(6, bg_osm.MIN_AREA)

    def test_level_6_only_when_asked(self):
        import clarion_format
        lev = coarse(clarion_format.get('x08-03'))
        self.assertNotIn(6, [p[0] for p in bg_osm.lev_parcels(lev, clarion_format.get('x08-03'))])
        self.assertIn(6, [p[0] for p in bg_osm.lev_parcels(lev, clarion_format.get('x08-03'), True)])


def bg(word):
    return {'plain': bytes(4) + struct.pack('>H', word) + bytes(38)}


def coarse(fmt, words=None):
    """A coarse file as lev_file.read gives it, its south-west corner at mesh x 904 (20 W), y 96
    (64 N), each level's directory x stored as the format stores it."""
    import lev_file
    words = words or {level: fmt.coarse_bg[level][-1] for level in (3, 4, 5, 6)}
    x = lambda level: (904 - fmt.coarse_x_base[level]) & 0xffff
    road = bg(0xfa)
    return {'sections': [{'id': 1, 'levels': [
        {'level': 6, 'dirs': [{'y': 32, 'x': x(6), 'cols': 1, 'pairs': 1, 'box': (120, 32, x(6), (x(6) + 88) & 0xffff),
                               'rows': [[lev_file.rawrec(bg(words[6])['plain'])]]}]},
        {'level': 5, 'dirs': [{'y': 96, 'x': x(5), 'cols': 2, 'pairs': 2, 'rows': [[bg(words[5]), bg(0xfa)]]}]},
        {'level': 4, 'dirs': [{'y': 96, 'x': x(4), 'cols': 2, 'pairs': 4, 'rows': [[road, bg(words[4]), None, bg(words[4])]]}]},
        {'level': 3, 'dirs': [{'y': 96, 'x': x(3), 'cols': 2, 'pairs': 4, 'rows': [[road, bg(words[3]), road, None]]}]}]}]}


class TestCoarseLevels(unittest.TestCase):
    """The 2017 QY8 coarse file: level 3 has 0x19 records and its directories' own x, level 4
    0x3e8 and x less 1024, level 5 0xfa or 0xfa0 and x less 1024, level 6 one raw 0xfa0 record."""

    def read(self, name, words=None, level6=True):
        import clarion_format
        fmt = clarion_format.get(name)
        return [(level, geo[0], geo[1]) for level, geo, _, _ in bg_osm.lev_parcels(coarse(fmt, words), fmt, level6)]

    def test_qy8_reads_every_level_at_its_place(self):
        self.assertEqual(self.read('x08-03'), [(6, -20.0, 32 / 1.5), (5, -20.0, 64.0), (5, -12.0, 64.0),
                                               (4, -20.0, 64.0), (4, -18.0, 64.0), (3, -20.0, 64.0)])

    def test_qy7_reads_every_level_at_its_place(self):
        self.assertEqual(self.read('x08-02'), [(6, -20.0, 32 / 1.5), (5, -20.0, 64.0), (5, -12.0, 64.0),
                                               (4, -20.0, 64.0), (4, -18.0, 64.0), (3, -20.0, 64.0)])

    def test_a_road_record_in_the_background_slot_is_not_read(self):
        # every QY8 road record has 0xfa: on level 4 the background slot holds 0x3e8 only
        got = self.read('x08-03', {3: 0x19, 4: 0xfa, 5: 0xfa, 6: 0xfa0})
        self.assertEqual(sorted({level for level, _, _ in got}), [3, 5, 6])

    def test_level_6_is_stored_raw(self):
        import clarion_format
        import lev_file
        fmt = clarion_format.get('x08-03')
        lev = coarse(fmt)
        level, geo, plain, store = next(iter(bg_osm.lev_parcels(lev, fmt, True)))
        self.assertEqual((level, geo[2:], len(plain)), (6, bg_osm.PARCEL[6], 44))
        store(plain + b'\x01')
        self.assertEqual(lev_file.raw_of(lev['sections'][0]['levels'][0]['dirs'][0]['rows'][0][0]), (plain + b'\x01\0', b''))

    def test_a_level_asked_for_that_gives_no_record_stops(self):
        class A:
            levels, level6 = None, True
        bg_osm.check_levels(A, {3: 9, 4: 2, 5: 1, 6: 1}, True)
        bg_osm.check_levels(A, {3: 9, 4: 2, 5: 1}, False)
        with self.assertRaises(SystemExit) as e:
            bg_osm.check_levels(A, {3: 9, 5: 1}, True)
        self.assertIn('level 4, 6', str(e.exception))
        A.levels = {3, 5}
        bg_osm.check_levels(A, {3: 9, 5: 1}, False)

    def test_a_coarse_file_with_an_unread_level_is_not_written(self):
        import clarion_format
        import lev_file
        fmt = clarion_format.get('x08-03')
        lev = coarse(fmt, {3: 0x19, 4: 0xfa, 5: 0xfa, 6: 0xfa0})
        areas = types.SimpleNamespace(levels=None, level6=True)
        with mock.patch.object(lev_file, 'read', lambda d: lev), mock.patch.object(bg_osm, 'redraw', lambda *a: None):
            with self.assertRaises(SystemExit) as e:
                bg_osm.apply_file(areas, b'', fmt, True)
        self.assertIn('level 4', str(e.exception))

    def test_qy8_levels_4_and_5_draw_no_airport_and_no_region_line(self):
        levels = {s[4][0]: s[5] for s in bg_osm.format_specs(bg_osm.SPECS, 'x08-03')}
        self.assertEqual((levels['airport'], levels['adm4']), ((1, 2, 3), (1, 2, 3, 4)))
        levels = {s[4][0]: s[5] for s in bg_osm.format_specs(bg_osm.SPECS, 'x08-02')}
        self.assertEqual((levels['airport'], levels['adm4']), ((1, 2, 3, 4), (1, 2, 3, 4, 5)))


class TestSharedBorders(unittest.TestCase):
    def test_no_line_where_the_units_end_inside_the_area(self):
        from shapely.geometry import box
        # the area reaches out to sea (territorial waters), the regions end at the shore
        from shapely.geometry import Polygon
        west = Polygon([(0, 0), (1, 0), (1, 1), (1, 2), (0, 2), (0, 1)])
        east = Polygon([(1, 0), (2, 0), (2, 2), (1, 2), (1, 1)])
        got = bg_osm.border_lines({'4': [west, east]}, box(-1, -1, 3, 3), shared=True)
        self.assertGreater(sum(l.length for l in bg_osm.border_lines({'4': [west, east]}, box(-1, -1, 3, 3))['adm4']), 2.5, 'without --border: the shore too')
        self.assertAlmostEqual(sum(l.length for l in got['adm4']), 2.0, delta=0.01)

    def test_a_unit_alone_in_its_parent_keeps_its_outline(self):
        from shapely.geometry import Polygon, box
        region = Polygon([(0, 0), (4, 0), (4, 4), (0, 4)])
        town = box(1, 1, 2, 2)                   # no other level-8 unit beside it
        got = bg_osm.border_lines({'4': [region], '8': [town]}, box(-1, -1, 5, 5), shared=True)
        self.assertAlmostEqual(sum(l.length for l in got['adm8']), 4.0, delta=0.01)
        self.assertNotIn('adm4', got, 'the region\'s outer edge is the outline: no region line')


class TestCountryBorder(unittest.TestCase):
    def test_country_border_follows_osm_on_land_only(self):
        from shapely.geometry import LineString, box
        lon0, lat0, w, h = 17.0, 50.0, 1 / 32, 1 / 48
        card = bg_encode_line(0xc107, [(0, 1000), (2047, 1010)])
        layer = bg_osm.Sub(kind=bg_osm.LINE, shapes=card)
        osm = LineString([(lon0 - 1, lat0 + 1010 / 2048 * h), (lon0 + 1, lat0 + 1030 / 2048 * h)])
        got = bg_osm.country_border(layer, osm, box(lon0, lat0, lon0 + w, lat0 + h), lon0, lat0, w, h)
        self.assertIsNotNone(got)
        ys = [y for sh in got[0]['shapes'] for _x, y in sh['pts']]
        self.assertTrue(all(abs(y - 1020) < 15 for y in ys), ys)
        far = LineString([(lon0 - 1, lat0 + 5 * h), (lon0 + 1, lat0 + 5 * h)])
        self.assertIsNone(bg_osm.country_border(layer, far, box(lon0, lat0, lon0 + w, lat0 + h), lon0, lat0, w, h))

    def test_country_border_keeps_far_card_lines_as_they_are(self):
        from shapely.geometry import LineString, box
        lon0, lat0, w, h = 17.0, 50.0, 1 / 32, 1 / 48
        near = bg_encode_line(0xc107, [(0, 1000), (2047, 1010)])[0]
        short = bg_encode_line(0xc107, [(100, 100), (101, 100)])[0]     # one unit: line_shapes would drop it
        layer = bg_osm.Sub(kind=bg_osm.LINE, shapes=[near, short])
        osm = LineString([(lon0 - 1, lat0 + 1010 / 2048 * h), (lon0 + 1, lat0 + 1030 / 2048 * h)])
        got = bg_osm.country_border(layer, osm, box(lon0, lat0, lon0 + w, lat0 + h), lon0, lat0, w, h)
        self.assertIn(short, got[0]['shapes'])

    def test_no_country_border_on_a_level_without_a_tolerance(self):
        from shapely.geometry import LineString, box
        lon0, lat0, w, h = -20.0, 21.0, 88.0, 176 / 3
        layer = bg_osm.Sub(kind=bg_osm.LINE, shapes=bg_encode_line(0x8007, [(0, 1000), (2047, 1010)]))
        osm = LineString([(lon0, lat0 + 1010 / 2048 * h), (lon0 + w, lat0 + 1030 / 2048 * h)])
        self.assertIsNone(bg_osm.country_border(layer, osm, box(lon0, lat0, lon0 + w, lat0 + h), lon0, lat0, w, h))


class TestCountryBorderRedraw(unittest.TestCase):
    """redraw with background_border on and off: the card's border near OSM's outline."""
    EDGE = LAT + 1020 / 2048 * H               # the area's southern edge runs through the parcel

    def setUp(self):
        import bg_encode
        # layer 11 as lines (the builder's coast argument): the card's country border
        self.plain, _ = bg_encode.build_parcel_record(1, 76, 941, 3, 4, [], bg_encode_line(
            0xc107, bg_encode.densify([(0, 1000), (2047, 1010)])), [])

    def areas(self, border):
        a = areas_of(self, [], inside=box(16, self.EDGE, 18, 52), themes=('borders',))
        a.border = border
        return a

    def card_ys(self, plain):
        layer = parsed(plain)['layers'][11]
        return [y for g in bg_osm.subs_of(layer) for sh in g['shapes'] if sh['type'] & 0xff == bg_osm.COUNTRY for _x, y in sh['pts']]

    def test_on_the_border_follows_osm(self):
        st = bg_osm.new_stats()
        new = bg_osm.redraw(self.areas(True), self.plain, 1, LON, LAT, W, H, st)
        self.assertEqual(st['border'], 1)
        ys = self.card_ys(some(new))
        self.assertTrue(ys and all(abs(y - 1020) <= 2 for y in ys), ys)

    def test_off_the_record_keeps_the_cards_border(self):
        st = bg_osm.new_stats()
        new = bg_osm.redraw(self.areas(False), self.plain, 1, LON, LAT, W, H, st)
        self.assertEqual(st['border'], 0)
        self.assertEqual(self.card_ys(new or self.plain), self.card_ys(self.plain))

    def test_a_record_that_stays_too_large_is_kept_and_the_loop_ends(self):
        """OSM's outline zigzags: the border drawn is more than the card's line, and nothing
        else in the record can be thinned."""
        from shapely.geometry import Polygon
        u = H / 2048
        edge = [(LON + i / 64 * W, self.EDGE + (8 * u if i % 2 else 0)) for i in range(65)]
        a = areas_of(self, [], inside=Polygon([(16, 52), *edge, (LON + W, 52)]), themes=('borders',))
        a.border = True
        st = bg_osm.new_stats()
        self.assertGreater(len(some(bg_osm.redraw(a, self.plain, 1, LON, LAT, W, H, bg_osm.new_stats()))), len(self.plain))
        with mock.patch.object(bg_osm, 'MAX_PLAIN', 10):
            self.assertIsNone(bg_osm.redraw(a, self.plain, 1, LON, LAT, W, H, st))
        self.assertEqual(st['kept_big'], 1)

    def test_the_border_counts_once_a_record_however_often_it_is_thinned(self):
        woods = [('forest', geo(100 * i, 1200 + 40 * j, 100 * i + 60, 1230 + 40 * j)) for i in range(20) for j in range(15)]
        a = areas_of(self, woods, inside=box(16, self.EDGE, 18, 52), themes=('green', 'borders'))
        a.border = True
        full = some(bg_osm.redraw(a, self.plain, 1, LON, LAT, W, H, bg_osm.new_stats()))
        st = bg_osm.new_stats()
        with mock.patch.object(bg_osm, 'MAX_PLAIN', len(full) - 1):
            some(bg_osm.redraw(a, self.plain, 1, LON, LAT, W, H, st))
        self.assertGreater(st['thinned'], 0)
        self.assertEqual(st['border'], 1)

    def test_tolerance_is_metres_the_same_both_ways(self):
        from shapely.geometry import Point
        g = bg_osm.buffer_m(Point(17.0, 52.0), 1000, 52.0)
        x0, y0, x1, y1 = g.bounds
        import math
        self.assertAlmostEqual((y1 - y0) / 2 * bg_osm.M_PER_DEG, 1000, delta=5)
        self.assertAlmostEqual((x1 - x0) / 2 * bg_osm.M_PER_DEG * math.cos(math.radians(52.0)), 1000, delta=5)


def bg_encode_line(typ, pts):
    return [bg_osm.Shape(type=typ, ref=0xffff, pts=pts)]


class TestCovered(unittest.TestCase):
    def areas(self):
        return types.SimpleNamespace(checked={}, unions={})

    def ring(self, x, n=16):
        import numpy as np
        import shapely
        t = np.linspace(0, 2 * np.pi, n, endpoint=False)
        return shapely.polygons(np.column_stack((x + np.cos(t), np.sin(t))))

    def test_it_is_the_union_of_the_valid_forms(self):
        from shapely.geometry import Polygon
        from shapely.ops import unary_union
        bowtie, other = Polygon([(0, 0), (2, 2), (2, 0), (0, 2)]), self.ring(3)
        want = unary_union([bg_osm.valid(bowtie), other])
        self.assertEqual(bg_osm.covered(self.areas(), [bowtie, other]).wkb, want.wkb)

    def test_a_large_union_is_made_once(self):
        a, big = self.areas(), self.ring(0, bg_osm.UNION_FROM)
        self.assertIs(bg_osm.covered(a, [big]), bg_osm.covered(a, [big]))
        self.assertEqual(len(a.unions), 1)

    def test_a_small_union_is_not_kept(self):
        a = self.areas()
        bg_osm.covered(a, [self.ring(0)])
        self.assertEqual(a.unions, {})

    def test_the_longest_unused_goes_when_the_points_are_too_many(self):
        a, n = self.areas(), bg_osm.UNION_KEEP * 2 // 5      # two fit, three do not
        first, second, third = (self.ring(x, n) for x in (0, 5, 10))
        for g in (first, second, first, third):
            bg_osm.covered(a, [g])
        self.assertEqual([k for k in a.unions], [(id(first),), (id(third),)])


if __name__ == '__main__':
    unittest.main()


class TestPlaceSize(unittest.TestCase):
    def test_population_as_osm_writes_it(self):
        self.assertEqual(bg_osm.place_size({'population': '139 875'}), {'population': 139875})
        self.assertEqual(bg_osm.place_size({'population': '12,000', 'capital': 'yes'}), {'population': 12000, 'capital': True})
        self.assertEqual(bg_osm.place_size({'population': 'about 500', 'capital': '6'}), {})

    def test_a_regions_seat_is_on_level_4_whatever_its_size(self):
        # stock names VADSØ (capital=4, 4,847 people) at 10 km and leaves Alta (16,382) out
        seat = bg_osm.place_size({'name': 'Vadsø', 'population': '4847', 'capital': '4'})
        self.assertEqual(seat, {'population': 4847, 'seat': True})
        listed = bg_osm.place_size({'name': 'Selfoss', 'population': '11000'}, ('Selfoss', 'Akranes'))
        self.assertEqual(listed, {'population': 11000, 'seat': True})
        alta = bg_osm.place_size({'name': 'Alta', 'population': '16382'}, ('Selfoss',))
        self.assertEqual([bg_osm.owed(4, 'town', size) for size in (seat, listed, alta)], [True, True, False])
        self.assertEqual([bg_osm.owed(5, 'town', size) for size in (seat, listed)], [False, False])

    def test_extract_keeps_the_size_of_a_place(self):
        try:
            import osmium
        except ImportError:
            self.skipTest('needs pyosmium')
        node, way, rel = osmium.osm.mutable.Node, osmium.osm.mutable.Way, osmium.osm.mutable.Relation
        with tempfile.TemporaryDirectory() as d:
            src, dest = os.path.join(d, 'a.osm.pbf'), os.path.join(d, 'a.pickle')
            with osmium.SimpleWriter(src) as w:
                for i, (x, y) in enumerate(((16, 50), (16, 52), (18, 52), (18, 50)), 1):
                    w.add_node(node(id=i, location=(x, y)))
                w.add_node(node(id=5, location=(17.0, 51.0), tags={'place': 'city', 'name': 'Wrocław', 'population': '672 929'}))
                w.add_node(node(id=6, location=(17.2, 51.2), tags={'place': 'town', 'name': 'Oleśnica'}))
                w.add_way(way(id=1, nodes=[1, 2, 3, 4, 1]))
                w.add_relation(rel(id=1, members=[('w', 1, 'outer')], tags={'type': 'boundary', 'boundary': 'administrative'}))
            with mock.patch('builtins.print'):
                bg_osm.extract([src, dest, '--relation', '1'])
            with open(dest, 'rb') as f:
                items = pickle.load(f)['items']
            places = {it[2]: it[3:] for it in items if it[0] in ('city', 'town')}
            self.assertEqual(places, {'Wrocław': ({'population': 672929},), 'Oleśnica': ()})
