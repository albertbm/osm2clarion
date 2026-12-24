#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Signs on roads that leave a roundabout: the in-link list runs back round the ring and
up the road the traffic came in on.

    python3 -m unittest tests.test_ring_signs -v
"""
import struct, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import fa_encode, rd_build, sec4_check, sec4_write

# a ring driven west, south, east, north; the signed road leaves at the east node
RW, RS, RE, RN = (900, 1000), (1000, 900), (1100, 1000), (1000, 1100)
A0, A1 = (100, 1000), (840, 1000)        # the main road in from the west, in two links
LOCAL, OUT, TWIN = (1000, 100), (1900, 1000), (1900, 1100)
AKUREYRI = {'destination': 'Akureyri', 'destination:ref': '1'}


def link(a, b, way, direction=0, hw='secondary', name=None, ref=None, junction=None):
    # (from, to, length, way, name, hw, ref, maxspeed, inner, chain id, dir, junction)
    return (a, b, 100, way, name, hw, ref, None, [], way, direction, junction)


def ring(kind='ring7:trunk'):
    return [link(a, b, 40, 1, kind, junction='roundabout') for a, b in ((RW, RS), (RS, RE), (RE, RN), (RN, RW))]


def parcel(twin=True, local='secondary'):
    L = ring() + [link(A0, A1, 10, 1, 'trunk', 'Vesturlandsvegur', '1'), link(A1, RW, 10, 1, 'trunk', 'Vesturlandsvegur', '1'),
                  link(LOCAL, RS, 20, 0, local), link(RE, OUT, 50, 1, 'trunk', 'Vesturlandsvegur', '1')]
    if twin: L.append(link(TWIN, RN, 51, 1, 'trunk', 'Vesturlandsvegur', '1'))
    return L


def lonlat(p):
    return (-21.9 + p[0] * 1e-5, 64.1 + p[1] * 1e-5)


def signposts(L, nodes, idx, groups, ramps):
    """The road out to the east is signed by its own tags; ramps are {way: tags}."""
    roads = {50: [(AKUREYRI, None, rd_build.WayLine([lonlat(RE), lonlat(OUT)]))]}
    return rd_build.find_signposts(L, nodes, idx, groups, ramps, upper=True, roads=roads,
                                   geo={n: dict(geo=lonlat(n)) for n in nodes})


def lay_out(L):
    nodes = sorted({n for l in L for n in l[:2]}); idx = {n: i for i, n in enumerate(nodes)}
    groups = rd_build.link_groups(L, True)
    return nodes, idx, groups


def far_nodes(L, groups, path):
    """The node at the far end of each link of a list, walking back from the exit."""
    def node(i, n): return L[groups[i][n]][0] if n < len(groups[i]) else L[groups[i][-1]][1]
    return [node(i, far) for i, _, far in path]


def find(L, ramps=None):
    nodes, idx, groups = lay_out(L)
    found = signposts(L, nodes, idx, groups, ramps or {})
    return [far_nodes(L, groups, s['path']) for s in found], found


def build(L, ramps=None):
    nodes, idx, groups = lay_out(L)
    chains = rd_build.chains_of(L, idx, True, rd_build.link_ids(L, 1), groups)
    found = signposts(L, nodes, idx, groups, ramps or {})
    kw = dict(hws=[L[g[0]][5] for g in groups], styles=[[0x101e] * len(c) for c in chains], country=352,
              dirs=[[L[k][10] for k in g] for g in groups],
              rings=[all(L[k][11] == 'roundabout' for k in g) for g in groups])
    gs = {}
    for s in found: gs.setdefault(s['exit'][0], {})[s['exit'][1]] = 0
    fa0, _ = fa_encode.build_record(1, 96, 898, 7, 9, nodes, chains, gs=gs, **kw)
    occ = fa_encode.occurrence_words(fa_encode.LAST.index)
    subs = rd_build.signpost_subs(found, occ, rd_build.ring_hops(fa0))
    for s, Lw in zip(subs, sec4_write.sub_offsets(subs)):
        for o in gs.values():
            for n in o:
                if occ[s['exit'][0]][n] - 22 == s['key']: o[n] = Lw
    fa, _ = fa_encode.build_record(1, 96, 898, 7, 9, nodes, chains, gs=gs, **kw)
    for s in subs: del s['exit']
    s4 = sec4_write.encode(dict(code=struct.unpack_from('>HH', fa, 0), country=352, subs=subs))
    return subs, fa, s4


class TestRingLists(unittest.TestCase):
    def test_the_list_runs_back_to_the_main_road_and_past_the_ring(self):
        got, found = find(parcel())
        self.assertEqual(got[0], [RS, RW, A1, A0], 'two ring links, then the trunk road until it is far enough back')
        self.assertEqual({s['in_occ'] for s in found}, {found[0]['in_occ']}, 'every entry has the last ring link as its in link')

    def test_a_lesser_road_gets_the_next_entry(self):
        got, _ = find(parcel())
        self.assertEqual(got[1:], [[RS, LOCAL]])

    def test_roads_of_one_class_go_nearest_first(self):
        got, _ = find(parcel(local='trunk'))
        self.assertEqual([g[-1] for g in got], [LOCAL, A0])

    def test_no_list_from_the_other_carriageway_of_the_signed_road(self):
        got, _ = find(parcel())
        self.assertFalse([g for g in got if TWIN in g])

    def test_a_ring_with_no_road_in_keeps_the_one_link_list(self):
        L = ring() + [link(RE, OUT, 50, 1, 'trunk')]
        got, _ = find(L)
        self.assertEqual(got, [[RS]])

    def test_a_plain_junction_keeps_the_one_link_list(self):
        J, W, E, N = (1000, 1000), (100, 1000), (1900, 1000), (1700, 1300)
        L = [link(W, J, 10, 0, 'trunk'), link(J, E, 10, 0, 'trunk'), link(J, N, 20, 1, 'trunk_link')]
        _, found = find(L, {20: AKUREYRI})
        self.assertTrue(found)
        self.assertFalse([s for s in found if len(s.get('path', ())) > 1])


class TestRingRecord(unittest.TestCase):
    def test_the_pairs_follow_the_factory_grammar(self):
        subs, fa, s4 = build(parcel())
        entries = subs[0]['groups'][0]['entries']
        self.assertEqual(len(entries), 2)
        self.assertEqual(len({e['dir'] for e in entries}), 1, 'one in link')
        S = fa_encode.link_strings(fa); nodes = sec4_check.nodes_of(S)
        def at(ref): si, k = nodes[ref + 22]; return S[si]['pts'][k][1:3]
        first = entries[0]['pairs']
        # a node where the walk changes string is listed on both, the second time with the side it goes on to
        self.assertEqual([at(r) for _, r in first], [RS, RW, RW, A1, A0])
        self.assertEqual([f & 0x0140 for f, _ in first], [0x0040] * 4 + [0x0140])
        self.assertEqual(first[1][0] & 0x0600, 0, 'the ring is left at its west node')
        self.assertTrue(all(f & 0x0600 in (0x0200, 0x0400) for f, _ in (first[0], first[2], first[3])))
        self.assertEqual([at(r) for _, r in entries[1]['pairs']], [RS, RS, LOCAL])

    def test_the_record_passes_the_check(self):
        subs, fa, s4 = build(parcel())
        self.assertEqual(sec4_check.check_pair(fa, s4), [])
        self.assertEqual(sec4_check.check_pair(fa, s4, subs), [])

    def test_a_walk_ends_where_its_string_passes_a_node_twice(self):
        words = [[30, 40, 50, 60, 70], [100, 110]]
        # string 0 is a lollipop: its nodes 1 and 4 are one point
        path = [(1, 1, 0), (0, 4, 3), (0, 1, 0)]
        self.assertEqual(rd_build.list_pairs(path, words), rd_build.list_pairs(path[:2], words))
        self.assertEqual(rd_build.list_pairs(path, words)[-1], (sec4_write.FLAG, 60 - 22))

    def test_a_list_that_jumps_is_caught(self):
        subs, fa, _ = build(parcel())
        e = subs[0]['groups'][0]['entries'][0]
        code = struct.unpack_from('>HH', fa, 0)
        for pairs in (e['pairs'][:1] + e['pairs'][2:],                              # skips the change of string
                      [(f ^ 0x0600 if f & 0x0600 else f, r) for f, r in e['pairs']],   # sides turned round
                      e['pairs'][:-1]):                                             # no last pair
            bad = [dict(key=subs[0]['key'], groups=[dict(hdr=subs[0]['groups'][0]['hdr'], entries=[dict(e, pairs=pairs)])])]
            self.assertTrue(sec4_check.check_pair(fa, sec4_write.encode(dict(code=code, country=352, subs=bad))), pairs)


class TestRingTally(unittest.TestCase):
    def tally(self, subs, fa):
        t = sec4_check.collections.Counter()
        s4 = sec4_write.encode(dict(code=struct.unpack_from('>HH', fa, 0), country=352, subs=subs))
        sec4_check.ring_tally(fa, s4, 64.0, t)
        return t

    def test_an_exit_with_a_list_from_a_road_counts(self):
        subs, fa, _ = build(parcel())
        t = self.tally(subs, fa)
        self.assertEqual((t[sec4_check.RING_EXITS], t[sec4_check.RING_FROM_ROAD]), (1, 1))
        self.assertEqual(sec4_check.ring_problem(t), None)

    def test_one_link_lists_alone_fail(self):
        subs, fa, _ = build(parcel())
        for g in subs[0]['groups']:
            g['entries'] = [dict(e, pairs=[(sec4_write.FLAG, e['pairs'][0][1])]) for e in g['entries'][:1]]
        t = self.tally(subs, fa)
        self.assertEqual((t[sec4_check.RING_EXITS], t[sec4_check.RING_FROM_ROAD]), (1, 0))
        self.assertIn('roundabout', sec4_check.ring_problem(t))

    def test_a_ring_no_road_enters_is_not_counted(self):
        subs, fa, _ = build(ring() + [link(RE, OUT, 50, 1, 'trunk')])
        self.assertEqual(self.tally(subs, fa)[sec4_check.RING_EXITS], 0)


if __name__ == '__main__':
    unittest.main()
