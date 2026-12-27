# SPDX-License-Identifier: GPL-3.0-or-later
"""Names and genres of the POIs written for a North American state."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import extract_pois, poi_point  # noqa: E402


class TestNames(unittest.TestCase):
    def test_a_name_is_plain_capitals_of_40_at_most(self):
        self.assertEqual(poi_point.plain_name('Leonard\u2019s Bakery'), "LEONARD'S BAKERY")
        self.assertEqual(poi_point.plain_name('K\u012blauea Caf\u00e9'), 'KILAUEA CAFE')
        self.assertEqual(len(poi_point.plain_name('A' * 30 + ' ' + 'B' * 30)), 40)

    def test_the_text_is_the_first_key(self):
        keys = poi_point.word_keys('MAC 24-7 BAR & GRILL', 1)
        self.assertEqual(keys[0], (b'MAC 24 7 BAR & GRILL', False))
        self.assertEqual([k for k, _later in keys[1:]], [b'24 7 BAR & GRILL', b'BAR & GRILL', b'GRILL'])


class TestNorthAmericanGenres(unittest.TestCase):
    def test_codes_of_the_cards_own_list(self):
        c = extract_pois.classify_na2014
        self.assertEqual(c({'amenity': 'restaurant', 'cuisine': 'hawaiian'}), (6, 954))
        self.assertEqual(c({'amenity': 'cafe'}), (6, 944))
        self.assertEqual(c({'amenity': 'fuel', 'brand': 'Chevron'}), (2, 404))
        self.assertEqual(c({'amenity': 'pharmacy', 'name': 'Longs Drugs'}), (68, 800))
        self.assertEqual(c({'shop': 'mall'}), (110, 0xffff))
        self.assertEqual(c({'tourism': 'hotel', 'brand': 'Hilton Garden Inn'}), (5, 3624))
        self.assertIsNone(c({'amenity': 'bench'}))

    def test_the_european_chain_codes_stay_european(self):
        self.assertEqual(extract_pois.classify_base({'tourism': 'hotel', 'brand': 'ibis'}), (5, 3550))
        self.assertEqual(extract_pois.classify_na2014({'tourism': 'hotel', 'brand': 'ibis'}), (5, 3500))


if __name__ == '__main__':
    unittest.main()
