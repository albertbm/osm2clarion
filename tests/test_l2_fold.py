# SPDX-License-Identifier: GPL-3.0-or-later
"""Level 2 folds a way boundary into one link unless a factory tile would keep a node there.

Measured on factory tiles (QY8 B50R068R, B58R060R, B60R050R, B68R050R; QY7 B50R068R, B58R050R,
B60R050R), which a rebuilt tile is held to:
  - of the places where exactly two level-2 links meet, the factory keeps a node at 20% (QY8)
    and 10% (QY7); it always keeps one where class, link code, one-way sense, the levels above,
    name or route number changes, and almost never where none does;
  - about 3 level-1 links to a level-2 link for classes 3, 4, 5 and 7;
  - no level-2 record above 1,971 nodes;
  - no QY7 level-2 link above 3,500 m (2 of 831,832), cut on a level-1 parcel line; QY8 has 0.1%
    above it and cuts on that grid moved back a quarter parcel;
  - level 1 is the driven one: the fold leaves its nodes and shapes as they were.
"""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
import clarion_format, fa_encode, rd_build, rd_encode

LAT = 64.01


def way(i, lons, lat=LAT, **kw):
    w = dict(id=i, hw='primary', name='Aðalgata', ref=None, junction=None, maxspeed='50', dir=0,
             nodes=[[lon, lat] for lon in lons])
    w.update(kw)
    return w


class TestJoin(unittest.TestCase):
    def joined(self, *ways):
        out = rd_build.join_ways(list(ways))
        return sorted(len(w['nodes']) for w in out)

    def test_two_ways_of_one_road_become_one(self):
        a, b = way(1, [-21.90, -21.89]), way(2, [-21.89, -21.88])
        out = rd_build.join_ways([a, b])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]['nodes'], [[-21.90, LAT], [-21.89, LAT], [-21.88, LAT]])
        self.assertEqual(rd_build.JOINED, {1: 1, 2: 1})
        self.assertEqual(len(a['nodes']), 2, 'the ways handed in are left as they were')

    def test_a_way_drawn_the_other_way_is_turned(self):
        out = rd_build.join_ways([way(1, [-21.90, -21.89]), way(2, [-21.88, -21.89])])
        self.assertEqual([p[0] for p in out[0]['nodes']], [-21.90, -21.89, -21.88])

    def test_what_keeps_the_node(self):
        a = way(1, [-21.90, -21.89])
        for why, other in (('name', dict(name='Hafnargata')), ('route number', dict(ref='41')), ('class', dict(hw='tertiary')),
                           ('ring', dict(junction='roundabout')), ('one way', dict(dir=1)), ('speed', dict(maxspeed='70'))):
            self.assertEqual(self.joined(a, way(2, [-21.89, -21.88], **other)), [2, 2], why)

    def test_one_way_sense_runs_on_through_the_point(self):
        a = way(1, [-21.90, -21.89], dir=1)
        self.assertEqual(self.joined(a, way(2, [-21.89, -21.88], dir=1)), [3])
        self.assertEqual(self.joined(a, way(2, [-21.88, -21.89], dir=-1)), [3], 'drawn against the traffic, same sense')
        self.assertEqual(self.joined(a, way(2, [-21.88, -21.89], dir=1)), [2, 2], 'two one-way roads meeting head on')
        out = rd_build.join_ways([way(1, [-21.89, -21.90], dir=-1), way(2, [-21.89, -21.88], dir=1)])
        self.assertEqual((len(out), out[0]['dir'], out[0]['nodes'][0][0]), (1, 1, -21.90), 'the joined way carries the sense of its own direction')

    def test_a_junction_stays(self):
        a, b = way(1, [-21.90, -21.89]), way(2, [-21.89, -21.88])
        side = dict(way(3, [-21.89]), nodes=[[-21.89, LAT], [-21.89, LAT + 0.01]])
        self.assertEqual(len(rd_build.join_ways([a, b, side])), 3)
        through = dict(way(4, []), nodes=[[-21.89, LAT - 0.01], [-21.89, LAT], [-21.89, LAT + 0.01]], name='Þvergata')
        self.assertEqual(len(rd_build.join_ways([a, b, through])), 3, 'a way passing through the point counts too')

    def test_a_ring_of_ways_is_not_closed(self):
        sq = [[-21.90, LAT], [-21.89, LAT], [-21.89, LAT + 0.01], [-21.90, LAT + 0.01]]
        ways = [dict(way(i, []), nodes=[sq[i], sq[(i + 1) % 4]]) for i in range(4)]
        out = rd_build.join_ways(ways)
        self.assertTrue(all(w['nodes'][0] != w['nodes'][-1] for w in out))
        self.assertEqual(sum(len(w['nodes']) - 1 for w in out), 4, 'every segment is still there')

    def test_a_chain_of_many(self):
        ways = [way(i, [round(-21.90 + 0.01 * i, 2), round(-21.89 + 0.01 * i, 2)]) for i in range(6)]
        out = rd_build.join_ways(ways[3:] + ways[:3])
        self.assertEqual((len(out), len(out[0]['nodes'])), (1, 7))

    def test_the_graph_has_no_node_at_the_boundary(self):
        a, b = way(1, [-21.905, -21.895]), way(2, [-21.895, -21.885])
        for ways, nodes, links in (([a, b], 3, 2), (rd_build.join_ways([a, b]), 2, 1)):
            P = [p for p in rd_build.build_graphs(ways, 'B60R080R', 2, True).values() if p['links']]
            self.assertEqual((len(P), len(P[0]['nodes']), len(P[0]['links'])), (1, nodes, links))


