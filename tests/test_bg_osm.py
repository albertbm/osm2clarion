# SPDX-License-Identifier: GPL-3.0-or-later
"""bg_osm: classes of a background record redrawn from OSM inside a boundary."""
import os
import pickle
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import bg_osm

try:
    from shapely.geometry import box, LineString
    HAVE = True
except ImportError:
    HAVE = False

W, H = bg_osm.PARCEL[1]
LON, LAT = 17.0, 51.0


def sq(x0, y0, x1, y1, typ):
    import bg_encode
    return dict(type=typ, ref=0xffff, pts=bg_encode.densify([(x0, y0), (x0, y1), (x1, y1), (x1, y0), (x0, y0)]))


def geo(x0, y0, x1, y1):
    return box(LON + x0 / 2048 * W, LAT + y0 / 2048 * H, LON + x1 / 2048 * W, LAT + y1 / 2048 * H)


class TestClassify(unittest.TestCase):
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
        rec = clarion_bg.parse_record(plain)
        return {li: [(g['kind'], [s['type'] for s in g['shapes']]) for g in [L] + L.get('more', [])]
                for li, L in rec['layers'].items()}

    def test_inside_swaps_the_class_and_keeps_the_rest(self):
        plain = self.record({3: [sq(5, 5, 300, 300, 0xc11a), sq(900, 900, 1200, 1200, 0xc11c)],
                             4: [sq(10, 10, 90, 90, 0xc12a)]})
        a = self.areas([('forest', geo(1000, 100, 1800, 700)), ('lake', geo(100, 1500, 400, 1900))])
        st = bg_osm.new_stats()
        new = bg_osm.redraw(a, plain, 1, LON, LAT, W, H, st)
        got = self.layers(new)
        self.assertEqual(got[3], [(0x80, [0xc11c, 0xc11a])])      # the card's other class, then OSM's wood
        self.assertEqual(got[4], [(0x80, [0xc12a])])               # the runway is not ours to touch
        self.assertEqual(got[7], [(0x80, [0xc115])])
        self.assertEqual((st['redrawn'], st['mixed'], st['shapes_in'], st['shapes_out']), (1, 0, 1, 2))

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
        shapes = clarion_bg.parse_record(got)['layers'][3]['shapes']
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
        rec['layers'][3]['shapes'].append(sq(50, 50, 90, 90, 0xc11a))
        again, fix2 = bg_osm.parse_whole(bg_osm.build_whole(rec, fix))
        self.assertEqual(again['sections']['names'], names)
        self.assertEqual(len(again['layers'][3]['shapes']), 2)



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
        ents, end, sub = bg_osm.read_names(self.section())
        self.assertEqual([e[5] for e in ents], [b'BAJKAL', b'WROCLAW\0', b'1=ULICA AB'])
        self.assertEqual(ents[1][4], 0x0c00)
        self.assertEqual(sub, 24 + len(self.LAKE + self.CITY + self.ROAD))
        self.assertIsNone(bg_osm.read_names(b'\0' * 30))

    def test_added_names_leave_the_road_labels_where_they_were(self):
        for sub in (True, False):
            old = self.section(sub)
            new = bg_osm.add_names(old, [(0xc188, 0x2800, 100, 200, b'MORSKIE OKO'), (0xc0ce, 0x4800, 9, 9, b'PARK')])
            at = old.index(b'1=ULICA AB')
            self.assertEqual(new[:2] + new[4:8], old[:2] + old[4:8])
            self.assertEqual(new[24:at + 10], old[24:at + 10])          # every old entry, byte for byte, same offset
            ents, end, s2 = bg_osm.read_names(new)
            self.assertEqual([e[5] for e in ents][3:], [b'MORSKIE OKO\0', b'PARK'])
            self.assertEqual(ents[4][4], bg_osm.LABEL_OFFSET)
            if sub:
                self.assertEqual(new[s2:], old[bg_osm.read_names(old)[2]:])   # the sub-table moved, unchanged
            self.assertEqual(len(new) % 4, 0)

    def test_new_section(self):
        new = bg_osm.add_names(None, [(0xc188, 0x2800, 1, 2, b'STAW')])
        ents, end, sub = bg_osm.read_names(new)
        self.assertEqual((len(ents), sub, ents[0][:4]), (1, None, (0xc188, 0x2800, 1, 2)))

    def test_fold(self):
        self.assertEqual(bg_osm.fold('Jezioro Śniardwy'), b'JEZIORO SNIARDWY')
        self.assertEqual(bg_osm.fold('Łódź'), b'LODZ')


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
        ents, _, _ = bg_osm.read_names(clarion_bg.parse_record(new)['sections']['names'])
        got = {e[5].rstrip(b'\0'): (e[0], e[1]) for e in ents}
        self.assertEqual(got, {b'BAJKAL': (0xc188, 0x2800), b'STAW GORNY': (0xc188, 0x2800),
                               b'WIDAWA': (0xc182, 0x2800), b'ZERNIKI': (0xc068, 0x4800)})
        self.assertEqual(st['names_added'], 3)
        self.assertIsNone(bg_osm.redraw(a, new, 1, LON, LAT, W, H, bg_osm.new_stats()))   # a second pass adds nothing

    def test_a_waterway_is_as_long_as_its_joined_ways(self):
        from shapely.geometry import Point
        a, b = LineString([(17, 51), (17.5, 51)]), LineString([(17.5, 51), (18, 51)])
        far = LineString([(20, 51), (20.1, 51)])
        got = bg_osm.whole_lengths([(a, 'Odra'), (b, 'Odra'), (far, 'Odra'), (Point(17, 51), 'Odra')])
        self.assertAlmostEqual(got[0][2], 70.0, delta=1)
        self.assertEqual(got[0][2], got[1][2])
        self.assertAlmostEqual(got[2][2], 7.0, delta=0.2)
        self.assertIsNone(got[3][2])

    def test_a_short_stream_is_not_named_on_a_coarse_level(self):
        w, h = bg_osm.PARCEL[2]
        line = LineString([(17.0 + 0.1 * w, 51.0 + 0.1 * h), (17.0 + 0.9 * w, 51.0 + 0.9 * h)])
        a = self.areas([('stream', line, 'Młynówka')])
        rect = box(17.0, 51.0, 17.0 + w, 51.0 + h)
        self.assertEqual(bg_osm.new_labels(a, 2, rect, rect, 17.0, 51.0, w, h, set()), [])
        self.assertEqual(len(bg_osm.new_labels(a, 1, rect, rect, 17.0, 51.0, w, h, set())), 1)


if __name__ == '__main__':
    unittest.main()
