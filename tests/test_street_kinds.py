#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""One-way local streets are class 9, as on the factory card. No card needed."""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'tools'))
import fa_encode, rd_build, rd_encode

L2 = {'primary', 'secondary', 'tertiary'}


def way(hw, direction=0):
    return dict(id=1, hw=hw, dir=direction, nodes=[[-21.9, 64.1], [-21.8, 64.1]])


def kind(hw, direction=0, l2=frozenset(L2)):
    w = way(hw, direction)
    rd_build.street_kinds([w], l2)
    return w['hw']


class StreetKinds(unittest.TestCase):
    def test_a_one_way_street_is_class_9_on_level_1(self):
        for hw in ('residential', 'unclassified', 'living_street'):
            for d in (1, -1):
                self.assertEqual(kind(hw, d), 'oneway9:' + hw)
            self.assertEqual(fa_encode.layer_class('oneway9:' + hw, 1), (4, 9))
            self.assertEqual(fa_encode.layer_class(hw, 1), (5, 8), 'a two-way one stays class 8')

    def test_a_two_way_street_keeps_its_class(self):
        self.assertEqual(kind('residential'), 'residential')

    def test_other_classes_are_left_alone(self):
        for hw in ('tertiary', 'primary', 'service', 'track', 'trunk_link', 'ferry'):
            self.assertEqual(kind(hw, 1), hw)

    def test_a_way_with_a_kind_keeps_it(self):
        for hw in ('lift:residential', 'ring9:residential', 'ring7:unclassified'):
            self.assertEqual(kind(hw, 1), hw)

    def test_a_street_level_2_carries_keeps_its_class(self):
        self.assertEqual(kind('unclassified', 1, L2 | {'unclassified'}), 'unclassified')

    def test_it_counts_the_ways_it_changes(self):
        ways = [way('residential', 1), way('residential'), way('living_street', -1)]
        self.assertEqual(rd_build.street_kinds(ways, L2), 2)

    def test_the_speed_is_still_the_streets(self):
        self.assertEqual(rd_encode.speed_of('oneway9:residential'), rd_encode.speed_of('residential'))
        self.assertEqual(fa_encode.highway('oneway9:living_street'), 'living_street')


if __name__ == '__main__':
    unittest.main()
