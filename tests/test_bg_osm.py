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
        self.assertEqual(bg_osm.new_labels(a, 2, rect, rect, 17.0, 51.0, w, h, set()), ([], []))
        self.assertEqual(len(bg_osm.new_labels(a, 1, rect, rect, 17.0, 51.0, w, h, set())[0]), 1)

    def icon_record(self, names):
        import bg_encode
        pt = lambda t, x, y: dict(type=t, ref=0xffff, pts=[(x, y)])
        plain, _ = bg_encode.build_parcel_record(1, 76, 941, 3, 4, [], [], names, extra_layers={
            25: [pt(0xc00c, 100, 100), pt(0xc023, 500, 500), pt(0xc050, 300, 300)]})
        import clarion_bg
        rec = clarion_bg.parse_record(plain)
        rec['layers'][25]['kind'] = 0                              # the card's point groups
        return clarion_bg.build_record(rec)

    def icons(self, plain):
        import clarion_bg
        return [(s['type'], s['pts'][0]) for s in clarion_bg.parse_record(plain)['layers'][25]['shapes']]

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
        ents, _, _ = bg_osm.read_names(clarion_bg.parse_record(new)['sections']['names'])
        self.assertEqual({e[5].rstrip(b'\0'): (e[0], e[4]) for e in ents},
                         {b'ZERNIKI': (0xc068, 0x0c00), b'MUZEUM WSI': (0xc0d1, 0x2c00), b'OSIEDLE': (0xc169, 0x2c00)})

    def test_icons_stay_where_the_card_kept_its_names(self):
        from shapely.geometry import Point
        a = self.areas([('village', Point(LON + 0.5 * W, LAT + 0.25 * H), 'Żerniki')])
        new = bg_osm.redraw(a, self.icon_record([(0xc068, 0x4800, 100, 100, 'STARE')]), 1, LON, LAT, W, H, bg_osm.new_stats())
        self.assertEqual([t for t, _ in self.icons(new)], [0xc00c, 0xc00c, 0xc023, 0xc050])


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
        self.assertEqual(bg_osm.read_names(sec), ([], 24, 24))
        new = bg_osm.add_names(sec, [(0xc068, 0x4800, 5, 6, b'WIES', 0x0c00)])
        ents, p, at = bg_osm.read_names(new)
        self.assertEqual((struct.unpack_from('>HH', new, 0), [e[5] for e in ents], new[at:]), ((6, 1), [b'WIES'], sub))

@unittest.skipUnless(HAVE, 'needs shapely')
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


if __name__ == '__main__':
    unittest.main()
