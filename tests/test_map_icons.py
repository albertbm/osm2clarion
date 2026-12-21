# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bg_encode
import clarion_bg as cb
import clarion_format
import map_icons as mi

CHAINS = [{'brand': 'Max', 'code': 0x3c0, 'amenity': 'fast_food'}, {'brand': "McDonald's", 'code': 0x3c1},
          {'brand': 'InPost', 'code': 0xdaf}]


class TestClassify(unittest.TestCase):
    def test_chain_by_brand_operator_or_name(self):
        self.assertEqual(mi.classify({'amenity': 'fast_food', 'brand': 'Max'}, CHAINS), (0x3c0, 0))
        self.assertEqual(mi.classify({'amenity': 'fast_food', 'name': "McDonald's Rondo"}, CHAINS), (0x3c1, 0))
        self.assertEqual(mi.classify({'amenity': 'parcel_locker', 'operator': 'InPost'}, CHAINS), (0xdaf, 0))

    def test_chain_tag_filter(self):
        self.assertEqual(mi.classify({'amenity': 'restaurant', 'name': 'Max'}, CHAINS), (mi.RESTAURANT, 2))
        self.assertIsNone(mi.classify({'shop': 'clothes', 'name': 'Max'}, CHAINS))

    def test_kinds(self):
        self.assertEqual(mi.classify({'amenity': 'hospital'}), (mi.HOSPITAL, 1))
        self.assertEqual(mi.classify({'highway': 'services'}), (mi.REST_AREA, 1))
        self.assertEqual(mi.classify({'tourism': 'hotel'}), (mi.HOTEL, 1))
        self.assertEqual(mi.classify({'tourism': 'hotel', 'brand': 'Ibis'}), (3550, 0))   # the card's own logo
        self.assertIsNone(mi.classify({'tourism': 'guest_house'}))
        self.assertIsNone(mi.classify({'amenity': 'cafe'}, plain=('hotel',)))
        self.assertEqual(mi.classify({'amenity': 'fast_food', 'brand': "McDonald's"}, CHAINS, plain=()), (0x3c1, 0))
        self.assertEqual(mi.classify({'amenity': 'cafe'}), (mi.RESTAURANT, 2))
        self.assertIsNone(mi.classify({'amenity': 'fuel', 'brand': 'Orlen'}))
        self.assertEqual(mi.classify({'amenity': 'fuel', 'brand': 'Orlen'}, plain=('fuel',)), (mi.FUEL, 1))

    def test_any_value_and_lists(self):
        chains = [{'brand': 'Lidl', 'code': 0x1a6, 'shop': '*'}, {'brand': 'Dino', 'code': 0x1be, 'shop': ['supermarket', 'convenience']}]
        self.assertEqual(mi.classify({'shop': 'supermarket', 'brand': 'Lidl'}, chains), (0x1a6, 0))
        self.assertIsNone(mi.classify({'amenity': 'parking', 'name': 'Lidl'}, chains))
        self.assertEqual(mi.classify({'shop': 'convenience', 'name': 'Dino'}, chains), (0x1be, 0))
        self.assertIsNone(mi.classify({'shop': 'bakery', 'name': 'Dino'}, chains))


def empty():
    old, bg_encode.FMT = bg_encode.FMT, clarion_format.X08_02
    try:
        return cb.parse_record(bg_encode.build_parcel_record(1, 96, 898, 7, 9, [], [], [])[0])
    finally:
        bg_encode.FMT = old


