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


class Remapped(unittest.TestCase):
    def test_base_ladders_follow_the_new_tree(self):
        import icode_remap
        # gmina 20.4.1 became 20.4.2 with three rows where it had two
        remap = icode_remap.Remap([[(20, 4, 1), (20, 4, 2)], [(20, 4, 1, 0), (20, 4, 2, 1)], [(20, 4, 1, 1), (20, 4, 2, 0)]],
                                  [[(20, 4, 2, k), 'X', 0, 0] for k in range(3)])
        old, new = {(20, 4, 1): 2}, scope.tree_counts(remap)
        self.assertEqual(scope.remap_ladder(remap, (20, 4, 1, 0, 0xffff), old, new), (20, 4, 2, 1, 0xffff))
        # a street of the municipality as a whole: one past its rows, in the old tree and the new
        self.assertEqual(scope.remap_ladder(remap, (20, 4, 1, 2), old, new), (20, 4, 2, 3))
        self.assertEqual(scope.remap_ladder(remap, (20, 4, 1, 2)), (20, 4, 2, 2), 'without the counts: by prefix')


class Coverage(unittest.TestCase):
    def test_city_prefix_and_zero_settlement_index(self):
        a, b = (8, 4, 4, 1), (8, 4, 4, 3)
        city = a + (0,)
        missing = a + (1,)
        marker = b + (7,)
        stock = scope.coverage([city, marker], 5)
        scopes = {a, b, city, missing, b + (2,)}
        diff = scope.compare(stock, stock, scopes, scopes, 0.01, 100)
        self.assertEqual(diff.base_empty, {missing, b + (2,)})
        self.assertEqual(diff.image_empty, diff.base_empty)
        self.assertTrue(diff.passes())

    def test_rows_are_counted_per_prefix(self):
        a = (8, 4, 4, 1)
        cov = scope.coverage([a + (0,)] * 3 + [a + (2,)], 5)
        self.assertEqual((cov.rows[a + (0,)], cov.rows[a], cov.total), (3, 4, 4))

    def setUp(self):
        self.a, self.b = (8, 4, 4, 1), (8, 4, 4, 3)
        self.tiny, self.town, self.other = self.a + (0,), self.a + (1,), self.b + (0,)
        self.scopes = {self.a, self.b, self.tiny, self.town, self.other}

    def run_case(self, tiny_rows, town_rows, image_ladders, **kw):
        base = scope.coverage([self.tiny] * tiny_rows + [self.town] * town_rows + [self.other] * 1000, 5)
        image = scope.coverage(image_ladders, 5)
        return scope.compare(base, image, self.scopes, self.scopes, kw.get('share', 0.01), kw.get('big', 100), kw.get('lost', 0))

    def test_small_empty_scope_passes(self):
        diff = self.run_case(2, 50, [self.town] * 50 + [self.other] * 1000)
        self.assertEqual(diff.newly_empty, {self.tiny: 2})
        self.assertTrue(diff.passes())

    def test_share_over_limit_fails(self):
        diff = self.run_case(30, 50, [self.town] * 50 + [self.other] * 1000, share=0.01)
        self.assertGreater(diff.share, 0.01)
        self.assertFalse(diff.passes())
        self.assertTrue(self.run_case(30, 50, [self.town] * 50 + [self.other] * 1000, share=0.05).passes())

    def test_one_big_town_going_empty_fails(self):
        diff = self.run_case(0, 150, [self.other] * 1000, share=1.0)
        self.assertEqual(diff.big, {self.town: 150})
        self.assertFalse(diff.passes())

    def test_lost_kunta_fails(self):
        diff = self.run_case(1, 1, [self.tiny, self.town], share=1.0)
        self.assertEqual(diff.lost_kuntas, {self.b})
        self.assertFalse(diff.passes())

    def test_a_lost_kunta_within_the_profile_limit_passes(self):
        # Christiansø: two street rows on the card, no road a car may use in OSM
        image = [self.other] * 1000
        diff = self.run_case(1, 1, image)
        self.assertEqual((diff.lost_kuntas, diff.kunta_rows), ({self.a}, 2))
        self.assertFalse(diff.passes())
        self.assertTrue(self.run_case(1, 1, image, lost=2).passes())
        self.assertFalse(self.run_case(1, 2, image, lost=2).passes())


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
