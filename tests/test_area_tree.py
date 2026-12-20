# SPDX-License-Identifier: GPL-3.0-or-later
"""The area tree from OSM: tree_osm.build_spec (units and places to a spec), icode_rebuild
(the spec into a card's frames, old ladders to new rows) and icode_remap (what the later
steps read)."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools' / 'addr'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import icode_rebuild
import icode_remap
import icode_tree
import tree_osm

PL = {'code': 'teryt:terc', 'prefix': [2, 4, 7], 'tiers': [
    {'level': 4, 'strip': ['^WOJEWODZTWO '], 'format': 'WOJ. {name}'},
    {'level': 6, 'format': '{name}'},
    {'level': 7, 'strip': ['^(GMINA|MIASTO) ']}], 'twin': {'suffix': ' (GMINA)', 'code_end': '2'},
    'languages': {'5': 'de', '4': 'fr'}, 'translate': ['city']}


class TestSpec(unittest.TestCase):
    UNITS = [(4, '02', 'województwo dolnośląskie'), (6, '0221', 'powiat wałbrzyski'), (6, '0265', 'Wałbrzych'),
             (7, '0221011', 'Boguszów-Gorce'), (7, '0221022', 'gmina Głuszyca'), (7, '0265011', 'Wałbrzych'),
             (6, '0218', 'powiat stargardzki'), (7, '0218011', 'Stargard'), (7, '0218022', 'gmina Stargard')]
    PLACES = [('town', 'Boguszów-Gorce', 50.75, 16.2, '0221011'), ('village', 'Łomnica', 50.6, 16.4, '0221022'),
              ('village', 'Łomnica', 50.61, 16.4, '0221022'), ('village', 'Łomnica', 50.7, 16.5, '0221022'),
              ('hamlet', 'Kolonia', 50.65, 16.45, '0221022'),
              ('city', 'Wałbrzych', 50.77, 16.28, '0265011', {'de': 'Waldenburg', 'fr': 'Wałbrzych'}),
              ('hamlet', 'Przemocze', 53.3, 15.0, '0218022')]

    def setUp(self):
        self.spec = tree_osm.build_spec(self.UNITS, self.PLACES, PL)
        self.w = self.spec['WOJ. DOLNOSLASKIE']

    def test_units_nest_by_code_prefix_under_formatted_names(self):
        self.assertEqual(set(self.w), {'POWIAT WALBRZYSKI', 'WALBRZYCH', 'POWIAT STARGARDZKI'})
        self.assertEqual(self.w['WALBRZYCH'], {'WALBRZYCH': [['WALBRZYCH', 50.77, 16.28]]})
        self.assertEqual(set(self.w['POWIAT WALBRZYSKI']), {'BOGUSZOW-GORCE', 'GLUSZYCA'})

    def test_places_of_one_name_close_by_are_one_row(self):
        """Two of the three villages are 1.1 km apart; a kind the profile does not list is no row."""
        self.assertEqual([r[0] for r in self.w['POWIAT WALBRZYSKI']['GLUSZYCA']], ['LOMNICA', 'LOMNICA'])

    def test_a_twin_takes_the_suffix_and_a_unit_without_a_place_its_own_name(self):
        st = self.w['POWIAT STARGARDZKI']
        self.assertEqual(set(st), {'STARGARD', 'STARGARD (GMINA)'})
        self.assertEqual(st['STARGARD (GMINA)'], [['STARGARD', 53.3, 15.0]])

    def test_a_city_carries_its_names_in_other_languages(self):
        """For the place and the units named like it; a name that only differs by letters the
        card folds (name:fr = Wałbrzych) is none."""
        self.assertEqual(self.spec['_names'], [[['WOJ. DOLNOSLASKIE', 'WALBRZYCH', 'WALBRZYCH', 'WALBRZYCH'], {5: 'WALDENBURG'}],
                                               [['WOJ. DOLNOSLASKIE', 'WALBRZYCH', 'WALBRZYCH'], {5: 'WALDENBURG'}],
                                               [['WOJ. DOLNOSLASKIE', 'WALBRZYCH'], {5: 'WALDENBURG'}]])

    def test_spellings(self):
        self.assertEqual(tree_osm.fold('Łódź'), 'LODZ')
        self.assertEqual(tree_osm.own_spelling('Cracóvia'), 'CRACÓVIA')
        self.assertEqual(tree_osm.own_spelling('Łódź'), 'LÓDZ')


def tree(spec):
    return [(n, tree(s) if s is not None else None) for n, s in icode_rebuild.spec_rows(spec)]


class TestMatch(unittest.TestCase):
    A = {'W1': {'P1': {'G1': ['S1', 'S2'], 'G2': ['S3']}}, 'W2': {'P2': {'G3': ['S4']}}}
    B = {'W1': {'P1': {'G1': ['S1'], 'G2': ['S2', 'S3'], 'GN': ['S9']}}, 'W2': {'P2': {'G3': ['S4']}, 'P3': {'G1': ['X']}}}

    def test_old_rows_find_their_new_ones(self):
        pairs = []
        icode_rebuild.match(tree(self.A), tree(self.B), (20,), (20,), pairs)
        got = {o: n for o, n, _ in pairs}
        self.assertEqual(got[(20, 0, 0, 0, 1)], (20, 0, 0, 1, 0), 'S2 moved to G2: found by name in the grandparent')
        self.assertEqual(got[(20, 0, 0, 1, 0)], (20, 0, 0, 1, 1), 'S3 still in G2, now second')
        self.assertEqual(got[(20, 1, 0, 0, 0)], (20, 1, 0, 0, 0))

    def test_a_renamed_row_is_found_by_the_children_it_shares(self):
        pairs = []
        icode_rebuild.match(tree({'P': {'OLD': ['A', 'B']}}), tree({'P': {'NEW': ['A', 'B']}}), (1,), (1,), pairs)
        self.assertEqual({o: n for o, n, _ in pairs}[(1, 0, 0)], (1, 0, 0))

    def test_lists_are_in_the_cards_order(self):
        """By name, a hyphen read as a space."""
        self.assertLess(icode_rebuild.order('LIPINY GORNE-BOROWINA'), icode_rebuild.order('LIPINY GORNE LEWKI'))
        self.assertLess(icode_rebuild.order('DLUGOPOLE DOLNE'), icode_rebuild.order('DLUGOPOLE-ZDROJ'))


class TestRebuild(unittest.TestCase):
    """The spec written into a small ICODE file: country 246 with COUNTY, KUNTA, SETTLEMENT."""
    SPEC = {'ITA': {'JAMSA': [['JAMSA', 61.86, 25.19]]},
            'KESKI': {'JYVASKYLA': [['JYVASKYLA', 62.24, 25.74], ['PALOKKA', 62.29, 25.74], ['VAAJAKOSKI', 62.24, 25.88]],
                      'UURAINEN': [['UURAINEN', 62.5, 25.44]]}}

    def setUp(self):
        from test_addr_country import icode
        self.d = icode()
        self.new, self.pairs, _tree = icode_rebuild.rebuild(self.d, 1, self.SPEC, 4)

    def names(self, d, ladder):
        _e, _lang, base, _tot = icode_tree.area_frames(d)[0]
        node = icode_tree.frame_tree(d, base)
        for k in ladder:
            node = node.kids[k][1]
            assert node is not None
        return [node.name(i) for i in range(len(node.kids))]

    def test_the_country_has_the_specs_tree(self):
        self.assertEqual(self.names(self.new, (1,)), ['ITA', 'KESKI'])
        self.assertEqual(self.names(self.new, (1, 0)), ['JAMSA'])
        self.assertEqual(self.names(self.new, (1, 1)), ['JYVASKYLA', 'UURAINEN'])
        self.assertEqual(self.names(self.new, (1, 1, 0)), ['JYVASKYLA', 'PALOKKA', 'VAAJAKOSKI'])
        self.assertEqual(self.names(self.new, ()), ['AA', 'FI'], 'the country list is as it was')

    def test_old_ladders_go_to_the_rows_of_their_names(self):
        got = {o: (n, named) for o, n, named in self.pairs}
        self.assertEqual(got[(1, 1, 1)], ((1, 1, 0), True), 'the kunta, second of two before, is the first now')
        self.assertEqual(got[(1, 1, 1, 2)], ((1, 1, 0, 1), True), 'PALOKKA')
        self.assertFalse(got[(1, 1, 1, 0)][1], 'HAAPANIEMI has no row any more')
        self.assertEqual(got[(1, 1, 1, 0)][0][:3], (1, 1, 0), 'and stays in its kunta, at the same depth')

    def test_the_written_file_reads_back_and_rebuilds_the_same(self):
        self.assertEqual(icode_tree.edit_frames(self.new, lambda top, lang: None), self.new)
        again, _pairs, _tree = icode_rebuild.rebuild(self.new, 1, self.SPEC, 4)
        self.assertEqual(again, self.new)

    def test_moves_json_lists_every_row_with_its_point(self):
        new, pairs, tree_ = icode_rebuild.rebuild(self.d, 1, self.SPEC, 4)
        m = icode_rebuild.moves_json(pairs, tree_, 1)
        rows = {tuple(r[0]): r[1:] for r in m['tree']}
        self.assertEqual(rows[(1, 1, 0, 2)], ['VAAJAKOSKI', 62.24, 25.88])
        self.assertEqual(rows[(1, 1)], ['KESKI'])
        r = icode_remap.Remap(m['remap'], m['tree'])
        self.assertEqual(r((1, 1, 1, 2)), (1, 1, 0, 1))


class TestRemap(unittest.TestCase):
    def test_a_ladder_follows_its_longest_matched_prefix(self):
        r = icode_remap.Remap([((20, 0, 1), (20, 3, 0)), ((20, 0, 1, 5), (20, 3, 0, 2))], [])
        self.assertEqual(r((20, 0, 1, 5)), (20, 3, 0, 2))
        self.assertEqual(r((20, 0, 1, 7)), (20, 3, 0, 7))
        self.assertEqual(r((20, 9)), (20, 9))
        self.assertTrue(r)
        self.assertFalse(icode_remap.Remap())

    def test_load_reads_what_the_icode_step_wrote(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(icode_remap.Remap.load(d))
            self.assertEqual(icode_remap.area_icode(d, b'card')[0], b'card')
            with open(os.path.join(d, 'moves.json'), 'w') as f:
                json.dump({'remap': [[[20, 0], [20, 1]]], 'unmatched': [[20, 4]], 'tree': [[[20, 1], 'A', 50.0, 20.0], [[20, 2], 'B']],
                           'own_names': [[[20, 1], {'5': 'AA'}]]}, f)
            Path(d, 'ICODE001.DAT').write_bytes(b'new')
            blob, r = icode_remap.area_icode(d, b'card')
        self.assertEqual(blob, b'new')
        self.assertEqual(r.tree, [((20, 1), 'A', (50.0, 20.0)), ((20, 2), 'B', None)])
        self.assertEqual((r((20, 0, 3)), r.unmatched, r.own_names), ((20, 1, 3), {(20, 4)}, {(20, 1): {5: 'AA'}}))


if __name__ == '__main__':
    unittest.main()