class TestPlace(unittest.TestCase):
    def test_level_two_takes_no_ordinary_restaurant_and_records_are_capped(self):
        icons = [dict(id='n1', code=0x3c1, rank=0, lat=50.5, lon=17.5),
                 dict(id='n2', code=mi.RESTAURANT, rank=2, lat=50.6, lon=17.6),
                 dict(id='n3', code=mi.HOSPITAL, rank=1, lat=52.0, lon=17.5)]
        rec = empty()
        self.assertEqual(mi.place(rec, icons, 17.0, 50.0, 1.0, 1.0, 2), 1)
        rec = empty()
        self.assertEqual(mi.place(rec, icons, 17.0, 50.0, 1.0, 1.0, 1), 2)
        cap = mi.PER_RECORD[1]          # as many as the fullest level-1 record of the factory card
        many = [dict(id='n%d' % i, code=mi.RESTAURANT, rank=2, lat=50.5, lon=17.5) for i in range(cap + 9)]
        rec = empty()
        self.assertEqual(mi.place(rec, many, 17.0, 50.0, 1.0, 1.0, 1), cap)
        back = cb.parse_record(cb.build_record(rec))
        self.assertEqual(sum(s['type'] == cb.ICON for s in back['layers'][25].get('shapes', [])), cap)

    def test_strip_keeps_cameras_and_outside_icons(self):
        rec = empty()
        cam1 = cb.camera_service_record(1, 9, 101)
        cb.add_point(rec, 0x0050, 100, 100, side=cam1)
        cb.add_point(rec, cb.ICON, 200, 200, side=cb.emblem_entry(0x391))     # inside: goes
        cam2 = cb.camera_service_record(2, 9, 102)
        cb.add_point(rec, 0x0050, 300, 300, side=cam2)
        cb.add_point(rec, cb.ICON, 1800, 1800, side=cb.emblem_entry(0x1cb))   # outside: stays
        gone = mi.strip_icons(rec, lambda lon, lat: lon < 17.5, 17.0, 50.0, 1.0, 1.0)
        self.assertEqual(gone, 1)
        back = cb.parse_record(cb.build_record(rec))
        sec = back['sections']['points']
        got = [(sh['type'], sec[2 * sh['idx']:2 * sh['idx'] + 20 if sh['type'] == 0x50 else 2 * sh['idx'] + 12])
               for sh in back['layers'][25].get('shapes', []) if 'idx' in sh]
        self.assertEqual(got, [(0x50, cam1), (0x50, cam2), (cb.ICON, cb.emblem_entry(0x1cb))])

    def test_strip_takes_only_the_kinds_drawn_from_osm(self):
        def codes(kinds):
            rec = empty()
            for i, code in enumerate((0x193, 0x391, 3501, 2000, 3272)):     # fuel range (a dealer emblem too), restaurant, hotel, hospital, rest area
                cb.add_point(rec, cb.ICON, 100 + 50 * i, 100, side=cb.emblem_entry(code))
            gone = mi.strip_icons(rec, lambda lon, lat: True, 17.0, 50.0, 1.0, 1.0, kinds)
            back = cb.parse_record(cb.build_record(rec))
            sec = back['sections']['points']
            import struct
            return gone, [struct.unpack_from('>H', sec, 2 * sh.get('idx', 0) + 8)[0] & 0x1fff for sh in back['layers'][25].get('shapes', [])]
        self.assertEqual(codes(None), (4, [0x193]))                          # the default kinds leave the fuel range alone
        self.assertEqual(codes(mi.replaced_kinds(('restaurant',))), (2, [0x193, 2000, 3272]))    # hotels always go
        self.assertEqual(codes(mi.replaced_kinds(mi.PLAIN + ('fuel',))), (5, []))

    def test_kind_of_a_code(self):
        self.assertEqual([mi.kind_of(c) for c in (mi.RESTAURANT, mi.HOTEL, mi.HOSPITAL, mi.REST_AREA, mi.FUEL, 0x2000 | 0x3c1, 0x193, 5000)],
                         ['restaurant', 'hotel', 'hospital', 'rest_area', 'fuel', 'restaurant', 'fuel', None])

    def test_the_boundary_is_saved_and_read_back(self):
        import shapely
        import tempfile
        from shapely import wkb
        region = shapely.Polygon([(0, 0), (2, 0), (0, 2)])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'boundary.wkb')
            with open(path, 'wb') as f:
                f.write(wkb.dumps(region))
            self.assertTrue(mi.load_boundary(path).equals(region))

    def test_dedupe_keeps_the_node(self):
        got = mi.dedupe([dict(id='w5', code=1, rank=0, lat=50.0, lon=17.0),
                         dict(id='n9', code=1, rank=0, lat=50.0001, lon=17.0),
                         dict(id='n10', code=2, rank=0, lat=50.0001, lon=17.0)])
        self.assertEqual(sorted(p['id'] for p in got), ['n10', 'n9'])


PROFILE = ('name = "demo"\ncountry = 246\nformat = "x08-02"\n[build]\nmode = "area"\n%s'
           '[source]\nosm = "x.osm.pbf"\n[areas.demo]\nrelations = [7]\ncells = ["B4CR03A", "B4CR03B"]\n'
           'bbox = [25.0, 61.0, 26.0, 62.0]\n[grid]\ncells = ["B4CR03A", "B4CR03B"]\n')


