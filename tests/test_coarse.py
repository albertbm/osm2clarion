#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Coarse road shapes, chained level-2 shapes, edge twins across parcels, and the region
road selector. Inputs are built in code; nothing here needs a card or an OSM extract."""
import contextlib
import io
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))

import clarion_format
import clarion_profile
try:
    import lev_roads                     # lev_coarse needs shapely
except ImportError:
    lev_roads = None
import fa_encode
import osm_roads
import rd_build


class TestPartBOrder(unittest.TestCase):
    def test_a_child_parcel_is_listed_by_upper_node_or_by_child_node(self):
        # stock coarse graphs: by upper node in 556 of 556 QY8 records, by child node in 419 of 419 QY7
        import clarion_format, clarion_rd, lev_graph
        refs = [(0x10, 5), (0x10, 2), (0x00, 9)]
        got = {}
        for fmt in (clarion_format.X08_03, clarion_format.X08_02):
            old, rd_build.FMT = rd_build.FMT, fmt
            try:
                b = lev_graph.pairing_record(5, (32, 896), (7, 5), 246, (1, 2), [0, 1, 2], refs, [[], [], []])
            finally:
                rd_build.FMT = old
            got[fmt.name] = [n['upper'] for n in clarion_rd.parse_part_b(b)['nodes']]
        self.assertEqual(got, {'x08-03': [2, 0, 1], 'x08-02': [2, 1, 0]})


@unittest.skipIf(lev_roads is None, 'shapely is not installed')
class TestCoarseShapes(unittest.TestCase):
    # factory words off the 2015 coarse file: named and unnamed level-4 shapes, a level-3 shape
    L4_NAMED = [0x0010, 0x8004, 0x6000, 0x0000, 0x000c, 0x0000, 0x0000, 0x0d01, 0x08cc, 0x0001,
                0x3cf9, 0x00d5, 0x1cf1, 0x00e8, 0x14ef, 0x0121]
    L4_TWO = [0x000f, 0x8003, 0x6000, 0x1000, 0x000c, 0x0000, 0x0000, 0x0d01, 0x88cc, 0x0002,
              0x2501, 0x88cc, 0x0003, 0x3501, 0x80cc]
    L3 = [0x000d, 0x0003, 0x7000, 0x0000, 0x000c, 0x0000, 0x0000, 0x0967, 0x0372, 0x016d, 0x038e,
          0x1167, 0x0388]

    def test_factory_shapes_round_trip(self):
        for words, level in ((self.L4_NAMED, 4), (self.L4_TWO, 4), (self.L3, 3)):
            s = lev_roads.decode(words, level)
            self.assertIsNotNone(s, words)
            self.assertEqual(lev_roads.encode(s, level), words)

    def test_link_end_inside_a_level4_shape(self):
        s = lev_roads.decode(self.L4_TWO, 4)
        self.assertEqual([lid for lid, _ in s['links']], [2, 3])
        self.assertEqual([len(p) for _, p in s['links']], [1, 1])

    def test_broken_flags_are_refused(self):
        bad = list(self.L4_NAMED)
        bad[12] &= ~0x0800
        self.assertIsNone(lev_roads.decode(bad, 4))

    def test_shape_writes_the_named_form(self):
        w = lev_roads.shape(4, 6, [[(10, 20), (30, 40), (50, 60)]], name_off=12)
        self.assertEqual(w[1], 0x8003)
        self.assertEqual((w[2], w[3], w[4]), (0x6000, 0, 12))
        self.assertEqual(w[7:9], [0x0800 | 10, 0x0800 | 20], 'start, y says a link header follows')
        self.assertEqual(w[9], 1, 'the link id')
        self.assertEqual(w[10] & 0xf800, 0x3800, 'first point of the link, goes on')
        self.assertEqual(w[12] & 0xf800, 0x1000, 'the last point')
        self.assertIsNotNone(lev_roads.decode(w, 4))

    def test_level4_shape_names_its_level5_link(self):
        w = lev_roads.shape(4, 4, [[(10, 20), (30, 40)]], name_off=12, ids=[7], upper=3)
        self.assertEqual(w[0] >> 13, 1, 'one more header word')
        self.assertEqual(w[5:8], [0, 0x8000 | 3, 0], 'the factory place: after word 5')
        self.assertEqual(w[8:11], [0x0800 | 10, 0x0800 | 20, 7], 'start and link id follow')
        self.assertIsNotNone(lev_roads.decode(w, 4))

    def test_direction_goes_on_every_y(self):
        along = lev_roads.shape(4, 4, [[(10, 20), (30, 40), (50, 60)]], name_off=12, ids=[7], direction=1)
        self.assertEqual(along[3], 0x1000, 'named and one-way')
        self.assertEqual([y & 0xc000 for y in (along[8], along[11], along[13])], [0x4000] * 3)
        against = lev_roads.shape(4, 4, [[(10, 20), (30, 40)]], ids=[7], direction=-1)
        self.assertEqual((against[3], against[8] & 0xc000), (0x3000, 0x8000))
        both = lev_roads.shape(4, 7, [[(10, 20), (30, 40)]], ids=[7], direction=0)
        self.assertEqual((both[3], both[8] & 0xc000, both[11] & 0xc000), (0, 0, 0), 'unnamed and two-way')
        self.assertIsNotNone(lev_roads.decode(along, 4))

    def test_a_ring_link_takes_its_graph_code(self):
        # stock coarse files: code 7 on every shape link of a code-7 graph link, named or not
        for name_off in (0xffff, 12):
            ring = lev_roads.shape(4, 4, [[(10, 20), (30, 40)]], name_off=name_off, ids=[7], direction=1, ring=True)
            self.assertEqual((ring[3], ring[8] & 0xc000), (0x7000, 0x4000))
        for fmt in (clarion_format.X08_03, clarion_format.X08_02):
            old, fa_encode.FMT = fa_encode.FMT, fmt
            try:
                self.assertEqual(lev_roads.shape(4, 4, [[(10, 20), (30, 40)]], ids=[7], direction=1, ring=True)[3], 0x7000)
            finally:
                fa_encode.FMT = old

    def test_a_run_holds_one_direction(self):
        def way(i, nodes, d=0, junction=None):
            return dict(id=i, hw='primary', ref='5', nodes=[[x, 0.0] for x in nodes], dir=d, junction=junction)
        runs = lev_roads.chains([way(1, [0, 1], 1), way(2, [1, 2], 1), way(3, [3, 2], -1), way(4, [3, 4]),
                                 way(5, [4, 5, 4.5], 1, 'roundabout')])
        got = sorted(([p[0] for p in r['nodes']], r['dir'], r['ring']) for r in runs)
        self.assertEqual(got, [([0, 1, 2, 3], 1, False), ([3, 4], 0, False), ([4, 5, 4.5], 1, True)])

    def test_a_one_way_way_does_not_join_head_on(self):
        ways = [dict(id=1, hw='primary', ref='5', nodes=[[0, 0.0], [1, 0.0]], dir=1),
                dict(id=2, hw='primary', ref='5', nodes=[[2, 0.0], [1, 0.0]], dir=1)]
        self.assertEqual(sorted([p[0] for p in r['nodes']] for r in lev_roads.chains(ways)), [[0, 1], [2, 1]])

    def test_level_3_keeps_the_class_a_road_has_on_levels_2_and_4(self):
        def cls(hw, ref='1'):
            return lev_roads.chains([dict(id=1, hw=hw, ref=ref, nodes=[(0, 0), (1, 0)])])[0]['cls']
        self.assertEqual([cls(h) for h in ('motorway', 'trunk', 'primary', 'secondary', 'tertiary')], [1, 3, 4, 5, 7])
        self.assertEqual(cls('secondary', None), 6, 'a main street with no number')
        self.assertEqual(cls('trunk_link'), 3)
        for hw in ('motorway', 'trunk', 'primary', 'secondary'):
            self.assertEqual(cls(hw), fa_encode.layer_class(hw, 2)[1], hw)

    def test_level_3_draws_ferries_in_layer_0(self):
        self.assertIn('ferry', lev_roads.LEVEL_CLASSES[3])
        cls = lev_roads.chains([dict(id=1, hw='ferry', nodes=[(0, 0), (1, 0)])])[0]['cls']
        self.assertEqual((cls, lev_roads.layer_of(cls)), (10, 0))
        unit = lev_roads.road_unit([lev_roads.shape(3, cls, [[(10, 20), (30, 40)]]), lev_roads.shape(3, 3, [[(10, 20), (30, 40)]])])
        self.assertEqual((unit[1], unit[13]), (1, 1), 'one shape in layer 0, one in layer 6')

    def test_level_3_takes_the_roads_direction(self):
        # stock coarse files: level 3 is one-way where level 4 is, 0x4000 along the drawn points
        along = lev_roads.shape(3, 4, [[(10, 20), (30, 40), (50, 60)]], direction=1)
        self.assertEqual([y & 0xc000 for y in (along[8], along[10], along[12])], [0x4000] * 3)
        both = lev_roads.shape(3, 4, [[(10, 20), (30, 40)]], direction=0)
        self.assertEqual((both[3], both[8] & 0xc000, both[10] & 0xc000), (0, 0, 0), 'unnamed and two-way is plain')
        self.assertEqual(lev_roads.shape(3, 4, [[(10, 20), (30, 40)]], direction=1, ring=True)[3], 0x7000)

    def test_layer_keeps_a_class_together(self):
        shapes = [lev_roads.shape(4, c, [[(0, 0), (9, 9)]], ids=[i]) for i, c in enumerate((5, 3, 7, 3, 10, 5), 1)]
        order = [(sh[2] >> 12, sh[-3]) for sh in lev_roads.by_layer(shapes)]
        self.assertEqual(order, [(10, 5), (3, 2), (3, 4), (5, 1), (5, 6), (7, 3)], 'layer 0 first, ids in step')

    def test_level3_has_no_link_ids(self):
        w = lev_roads.shape(3, 7, [[(1, 2), (3, 4), (5, 6)]])
        self.assertEqual(w[1], 3, 'level 3 counts points without 0x8000')
        self.assertEqual(w[3], 0x3000, 'unnamed')
        self.assertEqual(len(w), 7 + 6)
        self.assertIsNotNone(lev_roads.decode(w, 3))

    def test_record_and_road_block(self):
        shapes = [lev_roads.shape(4, 4, [[(0, 0), (100, 100)]], 12)]
        plain = lev_roads.record((0x9400, 0xc600), shapes, 352)
        w = struct.unpack('>%dH' % (len(plain) // 2), plain)
        self.assertEqual((w[2], w[7], w[20]), (0x00fa, 11, 352))
        g = 2 * w[7]
        self.assertEqual((w[g + 12], w[g + 13]), (11, 1), 'layer 6: data at dword 11, one shape')
        self.assertEqual(list(w[g + 22:g + 22 + len(shapes[0])]), shapes[0])

    def test_a_record_lists_its_background_records_countries(self):
        # stock QY7: the two lists are the same on 5,368 of 5,368 road records of levels 3 and 4
        shapes = [lev_roads.shape(4, 4, [[(0, 0), (100, 100)]], 12)]
        for codes, unit in (([752], 11), ([578, 752], 11), ([208, 616, 752], 12), ([208, 440, 616, 752], 12)):
            plain = lev_roads.record((0x9400, 0xc600), shapes, codes)
            w = struct.unpack('>%dH' % (len(plain) // 2), plain)
            self.assertEqual(w[7], unit, codes)
            self.assertEqual(lev_roads.parcel_countries(plain, 246), codes)
            g = 2 * w[7]
            self.assertEqual(list(w[g + 22:g + 22 + len(shapes[0])]), shapes[0])

    def test_a_background_record_with_no_country_leaves_the_profiles(self):
        w = [0x9400, 0xc600, 0x00fa, 0xffff, 0xffff, 0, 0, 0xffff, 0, 11, 1] + [0xffff, 0] * 4 + [0, 0xffff, 0]
        self.assertEqual(lev_roads.parcel_countries(struct.pack('>22H', *w), 352), [352])

    def test_a_graph_record_takes_the_listed_countries(self):
        import clarion_rd, lev_graph, rd_encode
        for codes in ([246], [246, 578, 752]):
            a, _ = rd_encode.build_record_edges(4, 32, 904, 3, 2, [(10, 10), (500, 500)], [(0, 1, 9000.0)], {},
                                                compress=False, class_codes=[4], speeds=[80.0], country=codes)
            self.assertEqual([c for c in clarion_rd.parse_record(a)['countries'] if c], codes)
            b = lev_graph.pairing_record(4, (32, 904), (3, 2), codes, struct.unpack_from('>HH', a), [0, 1],
                                         [(1, 0), (1, 1)], [[], []])
            self.assertEqual(len(clarion_rd.parse_part_b(b)['nodes']), 2)

    def test_a_level5_parcel_with_no_background_is_refused_by_name(self):
        shapes = [lev_roads.shape(5, 4, [[(0, 0), (100, 100)]], 12)]
        w = [0x9400, 0xc600, 0xfa0, 0xffff, 0xffff, 0, 0, 0xffff, 0, 0xffff, 0] + [0xffff, 0] * 4 + [0, 0xffff, 0]
        with self.assertRaises(SystemExit) as e:
            lev_roads.road_block(struct.pack('>22H', *w), shapes, 352, where='row 7, column 0')
        self.assertIn('row 7, column 0', str(e.exception))
        self.assertIn('0xfa0', str(e.exception))

    def test_an_all_land_level5_parcel_takes_roads(self):
        # stock all-land parcels with roads: type 0xfa, a 26-layer table after the road block
        import bg_encode, clarion_bg
        for labels in ([], [(0x68, 0x2000, 1000, 1000, 'MIDDLE')]):
            plain, _ = bg_encode.build_parcel_record(5, 32, 896, 5, 4, [], [], labels)
            w = struct.unpack_from('>22H', plain)
            self.assertEqual((w[2], w[9], w[10]), (0x00fa, 11, 26))
            shapes = [lev_roads.shape(5, 4, [[(0, 0), (100, 100)]], 12)]
            out = lev_roads.road_block(plain, shapes, 352, where='row 5, column 4')
            w = struct.unpack_from('>22H', out)
            self.assertEqual((w[2], w[7], w[20]), (0x00fa, 11, 352))
            rec = clarion_bg.parse_record(out)
            self.assertEqual((rec['gi'], rec['nlayers'], rec['layers']), (9, 26, {}))
            self.assertIn('roads', rec['sections'])
            self.assertEqual('names' in rec['sections'], bool(labels))

    def test_a_landlocked_level5_parcel_gets_its_roads(self):
        from shapely.geometry import box
        from shapely.strtree import STRtree
        import bg_tiles, clarion_bg, lev_build, lev_file
        lon0, lat0, w, h = clarion_bg.parcel_geo(5, 32, 904, 5, 4)
        cover = box(lon0, lat0, lon0 + w, lat0 + h).buffer(-w / 10)
        recs = bg_tiles.encode_level_fast(5, 32, 904, cover.buffer(5), [], STRtree([]), cover)
        D = lev_build.directory(5, 32, 904, recs)
        road = dict(id=1, hw='trunk', ref='1', name='', oneway='no',
                    nodes=[(lon0 + w * 0.2, lat0 + h * 0.3), (lon0 + w * 0.5, lat0 + h * 0.5), (lon0 + w * 0.8, lat0 + h * 0.6)])
        with contextlib.redirect_stdout(io.StringIO()):
            stats = lev_roads.build({5: [D]}, [road], (32, 904), 352, only=(5,))
        self.assertEqual(stats[5][:2], (1, 1))
        rec = clarion_bg.parse_record(lev_file.plain_of(D['rows'][5][4]))
        self.assertEqual((rec['hdr'][2], rec['gi'], rec['nlayers']), (0x00fa, 9, 26))
        self.assertIn('roads', rec['sections'])

    def test_chains_join_one_route(self):
        a = dict(id=1, hw='trunk', ref='1', nodes=[(0, 0), (1, 0)])
        b = dict(id=2, hw='trunk', ref='1', nodes=[(2, 0), (1, 0)])
        c = dict(id=3, hw='primary', ref='41', nodes=[(1, 0), (1, 1)])
        runs = lev_roads.chains([a, b, c])
        self.assertEqual(sorted(len(r['nodes']) for r in runs), [2, 3])

    def test_link_runs_chain_graph_links(self):
        def it(lid, pts, cls=4, ref='41', up=None, way=0): return (cls, ref, pts, lid, up, way, False)
        items = [it(2, [(5, 0), (9, 0)]), it(1, [(0, 0), (5, 0)]), it(3, [(9, 0), (9, 5)]),
                 it(4, [(5, 0), (5, 5)], ref='42'),            # another route at the junction
                 it(5, [(9, 5), (9, 9)], up=7),                # another level-5 link
                 it(6, [(9, 9), (9, 1)], way=1)]               # one-way
        runs = [[r[3] for r in run] for run in lev_roads.link_runs(items)]
        self.assertEqual(sorted(runs), [[1, 2, 3], [4], [5], [6]])

    def test_link_runs_take_the_next_id_at_a_fork(self):
        items = [(4, '41', [(0, 0), (5, 0)], 1, None, 0, False), (4, '41', [(5, 0), (5, 9)], 3, None, 0, False),
                 (4, '41', [(5, 0), (9, 0)], 2, None, 0, False)]
        self.assertEqual([[r[3] for r in run] for run in lev_roads.link_runs(items)], [[1, 2], [3]])

    def test_one_shape_for_a_run(self):
        w = lev_roads.shape(4, 4, [[(0, 0), (5, 0)], [(9, 0)], [(9, 5)]], ids=[1, 2, 3])
        s = lev_roads.decode(w, 4)
        self.assertEqual([lid for lid, _ in s['links']], [1, 2, 3])


class TestLevel2Chains(unittest.TestCase):
    def setUp(self):
        clarion_format.zone(None)     # another test may have loaded iceland's clock

    NODES = [(100, 100), (300, 120), (500, 300)]

    def test_ring_marker_in_header_word(self):
        chain = [(1, 0, 1, []), (2, 1, 2, [])]
        plain = fa_encode.shape_words(chain, self.NODES, 12, level=1, cls=8)
        ring = fa_encode.shape_words(chain, self.NODES, 12, level=1, cls=8, ring=True)
        self.assertEqual((plain[3], ring[3]), (0x0004, 0x7004))
        self.assertEqual(plain[:3] + plain[4:], ring[:3] + ring[4:], 'only word 3 changes')
        self.assertEqual(fa_encode.shape_words(chain, self.NODES, 12, level=2, cls=7, ring=True)[3], 0x7000,
                         'level 2 carries the code too, without the level-1 constant')


    def test_two_links_with_bends(self):
        chain = [(1, 0, 1, [(200, 110)]), (2, 1, 2, [(400, 200)])]
        w = fa_encode.shape_words(chain, self.NODES, 12, level=2, cls=7)
        self.assertEqual(w[1], 0x8005)
        self.assertEqual(w[7:11], [0x0800 | 100, 0x2800 | 100, 0x101e, 1], 'start, style, first id')
        self.assertEqual(w[11] & 0xf800, 0x5800, 'first point of the styled link')
        self.assertEqual((w[13] & 0xf800, w[14] & 0xf800), (0, 0x0800), 'link end inside the shape')
        self.assertEqual(w[15], 2, 'the second link has no style word')
        self.assertEqual(w[16] & 0xf800, 0x3800, 'first point of an unstyled link')
        self.assertEqual(w[18] & 0xf800, 0x1000, 'the last point')
        self.assertEqual(len(w), w[0])

    def test_rd_build_chains_level2(self):
        ways = [dict(id=1, hw='residential', name='A', ref=None,
                     nodes=[(-21.900 + 0.002 * i, 64.130 + 0.0004 * i) for i in range(5)])]
        parcels = rd_build.build_graphs(ways, 'B60R080R', 2, True)
        P = next(iter(parcels.values()))
        self.assertEqual(len(P['links']), 1)
        self.assertEqual(len(P['links'][0][8]), 3, 'the bends ride inside the level-2 link')

    def test_level2_keeps_both_sides_of_an_island(self):
        p, q = (-21.900, 64.130), (-21.899, 64.130)
        east = dict(id=1, hw='secondary', name='A', ref=None, dir=1, nodes=[p, q])
        west = dict(id=2, hw='secondary', name='A', ref=None, dir=1, nodes=[q, p])
        self.assertEqual(len(next(iter(rd_build.build_graphs([east, west], 'B60R080R', 2, True).values()))['links']), 1)
        west['full'] = [q, (-21.8995, 64.1301), p]
        links = next(iter(rd_build.build_graphs([east, west], 'B60R080R', 2, True).values()))['links']
        self.assertEqual(sorted(l[3] for l in links), [1, 2, 2], 'the side simplify left no point is cut at one it took')
        del west['full']; east['full'] = [p, (-21.8995, 64.1299), q]
        links = next(iter(rd_build.build_graphs([east, west], 'B60R080R', 2, True).values()))['links']
        self.assertEqual(sorted(l[3] for l in links), [1, 1, 2], 'whichever side has a point to cut at is the one cut')


    def test_level2_keeps_junctions_of_one_unit_apart(self):
        a, b, c, d = (-21.9020, 64.1300), (-21.90000, 64.13000), (-21.899995, 64.13001), (-21.8980, 64.1310)
        pc = rd_build.parcel_of(*b, 2)
        self.assertEqual(rd_build.quant(b, pc, 2), rd_build.quant(c, pc, 2))
        ways = [dict(id=1, hw='trunk', name='A', ref='1', nodes=[a, b]),
                dict(id=2, hw='primary', name='B', ref='47', nodes=[b, c]),
                dict(id=3, hw='trunk', name='A', ref='1', nodes=[c, d]),
                dict(id=4, hw='primary', name='B', ref='47', nodes=[c, (-21.8990, 64.1290)]),
                dict(id=5, hw='primary', name='B', ref='47', nodes=[b, (-21.9010, 64.1310)])]
        P = next(iter(rd_build.build_graphs(ways, 'B60R080R', 2, True).values()))
        geos = sorted(tuple(nd['geo']) for nd in P['nodes'].values())
        self.assertEqual(len(geos), 6, 'two junctions 2 m apart are two level-2 nodes')
        self.assertIn(b, geos); self.assertIn(c, geos)
        self.assertEqual(sorted(l[3] for l in P['links']), [1, 2, 3, 4, 5], 'the link between them is kept')

    def test_level2_keeps_a_dip_over_its_parcel_line(self):
        line = 772 / 12
        w = dict(id=1, hw='primary', name='A', ref='47',
                 nodes=[(-21.720, line - 0.0003), (-21.717, line + 0.00001), (-21.714, line - 0.0003)])
        pinned = rd_build.pin_crossings([w])
        self.assertIn((-21.717, line + 0.00001), pinned)
        w['nodes'] = rd_build.simplify(w['nodes'], 5, pinned)
        parcels = rd_build.build_graphs([w], 'B60R080R', 2, True)
        self.assertEqual(sorted(len(P['links']) for P in parcels.values()), [1, 2], 'a level-2 link over the line too')

    def test_a_secondary_without_a_number_is_class_6(self):
        self.assertEqual(fa_encode.road_kind('secondary', '34'), 'secondary')
        self.assertEqual(fa_encode.road_kind('primary', None), 'primary')
        for level in (1, 2):
            self.assertEqual(fa_encode.layer_class(fa_encode.road_kind('secondary', None), level), (6, 6))
            self.assertEqual(fa_encode.layer_class(fa_encode.road_kind('secondary_link', ''), level), (6, 6))


class TestEdgeTwins(unittest.TestCase):
    def setUp(self):
        rd_build.use_profile(clarion_profile.load(str(Path(__file__).resolve().parent.parent
                                                      / 'profiles' / 'iceland.toml')))

    def test_every_edge_entry_is_answered(self):
        lon_edge = -22.0 + 1.875 / 60 * 3
        a = dict(id=1, hw='residential', name='A', ref=None,
                 nodes=[(lon_edge - 0.01, 64.130), (lon_edge + 0.01, 64.131)])
        b = dict(id=2, hw='residential', name='B', ref=None,
                 nodes=[(lon_edge - 0.01, 64.1352), (lon_edge + 0.0000001, 64.1353), (lon_edge - 0.01, 64.1354)])
        parcels = rd_build.build_graphs([a, b], 'B60R080R', 1, True)
        recs = rd_build.encode_parcels(parcels, 1)
        import rd_check
        n, bad = rd_check.edge_joins([zlib_plain(r) for r in recs.values()], 1)
        self.assertGreater(n, 0)
        self.assertEqual(bad, [])

    def test_two_points_on_one_line_key_move_alike_on_both_sides(self):
        """A dead end on the line and a crossing 0.4 units north of it share a key. Both parcels
        must move the crossing to the same free key, or the road is cut there."""
        line, lat, u = -22.0 + 1.875 / 60 * 2, 64.13, rd_build.PSIZE[1][1] / 2048
        a = dict(id=1, hw='residential', name='A', ref=None, nodes=[(line - 0.004, lat - 0.0004), (line, lat)])
        y = lat + 0.4 * u
        b = dict(id=2, hw='residential', name='B', ref=None,
                 nodes=[(line - 0.004, y + 0.0003), (line + 0.004, y - 0.0003)])
        parcels = rd_build.build_graphs([a, b], 'B60R080R', 1, True)
        ends = {pc[3]: [k for l in P['links'] if l[3] == 2 for k in l[:2] if k[0] in (0, 2047)]
                for pc, P in parcels.items()}
        self.assertEqual(len(ends[1]), 1, 'the west half of B ends on the line')
        self.assertEqual(ends[1][0][0], 2047)
        self.assertEqual(ends[2], [(0, ends[1][0][1])], 'and the east half starts at the same key')
        a_end = [k for P in parcels.values() for l in P['links'] if l[3] == 1 for k in l[:2]]
        self.assertNotIn((2047, ends[1][0][1]), a_end, 'the dead end is not B\'s twin')

    def through_corner(self, heading, off, cell='B60R080R', lon=-22.0 + 1.875 / 60 * 2, lat=64.125):
        """A straight way that passes off units beside a four-parcel corner: (links, edge joins, unanswered)."""
        import math
        import rd_check
        ux, uy = (s / 2048 for s in rd_build.PSIZE[1])
        dx, dy = math.cos(math.radians(heading)), math.sin(math.radians(heading))
        ox, oy = -dy * off, dx * off
        w = dict(id=1, hw='residential', name='A', ref=None,
                 nodes=[(lon + (ox - 300 * dx) * ux, lat + (oy - 300 * dy) * uy),
                        (lon + (ox + 300 * dx) * ux, lat + (oy + 300 * dy) * uy)])
        parcels = rd_build.build_graphs([w], cell, 1, True)
        n, bad = rd_check.edge_joins([zlib_plain(r) for r in rd_build.encode_parcels(parcels, 1).values()], 1)
        return sum(len(P['links']) for P in parcels.values()), n, bad

    def test_a_road_through_a_corner_is_not_cut_in_two(self):
        """Both crossings land on the corner key, so the parcel between them had no link."""
        for heading in (10, 30, 45, 60, 80, 100, 135, 170):
            for off in (0, 0.0005, -0.0005):
                self.assertEqual(self.through_corner(heading, off), (3, 4, []), (heading, off))
        self.assertEqual(self.through_corner(45, 0, 'B58R050R', 24.9375, 60.1875), (3, 4, []))

    def test_level_2_keeps_the_road_through_a_corner_it_shares(self):
        """Level 2 reads the level-1 cut points in units four times the size, so its corner is wider."""
        import math
        lon, lat = -22.0, 64.0 + 2 / 12
        ux, uy = (s / 2048 for s in rd_build.PSIZE[1])
        for heading, off in ((10, 0.0005), (10, -0.0005), (45, 0), (100, 0.003), (135, -0.003)):
            dx, dy = math.cos(math.radians(heading)), math.sin(math.radians(heading))
            ox, oy = -dy * off, dx * off
            w = dict(id=1, hw='primary', name='A', ref='1',
                     nodes=[[lon + (ox - 900 * dx) * ux, lat + (oy - 900 * dy) * uy],
                            [lon + (ox + 900 * dx) * ux, lat + (oy + 900 * dy) * uy]])
            rd_build.pin_crossings([w])
            parcels = rd_build.build_graphs([w], 'B60R080R', 2, True)
            sides = sorted(nd['edge'] for P in parcels.values() for nd in P['nodes'].values() if nd['edge'])
            self.assertEqual(sum(len(P['links']) for P in parcels.values()), 3, (heading, off))
            self.assertIn(sides, (['bottom', 'left', 'right', 'top'],), (heading, off))

    def test_a_road_over_the_top_line_at_a_corner_is_a_top_crossing(self):
        """It runs north half a thousandth of a unit west of the corner and never crosses the other line."""
        lon, lat = -22.0 + 1.875 / 60 * 2, 64.125
        ux, uy = (s / 2048 for s in rd_build.PSIZE[1])
        w = dict(id=1, hw='residential', name='A', ref=None,
                 nodes=[(lon - 0.0005 * ux, lat - 300.5 * uy), (lon - 0.0005 * ux, lat + 300.5 * uy)])
        parcels = rd_build.build_graphs([w], 'B60R080R', 1, True)
        sides = {pc[2]: [nd['edge'] for k, nd in P['nodes'].items() if k[1] in (0, 2047)] for pc, P in parcels.items()}
        self.assertEqual(sides, {5: ['top'], 6: ['bottom']})
        runs = rd_build.cut(w['nodes'], 1)
        self.assertEqual([pc[2:] for pc, _ in runs], [(5, 1), (6, 1)], 'both halves west of the line')
        self.assertAlmostEqual((lon - runs[1][1][0][0]) / ux, 1.0, 6, 'one unit west of the corner')

    def test_a_crossing_beside_a_corner_keeps_its_twin(self):
        lon, lat, u = -22.0 + 1.875 / 60 * 3, 64.125, 1.875 / 60 / 2048
        w = dict(id=1, hw='secondary', name='A', ref='26',
                 nodes=[(lon - 0.3 * u - 0.001, lat - 0.002), (lon - 0.3 * u + 0.001, lat + 0.002)])
        parcels = rd_build.build_graphs([w], 'B60R080R', 1, True)
        self.assertEqual(sum(len(P['links']) for P in parcels.values()), 3, 'the clipped parcel keeps its piece')
        import rd_check
        n, bad = rd_check.edge_joins([zlib_plain(r) for r in rd_build.encode_parcels(parcels, 1).values()], 1)
        self.assertEqual((n, bad), (4, []))

    def test_ring_parcels_are_built_but_not_written(self):
        x0 = -28.0
        w = dict(id=1, hw='residential', name='A', ref=None, nodes=[(x0 + 0.01, 64.13), (x0 - 0.01, 64.13)])
        parcels = rd_build.build_graphs([w], 'B60R080R', 1, True)
        self.assertEqual(sorted(P['ring'] for P in parcels.values()), [False, True])
        self.assertEqual(len(rd_build.encode_parcels(parcels, 1)), 1)


def zlib_plain(rec):
    import zlib
    return zlib.decompress(rec[1])


class TestAreaRoads(unittest.TestCase):
    def test_keep(self):
        k = osm_roads.keep
        self.assertIsNone(k({'highway': 'residential'}))
        self.assertIsNone(k({'highway': 'service', 'name': 'Skúlagata'}))
        self.assertEqual(k({'highway': 'service'}), 'service, unnamed')
        self.assertEqual(k({'highway': 'service', 'name': 'X', 'service': 'parking_aisle'}), 'service=parking_aisle')
        self.assertEqual(k({'highway': 'footway'}), 'not a road class')
        self.assertEqual(k({'highway': 'residential', 'access': 'private'}), 'closed to cars')

    def test_oneway(self):
        self.assertEqual(osm_roads.oneway({'oneway': 'yes'}), 1)
        self.assertEqual(osm_roads.oneway({'oneway': '-1'}), -1)
        self.assertEqual(osm_roads.oneway({'junction': 'roundabout'}), 1)
        # OSM: junction=circular implies oneway=yes, as junction=roundabout does
        self.assertEqual(osm_roads.oneway({'junction': 'circular'}), 1)
        self.assertEqual(osm_roads.oneway({'junction': 'circular', 'oneway': 'no'}), 0)
        self.assertEqual(osm_roads.oneway({}), 0)
        self.assertEqual(osm_roads.oneway({'oneway': 'true'}), 1)
        self.assertEqual(osm_roads.oneway({'junction': 'roundabout', 'oneway': 'no'}), 0)
        self.assertEqual(osm_roads.oneway({'highway': 'motorway'}), 1)
        self.assertEqual(osm_roads.oneway({'highway': 'motorway_link', 'oneway': 'no'}), 0)
        self.assertEqual(osm_roads.oneway({'highway': 'trunk', 'oneway': 'reversible'}), 0)

    def test_oneway_dir_is_the_shared_function(self):
        d = osm_roads.oneway_dir
        self.assertEqual(d('-1', None, None), -1)
        self.assertEqual(d(None, 'roundabout', None), 1)
        self.assertEqual(d(None, None, 'motorway'), 1)
        self.assertEqual(d('no', 'roundabout', None), 0, 'an explicit no overrides the roundabout')
        self.assertEqual(d(True, None, None), 1, 'a legacy collapsed bool reads as oneway=yes/absent')
        self.assertEqual(d(False, 'roundabout', None), 0, 'same legacy bool loses the roundabout implication')
        self.assertEqual(fa_encode.style_word(50, oneway=True), 0x0029)

    def test_clip_keeps_points_and_adds_crossings(self):
        inside = lambda p: p[0] < 10
        cross = lambda a, b: (10.0, a[1] + (b[1] - a[1]) * (10 - a[0]) / (b[0] - a[0]))
        pts = [(0, 0), (5, 0), (15, 0), (20, 0), (5, 5), (6, 5)]
        self.assertEqual(osm_roads.clip(pts, inside, cross), [pts], 'a way that comes back is not cut')
        self.assertEqual(osm_roads.clip(pts[:4], inside, cross), [[(0, 0), (5, 0), (10.0, 0.0)]])
        runs = osm_roads.clip(pts[2:], inside, cross)
        self.assertEqual(runs[0][0][0], 10.0)
        self.assertEqual(runs[0][1:], [(5, 5), (6, 5)])
        self.assertEqual(osm_roads.clip([(11, 0), (12, 0)], inside, cross), [])


class TestSealSeams(unittest.TestCase):
    def record(self, far):
        import lev_file, lev_graph, rd_encode
        nodes, links = [(0, 700), (500, 500)], [(0, 1, 50.0)]
        a, _ = rd_encode.build_record_edges(4, 32, 896, 0, 1, nodes, links, {0: (0xe000, far)}, compress=False,
                                            class_codes=[3], speeds=[50.0], country=246, dirs=[0], ids=[1], node_flags=[0, 0],
                                            link_w4=[0], tops=[None])
        b = lev_graph.pairing_record(4, (32, 896), (0, 1), 246, (1, 2), [0, 1], [(0, 0), (0, 1)], [[(1, 0, 1), (far, 0, 2)], [(0, 0, 0)]])
        return lev_file.rawrec(a, b)

    def test_an_edge_entry_into_a_cut_parcel_takes_the_missing_parcel_index(self):
        import clarion_rd, lev_graph
        D = dict(rows=[[None, self.record(5)]], cols=2)
        st = lev_graph.seal_seams({4: D}, {4: set()}, {4: {(0, 0)}})
        self.assertEqual(st['L4 entries'], 1)
        a, b = D['rows'][0][1]['raw']
        pa, pb = clarion_rd.parse_record(a), clarion_rd.parse_part_b(b)
        edge = pa['nodes'][0]['entries'][1]
        self.assertEqual(edge['other'] & 0x3fff, 0x3fff)
        self.assertEqual(edge['cls'] & 0xe000, 0xe000)
        self.assertEqual(pb['nodes'][0]['entries'][1][0], 0x3fff)

    def test_the_area_check_accepts_that_edit_and_no_other(self):
        import card_check, lev_graph
        D = dict(rows=[[None, self.record(5)]], cols=2)
        orig = D['rows'][0][1]
        lev_graph.seal_seams({4: D}, {4: set()}, {4: {(0, 0)}})
        self.assertTrue(card_check.seam_only(D['rows'][0][1], orig))
        self.assertFalse(card_check.seam_only(self.record(6), orig))

    def test_an_edge_entry_into_a_kept_parcel_is_left_alone(self):
        import lev_graph
        D = dict(rows=[[None, self.record(5)]], cols=2)
        before = D['rows'][0][1]['raw']
        self.assertFalse(lev_graph.seal_seams({4: D}, {4: set()}, {4: set()}))
        self.assertEqual(D['rows'][0][1]['raw'], before)


class TestSealOverTheCutCells(unittest.TestCase):
    """lev_add_roads seals towards the cells road_strip cut, which in area mode are the area's."""
    AREA, OTHER = 'B58R058R', 'B58R050R'      # level-4 columns 0 and 1 of the directory below

    def lev(self):
        import clarion_format
        rec = TestSealSeams.record(self, 5)     # in column 1, with an edge entry west into column 0
        D = dict(box=(176, 88, 936, 1024), cols=11, rows=[[None, rec] + [None] * 9])   # one row of 88 meshes, 11 columns of 8
        return dict(fmt=clarion_format.DEFAULT, sections=[dict(id=1, levels=[]), dict(id=2, levels=[dict(level=4, typ=0, dirs=[D])])])

    def sealed(self, cells):
        import lev_add_roads
        return lev_add_roads.seal(self.lev(), {4: dict(rows=[None], cols=11)}, cells)['L4 entries']

    def test_a_kept_parcel_beside_the_area_is_sealed(self):
        self.assertEqual(self.sealed([self.AREA]), 1)

    def test_a_parcel_inside_the_cells_is_taken_for_cut(self):
        self.assertEqual(self.sealed([self.AREA, self.OTHER]), 0)

    def test_the_cells_come_from_the_command_line(self):
        import lev_add_roads
        seen = {}
        old = lev_add_roads.add
        lev_add_roads.add = lambda src, out, P, ways, l2_tiles=(), cells=None: seen.update(cells=cells) or ({3: (0,) * 4, 4: (0,) * 4, 5: (0,) * 4}, 0)
        self.addCleanup(setattr, lev_add_roads, 'add', old)
        with tempfile.TemporaryDirectory() as d:
            roads = os.path.join(d, 'roads.json')
            with open(roads, 'w') as f:
                f.write('[]')
            with contextlib.redirect_stdout(io.StringIO()):
                lev_add_roads.main(['--profile', 'finland', '--cells', self.AREA, 'in.DAT', 'out.DAT', roads])
                self.assertEqual(seen['cells'], [self.AREA])
                lev_add_roads.main(['--profile', 'finland', 'in.DAT', 'out.DAT', roads])
                self.assertIsNone(seen['cells'])


