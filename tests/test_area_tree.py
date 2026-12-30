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

    def test_places_of_one_name_in_a_unit_are_one_row(self):
        """As on the 2011 card; a kind the profile does not list is no row."""
        self.assertEqual(self.w['POWIAT WALBRZYSKI']['GLUSZYCA'], [['LOMNICA', 50.6, 16.4, 50.61, 16.4, 50.7, 16.5]],
                         'every namesake keeps its position on the one row')

    def test_merge_km_keeps_namesakes_far_apart(self):
        """Two of the three villages are 1.1 km apart, the third 13 km."""
        spec = tree_osm.build_spec(self.UNITS, self.PLACES, dict(PL, merge_km=3.0))
        self.assertEqual([r[0] for r in spec['WOJ. DOLNOSLASKIE']['POWIAT WALBRZYSKI']['GLUSZYCA']], ['LOMNICA', 'LOMNICA'])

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

    def test_the_twin_suffix_comes_from_the_profile(self):
        self.assertEqual(icode_rebuild.words('SITKOWKA-NOWINY (GMINA)', ' (GMINA)'), ['SITKOWKA', 'NOWINY'])
        self.assertEqual(icode_rebuild.words('LAPUA (KUNTA)', ' (KUNTA)'), ['LAPUA'])
        self.assertEqual(icode_rebuild.words('LAPUA (KUNTA)'), ['LAPUA', '(KUNTA)'])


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

    def test_a_card_is_told_by_its_partition_table(self):
        with tempfile.TemporaryDirectory() as d:
            card, icode = Path(d, 'card.bin'), Path(d, 'ICODE001.img')
            mbr = bytearray(512)
            mbr[446 + 4], mbr[446 + 12:446 + 16], mbr[510:512] = 0x0c, (1000).to_bytes(4, 'little'), b'\x55\xaa'
            card.write_bytes(bytes(mbr) + bytes(512))
            icode.write_bytes('CLARION'.encode('utf-16-be') + b'\xff' * 600)
            self.assertTrue(icode_rebuild.is_card(str(card)))
            self.assertFalse(icode_rebuild.is_card(str(icode)), 'an .img name is not enough')


class TestRemap(unittest.TestCase):
    def test_a_row_of_namesakes_gives_a_settle_record_per_position(self):
        """An address in the second LOMNICA goes to the nearest position, still on LOMNICA's row."""
        import settle
        r = icode_remap.Remap([], [[[20, 0, 0], 'GMINA'], [[20, 0, 0, 0], 'LOMNICA', 50.6, 16.4, 50.7, 16.5], [[20, 0, 0, 1], 'ZAGAJE', 50.65, 16.45]])
        self.assertEqual(r.places[(20, 0, 0, 0)], [(50.6, 16.4), (50.7, 16.5)])
        self.assertEqual(r.tree[1][2], (50.6, 16.4))
        recs = settle.tree_records(r, {7: ((20, 0, 0), None)})
        self.assertEqual(recs, [(7, '', 0, 50.6, 16.4), (7, '', 0, 50.7, 16.5), (7, '', 1, 50.65, 16.45)])

    def test_moves_json_keeps_every_position(self):
        spec = {'A': {'G': [['LOMNICA', 50.6, 16.4, 50.7, 16.5]]}}
        self.assertEqual(icode_rebuild.new_points(spec, 1), {(1, 0, 0, 0): ((50.6, 16.4), (50.7, 16.5))})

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

    def test_postcodes_name_rows_of_the_new_tree(self):
        """ZCODE records carry ladders too; a code of a municipality as a whole (its last index
        one past the rows, the list's nameless entry) stays past the new parent's rows."""
        import struct

        import zcode_io
        prefix = bytearray(0x1100)
        prefix[0x1032], prefix[0x1033] = 6, 1
        old = zcode_io.assemble(bytes(prefix), ['101', '200', '300'], {'101': (20, 0, 1, 5), '200': (20, 0, 1, 9), '300': (20, 4)})
        r = icode_remap.Remap([((20, 0, 1), (20, 3, 0)), ((20, 0, 1, 5), (20, 3, 0, 2))], [((20, 3, 0, k), 'x') for k in range(4)])
        old_counts, new_counts = {(20, 0, 1): 9}, icode_remap.tree_counts(r)
        new = zcode_io.remap(old, lambda lad: icode_remap.remap_ladder(r, lad, old_counts, new_counts))
        off, n = zcode_io.records_at(new)
        got = [struct.unpack_from('>7H', new, off + 16 * i) for i in range(n)]
        self.assertEqual(got, [(20, 3, 0, 2) + (0xffff,) * 3, (20, 3, 0, 4) + (0xffff,) * 3, (20, 4) + (0xffff,) * 5])
        self.assertEqual(new[:off], old[:off], 'keys and trie stay')
        self.assertEqual([new[off + 16 * i + 14:off + 16 * i + 16] for i in range(n)], [b'\0\0'] * 3)

    def test_from_card_leaves_unsupported_8byte_zcode_untouched(self):
        """With [addr.tree] on, an unsupported 8-byte UK/NL ZCODE file is left as is on the card."""
        import contextlib
        import io
        import json
        import struct
        from unittest import mock

        import icode_rebuild

        # Synthetic 8-byte ZCODE header (record width 4 halfwords at 0x101a).
        bad_zcode = bytearray(0x1200)
        struct.pack_into('>I', bad_zcode, 0x1006, 16)
        struct.pack_into('>H', bad_zcode, 0x101a, 4)
        bad_zcode[0x1032], bad_zcode[0x1033] = 6, 1

        files_on_card = {
            '/REFER001/ICODE001.DAT': b'ic',
            '/REFER001/ICADM021.DAT': b'adm',
            '/REFER001/POINT021.DAT': b'pt',
            '/REFER001/ZCODE021.DAT': bytes(bad_zcode),
        }

        class _FakeFs:
            def __init__(self, _img):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def read(self, path):
                if path not in files_on_card:
                    raise FileNotFoundError(path)
                return files_on_card[path]

        pairs = [((20,), (20,), True)]
        tree = ([('TOWN', None)], {}, None, {})
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as d, \
             mock.patch('fatread.Fat32', _FakeFs), \
             mock.patch.object(icode_rebuild.ic, 'iso_ordinal', return_value=20), \
             mock.patch.object(icode_rebuild.ic, 'iso_entry', return_value=(None, ('COUNTRY', 'TOWN'))), \
             mock.patch.object(icode_rebuild, 'settlement_points', return_value={}), \
             mock.patch.object(icode_rebuild, 'rebuild', side_effect=lambda b, *_a: (b + b'!', pairs, tree)), \
             mock.patch.object(icode_remap, 'child_counts', return_value={}), \
             mock.patch.object(icode_remap, 'tree_counts', return_value={}), \
             contextlib.redirect_stdout(buf):
            rc = icode_rebuild.from_card('fake.img', d, 616, {})
            card = json.loads(Path(d, 'card.json').read_text(encoding='utf-8'))
            self.assertFalse(Path(d, 'ZCODE021.DAT').exists())
        self.assertEqual(rc, 0)
        self.assertIn('leaving ZCODE021.DAT as it is on the card', buf.getvalue())
        self.assertEqual(sorted(card['files']), ['REFER001/ICADM021.DAT', 'REFER001/ICODE001.DAT'])
        self.assertNotIn('REFER001:ZCODE021.DAT', card['index'])


if __name__ == '__main__':
    unittest.main()
