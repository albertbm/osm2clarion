# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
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
        many = [dict(id='n%d' % i, code=mi.RESTAURANT, rank=2, lat=50.5, lon=17.5) for i in range(mi.PER_RECORD + 9)]
        rec = empty()
        self.assertEqual(mi.place(rec, many, 17.0, 50.0, 1.0, 1.0, 1), mi.PER_RECORD)
        back = cb.parse_record(cb.build_record(rec))
        self.assertEqual(sum(s['type'] == cb.ICON for s in back['layers'][25].get('shapes', [])), mi.PER_RECORD)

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

    def test_dedupe_keeps_the_node(self):
        got = mi.dedupe([dict(id='w5', code=1, rank=0, lat=50.0, lon=17.0),
                         dict(id='n9', code=1, rank=0, lat=50.0001, lon=17.0),
                         dict(id='n10', code=2, rank=0, lat=50.0001, lon=17.0)])
        self.assertEqual(sorted(p['id'] for p in got), ['n10', 'n9'])


if __name__ == '__main__':
    unittest.main()
