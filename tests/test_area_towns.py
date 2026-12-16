#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""addr_csv.area_towns: the ICODE town rows follow the areas' addresses, poc_town first."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools' / 'addr'))
import addr_csv  # noqa: E402

HEAD = 'SVFNR,POSTNR,HEITI_NF,HEITI_TGF,HUSNR,BOKST,N_HNIT_WGS84,E_HNIT_WGS84\n'


class AreaTowns(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = self.dir.name
        rows = ['0000,101,Laugavegur,,1,,64.14,-21.93', '8401,780,Hafnarbraut,,2,,64.25,-15.2',
                '8710,845,Hrunamannavegur,,3,,64.12,-20.32', '9999,600,Glerárgata,,4,,65.68,-18.1',
                '8401,780,,,5,,64.25,-15.2']
        with open(os.path.join(d, 'a.csv'), 'w', encoding='utf-8') as f:
            f.write(HEAD + '\n'.join(rows) + '\n')
        with open(os.path.join(d, 'p.csv'), 'w', encoding='utf-8') as f:
            f.write('101;Reykjavík\n780;Höfn í Hornafirði\n845;Flúðir\n600;Akureyri\n')
        cfg = dict(data=dict(addresses=os.path.join(d, 'a.csv'), postcodes=os.path.join(d, 'p.csv')),
                   addr=dict(poc_town='REYKJAVÍK', alphabet='AÁBDÐEÉFGHIÍJKLMNOÓPRSTUÚVXYÝÞÆÖ',
                             area_municipalities={'capital': {'0000': 'Reykjavík'},
                                                  'south': {'8401': 'Hornafjörður', '8710': 'Hrunamannahreppur'}}))
        with open(os.path.join(d, 'c.json'), 'w', encoding='utf-8') as f:
            json.dump(cfg, f)
        self.env = os.environ.get('O2C_CONFIG')
        os.environ['O2C_CONFIG'] = os.path.join(d, 'c.json')

    def tearDown(self):
        if self.env is None:
            os.environ.pop('O2C_CONFIG', None)
        else:
            os.environ['O2C_CONFIG'] = self.env
        self.dir.cleanup()

    def test_rows(self):
        # Akureyri's municipality is in no area; Ú sorts after U, so FLÚÐIR before HÖFN
        self.assertEqual(addr_csv.area_towns(), ('REYKJAVÍK', 'FLÚÐIR', 'HÖFN Í HORNAFIRÐI'))


class BlankPostcode(unittest.TestCase):
    """A register row with a street and no known postcode has no town: it is left out, not a crash."""

    def test_groups_leave_the_row_out_and_say_so(self):
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, 'a.csv'), 'w', encoding='utf-8') as f:
                f.write(HEAD + '0000,101,Laugavegur,,1,,64.14,-21.93\n0000,,Nýjagata,,2,,64.141,-21.931\n'
                        '0000,999,Hvergigata,,3,,64.142,-21.932\n')
            with open(os.path.join(d, 'p.csv'), 'w', encoding='utf-8') as f:
                f.write('101;Reykjavík\n')
            cfg = dict(data=dict(addresses=os.path.join(d, 'a.csv'), postcodes=os.path.join(d, 'p.csv')),
                       addr=dict(source='register', register='stadfangaskra', poc_town='REYKJAVÍK',
                                 poc_box=[63.4, -24.53, 66.65, -13.41], box=[63.8, 64.4, -22.8, -20.85],
                                 alphabet='AÁBDÐEÉFGHIÍJKLMNOÓPRSTUÚVXYÝÞÆÖ',
                                 area_municipalities={'capital': {'0000': 'Reykjavík'}}))
            with open(os.path.join(d, 'c.json'), 'w', encoding='utf-8') as f:
                json.dump(cfg, f)
            tools = Path(__file__).resolve().parent.parent / 'tools'
            code = ("import sys; sys.path[:0] = [%r, %r]; sys.argv = ['x']; import build_addr_area0 as b; "
                    "g = b.groups(%r, %r, {'0000': 'Reykjavík'}); print(sorted(g))"
                    % (str(tools), str(tools / 'addr'), os.path.join(d, 'a.csv'), os.path.join(d, 'p.csv')))
            r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,
                               env=dict(os.environ, O2C_CONFIG=os.path.join(d, 'c.json'), PYTHONDONTWRITEBYTECODE='1'))
        self.assertEqual(r.returncode, 0, r.stderr[-400:])
        self.assertIn("[('Laugavegur', 'REYKJAVÍK')]", r.stdout)
        self.assertIn('2 address rows left out', r.stdout)


if __name__ == '__main__':
    unittest.main()
