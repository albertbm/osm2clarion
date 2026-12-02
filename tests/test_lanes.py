#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Lane guidance from turn:lanes: which exit each lane takes, the extended record in section
4, and the unit's lane reader over a synthetic junction.

    python3 -m unittest tests.test_lanes -v
"""
import math, struct, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import clarion_format, fa_encode, sec4_write, sec4_check, rd_build

W, J, E, N, S = (100, 1000), (1000, 1000), (1900, 1000), (1000, 1900), (1000, 100)


def lonlat(p):
    return (-21.9 + p[0] * 1e-5, 64.1 + p[1] * 1e-5)


def link(a, b, way, direction=0, inner=(), chain=0):
    # (from, to, length, way, name, hw, ref, maxspeed, inner, chain id, dir, junction)
    return (a, b, 900, way, None, 'secondary', None, None, list(inner), chain, direction, None)


def lanes_of(ways):
    """{way id: [(tags, WayLine)]} as rd_build.main prepares it, from {id: (tags, [points])}."""
    return {i: [(tags, rd_build.WayLine([lonlat(p) for p in pts]))] for i, (tags, pts) in ways.items()}


class TestLaneExit(unittest.TestCase):
    def test_a_value_picks_the_exit_that_turns_its_way(self):
        turns = [88, 3, -92]
        self.assertEqual([rd_build.lane_exit(v, turns) for v in ('left', 'through', 'right', 'slight_right', 'none', '')],
                         [0, 1, 2, 2, 1, 1])
        self.assertEqual(rd_build.lane_exit('slight_left', [80, 30, 0]), 1)
        self.assertEqual(rd_build.lane_exit('left', [80, 30, 0]), 0)

    def test_no_exit_that_way(self):
        self.assertIsNone(rd_build.lane_exit('left', [2, -90]))
        self.assertIsNone(rd_build.lane_exit('through', [90, -90]))
        self.assertIsNone(rd_build.lane_exit('reverse', [90, 0]))
        self.assertIsNone(rd_build.lane_exit('sideways', [90, 0]))


class TestFindLanes(unittest.TestCase):
    """A crossroads J with an approach from the west."""

    def cross(self, approach):
        L = [approach, link(J, E, 11, chain=1), link(J, N, 12, chain=2), link(S, J, 13, chain=3)]
        nodes = [W, J, E, N, S]; idx = {n: i for i, n in enumerate(nodes)}
        geo = {n: dict(geo=lonlat(n)) for n in nodes}
        return L, nodes, idx, rd_build.link_groups(L, True), geo

    def find(self, approach, ways):
        L, nodes, idx, groups, geo = self.cross(approach)
        return rd_build.find_lanes(L, nodes, idx, groups, geo, lanes_of(ways))

    def test_one_way_approach(self):
        found = self.find(link(W, J, 10, 1), {10: ({'turn:lanes': 'left|through;right'}, [W, J])})
        self.assertEqual(len(found), 1)
        e = found[0]
        self.assertEqual((e['in_occ'], e['end'], e['lanes']), ((0, 1), 1, 2))
        # left to right: north, east, south; the south road is stored into J, so it leaves on side 2
        self.assertEqual(e['exits'], [dict(occ=(2, 0), side=1, mask=0x8000), dict(occ=(1, 0), side=1, mask=0x4000),
                                      dict(occ=(3, 1), side=2, mask=0x4000)])

    def test_two_way_road_takes_the_tag_for_its_direction(self):
        # the way runs J to W, so travel into J is backward along it, whichever way the link is stored
        ways = {10: ({'turn:lanes:backward': 'left|through;right', 'turn:lanes:forward': 'left|right'}, [J, W])}
        for approach, occ, end in ((link(W, J, 10), (0, 1), 1), (link(J, W, 10), (0, 0), 2)):
            found = self.find(approach, ways)
            self.assertEqual([(e['in_occ'], e['end'], e['lanes']) for e in found], [(occ, end, 2)])
            self.assertEqual([x['mask'] for x in found[0]['exits']], [0x8000, 0x4000, 0x4000])

    def test_plain_turn_lanes_on_a_two_way_road_says_no_direction(self):
        self.assertEqual(self.find(link(W, J, 10), {10: ({'turn:lanes': 'left|through;right'}, [W, J])}), [])

    def test_only_where_the_way_ends(self):
        # the way goes on east through J, so its lanes describe the junction after E
        ways = {10: ({'turn:lanes': 'left|through;right'}, [W, J, E])}
        L, nodes, idx, groups, geo = self.cross(link(W, J, 10, 1))
        L[1] = link(J, E, 10, 1, chain=1)
        self.assertEqual(rd_build.find_lanes(L, nodes, idx, rd_build.link_groups(L, True), geo, lanes_of(ways)), [])

    def test_fewer_than_two_links_to_leave_by_is_counted(self):
        d = rd_build.find_lanes.dropped; before = d.copy()
        ways = lanes_of({10: ({'turn:lanes': 'left|through'}, [W, J])})
        geo = {n: dict(geo=lonlat(n)) for n in (W, J, E, N)}
        for L, why in (([link(W, J, 10, 1), link(J, E, 11, chain=1)], 'the way ends with one link on'),
                       ([link(W, J, 10, 1), link(J, E, 11, chain=1), link(N, J, 12, 1, chain=2)], 'the other links are one-way against')):
            nodes = [W, J, E, N]; idx = {n: i for i, n in enumerate(nodes)}
            self.assertEqual(rd_build.find_lanes(L, nodes, idx, rd_build.link_groups(L, True), geo, ways), [])
            self.assertEqual(d[why], before[why] + 1)

    def test_a_lane_with_no_exit_drops_the_entry(self):
        before = rd_build.find_lanes.dropped['a lane with no exit']
        self.assertEqual(self.find(link(W, J, 10, 1), {10: ({'turn:lanes': 'reverse|through'}, [W, J])}), [])
        self.assertEqual(rd_build.find_lanes.dropped['a lane with no exit'], before + 1)

    def test_one_exit_for_every_lane_is_no_entry_unless_the_format_has_them(self):
        ways = {10: ({'turn:lanes': 'through|through'}, [W, J])}
        before = rd_build.find_lanes.dropped['one exit takes every lane']
        self.assertEqual(self.find(link(W, J, 10, 1), ways), [])
        self.assertEqual(rd_build.find_lanes.dropped['one exit takes every lane'], before + 1)
        self.addCleanup(setattr, rd_build, 'FMT', rd_build.FMT)
        rd_build.FMT = clarion_format.X08_02
        self.assertEqual([x['mask'] for x in self.find(link(W, J, 10, 1), ways)[0]['exits']], [0xc000])

    def test_an_exit_no_lane_takes_is_left_out(self):
        found = self.find(link(W, J, 10, 1), {10: ({'turn:lanes': 'left|through'}, [W, J])})
        self.assertEqual([(x['occ'], x['mask']) for x in found[0]['exits']], [((2, 0), 0x8000), ((1, 0), 0x4000)])


class TestTurnOneNodeOn(unittest.TestCase):
    """An approach from the west meets a divided road: the near carriageway runs south
    through J, the far one north through F, and a short link joins them."""
    N1, S1, N2 = (1000, 1900), (1000, 100), (1030, 1900)

    def find(self, value, far=(1030, 1000), carriageway=1):
        F = far; N2, S2 = (F[0], 1900), (F[0], 100)
        L = [link(W, J, 10, 1), link(self.N1, J, 11, 1, chain=1), link(J, self.S1, 11, 1, chain=1),
             link(J, F, 12, chain=2), link(S2, F, 13, carriageway, chain=3), link(F, N2, 13, carriageway, chain=3),
             link(F, E, 14, chain=4)]
        nodes = [W, J, self.N1, self.S1, F, N2, S2, E]; idx = {n: i for i, n in enumerate(nodes)}
        geo = {n: dict(geo=lonlat(n)) for n in nodes}
        ways = {10: ({'turn:lanes': value}, [W, J])}
        return rd_build.find_lanes(L, nodes, idx, rd_build.link_groups(L, True), geo, lanes_of(ways))

    def test_the_left_lane_rides_on_the_exit_ahead(self):
        found = self.find('left|through|right')
        self.assertEqual(len(found), 1)
        # ahead is the short link, chain 2; right is the near carriageway's second link
        self.assertEqual([(x['occ'], x['side'], x['mask']) for x in found[0]['exits']],
                         [((2, 0), 1, 0xc000), ((1, 1), 1, 0x2000)])

    def test_a_far_carriageway_out_of_reach_drops_the_entry(self):
        before = rd_build.find_lanes.dropped['a lane with no exit']
        self.assertEqual(self.find('left|through|right', far=(1000 + rd_build.LANE_ON_MAX + 1, 1000)), [])
        self.assertEqual(rd_build.find_lanes.dropped['a lane with no exit'], before + 1)

    def test_no_left_turn_there_either_drops_the_entry(self):
        # the far carriageway runs south too, so nothing leaves F to the left
        self.assertEqual(self.find('left|through|right', carriageway=-1), [])

    def test_the_turn_may_be_two_short_links_on(self):
        M, F = (1015, 1000), (1030, 1000)
        L = [link(W, J, 10, 1), link(J, self.S1, 11, 1, chain=1), link(J, M, 12, chain=2), link(M, F, 12, chain=2),
             link((1015, 100), M, 15, 1, chain=5), link(F, self.N2, 13, 1, chain=3), link(F, E, 14, chain=4)]
        nodes = [W, J, self.S1, M, F, (1015, 100), self.N2, E]; idx = {n: i for i, n in enumerate(nodes)}
        geo = {n: dict(geo=lonlat(n)) for n in nodes}
        found = rd_build.find_lanes(L, nodes, idx, rd_build.link_groups(L, True), geo,
                                    lanes_of({10: ({'turn:lanes': 'left|right'}, [W, J])}))
        self.assertEqual([x['mask'] for x in found[0]['exits']], [0x8000, 0x4000])

    def test_a_through_lane_is_not_looked_for_further_on(self):
        # only left and right leave J, and a through lane cannot ride on either
        L = [link(W, J, 10, 1), link(J, N, 11, chain=1), link(J, S, 12, chain=2)]
        nodes = [W, J, N, S]; idx = {n: i for i, n in enumerate(nodes)}
        geo = {n: dict(geo=lonlat(n)) for n in nodes}
        self.assertEqual(rd_build.find_lanes(L, nodes, idx, rd_build.link_groups(L, True), geo,
                                             lanes_of({10: ({'turn:lanes': 'left|through|right'}, [W, J])})), [])


class TestFork(unittest.TestCase):
    """A one-way approach from the west splits into arms a few degrees apart."""

    def find(self, value, arms, hw='motorway'):
        ends = [(1000 + round(900 * math.cos(math.radians(a))), 1000 + round(900 * math.sin(math.radians(a)))) for a in arms]
        L = [link(W, J, 10, 1)] + [link(J, p, 11 + n, 1, chain=1 + n) for n, p in enumerate(ends)]
        L = [l[:5] + (hw,) + l[6:] for l in L]
        nodes = [W, J] + ends; idx = {n: i for i, n in enumerate(nodes)}
        geo = {n: dict(geo=lonlat(n)) for n in nodes}
        found = rd_build.find_lanes(L, nodes, idx, rd_build.link_groups(L, True), geo, lanes_of({10: ({'turn:lanes': value}, [W, J])}))
        return [[x['mask'] for x in e['exits']] for e in found]

    def test_a_slip_takes_its_lane_however_little_it_turns(self):
        for value in ('through|through|slight_right', 'none|none|right'):
            self.assertEqual(self.find(value, (2, -8)), [[0xc000, 0x2000]])
        self.assertEqual(self.find('through|through;slight_right|slight_right', (2, -8)), [[0xc000, 0x6000]])
        self.assertEqual(self.find('slight_left|through|through', (9, -1)), [[0x8000, 0x6000]])

    def test_the_lanes_not_signed_to_the_slip_take_the_other_arm(self):
        # the carriageway bends left, so the slip is the straighter arm of the two
        self.assertEqual(self.find('through|through|slight_right', (20, -16)), [[0xc000, 0x2000]])

    def test_a_side_lane_does_not_take_the_arm_ahead(self):
        self.assertEqual(self.find('through|right', (7, -5)), [])

    def test_the_carriageway_is_ahead_where_the_slip_leaves_straighter(self):
        # way 11 bends left by more than the slip, way 12, turns right
        rd_build.SLIP_WAYS = frozenset({12})
        try:
            for value in ('through|through|slight_right', 'none|none|slight_right', '||slight_right'):
                self.assertEqual(self.find(value, (5, -2)), [[0xc000, 0x2000]], value)
            self.assertEqual(self.find('through|through;slight_right|slight_right', (13, -2)), [[0xc000, 0x6000]])
            self.assertEqual(self.find('slight_left|through', (5, -2)), [], 'no arm to the left of the carriageway')
            self.assertEqual(self.find('through|slight_right', (5, -2), hw='trunk'), [], 'below motorway class the straighter arm is ahead')
            rd_build.SLIP_WAYS = frozenset({10, 12})
            self.assertEqual(self.find('through|slight_right', (5, -2)), [], 'a slip that forks has no carriageway to go on')
        finally:
            rd_build.SLIP_WAYS = frozenset()

    def test_a_motorway_fork_lists_every_arm(self):
        before = rd_build.find_lanes.dropped['a motorway fork arm with no lane']
        self.assertEqual(self.find('slight_left|slight_right', (20, 0, -20)), [])
        self.assertEqual(rd_build.find_lanes.dropped['a motorway fork arm with no lane'], before + 1)
        self.assertEqual(self.find('slight_left|slight_right', (20, 0, -20), hw='trunk'), [[0x8000, 0x4000]])
        self.assertEqual(self.find('slight_left|through|slight_right', (20, 0, -20)), [[0x8000, 0x4000, 0x2000]])


class TestLaneRecord(unittest.TestCase):
    ENTRY = dict(end=1, lanes=2, exits=[dict(hops=1, side=1, mask=0x8000), dict(hops=2, side=2, mask=0x4000)])

    def test_lane_words(self):
        self.assertEqual(sec4_write.lane_words([self.ENTRY]),
                         [0xffff, 0] * 4 + [12, 1, 0xffff, 0,
                                            0xffff, 0x4000, 0x2000, 0, 0, 0, 0, 0, 0, 2,
                                            0x1028, 0x8000, 0x00ff, 0x8000, 0x1050, 0x4000, 0x00ff, 0x8000, 0])

    def test_two_entries_chain_from_the_record_start(self):
        w = sec4_write.lane_words([self.ENTRY, dict(self.ENTRY, end=2)])
        self.assertEqual(w[12], 31, 'the next entry, counted from the first word')
        self.assertEqual(w[31:33], [0xffff, 0x8000])
        self.assertEqual([(e['end'], e['lanes'], [(x['hops'], x['side'], x['mask']) for x in e['exits']])
                          for e in sec4_write.lane_entries(w, 0)],
                         [(1, 2, [(1, 1, 0x8000), (2, 2, 0x4000)]), (2, 2, [(1, 1, 0x8000), (2, 2, 0x4000)])])

    def test_path_pairs_follow_their_exit(self):
        turn = dict(hops=1, side=1, mask=0x8000, path=[(40, 0x8000)])
        w = sec4_write.lane_words([dict(end=1, lanes=2, exits=[turn, dict(hops=1, side=1, mask=0x4000, path=[(40, 0x4000)])]),
                                   self.ENTRY])
        self.assertEqual(w[22:34], [0x1028, 0x8000, 0x01ff, 0x8000, 40, 0x8000, 0x1028, 0x4000, 0x01ff, 0x8000, 40, 0x4000])
        self.assertEqual((w[34], w[12], w[35]), (0, 35, 0xffff), 'the next entry starts after the pairs and the zero')
        self.assertEqual([x['path'] for x in sec4_write.lane_entries(w, 0)[0]['exits']], [[(40, 0x8000)], [(40, 0x4000)]])

    def test_the_other_format_has_its_own_distance_tail_and_padding(self):
        fmt = next(f for f in vars(clarion_format).values() if isinstance(f, clarion_format.Format) and f.lane_dist)
        w = sec4_write.lane_words([self.ENTRY], fmt)
        self.assertEqual((w[20], w[25], w[29], w[30:]), (fmt.lane_dist, fmt.lane_tail[0], fmt.lane_tail[0], [0, 0]))

    def test_encode_puts_two_zero_words_before_the_first_list(self):
        subs = [dict(key=5), dict(key=9, lanes=[self.ENTRY])]
        self.assertEqual(sec4_write.sub_offsets(subs), [11, 28])
        rec = sec4_write.encode(dict(code=(0x8000, 0), country=352, subs=subs))
        w = struct.unpack('>%dH' % (len(rec) // 2), rec)
        self.assertEqual(w[28 + 12], 0x4000)
        self.assertEqual(w[28 + 16:28 + 18], (9, 48), 'the key, then the extended record: 46 words of chain and two zeros')
        self.assertEqual(w[46:48], (0, 0))
        self.assertEqual(list(w[48:48 + 31]), sec4_write.lane_words([self.ENTRY]))
        self.assertEqual(len(w), 48 + 31)
        self.assertEqual(sec4_write.decode(rec)['subs'][1], dict(key=9, ext=48))


class TestLaneParcel(unittest.TestCase):
    """The crossroads built the way rd_build does it, then read the way the unit does."""

    def build(self, tags, sign=None):
        L = [link(W, J, 10, 1), link(J, E, 11, chain=1), link(J, N, 12, chain=2), link(S, J, 13, chain=3)]
        if sign: L[2] = L[2][:5] + ('secondary_link',) + L[2][6:10] + (1,) + L[2][11:]
        nodes = [W, J, E, N, S]; idx = {n: i for i, n in enumerate(nodes)}
        groups = rd_build.link_groups(L, True)
        chains = rd_build.chains_of(L, idx, True, rd_build.link_ids(L, 1), groups)
        laned = rd_build.find_lanes(L, nodes, idx, groups, {n: dict(geo=lonlat(n)) for n in nodes}, lanes_of({10: (tags, [W, J])}))
        found = rd_build.find_signposts(L, nodes, idx, groups, {12: sign}, upper=True) if sign else []
        kw = dict(hws=[L[g[0]][5] for g in groups], styles=[[0x101e] * len(c) for c in chains], country=352,
                  dirs=[[L[k][10] for k in g] for g in groups])
        gs = {}
        for i, n in [s['exit'] for s in found] + [s['in_occ'] for s in laned]: gs.setdefault(i, {})[n] = 0
        fa0, _ = fa_encode.build_record(1, 96, 898, 7, 9, nodes, chains, gs=gs, **kw)
        occ = fa_encode.occurrence_words(fa_encode.build_record.last_index)
        hops = rd_build.ring_hops(fa0)
        subs = rd_build.signpost_subs(found, occ, hops)
        at = {s.pop('exit'): s for s in subs}
        for o, entries in rd_build.lane_subs(laned, occ, hops).items():
            if o not in at: at[o] = dict(key=occ[o[0]][o[1]] - 22); subs.append(at[o])
            at[o]['lanes'] = entries
        subs.sort(key=lambda s: s['key'])
        for o, Lw in zip(sorted(at, key=lambda o: at[o]['key']), sec4_write.sub_offsets(subs)): gs[o[0]][o[1]] = Lw
        fa, _ = fa_encode.build_record(1, 96, 898, 7, 9, nodes, chains, gs=gs, **kw)
        s4 = sec4_write.encode(dict(code=struct.unpack_from('>HH', fa, 0), country=352, subs=subs))
        return subs, occ, fa, s4

    def test_the_reader_returns_every_exits_lanes(self):
        subs, occ, fa, s4 = self.build({'turn:lanes': 'left|through|through;right'})
        self.assertEqual(len(subs), 1)
        self.assertEqual(sec4_check.check_pair(fa, s4), [])
        self.assertEqual(sec4_check.check_pair(fa, s4, subs), [])
        road = struct.unpack('>%dH' % (len(fa) // 2 - 22), fa[44:]); rec = struct.unpack('>%dH' % (len(s4) // 2), s4)
        j = occ[0][1] - 22
        masks = [0x8000, 0x6000, 0x2000]
        for (chain, n, out_dir), route in zip(((2, 0, 0), (1, 0, 0), (3, 1, 1)), range(3)):
            self.assertEqual(sec4_check.read_lanes(road, rec, j, 0, occ[chain][n] - 22, out_dir), (0, [(3, masks, route)]))
        self.assertEqual(sec4_check.read_lanes(road, rec, j, 0, occ[3][1] - 22, 0), (0, [(3, masks, None)]), 'no exit on that side')
        self.assertEqual(sec4_check.read_lanes(road, rec, occ[1][0] - 22, 0, j, 0), (4, []), 'no lanes on the east road')

    def test_a_wrong_mask_or_hop_is_a_problem(self):
        subs, occ, fa, s4 = self.build({'turn:lanes': 'left|through|through;right'})
        w = list(struct.unpack('>%dH' % (len(s4) // 2), s4)); E = subs and sec4_write.decode(s4)['subs'][0]['ext']
        def problems(at, value):
            v = list(w); v[E + at] = value
            return sec4_check.check_pair(fa, struct.pack('>%dH' % len(v), *v))
        self.assertTrue(any('lanes with no exit' in p for p in problems(12 + 11, 0)))
        self.assertTrue(any('steps along the ring' in p for p in problems(12 + 10, sec4_write.exit_word(9, 1))))
        self.assertTrue(any('no link on side' in p for p in problems(12 + 10, w[E + 22] ^ 0x18)))
        self.assertTrue(any('other end of its string' in p for p in problems(12 + 1, 0x8000)))
        self.assertTrue(any('one exit' in p for p in problems(12 + 9, 1)))

    def test_a_sign_and_a_lane_list_on_one_node_share_a_sub_record(self):
        # the north road becomes a signed one-way ramp, and its only lane list would hang on the same junction;
        # the ramp's record of J carries the sign, the approach's record of J the lanes
        subs, occ, fa, s4 = self.build({'turn:lanes': 'left|through;right'}, sign={'destination': 'Akranes'})
        self.assertEqual(sorted(('groups' in s, 'lanes' in s) for s in subs), [(False, True), (True, False)])
        self.assertEqual(sec4_check.check_pair(fa, s4, subs), [])
        merged = [dict(subs[0], **{k: v for k, v in subs[1].items() if k != 'key'})]
        self.assertEqual(sec4_write.sub_size(merged[0]), sec4_write.sub_size(subs[0]) + sec4_write.sub_size(subs[1]) - 17)
        rec = sec4_write.encode(dict(code=(0x8000, 0), country=352, subs=merged))
        w = struct.unpack('>%dH' % (len(rec) // 2), rec)
        self.assertEqual(sec4_check.ext_word(w, 11), 11 + w[12] - 1, 'the unit finds the word after the key, past the groups')
        self.assertEqual(sec4_write.lane_entries(w, w[sec4_check.ext_word(w, 11)])[0]['lanes'], 2)


if __name__ == '__main__':
    unittest.main()