class TestCap(unittest.TestCase):
    def setUp(self):
        self.long = way(1, [-21.0 + 0.004 * i for i in range(60)])     # about 195 m a step, 11.5 km

    def lengths(self, w, cuts):
        out = []; cur = 0.0
        for a, b in zip(w['nodes'], w['nodes'][1:]):
            cur += rd_build.dist(a, b)
            if tuple(b) in cuts: out.append(cur); cur = 0.0
        return out + [cur]

    def test_no_stretch_is_left_over_the_cap(self):
        cuts, left = rd_build.cap_cuts([self.long], set(), lambda p: True)
        self.assertEqual(left, 0)
        self.assertLessEqual(max(self.lengths(self.long, cuts)), rd_build.L2_LINK_METRES)
        self.assertEqual(len(cuts), 3, 'as few nodes as the length asks for')

    def test_a_short_way_is_left_alone(self):
        self.assertEqual(rd_build.cap_cuts([way(1, [-21.0, -20.99])], set(), lambda p: True), (set(), 0))

    def test_the_cut_falls_on_a_level_1_parcel_line(self):
        w = dict(self.long, nodes=[list(p) for p in rd_build.cut(self.long['nodes'], 1)[0][1][:1]]
                 + [list(q) for _, run in rd_build.cut(self.long['nodes'], 1) for q in run[1:]])
        cuts, left = rd_build.cap_cuts([w], set(), rd_build.on_line)
        self.assertEqual(left, 0)
        self.assertTrue(cuts and all(rd_build.on_line(p) for p in cuts))
        self.assertLessEqual(max(self.lengths(w, cuts)), rd_build.L2_LINK_METRES)

    def test_a_node_that_is_there_anyway_starts_the_count_again(self):
        mid = tuple(self.long['nodes'][30])
        cuts, _ = rd_build.cap_cuts([self.long], {mid}, lambda p: True)
        self.assertNotIn(mid, cuts)
        self.assertLessEqual(max(self.lengths(self.long, cuts | {mid})), rd_build.L2_LINK_METRES)

    def test_a_pin_that_is_no_node_does_not_stop_the_count(self):
        # a way that dips over a level-2 parcel line: its far point is pinned for the simplify only
        dip = dict(way(1, []), nodes=[[-21.01, LAT], [-20.99, LAT + 0.002], [-21.01, LAT + 0.004]])
        pinned = rd_build.pin_crossings([dip])
        far = (-20.99, LAT + 0.002)
        self.assertIn(far, pinned)
        self.assertEqual(len([p for p in pinned if rd_build.on_line(p, 2)]), 2, 'the two crossings are the nodes')
        self.assertFalse(rd_build.on_line(far, 2))
        mid = tuple(self.long['nodes'][30])
        cuts, left = rd_build.cap_cuts([self.long], {p for p in {mid} if rd_build.on_line(p, 2)}, lambda p: True)
        self.assertEqual(left, 0)
        self.assertLessEqual(max(self.lengths(self.long, cuts)), rd_build.L2_LINK_METRES)

    def test_a_second_choice_serves_where_the_first_has_no_point(self):
        base = {tuple(p) for p in self.long['nodes'][::7]}
        cuts, left = rd_build.cap_cuts([self.long], set(), lambda p: False, base.__contains__)
        self.assertEqual(left, 0)
        self.assertTrue(cuts <= base)
        self.assertLessEqual(max(self.lengths(self.long, cuts)), rd_build.L2_LINK_METRES)

    def test_no_point_to_cut_at_is_counted_not_made(self):
        self.assertEqual(rd_build.cap_cuts([self.long], set(), lambda p: False), (set(), 1))

    def test_past_a_gap_the_count_starts_again(self):
        late = {tuple(p) for p in self.long['nodes'][25::5]}       # the first is 4.9 km in
        cuts, left = rd_build.cap_cuts([self.long], set(), late.__contains__)
        self.assertEqual(left, 1, 'one link is long')
        self.assertIn(tuple(self.long['nodes'][25]), cuts)
        self.assertLessEqual(max(self.lengths(self.long, cuts)[1:]), rd_build.L2_LINK_METRES)

    def test_a_cut_point_beside_another_point_is_still_a_node(self):
        # two points of a way in one level-2 unit: the one to cut at is the one kept
        w = way(1, [-21.905, -21.90001, -21.90000, -21.895])
        cut = tuple(w['nodes'][2])
        P = [p for p in rd_build.build_graphs([w], 'B60R080R', 2, True, force=frozenset({cut}), only={cut}).values() if p['links']]
        self.assertEqual(len(P[0]['links']), 2)
        self.assertIn(cut, {tuple(nd['geo']) for nd in P[0]['nodes'].values()})


