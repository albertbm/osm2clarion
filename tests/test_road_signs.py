#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Signs on ordinary roads with destination tags: where the way starts, for the travel the
tags name, from every approach the ramp rule would take.

    python3 -m unittest tests.test_road_signs -v
"""
import sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import osm_roads, rd_build

W, J, E, N, S, F, G = (100, 1000), (1000, 1000), (1900, 1000), (1000, 1900), (1000, 100), (2800, 1000), (1900, 1900)
M = (500, 1000)
AKUREYRI, REYKJAVIK = {'destination': 'Akureyri'}, {'destination': 'Reykjavík', 'destination:ref': '1'}


def lonlat(p):
    return (-21.9 + p[0] * 1e-5, 64.1 + p[1] * 1e-5)


def link(a, b, way, direction=0, hw='secondary'):
    # (from, to, length, way, name, hw, ref, maxspeed, inner, chain id, dir, junction)
    return (a, b, 900, way, None, hw, None, None, [], way, direction, None)


def roads_of(ways):
    """{way id: [(tags along, tags against, WayLine, moved sign nodes)]} as rd_build.main prepares it."""
    return {i: [(along, against, rd_build.WayLine([lonlat(p) for p in pts]), *more)] for i, (along, against, pts, *more) in ways.items()}


def find(L, ways, signs=None):
    """[(way signed, way of the approach, text)] in order."""
    nodes = sorted({n for l in L for n in l[:2]}); idx = {n: i for i, n in enumerate(nodes)}
    groups = rd_build.link_groups(L, True)
    found = rd_build.find_signposts(L, nodes, idx, groups, signs or {}, upper=True, roads=roads_of(ways),
                                    geo={n: dict(geo=lonlat(n)) for n in nodes})
    way = lambda at: L[groups[at[0]][min(at[1], len(groups[at[0]]) - 1)]][3]
    return sorted((way(s['exit']), way(s['approach']), s['text']) for s in found)


def exits(L, ways):
    """[(node the sign stands at, way of the approach)]."""
    nodes = sorted({n for l in L for n in l[:2]}); idx = {n: i for i, n in enumerate(nodes)}
    groups = rd_build.link_groups(L, True)
    found = rd_build.find_signposts(L, nodes, idx, groups, {}, upper=True, roads=roads_of(ways),
                                    geo={n: dict(geo=lonlat(n)) for n in nodes})
    def node(at): g = groups[at[0]]; return L[g[at[1]]][0] if at[1] < len(g) else L[g[-1]][1]
    return [(node(s['exit']), L[groups[s['approach'][0]][0]][3]) for s in found]


def cross(east=0, south='secondary', south_dir=0):
    return [link(W, J, 10), link(J, E, 11, east), link(J, N, 12), link(S, J, 13, south_dir, south)]


class TestRoadSigns(unittest.TestCase):
    def test_a_one_way_road_is_signed_where_it_starts_from_every_approach(self):
        got = find(cross(east=1), {11: (AKUREYRI, None, [J, E])})
        self.assertEqual(got, [(11, 10, '0=AKUREYRI'), (11, 12, '0=AKUREYRI'), (11, 13, '0=AKUREYRI')])

    def test_a_two_way_road_is_signed_at_each_end_for_its_own_travel(self):
        L = cross() + [link(E, F, 14), link(G, E, 15)]
        got = find(L, {11: (AKUREYRI, REYKJAVIK, [J, E])})
        self.assertEqual([g for g in got if g[1] in (14, 15)], [(11, 14, '0=REYKJAVÍK;2=1'), (11, 15, '0=REYKJAVÍK;2=1')],
                         'against the way, from its last node')
        self.assertEqual([g[2] for g in got if g[1] not in (14, 15)], ['0=AKUREYRI'] * 3, 'along the way, from its first node')

    def test_tags_for_one_travel_sign_one_end_only(self):
        L = cross() + [link(E, F, 14), link(G, E, 15)]
        self.assertEqual(find(L, {11: (None, REYKJAVIK, [J, E])}), [(11, 14, '0=REYKJAVÍK;2=1'), (11, 15, '0=REYKJAVÍK;2=1')])

    def test_no_sign_where_only_two_links_meet(self):
        # nothing joins at E, so the unit has no turn to show a sign at
        L = cross() + [link(E, F, 14)]
        self.assertEqual(find(L, {11: (None, REYKJAVIK, [J, E])}), [])

    def test_tags_that_begin_between_junctions_sign_the_next_junction(self):
        # way 9 takes its tags up at M, halfway along the road in from the west
        L = [link(W, M, 8), link(M, J, 9), link(J, E, 9), link(J, N, 12), link(S, J, 13)]
        ways = {9: (AKUREYRI, None, [M, J, E], {True: {lonlat(J)}})}
        self.assertEqual(find(L, ways), [(9, 9, '0=AKUREYRI'), (9, 12, '0=AKUREYRI'), (9, 13, '0=AKUREYRI')])
        self.assertEqual({at for at, _ in exits(L, ways)}, {J})

    def test_a_road_signed_at_a_junction_behind_is_not_signed_again(self):
        # the tags begin at J, a junction, and the road runs on through E where a side road joins
        L = cross() + [link(E, F, 11), link(G, E, 15)]
        self.assertEqual({at for at, _ in exits(L, {11: (AKUREYRI, None, [J, E, F])})}, {J})

    def test_no_sign_against_a_one_way_road(self):
        L = cross(east=1) + [link(E, F, 14)]
        self.assertEqual(find(L, {11: (None, REYKJAVIK, [J, E])}), [])

    def test_only_the_first_link_of_the_way_is_signed(self):
        # way 11 runs J, E, F; a side road joins at E, where nothing new is signed
        L = cross(east=1) + [link(E, F, 11, 1), link(G, E, 15)]
        got = find(L, {11: (AKUREYRI, None, [J, E, F])})
        self.assertEqual(sorted(g[1] for g in got), [10, 12, 13])

    def test_the_next_way_with_the_same_sign_gets_none(self):
        L = cross(east=1) + [link(E, F, 14, 1), link(G, E, 15)]
        ways = {11: (AKUREYRI, None, [J, E]), 14: (AKUREYRI, None, [E, F])}
        self.assertEqual({g[0] for g in find(L, ways)}, {11})
        ways[14] = (REYKJAVIK, None, [E, F])
        self.assertEqual(sorted(g[:2] for g in find(L, ways) if g[0] == 14), [(14, 11), (14, 15)])

    def test_a_ramp_that_ends_on_the_road_is_an_approach(self):
        got = find(cross(east=1, south='trunk_link', south_dir=1), {11: (AKUREYRI, None, [J, E])})
        self.assertIn((11, 13, '0=AKUREYRI'), got)

    def test_an_arm_no_traffic_arrives_on_is_no_approach(self):
        got = find(cross(east=1, south_dir=-1), {11: (AKUREYRI, None, [J, E])})
        self.assertEqual(sorted(g[1] for g in got), [10, 12])

    def test_a_ramp_keeps_its_own_rule(self):
        L = cross() + [link(J, G, 20, 1, 'trunk_link')]
        got = find(L, {}, {20: AKUREYRI})
        self.assertEqual({g[0] for g in got}, {20})


class TestSignStarts(unittest.TestCase):
    """Where a sign goes when its tags begin between junctions. The road runs W, M, J, E, F
    with side roads at J."""
    SIDE = [(12, [J, N], None, None), (13, [S, J], None, None)]

    def test_the_first_junction_on_the_way(self):
        ways = [(8, [W, M], None, None), (9, [M, J, E], AKUREYRI, None)] + self.SIDE
        self.assertEqual(rd_build.sign_starts(ways), {9: {True: {J}}})

    def test_each_travel_has_its_own_first_junction(self):
        ways = [(8, [W, M], None, None), (9, [M, J, E], AKUREYRI, REYKJAVIK), (14, [E, F], None, None)] + self.SIDE
        self.assertEqual(rd_build.sign_starts(ways), {9: {True: {J}, False: {J}}}, 'against the way the tags begin at E')

    def test_tags_that_begin_at_a_junction_stay_there(self):
        ways = [(8, [W, J], None, None), (9, [J, E], AKUREYRI, None)] + self.SIDE
        self.assertEqual(rd_build.sign_starts(ways), {})

    def test_the_walk_goes_on_to_the_next_way_with_the_same_tags(self):
        K = (700, 1000)
        ways = [(8, [W, M], None, None), (9, [M, K], AKUREYRI, None), (10, [K, J, E], dict(AKUREYRI), None)] + self.SIDE
        self.assertEqual(rd_build.sign_starts(ways), {10: {True: {J}}})

    def test_a_junction_where_the_way_ends_signs_the_way_after(self):
        ways = [(8, [W, M], None, None), (9, [M, J], AKUREYRI, None), (10, [J, E], dict(AKUREYRI), None)] + self.SIDE
        self.assertEqual(rd_build.sign_starts(ways), {10: {True: {J}}})

    def test_tags_that_end_before_a_junction_sign_nothing(self):
        ways = [(8, [W, M], None, None), (9, [M, J], AKUREYRI, None), (10, [J, E], None, None)] + self.SIDE
        self.assertEqual(rd_build.sign_starts(ways), {})


class TestDestTags(unittest.TestCase):
    TAGS = {'destination': 'Selfoss', 'destination:forward': 'Hveragerði', 'destination:ref:forward': '38',
            'destination:backward': 'Reykjavík', 'destination:lanes': 'A|B'}

    def test_a_two_way_road_keeps_each_travel_apart(self):
        w = dict(dir=0)
        self.assertEqual(osm_roads.dest_tags(self.TAGS, w), {'destination': 'Selfoss'})
        self.assertEqual(w['dest_fwd'], {'destination': 'Hveragerði', 'destination:ref': '38'})
        self.assertEqual(w['dest_back'], {'destination': 'Reykjavík'})

    def test_a_one_way_road_takes_the_form_for_its_travel_where_the_plain_tag_is_missing(self):
        w = dict(dir=1)
        self.assertEqual(osm_roads.dest_tags(self.TAGS, w), {'destination': 'Selfoss', 'destination:ref': '38'})
        self.assertNotIn('dest_fwd', w)
        self.assertEqual(osm_roads.dest_tags(self.TAGS, dict(dir=-1)), {'destination': 'Selfoss'})
        self.assertEqual(osm_roads.dest_tags({'destination:backward': 'Vík'}, dict(dir=-1)), {'destination': 'Vík'})

    def test_lanes_are_not_read(self):
        w = dict(dir=1)
        self.assertIsNone(osm_roads.dest_tags({'destination:lanes': 'A|B'}, w))
        self.assertEqual(w, dict(dir=1))


if __name__ == '__main__':
    unittest.main()