class TestQuantClamp(unittest.TestCase):
    def test_a_node_is_clamped_inside_unless_a_neighbour_uses_it(self):
        import clarion_bg, lev_graph
        lon0, lat0, w, h = clarion_bg.parcel_geo(4, 32, 904, 20, 29)
        near_east = (lon0 + w * 2047.6 / 2048, lat0 + h * 0.5)
        self.assertEqual(lev_graph.quant(4, (20, 29), near_east, (32, 904), set())[0], 2046)
        self.assertEqual(lev_graph.quant(4, (20, 29), near_east, (32, 904), {(1, 0)})[0], 2047)
        self.assertEqual(lev_graph.quant(4, (20, 29), near_east, (32, 904), {(-1, 0)})[0], 2046)
        near_south = (lon0 + w * 0.5, lat0 + h * 0.1 / 2048)
        self.assertEqual(lev_graph.quant(4, (20, 29), near_south, (32, 904), set())[1], 1)
        self.assertEqual(lev_graph.quant(4, (20, 29), near_south, (32, 904), {(0, -1)})[1], 0)

    def test_shape_points_keep_the_whole_range(self):
        import clarion_bg, lev_graph
        lon0, lat0, w, h = clarion_bg.parcel_geo(4, 32, 904, 20, 29)
        self.assertEqual(lev_graph.quant(4, (20, 29), (lon0 + w * 2047.9 / 2048, lat0), (32, 904)), (2047, 0))