class TestLevel1Stays(unittest.TestCase):
    """The fold makes no node level 1 lacks, and level 1 keeps its shapes."""

    def test_a_long_link_is_cut_at_a_node_of_before(self):
        step = 0.0005
        ways = [way(i, [round(-21.90 + step * (30 * i + k), 6) for k in range(31)]) for i in range(3)]
        was = rd_build.build_graphs(ways, 'B60R080R', 2, True)
        was_geo = {tuple(nd['geo']) for P in was.values() for nd in P['nodes'].values()}
        joined = rd_build.join_ways(ways)
        self.assertEqual(len(joined), 1)
        free = rd_build.build_graphs(joined, 'B60R080R', 2, True)
        held = rd_build.build_graphs(joined, 'B60R080R', 2, True, only=was_geo)
        geo = lambda parcels: {tuple(nd['geo']) for P in parcels.values() for nd in P['nodes'].values()}
        self.assertFalse(geo(free) <= was_geo, 'left alone it cuts 40 points on, where level 1 has no node')
        self.assertLessEqual(geo(held), was_geo)
        self.assertLess(len(geo(held)), len(was_geo))
        self.assertLessEqual(max(len(l[8]) for P in held.values() for l in P['links']), rd_build.MAX_INNER)

    def test_shapes_break_where_they_did(self):
        links = [(k, k + 1, 10.0, 1, 'A', 'primary', None, '50', [], 0, 0, None) for k in range(4)]
        self.assertEqual(rd_build.link_groups(links, True, [7, 7, 7, 7]), [[0, 1, 2, 3]])
        self.assertEqual(rd_build.link_groups(links, True, [7, 7, 7, 7], [1, 1, 2, 2]), [[0, 1], [2, 3]])

    def test_a_shape_end_is_a_point_to_cut_at(self):
        links = [(k, k + 1, 10.0, 1, 'A', 'primary', None, '50', [], 0, 0, None) for k in range(4)]
        P = dict(nodes={k: dict(geo=(float(k), 0.0)) for k in range(5)}, links=links)
        self.assertEqual(rd_build.shape_breaks({0: P}, {0: [7, 7, 8, 8]}), {(2.0, 0.0)})

    def test_links_that_meet_head_on_keep_their_node(self):
        P = dict(nodes={k: dict(geo=(float(k), 0.0)) for k in range(4)},
                 links=[(0, 1) + (0,) * 10, (2, 1) + (0,) * 10, (2, 3) + (0,) * 10])
        self.assertEqual(rd_build.turning_points({0: P}), {(1.0, 0.0), (2.0, 0.0)})


class TestSplitKeys(unittest.TestCase):
    """Two ways that pass within a unit of each other share no node."""

    def run_of(self, *pts):
        return ([(key, p) for key, p in pts], {})

    def test_a_plain_point_on_another_ways_key_moves(self):
        # two carriageways two level-1 units apart: at level 2 a point of each rounds to (10, 10)
        a = self.run_of(((5, 10), (1.0, 1.0)), ((10, 10), (1.1, 1.0)), ((15, 10), (1.2, 1.0)))
        b = self.run_of(((5, 11), (1.0, 1.01)), ((10, 10), (1.1, 1.001)), ((10, 10), (1.101, 1.001)), ((15, 11), (1.2, 1.01)))
        moved = rd_build.split_keys([a, b])
        self.assertEqual(set(moved), {((10, 10), (1.1, 1.001)), ((10, 10), (1.101, 1.001))})
        self.assertEqual(len(set(moved.values())), 1, 'the points of one way stay one point')
        self.assertNotIn(next(iter(moved.values())), {(5, 10), (10, 10), (15, 10), (5, 11), (15, 11)})

    def test_the_way_with_a_junction_there_keeps_the_key(self):
        j = (1.1, 1.001)
        a = self.run_of(((5, 10), (1.0, 1.0)), ((10, 10), (1.1, 1.0)), ((15, 10), (1.2, 1.0)))
        b = self.run_of(((5, 11), (1.0, 1.01)), ((10, 10), j))
        c = self.run_of(((10, 10), j), ((15, 11), (1.2, 1.01)))
        self.assertEqual(set(rd_build.split_keys([a, b, c])), {((10, 10), (1.1, 1.0))})

    def test_points_of_one_way_on_one_key_stay(self):
        a = self.run_of(((5, 10), (1.0, 1.0)), ((10, 10), (1.1, 1.0)), ((10, 10), (1.101, 1.0)), ((15, 10), (1.2, 1.0)))
        self.assertEqual(rd_build.split_keys([a]), {})


if __name__ == '__main__':
    unittest.main()
