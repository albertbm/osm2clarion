#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""City-scope coverage and ADDRE ladder alignment on synthetic records."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'tools' / 'addr'))

import addr_links
import addr_scope_check as scope
import addre_io
import clarion_format
import frames


class Coverage(unittest.TestCase):
    def test_city_prefix_and_zero_settlement_index(self):
        a, b = (8, 4, 4, 1), (8, 4, 4, 3)
        city = a + (0,)
        missing = a + (1,)
        marker = b + (7,)
        stock = scope.coverage([city, marker], 5)
        scopes = {a, b, city, missing, b + (2,)}
        diff = scope.compare(stock, stock, scopes, scopes, 0.05)
        self.assertEqual(diff.base_empty, {missing, b + (2,)})
        self.assertEqual(diff.image_empty, diff.base_empty)
        self.assertTrue(diff.passes())

    def test_tolerance_and_lost_prefix_are_independent(self):
        a, b = (8, 4, 4, 1), (8, 4, 4, 3)
        first, second, other = a + (0,), a + (1,), b + (0,)
        base = scope.coverage([first, second, other], 5)
        scopes = {a, b, first, second, other}
        image = scope.coverage([first, other], 5)
        self.assertFalse(scope.compare(base, image, scopes, scopes - {second}, 0.05).passes())
        self.assertTrue(scope.compare(base, image, scopes, scopes, 0.20).passes())
        lost = scope.compare(base, scope.coverage([first, second], 5), scopes, scopes, 1)
        self.assertEqual(lost.lost_kuntas, {b})
        self.assertFalse(lost.passes())


class EncodedLadders(unittest.TestCase):
    def test_each_row_reads_the_ladder_before_its_body_in_both_formats(self):
        first, second = (8, 4, 4, 1, 0), (8, 4, 4, 3, 2)
        link = dict(la=1, lo=2, refs=addre_io.street_refs(10, 20))
        entries = [dict(name='AAMITIE', nums=[], ladder=first, link=link),
                   dict(name='FONSEENINTIE', nums=[], ladder=second, link=link)]
        for fmt in (clarion_format.X08_02, clarion_format.X08_03):
            with self.subTest(fmt=fmt.name):
                prefix = frames.addre_prefix((4800, 1280, -1200, 4080), '14/04/12/01', fmt)
                data, _, _ = addr_links.addre_mixed(entries, lambda e: e['ladder'], addr_links.word_keys,
                                                   prefix, frames.addre_df(fmt), 8, 3, fmt=fmt, shorten=fmt.refer_v5)
                a = addre_io.Addre(data)
                ladders = list(scope.street_ladders(a, 5))
                self.assertEqual(ladders, [first, second])
                self.assertEqual(scope.probe_ladders(a, ladders)['AAMITIE'], {first: 1})
                self.assertEqual(scope.probe_ladders(a, ladders)['FONSEENINTIE'], {second: 1})


if __name__ == '__main__':
    unittest.main()
