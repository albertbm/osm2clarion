#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Road numbers in labels are written as the stock card writes them, and a rule holds a card to it."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import card_check
import rd_build
import shape_index


def drawn(*labels, level=1):
    return {level: dict(roads=[card_check.Road(t, 8, [(0, 0), (1, 1)], (0, 0), ()) for t in labels])}


class Number(unittest.TestCase):
    def test_spaces_go_and_a_colon_joins(self):
        self.assertEqual(shape_index.label_number('E 20'), 'E20')
        self.assertEqual(shape_index.label_number('E 20;26'), 'E20:26')
        self.assertEqual(shape_index.label_number('E 6; E 75 ;E 6'), 'E6:E75')
        self.assertEqual(shape_index.label_number('o 2091'), 'O2091')

    def test_what_is_no_number_is_left_out(self):
        # Swedish link numbers, a name typed as a ref, a Russian number with a Cyrillic letter
        self.assertEqual(shape_index.label_number('E 6.20;158'), '158')
        self.assertIsNone(shape_index.label_number('Södra Nackarondellen'))
        self.assertIsNone(shape_index.label_number('47К-088'))
        self.assertIsNone(shape_index.label_number(None))

    def test_the_label_takes_it(self):
        self.assertEqual(rd_build.label('Tana bru', 'E 6;E 75'), '1=Tana bru;2=E6:E75')
        self.assertEqual(rd_build.label('Västerleden', 'E 6.20'), '1=Västerleden')
        self.assertEqual(rd_build.label(None, 'E 6.20'), '')


class Rule(unittest.TestCase):
    def test_stock_forms_pass(self):
        r = card_check.check_road_labels(drawn('1=SÄRÖLEDEN;2=158', '2=E18:E20:50:51:52', '1=KAARLE IX\'N KATU', ''))
        self.assertTrue(r['passed'], r['notes'])
        self.assertEqual(r['counts']['L1 labels'], 3)

    def test_a_raw_osm_ref_fails(self):
        for text in ('1=ARBEIDERGATA;2=E 6', '2=E 6;E 75', '2=E6.20', '2=e6', '1=BEHRENS? GATE'):
            for level in (1, 2, 4, 5):
                self.assertFalse(card_check.check_road_labels(drawn(text, level=level))['passed'], text)

    def test_the_osm_ways_are_read_with_the_same_number(self):
        import json, tempfile
        with tempfile.NamedTemporaryFile('w', suffix='.json') as f:
            json.dump([dict(ref='E 6;E 75', name='Tana bru', nodes=[[28, 70], [28.1, 70]])], f)
            f.flush()
            self.assertEqual(card_check.load_osm_roads(f.name)['roads'][0].label, '2=E6:E75')


if __name__ == '__main__':
    unittest.main()
