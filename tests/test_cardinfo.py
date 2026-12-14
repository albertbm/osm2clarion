# SPDX-License-Identifier: GPL-3.0-or-later
"""cardinfo: what a card image is, read off small synthetic images."""
import os
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'tools'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cardinfo
import fakecard

UNITS = {'ZE0': {'version': '14/11/17/01'}, 'ZE1': {'version': '17/09/01/01'}, 'ME0': {'version': '17/09/01/01'}}


class TestCardinfo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def card(self, tree, name='c.img', **kw):
        p = os.path.join(self.tmp.name, name)
        free = fakecard.make(p, tree, **kw)
        return p, free

    def test_qy8_ze1(self):
        p, free = self.card(fakecard.qy8(tiles=('B58R078R', 'B60R080R')))
        i = cardinfo.read(p)
        self.assertEqual((i.series, i.generation, i.market), ('QY8', 218, 'Europe'))
        self.assertEqual((i.app, i.app_version), ('G218ENNI.120', '120'))
        self.assertEqual((i.db_code, i.db_year, i.db_release), ('GEURX-30-105-100', 2017, 33))
        self.assertEqual((i.data_version, i.tiles, i.japanese), ('17/09/01/01', 2, False))
        self.assertEqual(i.free_bytes, free * 512)
        self.assertEqual(i.units(UNITS), ['ZE1'])

    def test_generation_214_is_zero_or_me0_by_data_version(self):
        old = cardinfo.read(self.card(fakecard.qy8(skin='SK14ELNI.062', db='GEURX-30-100-100',
                                                     version='14/11/17/01'))[0])
        self.assertEqual((old.generation, old.app), (214, 'G214ELNI.062'))
        self.assertEqual(old.units(UNITS), ['ZE0'])
        me0 = cardinfo.read(self.card(fakecard.qy8(skin='SK14ELNI.017'), 'm.img')[0])
        self.assertEqual(me0.units(UNITS), ['ME0'])

    def test_north_america(self):
        i = cardinfo.read(self.card(fakecard.qy8(db='GNAMX-20-107-100', skin='SK18NNNI.161'))[0])
        self.assertEqual((i.market, i.app_version), ('North America', '161'))

    def test_japanese_card_has_no_tiles(self):
        i = cardinfo.read(self.card(fakecard.qy8(db='GJPNX-10-115-101', skin='SK18JNNI.271', tiles=()))[0])
        self.assertTrue(i.japanese)
        self.assertEqual((i.market, i.tiles, i.data_version), ('Japan', 0, None))
        self.assertIn('no map tiles in MAPAL001', i.notes)

    def test_qy7(self):
        i = cardinfo.read(self.card(fakecard.qy7())[0])
        self.assertEqual((i.series, i.market, i.generation, i.app), ('QY7', 'Europe', None, None))
        self.assertEqual((i.db_code, i.data_version, i.db_year), ('QSD-302-100', '14/04/12/01', 2014))

    def test_mixed_versions_are_reported(self):
        tree = fakecard.qy8(tiles=('B58R078R', 'B60R080R'))
        tree['MAPAL001']['B60R080R.DAT'] = fakecard.stamp('14/11/17/01') + b'\0' * 60
        i = cardinfo.read(self.card(tree)[0])
        self.assertEqual(i.data_versions, ['14/11/17/01', '17/09/01/01'])
        self.assertTrue(any('more than one' in n for n in i.notes))

    def test_not_a_card(self):
        p = os.path.join(self.tmp.name, 'junk.img')
        with open(p, 'wb') as f:
            f.write(os.urandom(4096))
        with self.assertRaises(cardinfo.CardError):
            cardinfo.read(p)
        with self.assertRaises(cardinfo.CardError):
            cardinfo.read(os.path.join(self.tmp.name, 'missing.img'))

    def test_a_volume_without_ver_info(self):
        p, _ = self.card({'DOCS': {'a.txt': b'x'}})
        with self.assertRaises(cardinfo.CardError) as c:
            cardinfo.read(p)
        self.assertIn('not a Clarion map card', str(c.exception))

    def test_stock_size_by_series(self):
        i = cardinfo.CardInfo('x', int(15.09 * cardinfo.GIB), series='QY8')
        self.assertTrue(i.stock_size)
        i.size = 8 * cardinfo.GIB + 1
        self.assertFalse(i.stock_size)
        i.series, i.size = 'QY7', int(7.42 * cardinfo.GIB)
        self.assertTrue(i.stock_size)
        i.size = 32 * cardinfo.GIB
        self.assertFalse(i.stock_size)

    def test_report_lines(self):
        i = cardinfo.read(self.card(fakecard.qy8())[0])
        text = dict(cardinfo.lines(i, UNITS))
        self.assertEqual(text['app version'], 'G218ENNI.120')
        self.assertEqual(text['can be the base of'], 'ZE1')
        self.assertIn('not a stock size', text['size'])


if __name__ == '__main__':
    unittest.main()
