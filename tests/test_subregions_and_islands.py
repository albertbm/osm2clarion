#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for sub-region partial updates, overseas clipping, and QY8 island profiles."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / 'tools'
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / 'addr'))

import build_inter  # noqa: E402
import clarion_bg  # noqa: E402
import clarion_format  # noqa: E402
import clarion_profile  # noqa: E402
import gen_profile  # noqa: E402
import inter_resolve  # noqa: E402


class SubregionsAndIslandsTest(unittest.TestCase):
    def test_gen_profile_check_box_accepts_custom_bounds(self):
        # Azores sits at -31.6..-24.8 E, which fails default EUROPE_BOUNDS (-20..68 E)
        # but succeeds with shifted bounds (-36..52 E = -2160..3120 arcmin).
        with self.assertRaises(gen_profile.ProfileError):
            gen_profile.check_box('Azores', (-31.6, 36.8, -24.8, 39.9))
        gen_profile.check_box('Azores', (-31.6, 36.8, -24.8, 39.9), bounds=(4800, 1280, -2160, 3120))

    def test_parcel_in_cells_matches_tile_square(self):
        sq = [clarion_bg.tile_cell('B38R070R')]
        # Build a parcel code at the center of B38R070R (y=yb+2, x=xb+2) -> level 1 sub-parcel
        yb, xb = sq[0]
        y1, x1 = (yb + 2) * 32, (xb + 2) * 32
        la, lo = clarion_bg.parcel_code(1, y1, x1)
        self.assertTrue(build_inter._parcel_in_cells(la, lo, sq))
        self.assertTrue(inter_resolve._parcel_in_cells(la, lo, sq))
        # Outside B38R070R (shift 20 tiles east)
        la2, lo2 = clarion_bg.parcel_code(1, y1, x1 + 640)
        self.assertFalse(build_inter._parcel_in_cells(la2, lo2, sq))
        self.assertFalse(inter_resolve._parcel_in_cells(la2, lo2, sq))

    def test_qy8_profiles_load_cleanly(self):
        self.addCleanup(clarion_format.zone, None)
        expected = {
            'portugal-qy8.toml': (620, 'x08-03', False, ['B30R070R', 'B38R070R'], None),
            'madeira-qy8.toml': (620, 'x08-03', False, ['B30R078R'], None),
            'canary-islands-qy8.toml': (724, 'x08-03', False, ['B28R078R'], 0),
            'azores-qy8.toml': (620, 'x08-03', True, ['B30R080R', 'B38R080R', 'B38R088R'], -1),
        }
        for fname, (country, fmt, shift, cells, utc_offset) in expected.items():
            p = clarion_profile.load(str(ROOT / 'profiles' / fname))
            self.assertEqual(p.country, country, fname)
            self.assertEqual(p.format, fmt, fname)
            self.assertEqual(bool(p.shift), shift, fname)
            area_key = fname.replace('-qy8.toml', '')
            self.assertEqual(p.areas[area_key]['cells'], cells, fname)
            self.assertEqual(p.raw['roads'].get('utc_offset'), utc_offset, fname)


if __name__ == '__main__':
    unittest.main()
