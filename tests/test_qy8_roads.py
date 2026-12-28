#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for QY8 X08-03 road classes, ADDRE clamping, PT refs, and --all-drivable."""
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / 'tools'
sys.path.insert(0, str(TOOLS))

import addre_io  # noqa: E402
import clarion_format  # noqa: E402
import fa_encode  # noqa: E402
import osm_roads  # noqa: E402
import rd_encode  # noqa: E402


class Qy8RoadsTest(unittest.TestCase):
    def test_addre_io_clamps_out_of_range_last_level(self):
        fmt = clarion_format.get('x08-03')
        rec = addre_io.name_record('Rua Teste', 0x1000, 0x2000, (1, 2, 300), b'', fmt=fmt)
        self.assertIsInstance(rec, (bytes, bytearray))
        self.assertIn(b'\xff', rec)

    def test_fa_encode_extra_classes_survive_market_switch(self):
        self.addCleanup(fa_encode.use_market, None)
        for key in ('service_minor', 'road', 'pedestrian'):
            self.assertIn(key, fa_encode.CLASSES)
        fa_encode.use_market('usa')
        for key in ('service_minor', 'road', 'pedestrian'):
            self.assertIn(key, fa_encode.CLASSES)

    def test_rd_encode_extra_speeds(self):
        self.assertEqual(rd_encode.SPEED_KMH['service_minor'], 10)
        self.assertEqual(rd_encode.SPEED_KMH['track'], 15)
        self.assertEqual(rd_encode.SPEED_KMH['road'], 30)
        self.assertEqual(rd_encode.SPEED_KMH['pedestrian'], 15)

    def test_osm_roads_pt_ref_normalization(self):
        self.assertEqual(osm_roads.normalize_ref('EN 101;EM 506;(CM 105)', 620), 'N101;M506;(M105)')
        self.assertEqual(osm_roads.normalize_ref('ER 102', 620), 'R102')
        self.assertEqual(osm_roads.normalize_ref('EN 101', 250), 'EN 101')
        d = osm_roads.dest_tags({'destination:ref': 'EN 101', 'destination': 'Braga'}, country=620)
        self.assertEqual(d, {'destination:ref': 'N101', 'destination': 'Braga'})

    def test_osm_roads_all_drivable_opt_in(self):
        self.assertIsNotNone(osm_roads.keep({'highway': 'track'}, all_drivable=False))
        self.assertIsNone(osm_roads.keep({'highway': 'track'}, all_drivable=True))
        self.assertEqual(
            osm_roads.effective_hw({'highway': 'service', 'service': 'driveway'}, 'service', all_drivable=True),
            'service_minor',
        )
        self.assertEqual(
            osm_roads.effective_hw({'highway': 'residential', 'access': 'private'}, 'residential', all_drivable=True),
            'service_minor',
        )
        self.assertIsNone(osm_roads.keep({'highway': 'pedestrian', 'motor_vehicle': 'destination'}))
        self.assertIsNotNone(osm_roads.keep({'highway': 'pedestrian'}))


if __name__ == '__main__':
    unittest.main()
