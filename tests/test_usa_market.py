# SPDX-License-Identifier: GPL-3.0-or-later
"""What a North American profile changes, and that a European one keeps its values."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
import clarion_format
import clarion_profile
import fa_encode
import lev_roads
import shape_index
import tile_header

USA_BOUNDS = (4800, 0, -10320, -3120)


def reset():
    clarion_format.market('')
    clarion_format.zone(None)
    fa_encode.use_market('')
    shape_index.use_market('')


class TestMarket(unittest.TestCase):
    def setUp(self):
        self.addCleanup(reset)

    def test_a_profile_without_a_market_writes_the_european_values(self):
        P = clarion_profile.Profile({})
        self.assertEqual(P.market, '')
        self.assertEqual((P.fmt.consts[0x182], P.fmt.consts[0x5d4]), ('24ff', '0b0b'))
        self.assertEqual((P.fmt.shape_w3, P.fmt.shape_w5, P.fmt.shape_w19, P.fmt.class_flag), (0x0004, 0x8004, 0x8104, 0x80))
        self.assertEqual(fa_encode.layer_class('motorway', 1), (7, 1))
        self.assertEqual(shape_index.label_number('E 20'), 'E20')

    def test_the_usa_market_sets_the_header_values(self):
        P = clarion_profile.Profile({'market': 'usa'})
        self.assertEqual((P.fmt.consts[0x182], P.fmt.consts[0x5d4]), ('26ff', '0f0f'))
        h = tile_header.author([(1, [(1, 0x92, 0)])], [(1, [])], USA_BOUNDS, '14/11/17/01', fmt=P.fmt)
        self.assertEqual((h[0x182], bytes(h[0x5d4:0x5d6])), (0x26, b'\x0f\x0f'))

    def test_an_unknown_market_stops_the_build(self):
        with self.assertRaises(SystemExit):
            clarion_profile.Profile({'market': 'mars'})

    def test_a_motorway_is_class_0_in_layer_7(self):
        clarion_profile.Profile({'market': 'usa'})
        for level in (1, 2):
            self.assertEqual(fa_encode.layer_class('motorway', level), (7, 0))
            self.assertEqual(fa_encode.layer_class('motorway_link', level), (7, 0))
        self.assertEqual(fa_encode.layer_class('trunk', 1), (6, 3))
        self.assertEqual(lev_roads.road_class({'hw': 'motorway', 'ref': 'I H1'}), 0)
        self.assertEqual(lev_roads.layer_of(0), 7)
        self.assertIn(0, fa_encode.NUMBERED)

    def test_road_numbers_take_a_hyphen(self):
        clarion_profile.Profile({'market': 'usa'})
        for ref, want in (('I H1', 'I-H1'), ('HI 78', 'HI-78'), ('US 277', 'US-277'), ('HI 32A', 'HI-32A'),
                          ('I H1;HI 78', 'I-H1:HI-78'), ('H201', 'H201')):
            self.assertEqual(shape_index.label_number(ref), want)

    def test_the_clock_words(self):
        self.assertEqual(clarion_format.zone_words(-10, False), (0, 0x80a8, 0x81a8, 0))      # Hawaii
        self.assertEqual(clarion_format.zone_words(-7, False), (0, 0x809c, 0x819c, 0))       # Arizona
        self.assertEqual(clarion_format.zone_words(-8, True), (4, 0x80a0, 0x81a0, 0x80))     # California
        self.assertEqual(clarion_format.zone_words(1, True), (4, 0x8004, 0x8104, 0x80))      # what a European build writes
        P = clarion_profile.Profile({'roads': {'utc_offset': -10, 'daylight_saving': False}})
        self.assertEqual((P.fmt.shape_w3, P.fmt.shape_w5, P.fmt.shape_w19, P.fmt.class_flag), (0, 0x80a8, 0x81a8, 0))

    def test_iceland_keeps_greenwich_time_all_year(self):
        self.addCleanup(reset)
        P = clarion_profile.load('iceland')
        self.assertEqual((P.fmt.shape_w3, P.fmt.shape_w5, P.fmt.shape_w19, P.fmt.class_flag), (0, 0x8000, 0x8100, 0))


if __name__ == '__main__':
    unittest.main()
