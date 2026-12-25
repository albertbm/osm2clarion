#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Road numbers in labels are written as the stock card writes them, and a rule holds a card to it."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import card_check
import clarion_format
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

    def test_the_signs_the_stock_card_writes_stay(self):
        # Spain, France and Britain on the stock card's level 4
        for ref in ('A-1', 'D104 A', 'A1(M)', 'SP1/A'):
            self.assertEqual(shape_index.label_number(ref), ref)
        self.assertEqual(shape_index.label_number('AP-15;E-82'), 'AP-15:E-82')

    def test_what_is_no_number_is_left_out(self):
        # Swedish link numbers, a name typed as a ref, a Russian number with a Cyrillic letter
        self.assertEqual(shape_index.label_number('E 6.20;158'), '158')
        self.assertIsNone(shape_index.label_number('Södra Nackarondellen'))
        self.assertIsNone(shape_index.label_number('47К-088'))
        self.assertIsNone(shape_index.label_number(None))

    def test_the_label_takes_it(self):
        self.assertEqual(rd_build.label('Tana bru', 'E 6;E 75'), '1=Tana bru;2=E6:E75')
        self.assertEqual(rd_build.label('Västerleden', 'E 6.20'), '1=Västerleden')
        self.assertEqual(rd_build.label('Eksjövägen;Björkelundsgatan', 'F 834'), '1=Eksjövägen;2=F834')
        self.assertEqual(rd_build.label(';Gula spåret; Blå spåret', None), '1=Gula spåret')
        self.assertEqual(rd_build.label(None, 'E 6.20'), '')


class Spelling(unittest.TestCase):
    """No letter of a road name ends as a question mark on a Latin-1 card."""

    def setUp(self):
        self.old = rd_build.FMT, rd_build.UPPER_NAMES, clarion_format.PLAIN_LETTERS
        rd_build.FMT, rd_build.UPPER_NAMES = clarion_format.X08_02, True

    def tearDown(self):
        rd_build.FMT, rd_build.UPPER_NAMES = self.old[:2]
        clarion_format.plain_letters(self.old[2])

    def spelt(self, name):
        return clarion_format.X08_02.label(rd_build.label(name, None)).decode('latin-1')

    def test_dashes_and_quotes_take_the_ascii_sign(self):
        self.assertEqual(self.spelt('Pålsboda–Finspång järnväg'), '1=PÅLSBODA-FINSPÅNG JÄRNVÄG')
        self.assertEqual(self.spelt('Rosenkrantz’ gate'), "1=ROSENKRANTZ' GATE")
        self.assertEqual(clarion_format.X08_03.text('Vaasa–Umeå'), 'Vaasa–Umeå'.encode())    # a UTF-8 card keeps them

    def test_a_question_mark_in_the_osm_name_is_left_out(self):
        self.assertEqual(self.spelt('??? skogen 1-10'), '1=SKOGEN 1-10')
        self.assertEqual(self.spelt('???'), '')

    def test_sami_letters_with_the_nordic_profiles(self):
        import clarion_profile
        for name in ('finland', 'sweden', 'norway', 'denmark'):
            clarion_profile.load(name)
            self.assertEqual(self.spelt('Láŧevuovdi'), '1=LÁTEVUOVDI', name)
            self.assertEqual(self.spelt('Loaŋkosáttu'), '1=LOANKOSÁTTU', name)

    def test_a_script_the_card_lacks_is_left_out(self):
        self.assertEqual(self.spelt('ЦУМ skogen 1-10'), '1=SKOGEN 1-10')
        self.assertEqual(self.spelt('Киркенес'), '')
        self.assertEqual(self.spelt('Hvor?'), '1=HVOR')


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
