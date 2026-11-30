#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The gates between the unit's lane reader and the screen, on crossings measured from the
factory tile B48R060R: headings in tenths of a degree, class, rank, closed, link code and
the three fields of shape word 3. The tile case skips without one:

    OSM2CLARION_FACTORY_TILE=B48R060R.DAT python3 -m unittest tests.test_lane_display -v
"""
import collections, os, struct, sys, unittest, unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools')); sys.path.insert(0, str(ROOT / 'tests'))
import fa_encode, sec4_check, sec4_write, test_lanes
from sec4_check import Row, HALF_LEFT, HALF_RIGHT, STRAIGHT

CARRIAGEWAY = (1616, 1, 0, False, 1, 0, 0, 0)


def rows(*r):
    return [Row(*x) for x in r]


class TestFork(unittest.TestCase):
    def test_two_carriageways_part(self):
        """Parcel 42030,53278 node 826: three lanes, two keep left, one goes right."""
        left, right = rows(CARRIAGEWAY, CARRIAGEWAY, (1534, 2, 0, False, 1, 0, 0, 0)), rows(CARRIAGEWAY, (1534, 2, 0, False, 1, 0, 0, 0), CARRIAGEWAY)
        masks = [0xc000, 0x2000]
        for r, route, pattern, mine, other in ((left, 0, 2, HALF_LEFT, HALF_RIGHT), (right, 1, 4, HALF_RIGHT, HALF_LEFT)):
            self.assertEqual(sec4_check.crossing_kind(r), (5, True))
            self.assertEqual(sec4_check.fork_pattern(r), pattern)
            self.assertEqual(sec4_check.lanes_shown(pattern, masks, route),
                             {'guide': mine, 'lanes': masks[route], mine: masks[route], other: masks[1 - route]})

    def test_a_connector_leaves_to_the_right(self):
        """Parcel 42031,53277 node 807: the carriageway goes on, a code-2 link bears off."""
        on, off = (3566, 1, 0, False, 1, 0, 0, 0), (3466, 2, 0, False, 2, 0, 0, 0)
        e = (3585, 1, 0, False, 1, 0, 0, 0)
        self.assertEqual(sec4_check.crossing_kind(rows(e, on, off)), (23, True))
        self.assertEqual(sec4_check.fork_pattern(rows(e, on, off)), 7)
        self.assertEqual(sec4_check.fork_pattern(rows(e, off, on)), 5)
        self.assertEqual(sec4_check.lanes_shown(7, [0x2000, 0xc000], 1), {'guide': STRAIGHT, 'lanes': 0xc000, STRAIGHT: 0xc000, HALF_RIGHT: 0x2000})
        self.assertEqual(sec4_check.lanes_shown(5, [0x2000, 0xc000], 0), {'guide': HALF_RIGHT, 'lanes': 0x2000, HALF_RIGHT: 0x2000, STRAIGHT: 0xc000})

    def test_three_ways(self):
        """Parcel 42397,53839 node 9957: one lane each, exits stored right, left, middle."""
        e, right, left, mid = (0, 2, 0, False, 2, 0, 0, 0), (3399, 2, 0, False, 2, 0, 0, 0), (117, 2, 0, False, 2, 0, 0, 0), (0, 2, 0, False, 2, 0, 0, 0)
        masks, hs = [0x2000, 0x8000, 0x4000], [3399, 117, 0]
        want = {HALF_LEFT: 0x8000, STRAIGHT: 0x4000, HALF_RIGHT: 0x2000}
        for route, r, pattern, guide in ((0, rows(e, right, left, mid), 11, HALF_RIGHT), (1, rows(e, left, mid, right), 8, HALF_LEFT),
                                         (2, rows(e, mid, left, right), 14, STRAIGHT)):
            self.assertEqual(sec4_check.crossing_kind(r), (13, True))
            self.assertEqual(sec4_check.fork_pattern(r), pattern)
            self.assertEqual(sec4_check.lanes_shown(pattern, masks, route, 0, hs), dict(want, guide=guide, lanes=masks[route]))

    def test_passing_a_slip_road_gets_no_lanes(self):
        """Parcel 42111,53500 node 3022: staying on the carriageway past a class-6 slip is kind 0x16."""
        r = rows((816, 1, 0, False, 1, 0, 0, 0), (766, 1, 0, False, 1, 0, 0, 0), (542, 6, 5, False, 3, 0, 0, 0))
        kind, sure = sec4_check.crossing_kind(r)
        self.assertEqual((kind, sure), (0x16, True))
        self.assertFalse(sec4_check.lane_kind(kind, r))
        taking = [r[0], r[2], r[1]]
        self.assertTrue(sec4_check.lane_kind(sec4_check.crossing_kind(taking)[0], taking))
        self.assertEqual(sec4_check.fork_pattern(taking), 5)

    def test_the_block_is_cleared(self):
        self.assertIsNone(sec4_check.lanes_shown(2, [0x8000, 0x4000, 0x2000], 0), 'a two-way fork with three exits kept')
        self.assertIsNone(sec4_check.lanes_shown(8, [0x8000, 0x4000], 0), 'a three-way fork with two')
        self.assertIsNone(sec4_check.lanes_shown(0, [0x8000, 0x4000], 0), 'no fork')
        self.assertIsNone(sec4_check.lanes_shown(2, [0x8000, 0x4000], None), 'the route takes none of the exits')

    def test_a_right_angle_is_no_fork(self):
        e = (900, 1, 0, False, 1, 0, 0, 0)
        self.assertEqual(sec4_check.fork_pattern(rows(e, (900, 1, 0, False, 1, 0, 0, 0), (0, 1, 0, False, 0, 0, 0, 0))), 0)

    def test_the_pattern_must_agree_with_the_turn(self):
        """A fork seen on the left of a route that turns right is dropped (0x554a2c)."""
        self.assertEqual(sec4_check.turn_dir(rows(CARRIAGEWAY, CARRIAGEWAY, (1534, 2, 0, False, 1, 0, 0, 0))), 5)
        self.assertEqual(sec4_check.turn_dir(rows(CARRIAGEWAY, (1534, 2, 0, False, 1, 0, 0, 0), CARRIAGEWAY)), 1)


class TestParcel(unittest.TestCase):
    """The synthetic crossroads of test_lanes: left, through and right off one approach."""

    def fates(self, hw):
        def link(a, b, way, direction=0, inner=(), chain=0):
            return (a, b, 900, way, None, hw, None, None, list(inner), chain, direction, None)
        with unittest.mock.patch.object(test_lanes, 'link', link):
            subs, occ, fa, s4 = test_lanes.TestLaneParcel().build({'turn:lanes': 'left|through|through;right'})
        strings = fa_encode.link_strings(fa); nodes = sec4_check.nodes_of(strings)
        w = struct.unpack('>%dH' % (len(s4) // 2), s4); road = struct.unpack('>%dH' % (len(fa) // 2 - 22), fa[44:])
        return [f for s in sec4_write.decode(s4)['subs'] if 'ext' in s for f in sec4_check.lane_fate(strings, nodes, 22, road, w, s, 64)]

    def test_a_class_3_approach_is_never_read(self):
        self.assertEqual(self.fates('trunk'), [('approach is class 3 or more', 3)])
        self.assertEqual(self.fates('secondary')[0][0], 'approach is class 3 or more')

    def test_a_motorway_crossroads_is_not_a_fork(self):
        (fate, cls), = self.fates('motorway')
        self.assertEqual(cls, 1)
        self.assertIn(fate, sec4_check.DROPS[4:])

    def test_the_tally(self):
        tally = collections.Counter()
        with unittest.mock.patch.object(sec4_check, 'lane_fate', lambda *a: [(sec4_check.DRAWN, 1), (sec4_check.DROPS[1], 4)]):
            subs, occ, fa, s4 = test_lanes.TestLaneParcel().build({'turn:lanes': 'left|through|right'})
            sec4_check.lane_tally(fa, s4, 64, tally)
        self.assertEqual((tally[sec4_check.WRITTEN], tally[sec4_check.READABLE], tally[sec4_check.DRAWN]), (2, 1, 1))


@unittest.skipUnless(os.environ.get('OSM2CLARION_FACTORY_TILE', '').endswith('B48R060R.DAT'), 'set OSM2CLARION_FACTORY_TILE to B48R060R.DAT')
class TestFactoryTile(unittest.TestCase):
    def test_counts(self):
        """Every entry comes out of the reader; 79% sit on class 3-9 and most of the rest are forks."""
        lanes = collections.Counter()
        sec4_check.check_tile(os.environ['OSM2CLARION_FACTORY_TILE'], strict=False, lanes=lanes)
        self.assertEqual((lanes[sec4_check.WRITTEN], lanes[sec4_check.READABLE]), (14320, 14320))
        self.assertEqual(sum(n for k, n in lanes.items() if isinstance(k, tuple) and k[2] >= 3), 11546)
        self.assertEqual(lanes[sec4_check.DRAWN], 2734)


if __name__ == '__main__':
    unittest.main()