class TestCollapse(unittest.TestCase):
    def test_merge_stops_at_the_longest_length_word(self):
        import lev_graph
        def link(a, b):
            return dict(a=a, b=b, length=40000.0, cls=1, speed=90.0, direction=0, parcel=(0, 0),
                        child=(0, 0), next_a=b, next_b=a, pa=(0, 0), pb=(0, 0))
        per = {(0, 0): [link(1, 2), link(2, 3), link(3, 4)]}
        lev_graph.collapse(per)
        self.assertEqual(sorted(l['length'] for l in per[(0, 0)]), [40000.0, 80000.0])


    def test_a_one_way_link_does_not_join_a_two_way_one(self):
        # stock QY8 B50R068R: a level-4 link and its end level-2 links are of one kind, 8,616 of 8,616
        import lev_graph
        def link(a, b, d):
            return dict(a=a, b=b, length=100.0, cls=5, speed=50.0, direction=d, parcel=(0, 0),
                        child=(0, 0), next_a=b, next_b=a, pa=(0, 0), pb=(0, 0))
        per = {(0, 0): [link(1, 2, 0), link(2, 3, 1), link(3, 4, 1), link(4, 5, 0)]}
        lev_graph.collapse(per)
        self.assertEqual(sorted((l['direction'], l['length']) for l in per[(0, 0)]), [(0, 100.0), (0, 100.0), (1, 200.0)])

    def test_level_4_keeps_the_node_where_a_level_2_shape_ends(self):
        # factory: no level-4 node inside a level-2 shape (0 of 20,873 on QY7, 0 of 27,272 on
        # QY8); a shape end inside a parcel keeps its node on 49% and 64%; a parcel line is joined over
        import lev_graph
        A, B, C, D = ((0, 0), 1), ((0, 0), 2), ((0, 0), 3), ((0, 0), 4)
        E = ('edge', 2048, 100); F = ((0, 1), 0)
        def link(a, b, shape):
            return dict(a=a, b=b, length=100.0, cls=3, speed=80.0, direction=0, parcel=(0, 0), shape=shape,
                        child=(0, 0), next_a=b, next_b=a, pa=(0, 0), pb=(0, 0), up=frozenset({4}))
        make = lambda: {(0, 0): [link(A, B, 's1'), link(B, C, 's1'), link(C, D, 's2'), link(D, E, 's2'), link(E, F, 's3')]}
        per = make(); lev_graph.collapse(per, 4)
        self.assertEqual(sorted((l['a'], l['b']) for l in per[(0, 0)]), [(A, C), (C, F)])
        per = make(); lev_graph.collapse(per, 5)
        self.assertEqual([(l['a'], l['b']) for l in per[(0, 0)]], [(A, F)])

    def test_no_join_leaves_two_links_between_one_pair_of_nodes(self):
        # the two sides of a split road between junctions 1 and 3; stock QY8 levels 4 and 5 have
        # no two links between one pair of nodes (0 in 1,398,594 and 194,588 link ends)
        import lev_graph
        def link(a, b, d, shape):
            return dict(a=((0, 0), a), b=((0, 0), b), length=100.0, cls=3, speed=80.0, direction=d, parcel=(0, 0),
                        shape=shape, child=(0, 0), next_a=b, next_b=a, pa=(0, 0), pb=(0, 0))
        for level in (4, 5):
            per = {(0, 0): [link(0, 1, 0, 'in'), link(1, 2, 1, 'east'), link(2, 3, 1, 'east'), link(3, 4, 1, 'west'),
                            link(4, 1, 1, 'west'), link(3, 9, 0, 'out')]}
            lev_graph.collapse(per, level)
            pairs = [frozenset((l['a'], l['b'])) for l in per[(0, 0)]]
            self.assertEqual(len(pairs), len(set(pairs)), 'level %d' % level)
            self.assertEqual(sorted(l['length'] for l in per[(0, 0)]), [100.0, 100.0, 100.0, 100.0, 200.0])

    def test_a_ring_link_does_not_join_the_road_through_it(self):
        import lev_graph
        def link(a, b, w4):
            return dict(a=a, b=b, length=100.0, cls=5, speed=50.0, direction=1, w4=w4, parcel=(0, 0),
                        child=(0, 0), next_a=b, next_b=a, pa=(0, 0), pb=(0, 0))
        per = {(0, 0): [link(1, 2, 0x0002), link(2, 3, 0x7002), link(3, 4, 0x7004), link(4, 5, 0x3002), link(5, 6, 0x3002)]}
        lev_graph.collapse(per)
        self.assertEqual(sorted((l['w4'] >> 12, l['length']) for l in per[(0, 0)]), [(0, 100.0), (3, 200.0), (7, 200.0)])


