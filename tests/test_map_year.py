# SPDX-License-Identifier: GPL-3.0-or-later
"""make_mmain.map_year sets the year of MMAIN001.DAT's DATA VERSION stamp and nothing else."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import make_mmain


class TestMapYear(unittest.TestCase):
    def test_sets_only_the_year(self):
        d = b'\xff' * 224 + 'DATA VERSION 11/06/27/01'.encode('utf-16-be') + b'\xff' * 8
        out = make_mmain.map_year(d, 26)
        self.assertEqual(len(out), len(d))
        self.assertIn('DATA VERSION 26/06/27/01'.encode('utf-16-be'), bytes(out))
        self.assertEqual(bytes(out[:224]), d[:224])

    def test_no_stamp(self):
        with self.assertRaises(SystemExit): make_mmain.map_year(b'\0' * 64, 26)


if __name__ == '__main__':
    unittest.main()
