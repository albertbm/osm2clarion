#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for per-building OSM heights in house_encode and QY8 SD reader/packer."""
import struct
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent / 'tools'
sys.path.insert(0, str(TOOLS))

import house_encode  # noqa: E402
import qy8_map_pack  # noqa: E402
import qy8_sd  # noqa: E402


class HouseHeightsTest(unittest.TestCase):
    def test_parse_building_floors(self):
        self.assertIsNone(house_encode.parse_building_floors({'building': 'yes'}))
        self.assertEqual(house_encode.parse_building_floors({'building:levels': '5'}), 5)
        self.assertEqual(house_encode.parse_building_floors({'building:levels': '3.6'}), 4)
        self.assertEqual(house_encode.parse_building_floors({'building:levels': '2;4'}), 2)
        self.assertIsNone(house_encode.parse_building_floors({'building:levels': '0'}))
        self.assertEqual(
            house_encode.parse_building_floors({'building:levels': '999'}),
            house_encode.MAX_BUILDING_FLOORS,
        )
        self.assertEqual(house_encode.parse_building_floors({'height': '18 m'}), 6)
        self.assertEqual(house_encode.parse_building_floors({'height': '12,5m'}), 4)
        self.assertEqual(house_encode.parse_building_floors({'height': '30 ft'}), 3)
        self.assertEqual(house_encode.parse_building_floors({'height': '150 cm'}), 1)
        self.assertEqual(house_encode.parse_building_floors({'building:levels': '7', 'height': '30 m'}), 7)
        self.assertEqual(house_encode.parse_building_floors({'building:levels': 'abc', 'height': '15'}), 5)


class Qy8SdAndPackTest(unittest.TestCase):
    def test_qy8_map_pack_selftest(self):
        self.assertEqual(qy8_map_pack.run_selftest(), 0)

    def test_lba1_clarion_id_shadow_mbr_sync(self):
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / 'synth.img'
            p0_lba = 64
            geom = qy8_map_pack._choose_fat32_geometry(
                1024 * 1024, 256 * 1024, min_clusters=16, align_sectors=8
            )
            with img.open('wb') as fh:
                pre = bytearray(p0_lba * qy8_sd.SECTOR)
                pre[0x1FE:0x200] = b'\x55\xAA'
                struct.pack_into('<B3xB3xII', pre, 446, 0, 0x0C, p0_lba, geom['total_sectors'])
                struct.pack_into('<B3xB3xII', pre, 446 + 16, 0, 0x0C, p0_lba + geom['total_sectors'], 16)
                pre[0x200:0x20A] = b'CLARION ID'
                pre[0x200 + 446 : 0x200 + 512] = pre[446:512]
                fh.write(pre)
                b = qy8_map_pack.Fat32Builder(fh, p0_lba, geom)
                b.finalize()
                fh.seek((p0_lba + geom['total_sectors'] + 16) * qy8_sd.SECTOR - 1)
                fh.write(b'\x00')
            data = img.read_bytes()
            self.assertEqual(data[0x200:0x20A], b'CLARION ID')
            self.assertEqual(data[0x200 + 446 : 0x200 + 512], data[446:512])


if __name__ == '__main__':
    unittest.main()