if __name__ == '__main__':
    unittest.main()


class TestLevel5OnePiece(unittest.TestCase):
    """Factory level 5 is one piece but for a few islands: 36,320 of 36,432 nodes on QY7 and
    82,360 of 82,538 on QY8 are in the largest part."""

    def setUp(self):
        self.old = fa_encode.LEVEL5_ROUTES, fa_encode.PIECES, fa_encode.OFF5

    def tearDown(self):
        fa_encode.LEVEL5_ROUTES, fa_encode.PIECES, fa_encode.OFF5 = self.old

    def way(self, wid, ref, pts, hw='trunk'):
        return dict(id=wid, hw=hw, ref=ref, nodes=[list(p) for p in pts])

    def test_a_far_stretch_of_a_route_stays_on_level_4(self):
        ways = [self.way(1, '1', [(0, 60), (1, 60)]), self.way(2, '1', [(1, 60), (2, 60)]),
                self.way(3, '1', [(5, 60), (5.01, 60)]),            # the same number, joined to nothing
                self.way(4, '100', [(1, 60), (1, 62)], 'primary')]
        fa_encode.pick_level5(ways, share=0.3)
        self.assertEqual(fa_encode.coarse_levels('trunk', '1', None, 1), (5, 4))
        self.assertEqual(fa_encode.coarse_levels('trunk', '1', None, 3), (4,))
        self.assertEqual(fa_encode.coarse_levels('primary', '100', None, 4), (4,))

    def test_a_ferry_that_joins_no_level_5_road_stays_on_level_4(self):
        ways = [self.way(1, '1', [(0, 60), (2, 60)]), self.way(2, '100', [(2, 60), (2, 62)], 'primary'),
                self.way(3, None, [(2, 62), (2.1, 62)], 'ferry'), self.way(4, None, [(0, 60), (0, 59.9)], 'ferry')]
        fa_encode.pick_level5(ways, share=0.3)
        self.assertEqual(fa_encode.coarse_levels('ferry', None, None, 3), (4,))
        self.assertEqual(fa_encode.coarse_levels('ferry', None, None, 4), (5, 4))

    def test_a_short_motorway_of_another_number_between_two_level_5_roads_goes_up(self):
        # the through carriageway of a junction numbered on its own, and a long road that is not
        ways = [self.way(1, 'A1', [(0, 60), (1, 60)], 'motorway'), self.way(2, 'A1', [(1.01, 60), (2, 60)], 'motorway'),
                self.way(3, 'S9', [(1, 60), (1.01, 60)], 'motorway'),
                self.way(4, 'S8', [(0, 60), (1, 61), (2, 60)], 'motorway')]
        fa_encode.pick_level5(ways, share=0.3)
        self.assertEqual(fa_encode.coarse_levels('motorway', 'S9', None, 3), (5, 4))
        self.assertEqual(fa_encode.coarse_levels('motorway', 'S8', None, 4), (4,))
        fa_encode.ON5 = frozenset()

    def test_a_short_trunk_of_another_number_between_two_level_5_roads_goes_up(self):
        # route 25 ends at a roundabout 0.4 km short of E6; OSM numbers the piece between E 6.05 alone
        ways = [self.way(1, 'E6', [(0, 60), (0, 60.5), (0, 61)], 'motorway'), self.way(2, '25', [(0.01, 60.5), (1, 60.5)], 'trunk'),
                self.way(3, 'E 6.05', [(0, 60.5), (0.01, 60.5)], 'trunk'),
                self.way(4, '120', [(0, 60), (0.005, 60.2), (0, 60.4)], 'primary'),
                self.way(5, '9', [(1, 60.5), (3, 60.5)], 'primary')]
        fa_encode.pick_level5(ways, share=0.5)
        self.assertEqual(fa_encode.coarse_levels('trunk', 'E 6.05', None, 3), (5, 4))
        self.assertEqual(fa_encode.coarse_levels('primary', '120', None, 4), (4,))
        fa_encode.ON5 = frozenset()

    def test_two_large_parts_both_stay(self):
        ways = [self.way(1, '1', [(0, 60), (2, 60)]), self.way(2, '1', [(5, 60), (6, 60)])]
        fa_encode.pick_level5(ways, share=1.0)
        self.assertEqual(fa_encode.OFF5, frozenset())

    def test_a_long_ferry_that_lands_on_no_level_5_road_stays_on_level_4(self):
        ways = [self.way(1, '1', [(0, 60), (2, 60)]), self.way(2, '100', [(2, 60), (2, 62)], 'primary'),
                self.way(3, None, [(2, 62), (20, 62)], 'ferry')]            # longer than every road together
        fa_encode.pick_level5(ways, share=0.3)
        self.assertEqual(fa_encode.coarse_levels('ferry', None, None, 3), (4,))
        self.assertEqual(fa_encode.coarse_levels('trunk', '1', None, 1), (5, 4))


