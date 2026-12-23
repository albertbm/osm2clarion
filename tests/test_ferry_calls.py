#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A ferry that calls at a quay and leaves along its own line is cut at the quay.

    python3 -m unittest tests.test_ferry_calls -v

The points are OSM way 898471802 (the Finnøy boat, NO) either side of Østhusvik quay, where
SCAN-001's cell B58R060R had a level-2 ferry link drawn backwards. Stock B58R060R: a line
that calls at a quay has two ferry ends there and its legs meet nowhere else.
"""
import collections, json, os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
import ferry_calls, rd_build, roads_join

QUAY = [5.7791636, 59.0913868]
IN = [[5.7820085, 59.0918798], [5.7807505, 59.0918178], [5.779911, 59.0915346], [5.7796374, 59.0914175], [5.7794785, 59.0913869]]
OUT = [[5.7794785, 59.0913924], [5.7796287, 59.091423], [5.7798091, 59.0914995], [5.7808873, 59.0918811], [5.7821774, 59.0921016]]
CELL = 'B58R060R'


def way(i, nodes, hw='ferry'):
    return dict(id=i, hw=hw, name=None, ref=None, junction=None, maxspeed=None, dir=0, country=578,
                nodes=[list(p) for p in nodes])


def boat():
    return way(1, IN + [QUAY] + OUT)


def other():
    return way(2, [QUAY, [5.7937002, 59.0925507]])


class TestCut(unittest.TestCase):
    def test_the_boat_is_cut_at_the_quay(self):
        gone, add = ferry_calls.calls([boat(), other()])
        self.assertEqual([w['id'] for w in gone], [1])
        self.assertEqual([w['nodes'] for w in add], [IN + [QUAY], [QUAY] + OUT])
        self.assertTrue(all(w['id'] == 1 and w['country'] == 578 for w in add))

    def test_legs_that_keep_apart_stay_one_piece(self):
        wide = way(1, IN + [QUAY] + [[p[0], p[1] - 0.001] for p in OUT])
        self.assertEqual(ferry_calls.calls([wide, other()]), ([], []))

    def test_no_cut_where_no_other_way_ends(self):
        self.assertEqual(ferry_calls.calls([boat()]), ([], []))

    def test_a_road_is_left_alone(self):
        road = dict(boat(), hw='primary')
        self.assertEqual(ferry_calls.calls([road, other()]), ([], []))

    def test_the_plan_gives_the_cells_the_two_pieces(self):
        ways = [boat(), other()]
        plan = {}
        roads_join.join([ways], decided=plan)
        gone, add = ferry_calls.calls(ways)
        plan['gone'] += [roads_join.piece_key(w) + [roads_join.box_of(w['nodes'])] for w in gone]
        plan['water'] += add
        part = roads_join.near(json.loads(json.dumps(plan)), (0.0, 58.6, 8.0, 64.0), 1.0)
        out, _ = roads_join.join([ways], plan=part)
        self.assertEqual(sorted(len(w['nodes']) for w in out if w['id'] == 1), [6, 6])


class TestGraph(unittest.TestCase):
    """What rd_build makes of the boat at the quay, whole and cut."""

    def own_nodes(self, ways, level):
        """Graph nodes with more than one link of the boat, as [how many of its links]."""
        out = []
        for P in rd_build.build_graphs([dict(w) for w in ways], CELL, level).values():
            ends = collections.Counter(k for l in P['links'] if l[3] == 1 for k in l[:2])
            out += [n for n in ends.values() if n > 1]
        return sorted(out)

    def test_whole_it_meets_itself_off_the_quay(self):
        self.assertGreater(len(self.own_nodes([boat(), other()], 1)), 1)

    def test_cut_its_legs_meet_at_the_quay_alone(self):
        _, add = ferry_calls.calls([boat(), other()])
        for level in (1, 2):
            self.assertEqual(self.own_nodes(add + [other()], level), [2], 'level %d' % level)


if __name__ == '__main__':
    unittest.main()
