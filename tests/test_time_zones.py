# SPDX-License-Identifier: GPL-3.0-or-later
"""Each road of a QY8 card carries its own country's time zone."""
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
import card_check
import clarion_format
import clarion_profile
import fa_encode
import rd_encode

EUR, QY7 = clarion_format.X08_03, clarion_format.X08_02
FINLAND, NORWAY, BELARUS, UK = 246, 578, 112, 826


def record(country, countries=None):
    """A level-1 road record of two one-link roads."""
    nodes = [(0, 0), (100, 100), (200, 50)]
    plain, _ = fa_encode.build_record(1, 96, 898, 7, 9, nodes, [[(1, 0, 1, [])], [(2, 1, 2, [])]],
                                      hws=['primary', 'service'], country=country, countries=countries)
    return plain


def words(plain):
    """(word 19, {(word 3 bit, word 5) of each shape})."""
    w = struct.unpack('>%dH' % (len(plain) // 2), plain)
    return w[19], [(w[s['at'] + 3] & 4, w[s['at'] + 5]) for s in fa_encode.parse_record(plain, 1)[2]]


class TimeZones(unittest.TestCase):
    def setUp(self):
        clarion_format.zone(None)     # another test may have loaded iceland's clock
        self.addCleanup(clarion_format.zone, None)
        self.addCleanup(setattr, fa_encode, 'FMT', fa_encode.FMT)
        self.addCleanup(setattr, rd_encode, 'FMT', rd_encode.FMT)
        fa_encode.FMT = rd_encode.FMT = EUR

    def test_a_record_has_its_countrys_zone(self):
        self.assertEqual(words(record(UK)), (0x8100, [(4, 0x8000)] * 2))
        self.assertEqual(words(record(NORWAY)), (0x8104, [(4, 0x8004)] * 2))
        self.assertEqual(words(record(FINLAND)), (0x8108, [(4, 0x8008)] * 2))
        self.assertEqual(words(record(BELARUS)), (0x810c, [(0, 0x800c)] * 2))

    def test_a_border_record_has_the_western_zone_and_each_road_its_own(self):
        head, shapes = words(record([FINLAND, NORWAY], [FINLAND, NORWAY]))
        self.assertEqual(head, 0x8104)
        self.assertEqual(sorted(shapes), [(4, 0x8004), (4, 0x8008)])

    def test_the_link_class_word_follows_daylight_saving(self):
        self.assertEqual(rd_encode.class_word(8, FINLAND), 0x898)
        self.assertEqual(rd_encode.class_word(8, BELARUS), 0x818)

    def test_a_profiles_own_offset_holds_for_every_road(self):
        clarion_format.zone(0, True)       # the Canary Islands, Spain's code
        self.assertEqual(words(record(724)), (0x8100, [(4, 0x8000)] * 2))

    def test_a_qy7_card_stores_no_zone(self):
        fa_encode.FMT = QY7
        self.assertEqual(words(record(FINLAND)), (0, [(0, 0)] * 2))

    def test_a_country_without_a_known_zone_needs_one_in_the_profile(self):
        russia = {'country': 643, 'format': 'x08-03'}
        with self.assertRaisesRegex(SystemExit, 'utc_offset'):
            clarion_profile.Profile(russia)
        clarion_profile.Profile(dict(russia, roads={'utc_offset': 3, 'daylight_saving': False}))
        clarion_format.zone(None)
        clarion_profile.Profile(dict(russia, format='x08-02'))


class ZoneRule(unittest.TestCase):
    setUp = TimeZones.setUp

    def rule(self, plain, country, fmt=EUR):
        return card_check.check_time_zones({(0, 0): plain}, country, fmt)

    def test_the_built_countrys_zone_passes(self):
        r = self.rule(record(FINLAND), FINLAND)
        self.assertTrue(r['passed'], r['notes'])
        self.assertEqual((r['counts']['records'], r['counts']['shapes']), (1, 2))

    def test_central_european_time_in_finland_fails(self):
        clarion_format.zone(1, True)
        plain = record(FINLAND)
        clarion_format.zone(None)
        self.assertFalse(self.rule(plain, FINLAND)['passed'])

    def test_a_neighbours_record_is_not_held_to_it(self):
        r = self.rule(record(NORWAY), FINLAND)
        self.assertTrue(r['passed'])
        self.assertNotIn('records', r['counts'])


if __name__ == '__main__':
    unittest.main()