class TestLevel5Order(unittest.TestCase):
    """Factory level 5 falls with the class: motorway and trunk km are on it at 79% (QY7) and 84%
    (QY8) of their level-4 km, the next class at 18 and 25%. Its share of the level-4 road km is
    43 and 46%, ferries left out."""

    def setUp(self):
        self.old = fa_encode.LEVEL5_ROUTES, fa_encode.PIECES, fa_encode.OFF5, fa_encode.OFF4

    def tearDown(self):
        fa_encode.LEVEL5_ROUTES, fa_encode.PIECES, fa_encode.OFF5, fa_encode.OFF4 = self.old

    def way(self, wid, ref, pts, hw='primary'):
        return dict(id=wid, hw=hw, ref=ref, nodes=[list(p) for p in pts])

    def test_a_trunk_route_goes_before_a_primary_with_a_lower_number(self):
        ways = [self.way(1, '22', [(0, 60), (1, 60)]), self.way(2, '30', [(1, 60), (2, 60)]),
                self.way(3, '41', [(2, 60), (3, 60)], 'trunk')]
        fa_encode.pick_level5(ways, share=0.3)
        self.assertEqual(fa_encode.LEVEL5_ROUTES, {'41'})

    def test_a_route_is_of_the_class_most_of_it_has(self):
        ways = [self.way(1, '22', [(0, 60), (1, 60)]), self.way(2, '30', [(1, 60), (1.1, 60)], 'trunk'),
                self.way(3, '30', [(1.1, 60), (2, 60)])]
        self.assertEqual(fa_encode.route_class(ways[1:]), 4)
        fa_encode.pick_level5(ways, share=0.3)
        self.assertEqual(fa_encode.LEVEL5_ROUTES, {'22'})

    def test_motorway_and_trunk_are_one_tier_in_number_order(self):
        ways = [self.way(1, '3', [(0, 60), (1, 60)], 'trunk'), self.way(2, '9', [(1, 60), (2, 60)], 'motorway'),
                self.way(3, '5', [(2, 60), (3, 60)])]
        fa_encode.pick_level5(ways, share=0.3)
        self.assertEqual(fa_encode.LEVEL5_ROUTES, {'3'})

    def test_an_e_road_by_int_ref_goes_first(self):
        # Finland: E4 from Keminmaa to Tornio is ref=29, int_ref=E 4; road 2 has the lower number
        ways = [self.way(1, 'E 4', [(0, 60), (1, 60)], 'trunk'), self.way(2, '29', [(1, 60), (2, 60)], 'trunk'),
                self.way(3, '2', [(2, 60), (4, 60)], 'trunk'), self.way(4, '29', [(2, 60), (2, 62)], 'trunk')]
        ways[1]['int_ref'] = 'E 4;E 8'
        fa_encode.pick_level5(ways, share=0.2)
        self.assertEqual(fa_encode.way_routes(ways[1]), ['29', 'E4', 'E8'])
        self.assertEqual(fa_encode.LEVEL5_ROUTES, {'E4'})
        self.assertEqual(fa_encode.coarse_levels('trunk', '29', None, 2), (5, 4), 'to the border with the E-road')
        self.assertEqual(fa_encode.coarse_levels('trunk', '29', None, 4), (4,), 'road 29 where it is no E-road')
        self.assertEqual(fa_encode.coarse_levels('trunk', '2', None, 3), (4,))
        self.assertEqual(dict(fa_encode.way_levels(ways))[2], [5, 4])
        fa_encode.ON5 = frozenset()

    def test_an_e_road_goes_before_a_better_class(self):
        # the 2014 card has class-4 E-road km on level 5 like the rest: 102 of 103 km in Finland
        ways = [self.way(1, '93', [(0, 60), (1, 60)]), self.way(2, '3', [(1, 60), (4, 60)], 'trunk')]
        ways[0]['int_ref'] = 'E 45'
        fa_encode.pick_level5(ways, share=0.2)
        self.assertEqual(fa_encode.LEVEL5_ROUTES, {'E45'})
        fa_encode.ON5 = frozenset()

    def test_a_route_the_profile_names_goes_first(self):
        ways = [self.way(1, '3', [(0, 60), (1, 60)], 'trunk'), self.way(2, '92', [(1, 60), (2, 60)]),
                self.way(3, '5', [(2, 60), (4, 60)], 'trunk')]
        old, fa_encode.LEVEL5_FIRST = fa_encode.LEVEL5_FIRST, frozenset({'92'})
        try:
            fa_encode.pick_level5(ways, share=0.4)
        finally:
            fa_encode.LEVEL5_FIRST = old
        self.assertEqual(fa_encode.LEVEL5_ROUTES, {'92', '3'})

    def test_int_ref_adds_only_e_numbers_once(self):
        self.assertEqual(fa_encode.way_routes(dict(ref='E 6', int_ref='E 6; AH1')), ['E6'])
        self.assertEqual(fa_encode.way_routes(dict(ref='29', int_ref='E 04;E 8')), ['29', 'E4', 'E8'])
        self.assertEqual(fa_encode.way_routes(dict(ref=None, int_ref='E 18')), ['E18'])
        self.assertEqual(fa_encode.way_routes(dict(ref='4;13')), ['4', '13'])

    def test_ferries_take_none_of_the_share(self):
        ways = [self.way(1, '1', [(0, 60), (1, 60)], 'trunk'), self.way(2, '2', [(1, 60), (2, 60)], 'trunk'),
                self.way(3, '3', [(2, 60), (3, 60)], 'trunk'), self.way(4, '4', [(3, 60), (4, 60)], 'trunk'),
                self.way(5, None, [(0, 60), (0, 20)], 'ferry')]            # lands on road 1, far longer than the roads
        km5, km4 = fa_encode.pick_level5(ways, share=0.5)
        self.assertEqual(fa_encode.LEVEL5_ROUTES, {'1', '2'}, 'half of the road km, whatever the ferry is')
        self.assertEqual(fa_encode.coarse_levels('ferry', None, None, 5), (5, 4), 'it lands on a level-5 road')
        self.assertGreater(km5, 0.9 * km4, 'the km handed back count the ferry')


