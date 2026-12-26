# SPDX-License-Identifier: GPL-3.0-or-later
"""drive_check: routes over a small graph, and what counts as a miss."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import card_check
import drive_check

PC = (3000, 29000)


def line(n=9):
    """A level-1 parcel with n nodes in a row, link k from node k - 1 to node k."""
    def node(k):
        ends = [dict(cls=0x0494, other=k + d, id=k + (d > 0), a=10, b=10) for d in (-1, 1) if 0 <= k + d < n]
        return dict(x=200 * k, y=100, nflags=0, entries=ends)
    return {PC: dict(nodes=[node(k) for k in range(n)])}


def tables(named, n=9):
    """Level-1 links 1..n-1 of class 4. named maps a link to its level-2 link id; a level-2
    link runs between the places of the level-1 links it covers."""
    shapes = {(PC, 4, k): (True, {2: (750, 7250, 4, named[k])} if k in named else {}) for k in range(1, n)}
    nodes = {2: {}, 4: {}, 5: {}}
    for k, up in named.items():
        nodes[2].setdefault((750, 7250, 4, up), set()).update({k - 1, k})
    drawn = {2: {key: None for key in nodes[2]}, 4: {}, 5: {}}
    walked = {2: {key: 'walked' for key in nodes[2]}, 4: {}, 5: {}}
    return shapes, drawn, walked, nodes


WHOLE = {1: 1, 2: 1, 3: 2, 4: 2, 5: 3, 6: 3, 7: 4, 8: 4}


class TestDrives(unittest.TestCase):
    def judge(self, shapes, drawn, walked, nodes):
        return drive_check.judge(drive_check.Graph(line()), shapes, drawn, walked, nodes, 20)

    def test_every_link_found_passes(self):
        r = self.judge(*tables(WHOLE))
        self.assertTrue(r['passed'], r)
        self.assertEqual(r['counts']['routes'], 20)
        self.assertEqual((r['counts']['L2 not drawn'], r['counts']['L2 not expanding']), (0, 0))
        self.assertGreater(r['counts']['L2 links driven'], 1)

    def test_a_level_1_link_with_no_shape_fails(self):
        shapes, drawn, walked, nodes = tables(WHOLE)
        del shapes[PC, 4, 5]
        r = self.judge(shapes, drawn, walked, nodes)
        self.assertFalse(r['passed'])
        self.assertIn('level 1 link class 4 id 5', r['notes'][0])
        self.assertIn('no shape', r['notes'][0])

    def test_an_upper_link_with_no_shape_fails(self):
        shapes, drawn, walked, nodes = tables(WHOLE)
        del drawn[2][750, 7250, 4, 2]
        r = self.judge(shapes, drawn, walked, nodes)
        self.assertFalse(r['passed'])
        self.assertIn('level 2 link class 4 id 2 in parcel (750, 7250)', r['notes'][0])

    def test_an_upper_link_that_does_not_expand_fails(self):
        shapes, drawn, walked, nodes = tables(WHOLE)
        walked[2][750, 7250, 4, 3] = 'backwards'
        r = self.judge(shapes, drawn, walked, nodes)
        self.assertFalse(r['passed'])
        self.assertIn('does not expand: backwards', r['notes'][0])

    def test_a_walk_off_the_loaded_tiles_is_no_miss(self):
        shapes, drawn, walked, nodes = tables(WHOLE)
        walked[2][750, 7250, 4, 3] = 'walk leaves the loaded tiles'
        self.assertTrue(self.judge(shapes, drawn, walked, nodes)['passed'])

    def test_a_stretch_no_upper_link_covers_fails(self):
        named = {k: v for k, v in WHOLE.items() if k != 5}
        named[6] = 5            # link 3 is gone, so the links either side of level-1 link 5 do not meet
        r = self.judge(*tables(named))
        self.assertFalse(r['passed'])
        self.assertTrue(any('a route falls off it' in n for n in r['notes']), r['notes'])
        self.assertEqual(r['counts']['L2 not expanding'], 1)

    def test_the_upper_link_across_the_stretch_is_driven_in_its_place(self):
        named = {k: v for k, v in WHOLE.items() if k != 5}
        named[6] = 5
        shapes, drawn, walked, nodes = tables(named)
        nodes[2][750, 7250, 4, 9] = {4, 5}      # a level-2 link no level-1 shape names
        drawn[2][750, 7250, 4, 9] = None
        self.assertTrue(self.judge(shapes, drawn, walked, nodes)['passed'])
        walked[2][750, 7250, 4, 9] = 'not named'
        r = self.judge(shapes, drawn, walked, nodes)
        self.assertFalse(r['passed'])
        self.assertTrue(any('id 9' in n and 'not named' in n for n in r['notes']), r['notes'])

    def long_stretch(self, between):
        """Level-1 links 1-2 under level-2 link 1 and 9-11 under link 3, the six between
        naming none; `between` adds level-2 links {id: node places}."""
        named = {1: 1, 2: 1, 9: 3, 10: 3, 11: 3}
        shapes, drawn, walked, nodes = tables(named, 12)
        for up, places in between.items():
            nodes[2][750, 7250, 4, up] = set(places)
            drawn[2][750, 7250, 4, up] = None
        return drive_check.judge(drive_check.Graph(line(12)), shapes, drawn, walked, nodes, 20), drawn, (shapes, walked, nodes)

    def test_a_long_stretch_off_a_level_is_reported(self):
        r = self.long_stretch({})[0]
        self.assertEqual(r['counts']['L2 stretches not followed'], 1)
        self.assertTrue(any('leaves it' in n and 'for 6 level-1 links' in n for n in r['notes']), r['notes'])

    def test_a_long_stretch_is_followed_on_the_level_s_own_links(self):
        r, drawn, (shapes, walked, nodes) = self.long_stretch({5: {2, 5}, 6: {5, 8}})
        self.assertTrue(r['passed'], r)
        self.assertEqual((r['counts']['L2 stretches not followed'], r['counts']['L2 stretches followed on its own links']), (0, 1))
        del drawn[2][750, 7250, 4, 6]
        r = drive_check.judge(drive_check.Graph(line(12)), shapes, drawn, walked, nodes, 20)
        self.assertFalse(r['passed'])
        self.assertTrue(any('id 6' in n and 'no shape' in n for n in r['notes']), r['notes'])

    def test_routes_that_never_reach_a_level_fail(self):
        shapes, drawn, walked, nodes = tables(WHOLE)
        shapes = {k: (True, {}) for k in shapes}
        r = self.judge(shapes, drawn, walked, nodes)
        self.assertFalse(r['passed'])
        self.assertEqual(r['counts']['L2 routes with no link'], 20)

    def test_a_parcel_that_did_not_load_is_not_judged(self):
        shapes, drawn, walked, nodes = tables(WHOLE)
        shapes = {(k[0], 4, k[2]): (True, {2: (751, 7250, 4, 1)} if k[2] == 5 else v[1]) for k, v in shapes.items()}
        self.assertTrue(self.judge(shapes, drawn, walked, nodes)['passed'])


def far_parcel(L1, rows=40, n=9):
    """A second line of n nodes `rows` parcels north of the first, joined to nothing."""
    L1[(PC[0] + rows, PC[1])] = line(n)[PC]
    return L1


class TestRoutesNotDriven(unittest.TestCase):
    """A net in pieces: fewer routes than asked for, ends not reached, starts with no route."""

    def judge(self, L1, count=20):
        g = drive_check.Graph(L1)
        return drive_check.judge(g, {}, {2: {}, 4: {}, 5: {}}, {2: {}, 4: {}, 5: {}}, {2: {}, 4: {}, 5: {}}, count)

    def test_a_whole_net_drives_every_route(self):
        r = drive_check.judge(drive_check.Graph(line()), *tables(WHOLE), 20)
        self.assertTrue(r['passed'], r)
        self.assertEqual((r['counts']['ends not reached'], r['counts'].get('starts without a route', 0)), (0, 0))

    def test_two_parts_far_apart_drive_no_route(self):
        r = self.judge(far_parcel(line()))
        self.assertFalse(r['passed'])
        self.assertEqual(r['counts'].get('routes', 0), 0)
        self.assertIn('0 routes driven of the 20 asked for', r['notes'])
        self.assertGreater(r['counts']['starts without a route'], drive_check.STRANDED)

    def test_nodes_with_no_link_drive_no_route(self):
        L1 = line()
        for nd in L1[PC]['nodes']:
            nd['entries'] = []
        self.assertFalse(self.judge(L1)['passed'])

    def test_an_island_shows_as_ends_not_reached(self):
        # the mainland spans far more than the island, so only mainland starts find a far end
        L1 = line(9)
        L1[(PC[0], PC[1] + 1)] = line(3)[PC]
        for k, nd in enumerate(L1[(PC[0], PC[1] + 1)]['nodes']):
            nd['x'] = 20 * k
        r = self.judge(L1)
        self.assertFalse(r['passed'])
        self.assertGreater(r['counts']['ends not reached'], drive_check.UNREACHED * r['counts']['ends drawn'])
        self.assertTrue(any(n.startswith('ends not reached, by the corner of their cell') for n in r['notes']), r['notes'])

    def test_a_one_way_trap_shows_as_ends_not_reached(self):
        L1 = line(9)
        # link 5 is one-way from node 4 to node 5: nodes 5 to 8 cannot drive back
        L1[PC]['nodes'][4]['entries'][1]['w5'] = 0x4000
        L1[PC]['nodes'][5]['entries'][0]['w5'] = 0x8000
        r = self.judge(L1, 60)
        self.assertFalse(r['passed'])
        self.assertGreater(r['counts']['ends not reached'], 0)
        self.assertTrue(any('ends were not reached from their start' in n for n in r['notes']), r['notes'])


def island():
    """A mainland line and three nodes in the next parcel joined to nothing; returns (L1, the island's parcel)."""
    L1, pc = line(9), (PC[0], PC[1] + 1)
    L1[pc] = line(3)[PC]
    for k, nd in enumerate(L1[pc]['nodes']):
        nd['x'] = 20 * k
    return L1, pc


def cut_off_part(g, L1, pc, km=0.1, chain=None, nodes=3):
    """osm_roads.py's entry for a part whose one way runs through the first `nodes` island nodes."""
    at = [g.place[i] for i in range(len(g.place) - len(L1[pc]['nodes']), len(g.place))][:nodes]
    return dict(km=km, at=list(at[0]), chain_km=chain, ways=[77], names=['Eyjavegur'], lines=[[[lon, lat] for lat, lon in at]])


class TestCutOffInTheExtract(unittest.TestCase):
    """An end on a part the OSM extract has no way in to is card_check's to judge; any other counts."""

    def judge(self, chain=None, km=0.1, named=None, nodes=3):
        L1, pc = island()
        g = drive_check.Graph(L1)
        notes = g.accept([cut_off_part(g, L1, pc, km, chain, nodes)], named or {})
        r = drive_check.judge(g, {}, {2: {}, 4: {}, 5: {}}, {2: {}, 4: {}, 5: {}}, {2: {}, 4: {}, 5: {}}, 20)
        return r, notes

    def unreached(self, r):
        return r['counts']['ends not reached'], r['counts'].get('ends on a part the extract has no way in to', 0)

    def test_the_island_sits_in_the_last_slots_of_the_graph(self):
        L1, pc = island()
        g = drive_check.Graph(L1)
        self.assertEqual([len(p) for p in g.parts()], [3])
        self.assertEqual(sorted(g.parts()[0]), [9, 10, 11])

    def test_a_part_with_no_way_in_is_left_out_and_printed(self):
        r, notes = self.judge()
        counted, left = self.unreached(r)
        self.assertEqual(counted, 0)
        self.assertGreater(left, drive_check.UNREACHED * r['counts']['ends drawn'])
        self.assertFalse(any('ends were not reached from their start' in n for n in r['notes']), r['notes'])
        self.assertTrue(any(n.startswith('%d ends left to the parts rule: on the part of 0.10 km at' % left) and 'Eyjavegur' in n
                            and n.endswith('no way in in the extract') for n in r['notes']), r['notes'])

    def test_a_part_behind_more_track_than_it_has_road_is_left_out_and_printed(self):
        r, notes = self.judge(chain=6.2)
        counted, left = self.unreached(r)
        self.assertEqual(counted, 0)
        self.assertTrue(any('its way in is 6.2 km of left-out way' in n for n in r['notes']), r['notes'])

    def test_an_island_whose_way_in_the_build_lost_still_fails(self):
        # Gotland: 254 m of service way at Nynäshamn join 3,174 km to the net in the extract
        for km, chain in ((3174.0, 0.254), (0.1, 4.9), (23.8, 5.46)):
            r, notes = self.judge(km=km, chain=chain, named={77: 'named, but within reach'})
            counted, left = self.unreached(r)
            self.assertFalse(r['passed'], (km, chain))
            self.assertEqual(left, 0)
            self.assertGreater(counted, drive_check.UNREACHED * r['counts']['ends drawn'])

    def test_a_part_over_5_km_counts_until_the_profile_names_it(self):
        r, notes = self.judge(km=5.3)
        self.assertEqual(self.unreached(r)[1], 0)
        self.assertIn('[roads] cut_off_named', notes[0])
        r, notes = self.judge(km=5.3, named={77: 'no car ferry lands on the island'})
        self.assertEqual((self.unreached(r)[0], notes), (0, []))
        r, notes = self.judge(km=5.3, named={78: 'another part'})
        self.assertEqual(self.unreached(r)[1], 0)

    def test_a_part_with_a_node_off_the_extracts_ways_counts(self):
        r, notes = self.judge(nodes=2)
        self.assertEqual(self.unreached(r)[1], 0)
        self.assertFalse(r['passed'])

    def test_nothing_is_left_out_on_a_card_that_fails_the_parts_rule(self):
        import types
        L1, pc = island()
        card = types.SimpleNamespace(L1=L1, L2={}, lev={4: {}, 5: {}}, origin=None)
        for limits, owned in (({1: 50.0}, 3), ({1: 0.0}, 0)):
            g = drive_check.Graph(L1)
            notes = drive_check.leave_to_parts_rule(g, card, [cut_off_part(g, L1, pc)], limits, {})
            self.assertEqual(len(g.owned), owned, notes)
        self.assertIn('the parts rule fails on this card', notes[0])

    def test_a_card_of_several_countries_takes_each_ones_list(self):
        import json, os, tempfile, types
        from unittest import mock
        import clarion_profile
        profs = {'fi': types.SimpleNamespace(cut_off_km=None, cut_off_named={1: 'an island'}),
                 'se': types.SimpleNamespace(cut_off_km={1: 9.0}, cut_off_named={2: 'a mine'})}
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, parts in (('fi', [dict(km=1.0)]), ('se', [dict(km=2.0), dict(km=3.0)])):
                paths.append(os.path.join(tmp, name + '.json'))
                with open(paths[-1], 'w') as f: json.dump(parts, f)
            with mock.patch.object(clarion_profile, 'load', profs.get):
                cut_off, limits, named = drive_check.cut_off_lists(paths, ['fi', 'se'])
                self.assertEqual([p['km'] for p in cut_off], [1.0, 2.0, 3.0])
                # the limits are the first profile's, as card_check.py has them
                self.assertEqual((limits, named), (None, {1: 'an island', 2: 'a mine'}))
                self.assertEqual(drive_check.cut_off_lists(paths, None)[1:], (None, None))
        self.assertEqual(drive_check.cut_off_lists(None, ['fi']), (None, None, None))

    def test_metres_off_a_way(self):
        line_ = [[-18.0, 63.0], [-18.0, 63.01]]
        self.assertAlmostEqual(drive_check.off_ways((63.005, -18.0), [line_]), 0.0, places=6)
        self.assertAlmostEqual(drive_check.off_ways((63.02, -18.0), [line_]), 1113.2, places=1)
        self.assertAlmostEqual(drive_check.off_ways((63.005, -18.001), [line_]), 111.32 * 0.4539, delta=0.1)


class TestLevelPath(unittest.TestCase):
    def test_the_fewest_links_between_two(self):
        at = {'a': {1}, 'b': {1, 2}, 'c': {2, 3}, 'd': {3}, 'e': {1, 3}}
        meeting = {1: {'a', 'b', 'e'}, 2: {'b', 'c'}, 3: {'c', 'd', 'e'}}
        self.assertEqual(drive_check.level_path(at, meeting, 'a', 'd', 5), ['e'])
        del at['e']
        meeting = {1: {'a', 'b'}, 2: {'b', 'c'}, 3: {'c', 'd'}}
        self.assertEqual(drive_check.level_path(at, meeting, 'a', 'd', 5), ['b', 'c'])
        self.assertIsNone(drive_check.level_path(at, meeting, 'a', 'd', 1))


class TestGraph(unittest.TestCase):
    def test_routes_are_long_and_run_link_by_link(self):
        g = drive_check.Graph(line())
        routes = g.routes(10)
        self.assertEqual(len(routes), 10)
        for start, end, path in routes:
            self.assertGreaterEqual(abs(start - end), 2)
            self.assertEqual(len(path), abs(start - end))
            self.assertEqual({link[0] for i, link in path}, {PC})

    def test_the_quickest_way_wins(self):
        L1 = line(3)
        L1[PC]['nodes'][0]['entries'].append(dict(cls=0x0494, other=2, id=7, a=5, b=99))
        L1[PC]['nodes'][2]['entries'].append(dict(cls=0x0494, other=0, id=7 | 0x2000, a=5, b=99))
        before = drive_check.Graph(L1).tree(0)
        self.assertEqual(before[2], (0, (PC, 4, 7)))

    def test_a_one_way_link_is_driven_its_own_way_only(self):
        L1 = line(3)
        L1[PC]['nodes'][0]['entries'].append(dict(cls=0x0494, other=2, id=7, a=5, b=99, w5=0x8000))
        L1[PC]['nodes'][2]['entries'].append(dict(cls=0x0494, other=0, id=7 | 0x2000, a=5, b=99, w5=0x4000))
        g = drive_check.Graph(L1)
        self.assertEqual(g.tree(0)[2], (1, (PC, 4, 2)))
        self.assertEqual(g.tree(2)[0], (2, (PC, 4, 7)))
        self.assertEqual(g.st['L1 link directions closed by one-way bits'], 1)

    def detour(self, word=None):
        """0-1-2 in a row, and 0-3-2 a little slower; word is a regulation word on node 1's
        entry towards 2."""
        L1 = line(3)
        nodes = L1[PC]['nodes']
        nodes[0]['entries'].append(dict(cls=0x0494, other=3, id=8, a=15, b=10))
        nodes[2]['entries'].append(dict(cls=0x0494, other=3, id=9 | 0x2000, a=15, b=10))
        nodes.append(dict(x=200, y=900, nflags=0, entries=[dict(cls=0x0494, other=0, id=8 | 0x2000, a=15, b=10),
                                                         dict(cls=0x0494, other=2, id=9, a=15, b=10)]))
        if word is not None:
            nodes[1]['entries'][1].update(w5=1 << 6, extra=[word])
        return drive_check.Graph(L1)

    def test_a_barred_turn_is_not_taken(self):
        self.assertEqual(self.detour().tree(0)[2], (1, (PC, 4, 2)))
        self.assertEqual(self.detour(0x00ff).tree(0)[2], (3, (PC, 4, 9)))
        self.assertEqual(self.detour(0xf0ff).tree(0)[2], (3, (PC, 4, 9)))

    def test_a_turn_barred_from_another_entry_stays_open(self):
        self.assertEqual(self.detour(0x10ff).tree(0)[2], (1, (PC, 4, 2)))

    def test_a_route_over_the_barred_turn_goes_round(self):
        g = self.detour(0x00ff)
        best, before = g.states(0)
        self.assertEqual([link[2] for i, link in g.path(before, g.ends(best)[2])], [8, 9])

    def test_the_layer_follows_the_class(self):
        self.assertEqual([drive_check.layer_of(c) for c in (0, 2, 3, 7, 8, 9, 10, 12)], [7, 7, 6, 6, 5, 4, 0, 0])

    def test_the_parcel_above(self):
        self.assertEqual(drive_check.parent(2, (3001, 29003), None), (750, 7250))
        self.assertEqual(drive_check.parent(4, (3001, 29003), (90, 900)), ((3001 - 2880) // 64, (29003 - 28800) // 64))


def two_parcels(w4, child=2):
    """Two level-2 parcels side by side, left node 0 crossing to right node 0 through one edge
    triple naming (cell 0x0000, w4); the right node's own block names (0x0000, child)."""
    left, right = (750, 7250), (750, 7251)
    L2 = {left: (dict(nodes=[dict(entries=[dict(cls=0xa000, other=0)])]),
                 dict(nodes=[dict(upper=0, parcel=0x00c0, child=0, entries=[(0, 0x0000, w4)])])),
          right: (dict(nodes=[dict(entries=[dict(cls=0xe000, other=0)])]),
                  dict(nodes=[dict(upper=0, parcel=0x0000, child=child, entries=[(0, 0x00c0, 0)])]))}
    L1 = {(3000, 29004): dict(nodes=[{}] * 3), (3000, 29003): dict(nodes=[{}])}
    return L1, L2, {left: 'B1', right: 'B2'}


class TestEdgeTriples(unittest.TestCase):
    def test_a_triple_naming_the_far_block_passes(self):
        st, per, notes = drive_check.edge_triples(*two_parcels(2))
        self.assertEqual((st['L2 edge triples'], st['L2 edge triples wrong'], notes), (2, 0, []))

    def test_a_triple_naming_the_far_level_2_index_is_wrong(self):
        st, per, notes = drive_check.edge_triples(*two_parcels(0))
        self.assertEqual((st['L2 edge triples wrong'], per['B1']['L2 edge triples wrong']), (1, 1))
        self.assertIn('the far level-2 index', notes[0])

    def test_a_child_past_the_level_1_record_is_reported(self):
        st, per, notes = drive_check.edge_triples(*two_parcels(5, 5))
        self.assertEqual((st['L2 edge triples wrong'], st['L2 edge triples child out of range']), (0, 1))
        self.assertIn('past the 3 nodes', notes[0])

    def test_a_wrong_triple_fails_the_drive(self):
        r = card_check.result('drives', True, {}, [])
        self.assertFalse(drive_check.add_edge_triples(r, *drive_check.edge_triples(*two_parcels(0)))['passed'])
        r = card_check.result('drives', True, {}, [])
        self.assertTrue(drive_check.add_edge_triples(r, *drive_check.edge_triples(*two_parcels(2)))['passed'])


class TestWalkOffTheTiles(unittest.TestCase):
    def test_a_walk_that_ends_at_an_unloaded_parcel_says_so(self):
        shapes = [((10, 10), (2048, 10)), ((2048 * 3, 10), (2048 * 3 + 5, 10))]
        self.assertEqual(card_check.walk_shapes(shapes, (10, 10)), 'walk stops short')
        self.assertEqual(card_check.walk_shapes(shapes, (10, 10), {(0, 0)}), 'walk leaves the loaded tiles')
        self.assertEqual(card_check.walk_shapes(shapes, (10, 10), {(0, 0), (0, 1)}), 'walk stops short')

    def test_a_shape_that_starts_a_few_units_on_is_a_stop(self):
        shapes = [((10, 10), (2048, 10)), ((2048, 13), (2060, 13))]
        self.assertEqual(card_check.walk_shapes(shapes, (10, 10), {(0, 0)}), 'walk stops short')


if __name__ == '__main__':
    unittest.main()
