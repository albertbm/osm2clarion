# SPDX-License-Identifier: GPL-3.0-or-later
"""How the extractors read OSM tags: turn restrictions, access, camera headings, phone numbers."""
import math
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import extract_cameras
import extract_pois
import osm_roads
try:
    import gen_roads_path
    import osm_turns
except ImportError:
    gen_roads_path = osm_turns = None


@unittest.skipIf(osm_turns is None, 'pyosmium not installed')
class TestTurnRestrictions(unittest.TestCase):
    def kind(self, **tags):
        return osm_turns.car_restriction({k.replace('__', ':'): v for k, v in tags.items()})

    def test_a_plain_ban_binds_cars(self):
        self.assertEqual(self.kind(restriction='no_left_turn'), ('no_left_turn', None))
        self.assertEqual(self.kind(restriction__motorcar='no_u_turn'), ('no_u_turn', None))
        self.assertEqual(self.kind(restriction__motor_vehicle='no_u_turn'), ('no_u_turn', None))

    def test_a_truck_ban_is_not_a_car_ban(self):
        kind, why = self.kind(restriction__hgv='no_right_turn')
        self.assertEqual(kind, '')
        self.assertIn('other vehicles', why)

    def test_a_ban_cars_are_exempt_from_is_dropped(self):
        for exempt in ('motorcar', 'bus;motorcar', 'psv; motor_vehicle'):
            kind, why = self.kind(restriction='no_straight_on', **{'except': exempt})
            self.assertEqual(kind, '', exempt)
            self.assertIn('exempt', why)

    def test_an_exemption_for_others_keeps_the_ban(self):
        self.assertEqual(self.kind(restriction='no_left_turn', **{'except': 'bus;taxi'}), ('no_left_turn', None))

    def test_an_only_restriction_is_kept_with_its_kind(self):
        for kind in ('only_straight_on', 'only_right_turn', 'only_left_turn'):
            self.assertEqual(osm_turns.why_dropped({'restriction': kind}, False), (None, kind))
        self.assertEqual(osm_turns.why_dropped({'restriction': 'no_left_turn'}, False), (None, 'no_left_turn'))

    def test_an_only_restriction_is_dropped_where_it_cannot_be_written(self):
        only = {'restriction': 'only_straight_on'}
        self.assertEqual(osm_turns.why_dropped(only, True)[0], 'via is a way, only_')
        self.assertEqual(osm_turns.why_dropped(dict(only, hour_on='07:00', hour_off='09:00'), False)[0], 'only_ at certain hours')
        self.assertIn('exempt', osm_turns.why_dropped(dict(only, **{'except': 'motorcar'}), False)[0])
        self.assertIn('other vehicles', osm_turns.why_dropped({'restriction:hgv': 'only_straight_on'}, False)[0])
        self.assertEqual(osm_turns.why_dropped({'restriction': 'only_u_turn'}, False)[0], 'kind only_u_turn')

    def test_an_only_restriction_cars_are_not_exempt_from_is_kept(self):
        self.assertEqual(osm_turns.why_dropped({'restriction': 'only_right_turn', 'except': 'bus;psv'}, False), (None, 'only_right_turn'))


class TestCameraKind(unittest.TestCase):
    def test_a_speed_relation_is_a_camera(self):
        for kind in ('maxspeed', 'average_speed', 'traffic_signals;maxspeed'):
            self.assertTrue(extract_cameras.speed_enforcement({'enforcement': kind}), kind)

    def test_a_red_light_camera_is_no_speed_camera(self):
        for kind in ('traffic_signals', 'mindistance', 'access', 'maxweight', ''):
            self.assertFalse(extract_cameras.speed_enforcement({'enforcement': kind}), kind)


class TestCameraHeading(unittest.TestCase):
    def test_degrees(self):
        self.assertEqual(extract_cameras.heading('135'), 135.0)
        self.assertEqual(extract_cameras.heading('22.5'), 22.5)

    def test_compass_points(self):
        self.assertEqual(extract_cameras.heading('NE'), 45.0)
        self.assertEqual(extract_cameras.heading('wsw'), 247.5)

    def test_anything_else_is_no_heading(self):
        for v in ('forward', 'backward', '90;270', '', None):
            self.assertIsNone(extract_cameras.heading(v), v)

    def test_bearing_runs_clockwise_from_north(self):
        self.assertAlmostEqual(extract_cameras.bearing(-21.9, 64.1, -21.9, 64.2), 0)
        self.assertAlmostEqual(extract_cameras.bearing(-21.9, 64.1, -21.8, 64.1), 90)
        self.assertAlmostEqual(extract_cameras.bearing(-21.9, 64.1, -21.9, 64.0), 180)