class TestNoLiftedStubs(unittest.TestCase):
    """A lifted road may not stop where the road goes on: 2 of 640 lifted dead ends do on the
    QY7 factory tiles, and 0.03% (QY7) and 0.4% (QY8) of level-4 nodes have one link."""

    def setUp(self):
        self.old = fa_encode.LEVEL5_ROUTES, fa_encode.PIECES, fa_encode.OFF5, fa_encode.OFF4

    def tearDown(self):
        fa_encode.LEVEL5_ROUTES, fa_encode.PIECES, fa_encode.OFF5, fa_encode.OFF4 = self.old

    def way(self, wid, ref, pts, hw='primary'):
        return dict(id=wid, hw=hw, ref=ref, nodes=[list(p) for p in pts])

    def roads(self, tail):
        # road 1 west to east, road 50 north off it in two ways, then a street going on
        return [self.way(1, '1', [(0, 60), (1, 60), (2, 60)], 'trunk'),
                self.way(2, '50', [(1, 60), (1, 60.001)]), self.way(3, '50', [(1, 60.001), (1, 60 + tail)]),
                self.way(4, None, [(1, 60 + tail), (1, 61)], 'residential')]

    def test_a_short_stub_comes_off_back_to_the_junction(self):
        ways = self.roads(0.002)
        self.assertEqual(fa_encode.stubs(ways[:3], ways), {2, 3})
        fa_encode.pick_level5(ways)
        self.assertEqual(fa_encode.coarse_levels('primary', '50', None, 3), ())
        self.assertTrue(fa_encode.coarse_levels('trunk', '1', None, 1))

    def test_a_long_spur_stays(self):
        ways = self.roads(0.5)
        self.assertEqual(fa_encode.stubs(ways[:3], ways), set())

    def test_a_real_dead_end_stays(self):
        ways = self.roads(0.002)[:3]
        self.assertEqual(fa_encode.stubs(ways, ways), set())

    def test_a_ferry_and_the_road_to_it_stay(self):
        ways = self.roads(0.002)[:3] + [self.way(4, None, [(1, 60.002), (1, 60.1)], 'ferry'),
                                         self.way(5, None, [(1, 60.1), (1, 60.2)], 'residential')]
        self.assertEqual(fa_encode.stubs(ways[:4], ways), set())


