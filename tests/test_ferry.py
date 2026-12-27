#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Ferry ways kept by osm_roads and encoded as graph class 10. No card or OSM extract needed."""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
import fa_encode
import osm_roads
import rd_encode

try:
    import shapely
except ImportError:
    shapely = None


class FerrySelection(unittest.TestCase):
    def test_route_ferry_open_to_cars_is_kept(self):
        self.assertEqual(osm_roads.ferry_hw({'route': 'ferry', 'motor_vehicle': 'yes'}), 'ferry')
        self.assertEqual(osm_roads.ferry_hw({'route': 'ferry', 'motorcar': 'yes'}), 'ferry')
        self.assertIsNone(osm_roads.keep({'route': 'ferry', 'motor_vehicle': 'yes'}, 'ferry'))

    def test_vehicle_yes_is_a_car_ferry(self):
        # Saefari to Grimsey (w27414062): vehicle=yes, ferry=primary, no motor_vehicle or motorcar tag
        self.assertEqual(osm_roads.ferry_hw({'route': 'ferry', 'vehicle': 'yes'}), 'ferry')
        self.assertEqual(osm_roads.ferry_hw({'route': 'ferry', 'vehicle': 'yes', 'ferry': 'primary', 'foot': 'yes'}), 'ferry')

    def test_a_road_class_on_the_ferry_is_a_car_ferry(self):
        # Dalaro-Orno (w40527724) and Haukkasalon lossi (w263036390), both on the 2014 stock card
        self.assertEqual(osm_roads.ferry_hw({'route': 'ferry', 'ferry': 'secondary'}), 'ferry')
        self.assertEqual(osm_roads.ferry_hw({'route': 'ferry', 'ferry': 'unclassified', 'ferry:cable': 'yes'}), 'ferry')
        self.assertIsNone(osm_roads.ferry_hw({'route': 'ferry', 'ferry': 'footway'}))

    def test_a_ferry_with_no_car_tag_is_dropped(self):
        self.assertIsNone(osm_roads.ferry_hw({'route': 'ferry', 'foot': 'yes', 'bicycle': 'yes'}))
        self.assertIsNone(osm_roads.ferry_hw({'route': 'ferry'}))

    def test_route_ferry_closed_to_cars_is_dropped(self):
        self.assertIsNone(osm_roads.ferry_hw({'route': 'ferry', 'motor_vehicle': 'no'}))
        # Hrisey (w256698530): a road class, and every vehicle tag says no
        self.assertIsNone(osm_roads.ferry_hw({'route': 'ferry', 'ferry': 'primary', 'motor_vehicle': 'no', 'vehicle': 'no'}))
        self.assertIsNone(osm_roads.ferry_hw({'route': 'ferry', 'vehicle': 'yes', 'motorcar': 'no'}))

    def test_seasonal_access_conditional_does_not_block_selection(self):
        # w479138550, Thorlakshofn winter route: access:conditional=no @ (Jun-Sep); the plain
        # motor_vehicle=yes tag still holds, and keep() doesn't read access:conditional
        tags = {'route': 'ferry', 'motor_vehicle': 'yes', 'access:conditional': 'no @ (Jun - Sep)'}
        self.assertEqual(osm_roads.ferry_hw(tags), 'ferry')
        self.assertIsNone(osm_roads.keep(tags, 'ferry'))

    def test_non_ferry_way_unaffected(self):
        self.assertIsNone(osm_roads.ferry_hw({'highway': 'primary'}))

    @unittest.skipUnless(shapely, 'needs shapely')
    def test_near_snaps_a_point_right_on_the_boundary(self):
        g = shapely.box(0, 0, 1, 1)
        self.assertTrue(osm_roads._near(g, (1.00001, 0.5), osm_roads.FERRY_SNAP_M))
        self.assertFalse(osm_roads._near(g, (5, 5), osm_roads.FERRY_SNAP_M))


class FerryEncoding(unittest.TestCase):
    def test_class_word_and_pair_slot(self):
        self.assertEqual(rd_encode.class_word(10), 0x0a8a)
        self.assertEqual(rd_encode.pair_slot(10), 10)           # 10 and up share the last pair slot, "u24"

    def test_layer_class_is_layer_zero_at_both_levels(self):
        self.assertEqual(fa_encode.layer_class('ferry', 1), (0, 10))
        self.assertEqual(fa_encode.layer_class('ferry', 2), (0, 10))

    def test_ferry_speed_reproduces_factory_ratio(self):
        self.assertEqual(rd_encode.speed_of('ferry'), 151.2)
        a, b = rd_encode.cost_words(13300, rd_encode.speed_of('ferry'))
        self.assertEqual(a & 0xfff, 3167)                      # round(13300 / 4.2)

    def test_qy7_ferry_is_150_and_ignores_maxspeed(self):
        import clarion_format
        old = rd_encode.FMT
        try:
            rd_encode.FMT = clarion_format.X08_02
            self.assertEqual(rd_encode.speed_of('ferry', '20'), 150)   # 25/6 m a time step on every QY7 ferry
        finally:
            rd_encode.FMT = old

    def test_qy7_travel_time_is_counted_at_a_speed_band(self):
        import clarion_format
        old = rd_encode.FMT
        try:
            rd_encode.FMT = clarion_format.X08_02
            for limit, kmh in (('5', 10), ('30', 30), ('40', 50), ('60', 70), ('80', 90), ('90', 90), ('100', 100),
                               ('110', 130), ('120', 130), ('140', 160), ('200', 160)):
                self.assertEqual(rd_encode.travel_kmh('primary', limit), kmh, limit)
            self.assertEqual(rd_encode.travel_kmh('living_street'), 30)       # the class default of 15
            self.assertEqual(rd_encode.travel_kmh('ferry', '20'), 150)
            for kind, kmh in (('slip', 70), ('slip6', 70), ('loop', 30), ('connector', 130)):
                self.assertEqual(rd_encode.travel_kmh(kind + ':motorway_link', '120'), kmh, kind)
            self.assertEqual(rd_encode.travel_kmh('slip:motorway_link', '50'), 50)
            self.assertEqual(rd_encode.speed_of('primary', '80'), 80)         # a camera's limit stays the posted one
            rd_encode.FMT = clarion_format.X08_03
            self.assertEqual(rd_encode.travel_kmh('primary', '80'), 80)
            self.assertEqual(rd_encode.travel_kmh('slip:motorway_link', '120'), 120)
        finally:
            rd_encode.FMT = old

    def test_l2_classes_always_includes_ferry(self):
        import clarion_profile
        self.assertIn('ferry', clarion_profile.l2_classes('narrow'))
        self.assertIn('ferry', clarion_profile.l2_classes('wide'))
        self.assertIn('ferry', clarion_profile.l2_classes('primary'))
        self.assertIn('ferry', clarion_profile.l2_classes(['primary']))


if __name__ == '__main__':
    unittest.main()
