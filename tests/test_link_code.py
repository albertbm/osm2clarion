# SPDX-License-Identifier: GPL-3.0-or-later
"""The link code of a one-way slip road: shape word 3's top nibble, 3 on both formats."""
import collections, os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
import clarion_format, clarion_profile, fa_encode, rd_build, rd_encode


def link(hw, d, junction=None):
    return (0, 1, 10.0, 1, 'A', hw, None, None, [], 0, d, junction)


class LinkCode(unittest.TestCase):
    def setUp(self):
        clarion_format.zone(None)     # another test may have loaded iceland's clock

    def tearDown(self):
        fa_encode.FMT = clarion_format.DEFAULT

    def words(self, fmt, **kw):
        fa_encode.FMT = fmt
        return fa_encode.shape_words([(1, 0, 1, [])], [(10, 10), (20, 20)], **kw)

    def test_slip_ways(self):
        def way(i, hw, d, a, b): return dict(id=i, hw=hw, dir=d, nodes=[[a, 64.0], [b, 64.0]])
        m = 1 / (111320 * 0.4384)                       # one metre of longitude at 64 N
        ways = [way(1, 'trunk_link', 1, 0, 70 * m), way(2, 'trunk_link', 1, 70 * m, 130 * m),   # 130 m in two pieces
                way(3, 'primary_link', 1, 1, 1 + 80 * m),                                        # 80 m on its own
                way(4, 'primary_link', 0, 2, 2 + 300 * m),                                       # long but two-way
                way(5, 'motorway_link', 0, 3, 3 + 20 * m),                                       # any motorway link
                way(6, 'primary', 1, 4, 4 + 500 * m)]
        self.assertEqual(rd_build.slip_ways(ways), {1, 2, 5})

    def test_ramp_kinds(self):
        def way(i, hw, pts, ref=None): return dict(id=i, hw=hw, dir=1, ref=ref, nodes=[[x, 64.0] for x in pts])
        ways = [way(1, 'motorway', (0, 1, 2), '1'), way(2, 'motorway', (5, 6), '4'), way(3, 'trunk', (8, 9), '50'),
                way(10, 'motorway_link', (1, 1.5)), way(11, 'motorway_link', (1.5, 2)),     # off road 1 and back on
                way(12, 'motorway_link', (0, 5)),                                          # road 1 to road 4
                way(13, 'motorway_link', (6, 8)),                                          # road 4 to the trunk road
                way(14, 'trunk_link', (9, 9.5)), way(15, 'trunk_link', (8, 8.5))]
        fa_encode.PIECES = {13: (4,), 14: (4,)}
        try:
            kinds = rd_build.ramp_kinds(ways, frozenset({10, 11, 12, 13, 14}))
        finally:
            fa_encode.PIECES = None
        self.assertEqual(kinds, {10: 'loop', 11: 'loop', 12: 'connector', 13: 'slip6', 14: 'slip6'})
        fa_encode.PIECES = {}
        try:
            self.assertEqual(rd_build.ramp_kinds(ways, frozenset({13}))[13], 'slip', 'level 4 leaves it out')
        finally:
            fa_encode.PIECES = None

    def test_road_carried_by_links(self):
        # S1 at Tychy: one ref, two motorway ways, each stopping at the links that join them
        def way(i, hw, pts, ref=None): return dict(id=i, hw=hw, dir=1, ref=ref, nodes=[[x, 64.0] for x in pts])
        ways = [way(1, 'motorway', (0, 1), 'S1'), way(2, 'motorway', (4, 5), 'S1'),
                way(10, 'motorway_link', (1, 2)), way(11, 'motorway_link', (2, 4)),   # one way
                way(12, 'motorway_link', (4, 3)), way(13, 'motorway_link', (3, 1))]   # and back
        self.assertEqual(rd_build.ramp_kinds(ways, frozenset()), {10: 'connector', 11: 'connector', 12: 'connector', 13: 'connector'})
        ways[1] = way(2, 'motorway', (1, 4, 5), 'S1')         # the road goes on by itself: a loop
        self.assertEqual(set(rd_build.ramp_kinds(ways, frozenset()).values()), {'loop'})

    def test_ramp_classes(self):
        # the factory has code 3 on classes 6 to 9 only, and codes 2 and 6 on class 2
        self.assertEqual(fa_encode.layer_class('slip6:motorway_link', 1), (6, 6))
        self.assertEqual(fa_encode.layer_class('slip:trunk_link', 1), (6, 7))
        self.assertEqual(fa_encode.layer_class('slip:trunk_link', 2), (6, 7))
        self.assertEqual(fa_encode.layer_class('connector:motorway_link', 2), (7, 2))
        self.assertEqual(fa_encode.layer_class('loop:motorway_link', 1), (7, 2))
        self.assertEqual(fa_encode.coarse_levels('slip6:motorway_link'), (5, 4))
        self.assertEqual(fa_encode.coarse_levels('loop:motorway_link'), ())

    def test_ramp_codes(self):
        rd_build.SLIP_WAYS = frozenset({1})
        try:
            self.assertEqual(rd_build.link_code(link('slip6:motorway_link', 1)), 0x3000)
            self.assertEqual(rd_build.link_code(link('connector:motorway_link', 1)), 0x2000)
            self.assertEqual(rd_build.link_code(link('loop:motorway_link', 1)), 0x6000)
        finally:
            rd_build.SLIP_WAYS = frozenset()
        self.assertEqual(rd_build.link_code(link('motorway', 1)), 0x1000, 'the factory has no class-1 link of code 0')
        self.assertEqual(rd_build.link_code(link('trunk', 1)), 0)
        self.assertEqual(self.words(clarion_format.X08_02, slip=0x2000)[3], 0x2000)
        self.assertEqual(self.words(clarion_format.X08_03, slip=0x6000)[3], 0x6004)

    def test_carriageways(self):
        m, lat = 1 / (111320 * 0.4384), 1 / 111320
        def way(i, hw, d, name, pts, **kw): return dict(id=i, hw=hw, dir=d, name=name, nodes=[[x * m, 64.0 + y * lat] for x, y in pts], **kw)
        ways = [way(1, 'trunk', 1, 'Miklabraut', [(0, 0), (300, 0)]), way(2, 'trunk', 1, 'Miklabraut', [(300, 20), (0, 20)]),
                way(3, 'trunk', -1, 'Miklabraut', [(300, 20), (600, 20)], ref='49'),     # stored against its travel
                way(4, 'trunk', 1, 'Vesturlandsvegur', [(300, 0), (600, 0)], ref='49'),  # another name, the same number
                way(5, 'trunk', 1, None, [(600, 0), (900, 0)], ref='49'),                    # nothing comes the other way
                way(6, 'primary', 1, 'Laugavegur', [(0, 500), (300, 500)]),              # a one-way street on its own
                way(7, 'primary', 1, 'Hverfisgata', [(300, 520), (0, 520)]),             # and another road beside it
                way(8, 'primary', 1, 'Sæbraut', [(0, 900), (300, 900)]), way(9, 'primary', 1, 'Sæbraut', [(0, 920), (300, 920)]),   # both run east
                way(10, 'primary', 1, 'Bústaðavegur', [(0, 1500), (300, 1500)]), way(11, 'primary', 1, 'Bústaðavegur', [(300, 1560), (0, 1560)]),   # too far apart
                way(12, 'secondary', 1, 'Suðurgata', [(0, 2000), (300, 2000)]), way(13, 'secondary', 1, 'Suðurgata', [(300, 2020), (0, 2020)]),
                way(14, 'trunk_link', 1, 'Miklabraut', [(0, 10), (300, 10)]),
                way(15, 'primary', 1, 'Hringbraut', [(0, 3000), (1000, 3000)]), way(16, 'primary', 1, 'Hringbraut', [(300, 3020), (0, 3020)]),   # a twin for a third of it
                way(17, 'primary', 0, 'Hringbraut', [(1000, 3000), (1300, 3000)])]
        self.assertEqual(rd_build.carriageways(ways), {1, 2, 3, 4, 16})
        rd_build.CARRIAGEWAYS = frozenset({1})
        try:
            self.assertEqual(rd_build.link_code(link('trunk', 1)), 0x1000)
            self.assertEqual(rd_build.link_code(link('trunk', 1)[:3] + (2,) + link('trunk', 1)[4:]), 0)
            a = ((10, 10), (20, 10), 200.0, 1, 'A', 'trunk', None, None, [], 0, 1, None)
            b = ((20, 10), (30, 10), 200.0, 2, 'A', 'trunk', None, None, [], 0, 1, None)
            self.assertEqual(rd_build.link_groups([a, b]), [[0], [1]], 'a shape ends where the divided road does')
        finally:
            rd_build.CARRIAGEWAYS = frozenset()

    def test_is_slip(self):
        rd_build.SLIP_WAYS = frozenset({7})
        try:
            self.assertTrue(rd_build.is_slip(link('primary_link', 1)[:3] + (7,) + link('primary_link', 1)[4:]))
            self.assertFalse(rd_build.is_slip(link('primary_link', 1)))
        finally:
            rd_build.SLIP_WAYS = frozenset()

    def ring_ways(self, ring=('tertiary',) * 3, arms=('tertiary', 'tertiary', 'residential'), refs=(None,) * 3):
        """A ring of three ways through A, B and C with a road coming in at each."""
        A, B, C = (0.0, 64.0), (0.001, 64.0), (0.0005, 64.001)
        def way(i, hw, pts, ref=None, junction=None): return dict(id=i, hw=hw, dir=1, ref=ref, junction=junction, nodes=[list(p) for p in pts])
        return ([way(1 + n, hw, pts, refs[n], 'roundabout') for n, (hw, pts) in enumerate(zip(ring, ((A, B), (B, C), (C, A))))]
                + [way(10 + n, hw, (p, (p[0], p[1] - 0.01 * (n + 1)))) for n, (hw, p) in enumerate(zip(arms, (A, B, C))) if hw])

    def test_ring_kinds(self):
        l2 = {'trunk', 'primary', 'tertiary'}
        def kinds(**kw): return set(rd_build.ring_kinds(self.ring_ways(**kw), l2).values())
        fa_encode.PIECES = {}
        try:
            self.assertEqual(kinds(), {'ring7'}, 'a level-2 ring')
            self.assertEqual(kinds(ring=('residential',) * 3, arms=('residential',) * 3), {'ring9'}, 'a level-1 ring')
            self.assertEqual(kinds(ring=('residential',) * 3), {'ring7'}, 'level-2 roads at two nodes lift it')
            self.assertEqual(kinds(ring=('residential',) * 3, arms=('tertiary', 'residential', None)), {'ring9'}, 'one is a dead end')
            self.assertEqual(kinds(ring=('primary',) * 3), {'ring7'}, 'level 4 leaves it out')
            fa_encode.PIECES = {1: (4,), 2: (4,), 3: (4,)}
            self.assertEqual(kinds(ring=('primary',) * 3), {'ring6'}, 'level 4 has it')
            self.assertFalse(fa_encode.RING_LEVELS)
            # two ways of the ring are on level 4 and one is not: the roads that come in decide
            fa_encode.PIECES = {1: (4,), 2: (5, 4), 10: (5, 4), 11: (4,)}
            ways = self.ring_ways(ring=('primary',) * 3, arms=('primary', 'primary', 'tertiary'))
            self.assertEqual(set(rd_build.ring_kinds(ways, l2).values()), {'ring6'})
            self.assertEqual(fa_encode.RING_LEVELS, {1: (4,), 2: (4,), 3: (4,)}, 'level 5 comes in at one node only')
            self.assertEqual(fa_encode.coarse_levels('ring6:primary', None, 'roundabout', 3), (4,))
            fa_encode.RING_LEVELS.clear()
            fa_encode.PIECES = {1: (4,), 10: (4,)}
            ways = self.ring_ways(ring=('primary',) * 3, arms=('primary', 'tertiary', 'tertiary'))
            self.assertEqual(set(rd_build.ring_kinds(ways, l2).values()), {'ring7'}, 'level 4 ends at the ring')
            self.assertEqual(fa_encode.RING_LEVELS, {1: (), 2: (), 3: ()})
        finally:
            fa_encode.PIECES = None; fa_encode.RING_LEVELS.clear()

    def test_a_ring_has_its_levels_class(self):
        # factory rings are class 6, 7 or 9 at level 1 and 6 or 7 at level 2, whatever road runs in
        for kind, want in (('ring6', (6, 6)), ('ring7', (7, 7)), ('ring9', (9, None))):
            for hw in ('trunk', 'primary', 'secondary_unnumbered', 'residential'):
                self.assertEqual(fa_encode.layer_class(kind + ':' + hw, 1)[1], want[0])
                if want[1]: self.assertEqual(fa_encode.layer_class(kind + ':' + hw, 2), (6, want[1]))
        self.assertEqual(fa_encode.layer_class('ring9:residential', 1)[0], 4, 'drawn in the layer of class 9')
        self.assertEqual(rd_build.link_code(link('ring6:trunk', 1, 'roundabout')), 0x7000)
        self.assertEqual(rd_encode.speed_of('ring7:tertiary', None, 'km/h'), rd_encode.speed_of('tertiary', None, 'km/h'))

    def test_a_shape_ends_where_two_links_do_not_meet(self):
        # a shape stores each link's end point only, so a link drawn after a gap would start at the wrong node
        def l(a, b): return (a, b, 60.0, 1, None, 'residential', None, None, [], 0, 0, None)
        A, B, D, X = (10, 10), (20, 10), (10, 20), (0, 10)
        self.assertEqual(rd_build.link_groups([l(X, A), l(A, B), l(A, D)]), [[0, 1], [2]])
        self.assertEqual(rd_build.link_groups([l(X, A), l(A, B), l(B, D)]), [[0, 1, 2]])

    def test_a_shape_ends_where_the_link_code_changes(self):
        # one chain: a one-way slip piece, a two-way piece of the same connector, a ring piece
        a = ((10, 10), (20, 10), 200.0, 1, None, 'trunk_link', None, None, [], 0, 1, None)
        b = ((20, 10), (30, 10), 60.0, 2, None, 'trunk_link', None, None, [], 0, 0, None)
        ring = ((30, 10), (40, 10), 60.0, 3, None, 'trunk_link', None, None, [], 0, 1, 'roundabout')
        rd_build.SLIP_WAYS = frozenset({1})
        try:
            self.assertEqual(rd_build.link_groups([a, b, ring]), [[0], [1], [2]])
            c = ((30, 10), (40, 10), 60.0, 2, None, 'trunk_link', None, None, [], 0, 0, None)
            self.assertEqual(rd_build.link_groups([b, c]), [[0, 1]])
            rd_build.SLIP_WAYS = frozenset({1, 2})
            self.assertEqual(rd_build.link_groups([a, b, ring]), [[0, 1], [2]])
        finally:
            rd_build.SLIP_WAYS = frozenset()

    def divided(self, gap=15.0, name='Miklabraut', hw='primary', side='tertiary', far=1):
        """Two carriageways gap metres apart, east and west, and a side road across both."""
        m, lat = 1 / (111320 * 0.4384), 1 / 111320
        def way(i, hw, d, name, pts): return dict(id=i, hw=hw, dir=d, name=name, nodes=[[x * m, 64.0 + y * lat] for x, y in pts])
        return [way(1, hw, 1, name, [(-200, 0), (0, 0), (200, 0)]),
                way(2, hw, far, name, [(200, gap), (0, gap), (-200, gap)]),
                way(3, side, 0, 'Grensásvegur', [(0, -100), (0, 0), (0, gap), (0, gap + 100)])]

    def test_inside_links(self):
        kind = lambda hw: {'primary': 4, 'tertiary': 7, 'service': 9}[hw]
        got = rd_build.inside_links(self.divided(), kind)
        self.assertEqual(len(got), 1)
        self.assertEqual(sorted(round((p[1] - 64.0) * 111320) for p in next(iter(got))), [0, 15])
        self.assertFalse(rd_build.inside_links(self.divided(gap=40.0), kind), 'too long')
        self.assertFalse(rd_build.inside_links(self.divided(far=-1), kind), 'both carriageways run east')
        self.assertFalse(rd_build.inside_links(self.divided(far=0), kind), 'the far road is two-way')
        self.assertFalse(rd_build.inside_links(self.divided(side='service'), kind), 'a service road across')
        self.assertFalse(rd_build.inside_links(self.divided(name=None), kind), 'no name to match')
        ways = self.divided(); ways[1]['name'] = 'Sæbraut'
        self.assertFalse(rd_build.inside_links(ways, kind), 'two roads, not one')

    def test_a_marked_link_cut_by_a_parcel_line_keeps_the_mark_on_both_pieces(self):
        A, B, C, D = (25.0, 60.0), (25.0003, 60.0), (25.0006, 60.0), (25.0012, 60.0)
        way = dict(id=1, nodes=[list(A), list(B), list(C), list(D)])
        cut = (25.0004, 60.0)                       # where a parcel line crosses the link from B to C
        rd_build.INSIDE = {frozenset((B, C)): frozenset({1})}
        try:
            self.assertTrue(rd_build.inside_piece(B, C, way))
            self.assertTrue(rd_build.inside_piece(B, cut, way))
            self.assertTrue(rd_build.inside_piece(cut, C, way))
            self.assertFalse(rd_build.inside_piece(A, B, way), 'the link before it')
            self.assertFalse(rd_build.inside_piece(C, (25.0009, 60.0), way), 'a piece of the link after it')
            self.assertFalse(rd_build.inside_piece(B, cut, dict(id=2, nodes=[list(A), list(D)])), 'a way with no marked link')
            loop = dict(id=3, nodes=[list(B), [25.0003, 60.001], [25.0006, 60.001], list(C)])
            self.assertFalse(rd_build.inside_piece(B, (25.0003, 60.001), loop), 'another way that meets both ends')
            # Mässvägen, Stockholm: an 18 m link of another way round the two ends of a 9 m marked one
            round_it = dict(id=4, nodes=[list(B), [25.00045, 60.00005], list(C)])
            self.assertFalse(rd_build.inside_piece(B, C, round_it), 'a short way round the same two points')
            rd_build.JOINED[1] = 5
            self.assertTrue(rd_build.inside_piece(B, C, dict(id=5, nodes=[list(A), list(B), list(C)])), 'the way it was joined into')
        finally:
            rd_build.INSIDE = {}; rd_build.JOINED.clear()

    def test_a_level_2_link_over_another_way_of_its_road_is_named_by_that_way(self):
        # a ferry drawn as two ways over each other: level 2 keeps way 1, level 1 way 2
        def l(a, b, way): return (a, b, 60.0, way, None, 'primary', '9', None, [], 0, 0, None, False)
        A, B, C = (10.0, 60.0), (10.001, 60.0), (10.002, 60.0)
        P1 = dict(nodes={'a': dict(geo=A), 'b': dict(geo=B), 'c': dict(geo=C)}, links=[l('a', 'b', 2), l('b', 'c', 2)])
        P2 = dict(nodes={'a': dict(geo=A), 'c': dict(geo=C)}, links=[l('a', 'c', 1)])
        pc = (0, 0, 0, 0)
        out, against, stats = {pc: [None, None]}, {pc: [False, False]}, collections.Counter()
        rd_build.bridge_dropped({pc: P2}, {pc: P1}, {'primary'}, out, against, stats)
        lid = rd_build.link_ids(P2['links'], 2)[0]
        self.assertEqual(out[pc], [lid, lid])
        self.assertEqual(stats['through a dropped way'], 2)

    def test_a_level_2_piece_cut_at_a_point_the_simplify_dropped_keeps_the_mark(self):
        # level 2 thins the way to its two ends and cuts it at a point of the full way
        B, mid, C = (25.0003, 60.0), (25.00045, 60.00005), (25.0006, 60.0)
        way = dict(id=1, nodes=[list(B), list(C)], full=[list(B), list(mid), list(C)])
        rd_build.INSIDE = {frozenset((B, C)): frozenset({1})}
        try:
            self.assertTrue(rd_build.inside_piece(B, mid, way))
            self.assertTrue(rd_build.inside_piece(mid, C, way))
        finally:
            rd_build.INSIDE = {}

    def test_a_link_that_ends_a_carriageway_is_the_motorway(self):
        def way(i, hw, pts, ref=None): return dict(id=i, hw=hw, dir=1, ref=ref, nodes=[[x, 64.0 + y] for x, y in pts])
        # a divided road narrows to one: carriageway 2 ends at a link onto the joint of 1 and 3
        ways = [way(1, 'motorway', [(0, 0), (1, 0)], 'S5'), way(2, 'motorway', [(0, .01), (.9, .01)], 'S5'),
                way(3, 'motorway', [(1, 0), (2, 0)], 'S5'), way(10, 'motorway_link', [(.9, .01), (1, 0)]),
                way(11, 'motorway_link', [(.2, 0), (.3, -.01), (.4, 0)]),        # off the road and back on
                way(4, 'trunk', [(5, 0), (6, 0)], '11'), way(12, 'motorway_link', [(2, 0), (5, 0)])]   # the motorway ends at an exit
        self.assertEqual(rd_build.carriageway_links(ways), {10})
        self.assertEqual((ways[3]['hw'], ways[3]['ref']), ('motorway', 'S5'))
        self.assertEqual(ways[4]['hw'], 'motorway_link')

    def test_a_motorway_that_runs_both_ways_is_a_trunk_road(self):
        def way(i, hw, d, **k): return dict(id=i, hw=hw, dir=d, nodes=[[25.0, 62.0], [25.0, 62.01]], **k)
        ways = [way(1, 'motorway', 1), way(2, 'motorway', 0), way(3, 'motorway', 0, junction='roundabout'), way(4, 'trunk', 0)]
        self.assertEqual(rd_build.two_way_motorways(ways), 1)
        self.assertEqual([w['hw'] for w in ways], ['motorway', 'trunk', 'motorway', 'trunk'])

    def test_near_cell_keeps_the_ways_in_reach_of_the_cell(self):
        x0, y0, x1, y1 = clarion_profile.cell_box('B50R050R')
        def way(i, pts): return dict(id=i, nodes=[list(p) for p in pts])
        ways = [way(1, [(x0 + 1, y0 + 1), (x0 + 2, y0 + 1)]),                    # inside
                way(2, [(x0 - 2, y0 + 1), (x0 - 0.4, y0 + 1)]),                  # ends in the margin
                way(3, [(x0 - 2, y0 + 1), (x0 - 0.6, y0 + 1)]),                  # stays outside it
                way(4, [(x1 + 3, y1 + 3), (x1 + 0.1, y1 + 0.1), (x1 + 3, y1)])]  # dips into the margin
        self.assertEqual([w['id'] for w in rd_build.near_cell(ways, 'B50R050R')], [1, 2, 4])

    def test_the_level_5_pick_passes_through_json(self):
        import json
        keep = fa_encode.level5_state()
        try:
            fa_encode.LEVEL5_ROUTES, fa_encode.PIECES = {'A1', 'S5'}, {7: (5, 4), 8: (4,), 9: ()}
            fa_encode.OFF5, fa_encode.OFF4, fa_encode.ON5 = frozenset({1}), frozenset({2, 3}), frozenset({4})
            state = json.loads(json.dumps(fa_encode.level5_state()))
            fa_encode.level5_state(dict(routes=None, pieces=None, off5=[], off4=[], on5=[]))
            self.assertIsNone(fa_encode.LEVEL5_ROUTES)
            fa_encode.level5_state(state)
            self.assertEqual(fa_encode.LEVEL5_ROUTES, {'A1', 'S5'})
            self.assertEqual(fa_encode.PIECES, {7: (5, 4), 8: (4,), 9: ()})
            self.assertEqual((fa_encode.OFF5, fa_encode.OFF4, fa_encode.ON5), ({1}, {2, 3}, {4}))
        finally:
            fa_encode.level5_state(keep)

    def test_a_shape_ends_where_the_junction_mark_changes(self):
        def l(a, b, inside): return (a, b, 60.0, 1, None, 'tertiary', None, None, [], 0, 0, None, inside)
        A, B, C, D = (10, 10), (20, 10), (30, 10), (40, 10)
        self.assertEqual(rd_build.link_groups([l(A, B, False), l(B, C, True), l(C, D, False)]), [[0], [1], [2]])
        self.assertEqual(rd_build.link_code(l(A, B, True)), 0x0200)
        self.assertEqual(rd_build.link_code(l(A, B, False)), 0)
        self.assertEqual(rd_build.link_code(l(A, B, False)[:12]), 0, 'a link made without the field')

    def test_junction_mark_word3(self):
        self.assertEqual(self.words(clarion_format.X08_03, inside=True)[3], 0x0204)
        self.assertEqual(self.words(clarion_format.X08_02, inside=True)[3], 0x0200)
        self.assertEqual(self.words(clarion_format.X08_03, slip=True, inside=True)[3], 0x3204)

    def test_qy8_word3(self):
        w = self.words(clarion_format.X08_03, slip=True)
        self.assertEqual(w[3], 0x3004)
        self.assertEqual(self.words(clarion_format.X08_03)[3], 0x0004)
        self.assertEqual(self.words(clarion_format.X08_03, ring=True, slip=True)[3], 0x7004)

    def test_qy7_word3(self):
        self.assertEqual(self.words(clarion_format.X08_02, slip=True)[3], 0x3000)
        self.assertEqual(self.words(clarion_format.X08_02)[3], 0x0000)
        self.assertEqual(self.words(clarion_format.X08_02, ring=True, slip=True)[3], 0x7000)

    def test_qy7_graph_code_is_the_shape_code(self):
        rd_build.FMT = clarion_format.X08_02; rd_build.SLIP_WAYS = frozenset({1})
        try:
            self.assertEqual(rd_build.link_code(link('primary_link', 1)), 0x3000)
        finally:
            rd_build.FMT = clarion_format.DEFAULT; rd_build.SLIP_WAYS = frozenset()


if __name__ == '__main__':
    unittest.main()