class TestCoarseRank(unittest.TestCase):
    def test_a_level_4_link_off_level_5_ranks_one(self):
        # factory QY7: 719,740 level-4 ends carry 1 against 721,376 with no level above; level 5 all 0
        import lev_graph
        self.assertEqual(lev_graph.length_top(4, frozenset({4})), 1)
        self.assertEqual(lev_graph.length_top(4, frozenset({4, 5})), 0)
        self.assertEqual(lev_graph.length_top(5, frozenset({4, 5})), 0)

    def test_the_rank_reaches_the_length_word(self):
        import rd_encode
        a, b = rd_encode.cost_words(1500, 80, reserved=False, length_top=1)
        self.assertEqual((b >> 14, a >> 15), (1, 0))
        self.assertEqual(rd_encode.unscaled(b & 0x3fff), rd_encode.unscaled(rd_encode.cost_words(1500, 80, False)[1]))


class TestLiftLess(unittest.TestCase):
    """Factory class 5 with a level above: 58 of 4,344 and 724 of 33,094 link ends on two Finnish
    QY7 tiles, 32 of 34,278 on a British QY8 one, 7,524 of 31,372 on a Norwegian one."""

    def setUp(self):
        self.old = fa_encode.LIFT_SECONDARY, fa_encode.LIFT_ROUTES, fa_encode.LEVEL5_ROUTES, fa_encode.PIECES

    def tearDown(self):
        fa_encode.LIFT_SECONDARY, fa_encode.LIFT_ROUTES, fa_encode.LEVEL5_ROUTES, fa_encode.PIECES = self.old

    def test_a_numbered_secondary_road_stays_on_level_2(self):
        fa_encode.LEVEL5_ROUTES, fa_encode.PIECES = set(), {}
        self.assertEqual(fa_encode.coarse_levels('secondary', '427'), ())
        self.assertEqual(fa_encode.coarse_levels('primary', '41'), (4,))
        self.assertEqual(fa_encode.coarse_levels('trunk', '1'), (4,))

    def test_the_profile_lifts_them_all_or_by_route(self):
        fa_encode.LEVEL5_ROUTES, fa_encode.PIECES = set(), {}
        fa_encode.LIFT_ROUTES = frozenset({'427'})
        self.assertEqual(fa_encode.coarse_levels('secondary', '427'), (4,))
        self.assertEqual(fa_encode.coarse_levels('secondary', '4;427'), (4,))
        self.assertEqual(fa_encode.coarse_levels('secondary', '428'), ())
        fa_encode.LIFT_ROUTES, fa_encode.LIFT_SECONDARY = frozenset(), True
        self.assertEqual(fa_encode.coarse_levels('secondary', '428'), (4,))

    def test_denmark_lifts_the_routes_the_stock_card_has_whole(self):
        # 501 is the road the Odden ferry lands on in Aarhus
        P = clarion_profile.load('denmark')
        self.assertEqual(P.lift_routes, {'151', '153', '154', '170', '501'})
        self.assertFalse(P.lift_secondary)

    def test_sweden_lifts_the_route_the_stock_card_has_whole(self):
        # 274 carries the Vaxholm ferries
        self.assertEqual(clarion_profile.load('sweden').lift_routes, {'274'})
        self.assertEqual(clarion_profile.load('norway').lift_routes, set())

    def test_the_profile_keys(self):
        P = clarion_profile.load('iceland')
        self.assertFalse(P.lift_secondary)
        self.assertEqual(P.lift_routes, set())
        self.assertEqual(P.level5_routes, set())