class TestPhoneText(unittest.TestCase):
    def test_the_first_number_of_a_list(self):
        self.assertEqual(extract_pois.phone_text('+354 555 1234; +354 555 9999'), '+354 555 1234')

    def test_only_ascii_digits_pass(self):
        # str.isdigit() takes these, and build_point's ASCII encode then raised
        for tag in ('٠١٢٣٤٥٦٧', '09 123 456²', '５５５１２３４'):
            self.assertIsNone(extract_pois.phone_text(tag), tag)

    def test_what_passes_encodes_as_ascii(self):
        self.assertEqual(extract_pois.phone_text('(09) 123-4567').encode('ascii'), b'(09) 123-4567')


class TestCarAccess(unittest.TestCase):
    def why(self, **tags):
        return osm_roads.keep(dict(tags, highway='residential'))

    def test_vehicle_no_closes_the_road(self):
        self.assertEqual(self.why(vehicle='no'), 'closed to cars')
        self.assertEqual(self.why(access='yes', vehicle='no'), 'closed to cars')

    def test_a_specific_yes_opens_a_general_no(self):
        self.assertIsNone(self.why(access='no', motor_vehicle='yes'))
        self.assertIsNone(self.why(access='private', motorcar='yes'))
        self.assertIsNone(self.why(vehicle='no', motor_vehicle='designated'))

    def test_a_specific_no_closes_a_general_yes(self):
        self.assertEqual(self.why(motor_vehicle='yes', motorcar='no'), 'closed to cars')

    def test_what_was_closed_stays_closed(self):
        self.assertEqual(self.why(access='no'), 'closed to cars')
        self.assertEqual(self.why(motor_vehicle='private'), 'closed to cars')
        self.assertEqual(self.why(access='no', motor_vehicle='agricultural'), 'closed to cars')
        self.assertEqual(self.why(access='no', bicycle='yes'), 'closed to cars')

    def test_open_roads_stay_open(self):
        self.assertIsNone(self.why())
        self.assertIsNone(self.why(access='destination'))
        self.assertIsNone(self.why(motor_vehicle='agricultural'))


try:
    import shapely
except ImportError:
    shapely = None


@unittest.skipIf(shapely is None, 'needs shapely')
class TestMetresNotDegrees(unittest.TestCase):
    LAT = 63.45

    def east(self, metres):
        return (-20.20 + metres / (111320 * math.cos(math.radians(self.LAT))), self.LAT)

    def test_a_harbour_east_of_the_region_snaps_like_one_north(self):
        g = shapely.box(-20.30, 63.40, -20.20, 63.50)
        for metres in (20, 30, 45):
            self.assertTrue(osm_roads._near(g, self.east(metres), osm_roads.FERRY_SNAP_M), metres)
            self.assertTrue(osm_roads._near(g, (-20.25, 63.50 + metres / 111320), osm_roads.FERRY_SNAP_M), metres)
        self.assertFalse(osm_roads._near(g, self.east(60), osm_roads.FERRY_SNAP_M))
        self.assertFalse(osm_roads._near(g, (-20.25, 63.50 + 60 / 111320), osm_roads.FERRY_SNAP_M))

    def test_the_buffer_is_as_wide_north_as_east(self):
        b = osm_roads.region(None, box=[-22.0, 64.0, -21.9, 64.1], buffer_m=500).bounds
        west = (-22.0 - b[0]) * 111320 * math.cos(math.radians(64.05))
        south = (64.0 - b[1]) * 111320
        self.assertAlmostEqual(west, 500, delta=5)
        self.assertAlmostEqual(south, 500, delta=5)


@unittest.skipIf(gen_roads_path is None, 'pyosmium not installed')
class TestPocRouteJoin(unittest.TestCase):
    def setUp(self):
        self.old = dict(gen_roads_path._CACHE)
        gen_roads_path._CACHE['v'] = dict(start='A', goal='B', box=[0, 0, 1, 1])

    def tearDown(self):
        gen_roads_path._CACHE.clear()
        gen_roads_path._CACHE.update(self.old)

    def way(self, wid, name, nodes):
        return dict(id=wid, hw='residential', name=name, dir=0, nodes=nodes)

    def test_streets_that_share_a_node_join_there(self):
        ways = [self.way(1, 'A', [(1, 0.1, 0.1), (2, 0.2, 0.1)]), self.way(2, 'B', [(2, 0.2, 0.1), (3, 0.2, 0.2)])]
        length, path, loc = gen_roads_path.route(ways)
        self.assertEqual((length, path), (0.0, []))
        self.assertEqual(gen_roads_path.join_point(ways, path, loc, 'A', 'B'), (0.2, 0.1))

    def test_a_route_joins_at_its_last_node(self):
        ways = [self.way(1, 'A', [(1, 0.1, 0.1), (2, 0.2, 0.1)]), self.way(2, None, [(2, 0.2, 0.1), (3, 0.3, 0.1)]),
                self.way(3, 'B', [(3, 0.3, 0.1), (4, 0.3, 0.2)])]
        length, path, loc = gen_roads_path.route(ways)
        self.assertEqual(gen_roads_path.join_point(ways, path, loc, 'A', 'B'), (0.3, 0.1))


if __name__ == '__main__':
    unittest.main()
