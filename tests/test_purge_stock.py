#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A straight factory dump works as the base: the folders a build writes whole lose their stock files."""
import tempfile
import types
import unittest
from unittest import mock

import genlev


class Ed:
    def __init__(self, files):
        self.files = files

    def load(self, d):
        return None, [types.SimpleNamespace(name=n) for n in self.files[d]]

    def write(self, *a):
        pass

    def close(self):
        pass


class TestPurgeStock(unittest.TestCase):
    def run_purge(self, groups, allow=()):
        with tempfile.TemporaryDirectory() as t:
            g = genlev.load(t)
            g.CONFIG['allow_leftovers'] = list(allow)
            stock = {d: ['STOCK.DAT', 'MINE.DAT'] for d in ('MAPAL001', 'REFER001', 'REFER002', 'HOUSE001')}
            kept = {}
            with mock.patch.object(g, 'Editor', lambda img: Ed(stock)), \
                    mock.patch.object(g, 'ed_read', lambda *a: b''), \
                    mock.patch.object(g, 'purge', lambda ed, drs, d, keep: kept.setdefault(d, keep) and drs):
                g.purge_stock('x.img', {'MAPAL001/MINE.DAT': 0, 'REFER001/MINE.DAT': 0}, groups)
            return kept

    def test_tiles_and_lev_purge_the_map_folder_only(self):
        self.assertEqual(sorted(self.run_purge(['lev', 'tiles'])), ['MAPAL001'])

    def test_a_lone_group_purges_nothing(self):
        self.assertEqual(self.run_purge(['lev']), {})
        self.assertEqual(self.run_purge(['tiles']), {})

    def test_all_three_purge_the_map_and_both_refer_folders(self):
        self.assertEqual(sorted(self.run_purge(['lev', 'tiles', 'addr'])), ['MAPAL001', 'REFER001', 'REFER002'])

    def test_allowed_leftovers_are_kept(self):
        kept = self.run_purge(['lev', 'tiles'], allow=['MAPAL001/STOCK.DAT'])
        self.assertIn('MAPAL001/STOCK.DAT', kept['MAPAL001'])


if __name__ == '__main__':
    unittest.main()