class TestStep(unittest.TestCase):
    """The area build's icons step: the finished tiles, from the cameras step's every time."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = Path(d.name)
        lon0, lat0, w, h = self.geo = cb.parcel_geo(1, 76, 941, 3, 4)
        self.icons = [dict(id='n1', code=mi.HOSPITAL, rank=1, lon=lon0 + 0.25 * w, lat=lat0 + 0.5 * h)]
        self.asked = []

    def plan(self, build_lines=''):
        import build
        import clarion_profile
        (self.d / 'profiles').mkdir(exist_ok=True)
        p = self.d / 'profiles' / 'demo.toml'
        p.write_text(PROFILE % build_lines)
        P = clarion_profile.load(str(p))
        work = self.d / 'w'
        (work / 'MAPAL001').mkdir(parents=True, exist_ok=True)
        (self.d / 'x.osm.pbf').write_bytes(b'')
        return dict(build.area_steps(P, P.path, '/b.img', str(self.d / 'o.img'), str(work), 'demo', str(self.d / 'x.osm.pbf')))

    def cameras(self):
        """What the cameras step leaves: a tile with a parcel for the icon (and a card icon of
        its kind there), one without."""
        from test_bg_osm import record, tile
        cam = self.d / 'w' / 'cam'
        cam.mkdir(parents=True, exist_ok=True)
        rec = cb.parse_record(record({}))
        cb.add_point(rec, cb.ICON, 900, 900, side=cb.emblem_entry(2001))      # the card's own hospital
        (cam / 'B4CR03A.DAT').write_bytes(tile({(3, 4): cb.build_record(rec)}))
        (cam / 'B4CR03B.DAT').write_bytes(tile({(3, 5): record({})}))
        return {n: (cam / n).read_bytes() for n in ('B4CR03A.DAT', 'B4CR03B.DAT')}

    def step(self, plan):
        import json
        import shapely
        from shapely import wkb
        from unittest import mock
        import build
        lon0, lat0, w, h = self.geo

        def run(*args, **kw):
            self.asked.append(args)
            with open(args[3], 'w') as f:                       # map_icons.py extract PBF OUT ...
                json.dump(self.icons, f)
            with open(args[args.index('--boundary-out') + 1], 'wb') as f:
                f.write(wkb.dumps(shapely.box(lon0, lat0, lon0 + w, lat0 + h)))
        with mock.patch.object(build, 'run', run), mock.patch('builtins.print'):
            plan['icons']()
        out = self.d / 'w' / 'MAPAL001'
        return {n: (out / n).read_bytes() for n in ('B4CR03A.DAT', 'B4CR03B.DAT')}

    def icon_codes(self, data):
        import struct
        import bg_osm
        import clarion_tile
        got = []
        for _level, _geo, plain, _store in bg_osm.tile_parcels(clarion_tile.read_tile(data), clarion_format.X08_02):
            rec = cb.parse_record(plain)
            sec = rec['sections'].get('points', b'')
            group = rec['layers'].get(25)
            got += [struct.unpack_from('>H', sec, 2 * s.get('idx', 0) + 8)[0] & 0x1fff
                    for s in (group.get('shapes', []) if group else []) if s['type'] == cb.ICON]
        return got

    def test_a_second_run_does_not_add_the_icons_again(self):
        plan = self.plan('map_icons = true\n')
        cam = self.cameras()
        once = self.step(plan)
        self.assertEqual(self.icon_codes(once['B4CR03A.DAT']), [mi.HOSPITAL], "OSM's icon, the card's own gone")
        self.assertEqual(once['B4CR03B.DAT'], cam['B4CR03B.DAT'], "a tile without an icon is the cameras step's")
        self.assertEqual(self.step(plan), once)
        self.assertEqual(self.cameras(), cam, "the cameras step's files are only read")

    def test_turned_off_and_resumed_the_icons_are_gone(self):
        cam = self.cameras()
        self.step(self.plan('map_icons = true\n'))
        self.assertEqual(self.step(self.plan()), cam)
        self.assertEqual(len(self.asked), 1, 'nothing is read from OSM with the option off')

    def test_the_icons_are_asked_for_inside_the_boundary(self):
        self.cameras()
        self.step(self.plan('map_icons = true\n'))
        args = self.asked[0]
        self.assertEqual(args[args.index('--relations') + 1], '7')

    def test_without_the_cameras_steps_tiles_it_says_so(self):
        plan = self.plan('map_icons = true\n')
        with self.assertRaisesRegex(SystemExit, 'cameras step'):
            plan['icons']()


if __name__ == '__main__':
    unittest.main()
