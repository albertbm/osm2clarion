# SPDX-License-Identifier: GPL-3.0-or-later
"""One state's search files come off a card, the others stay."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
import stale_search


class TestStateSearchFiles(unittest.TestCase):
    NAMES = ['ADDRE024.DAT.cmp', 'ADDRE025.DAT.cmp', 'ADDRE025.DAT.ind', 'INTER025.DAT.cmp', 'INTER025.DAT.ind',
             'POINT025.DAT.cmp', 'POINT025.DAT.ind', 'FRWAY025.DAT.cmp', 'FRWAY025.DAT.ind', 'POINT026.DAT.cmp']

    def test_one_state_and_the_kinds_asked_for(self):
        gone = stale_search.stale_files(self.NAMES, {24: 25}, ('ADDRE', 'POINT', 'FRWAY'))
        self.assertEqual(gone, ['ADDRE025.DAT.cmp', 'ADDRE025.DAT.ind', 'FRWAY025.DAT.cmp', 'FRWAY025.DAT.ind',
                                'POINT025.DAT.cmp', 'POINT025.DAT.ind'])

    def test_every_kind_without_a_list(self):
        self.assertIn('INTER025.DAT.cmp', stale_search.stale_files(self.NAMES, {24: 25}))

    def test_the_list_of_compressed_files_loses_their_entries_only(self):
        rows = [b'\\SystemSD\\REFER001\\ADDRE025.DAT', b'\\SystemSD\\REFER001\\INTER025.DAT',
                b'\\SystemSD\\REFER001\\POINT025.DAT', b'\\SystemSD\\_CMP_LST_NCG2K2\\']
        out = stale_search.unlisted(b'\0'.join(rows), ['ADDRE025.DAT.cmp', 'ADDRE025.DAT.ind', 'POINT025.DAT.cmp'])
        self.assertEqual(out, b'\0'.join([rows[1], rows[3]]))
        self.assertIsNone(stale_search.unlisted(b'\0'.join(rows), ['FRWAY025.DAT.cmp']))


if __name__ == '__main__':
    unittest.main()
