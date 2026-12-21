# SPDX-License-Identifier: GPL-3.0-or-later
"""The area tree's names with their own letters (the spec's _spell)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools', 'addr'))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_format
import icode_rebuild
import icode_remap
import icode_tree
import tree_osm

PL = {'code': 'teryt:terc', 'prefix': [2, 4, 7], 'tiers': [
    {'level': 4, 'strip': ['^WOJEWODZTWO '], 'format': 'WOJ. {name}'},
    {'level': 6, 'format': '{name}'},
    {'level': 7, 'strip': ['^(GMINA|MIASTO) ']}], 'twin': {'suffix': ' (GMINA)', 'code_end': '2'},
    'languages': {'5': 'de', '4': 'fr'}, 'translate': ['city']}
UNITS = [(4, '02', 'województwo dolnośląskie'), (6, '0221', 'powiat wałbrzyski'), (6, '0265', 'Wałbrzych'),
         (7, '0221011', 'Boguszów-Gorce'), (7, '0221022', 'gmina Głuszyca'), (7, '0265011', 'Wałbrzych'),
         (6, '0218', 'powiat stargardzki'), (7, '0218011', 'Stargard'), (7, '0218022', 'gmina Stargard')]
PLACES = [('town', 'Boguszów-Gorce', 50.75, 16.2, '0221011'), ('village', 'Łomnica', 50.6, 16.4, '0221022'),
          ('hamlet', 'Kolonia', 50.65, 16.45, '0221022'),
          ('city', 'Wałbrzych', 50.77, 16.28, '0265011', {'de': 'Waldenburg', 'fr': 'Wałbrzych'}),
          ('hamlet', 'Przemocze', 53.3, 15.0, '0218022')]


class SpellTest(unittest.TestCase):
    def test_a_name_keeps_its_own_letters_beside_the_folded_one(self):
        s = tree_osm.build_spec(UNITS, PLACES, PL)
        sp = {tuple(p): d for p, d in s['_spell']}
        self.assertEqual(sp[('WOJ. DOLNOSLASKIE',)], 'WOJ. DOLNOŚLĄSKIE')
        self.assertEqual(sp[('WOJ. DOLNOSLASKIE', 'POWIAT WALBRZYSKI', 'GLUSZYCA')], 'GŁUSZYCA')
        self.assertEqual(sp[('WOJ. DOLNOSLASKIE', 'POWIAT WALBRZYSKI', 'GLUSZYCA', 'LOMNICA')], 'ŁOMNICA')
        self.assertEqual(sp[('WOJ. DOLNOSLASKIE', 'WALBRZYCH', 'WALBRZYCH', 'WALBRZYCH')], 'WAŁBRZYCH')
        self.assertNotIn(('WOJ. DOLNOSLASKIE', 'POWIAT STARGARDZKI', 'STARGARD'), sp)       # nothing to show

    def test_spelled_like(self):
        self.assertEqual(tree_osm.spelled_like('Boguszów-Gorce', 'BOGUSZOW-GORCE'), 'BOGUSZÓW-GORCE')
        self.assertIsNone(tree_osm.spelled_like('Stargard', 'STARGARD'))
        self.assertEqual(tree_osm.spelled_like('gmina Głuszyca', 'GLUSZYCA', PL['tiers'][2]), 'GŁUSZYCA')

    def test_the_remap_reads_the_spelling(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'moves.json'), 'w') as f:
                json.dump({'remap': [], 'tree': [[[20, 0], 'LODZ']], 'spell': [[[20, 0], 'ŁÓDŹ']]}, f)
            r = icode_remap.Remap.load(d)
        self.assertEqual(r.spell, {(20, 0): 'ŁÓDŹ'})
        self.assertTrue(r.rebuilt)
        self.assertEqual(icode_remap.Remap().spell, {})


class RebuildTest(unittest.TestCase):
    """The spelling in the rebuilt tree: the rows keep the folded name unless list_letters is on."""
    SPEC = {'KESKI': {'JYVASKYLA': [['JYVASKYLA', 62.24, 25.74], ['PALOKKA', 62.29, 25.74]]},
            '_spell': [[['KESKI', 'JYVASKYLA', 'PALOKKA'], 'PAŁOKKA']]}

    def row(self, d, ladder):
        _e, _lang, base, _tot = icode_tree.area_frames(d)[0]
        node = icode_tree.frame_tree(d, base)
        for k in ladder[:-1]:
            node = node.kids[k][1]
            assert node is not None
        return node.name(ladder[-1])

    def test_rows_take_the_slots_only_with_list_letters(self):
        from test_addr_country import icode
        d = icode()
        try:
            clarion_format.map_letters('pl')
            clarion_format.list_letters(True)
            new, pairs, tree = icode_rebuild.rebuild(d, 1, self.SPEC, 4)
            m = icode_rebuild.moves_json(pairs, tree, 1)
        finally:
            clarion_format.list_letters(False)
            clarion_format.map_letters('')
        self.assertEqual(self.row(new, (1, 0, 0, 1)), 'PA\xa3OKKA')
        self.assertEqual(m['spell'], [[[1, 0, 0, 1], 'PAŁOKKA']])

    def test_off_the_output_is_as_without_the_spelling(self):
        """map_letters on, list_letters off: the ICODE file and moves.json as a spec with no
        _spell gives them (as before this option)."""
        from test_addr_country import icode
        d = icode()
        plain = {k: v for k, v in self.SPEC.items() if k != '_spell'}
        try:
            clarion_format.map_letters('pl')
            got = icode_rebuild.rebuild(d, 1, self.SPEC, 4)
            want = icode_rebuild.rebuild(d, 1, plain, 4)
        finally:
            clarion_format.map_letters('')
        self.assertEqual(got[0], want[0])
        self.assertEqual(icode_rebuild.moves_json(got[1], got[2], 1), icode_rebuild.moves_json(want[1], want[2], 1))


class PointNamesTest(unittest.TestCase):
    """The POINT build's ADM names and settlements from moves.json."""

    def test_the_spelling_only_with_list_letters(self):
        import build_point
        r = icode_remap.Remap([], [[[20, 0], 'LODZ', 51.77, 19.46]])
        r.spell = {(20, 0): 'ŁÓDŹ'}
        try:
            clarion_format.map_letters('pl')
            self.assertEqual(build_point.list_name(r, (20, 0), 'LODZ'), 'LODZ')
            clarion_format.list_letters(True)
            self.assertEqual(build_point.list_name(r, (20, 0), 'LODZ'), '\xa3\xd3D\xb1')
        finally:
            clarion_format.list_letters(False)
            clarion_format.map_letters('')
        self.assertEqual(build_point.list_name(r, (20, 0), 'LODZ'), 'LODZ')


class KeysAndSignsTest(unittest.TestCase):
    def test_a_symbol_keeps_its_key_without_list_letters(self):
        import addre_io
        try:
            clarion_format.map_letters('cs')
            before = addre_io.fold_key('KFC\xae \xa75 \xbd')
        finally:
            clarion_format.map_letters('')
        self.assertEqual(before, addre_io.fold_key('KFC\xae \xa75 \xbd'))

    def test_signposts_keep_plain_letters(self):
        import sec4_write
        fmt = clarion_format.get('x08-02')
        try:
            clarion_format.map_letters('pl')
            clarion_format.list_letters(True)
            self.assertEqual(fmt.text('ŁÓDŹ'), b'\xa3\xd3D\xb1')
            self.assertEqual(fmt.text('ŁÓDŹ', list_name=False), b'L\xd3DZ')
            self.assertEqual(sec4_write.sign_text({'destination': 'Łódź'}, upper=True, fmt=fmt), '0=ŁÓDŹ')
        finally:
            clarion_format.list_letters(False)
            clarion_format.map_letters('')


if __name__ == '__main__':
    unittest.main()
