#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A background layer's subgroups by format. The QY8 cards open one per shape type on
polygon and line layers, types rising, lakes before bays on layer 7 and 0x25 last on
layer 5; a QY7 layer is one subgroup with its types mixed.

The factory case needs a QY8 tile; set OSM2CLARION_FACTORY_TILE or it skips.
"""
import os
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))

import bg_encode, clarion_bg, clarion_format
from tile_scan import TileScan

TILE = os.environ.get('OSM2CLARION_FACTORY_TILE')


def squares(*types):
    return [dict(type=t, ref=0xffff, pts=[(i, 0), (i + 1, 0), (i + 1, 1), (i, 1), (i, 0)]) for i, t in enumerate(types)]


def record(extra, fmt):
    old, bg_encode.FMT = bg_encode.FMT, fmt
    try:
        return bg_encode.build_parcel_record(1, 96, 898, 7, 9, [], [], [], extra_layers=extra)[0]
    finally:
        bg_encode.FMT = old


def types(g):
    return [[s['type'] for s in sub['shapes']] for sub in [g] + g.get('more', [])]


class Subgroups(unittest.TestCase):
    def test_qy8_opens_a_subgroup_per_type_in_rising_order(self):
        plain = record({3: squares(0xc01d, 0xc01a, 0xc01b, 0xc01a)}, clarion_format.X08_03)
        r = clarion_bg.parse_record(plain)
        self.assertEqual(types(r['layers'][3]), [[0xc01a, 0xc01a], [0xc01b], [0xc01d]])
        self.assertEqual([s['pts'][0][0] for s in r['layers'][3]['shapes']], [1, 3], 'shapes keep their order inside a type')
        off = 4 * (11 + struct.unpack_from('>H', plain, 44 + 4 * 3)[0])
        self.assertEqual(struct.unpack_from('>7H', plain, off), (3, 7, 0x8002, 7 + 18, 0x8001, 7 + 27, 0x8001))
        self.assertEqual(clarion_bg.build_record(r), plain)

    def test_qy8_lakes_come_before_bays(self):
        r = clarion_bg.parse_record(record({7: squares(0xc014, 0xc015, 0xc014)}, clarion_format.X08_03))
        self.assertEqual(types(r['layers'][7]), [[0xc015], [0xc014, 0xc014]])

    def test_qy8_layer_5_ends_with_0x25(self):
        r = clarion_bg.parse_record(record({5: squares(0x5025, 0x5074, 0x5022, 0x5073)}, clarion_format.X08_03))
        self.assertEqual(types(r['layers'][5]), [[0x5022], [0x5073], [0x5074], [0x5025]])

    def test_one_type_is_one_subgroup_in_both(self):
        extra = {3: squares(0xc01a, 0xc01a), 7: squares(0xc015)}
        self.assertEqual(record(extra, clarion_format.X08_03), record(extra, clarion_format.X08_02))

    def test_qy7_keeps_one_subgroup_with_types_mixed(self):
        mixed = squares(0xc01d, 0xc01a, 0xc01b, 0xc01a)
        r = clarion_bg.parse_record(record({3: mixed}, clarion_format.X08_02))
        self.assertEqual(types(r['layers'][3]), [[0xc01d, 0xc01a, 0xc01b, 0xc01a]])

    def test_unmeasured_layer_11_types_are_refused(self):
        with self.assertRaises(ValueError):
            clarion_bg.typed_group(11, 0x40, squares(0xc0cb, 0xc009))

    @unittest.skipUnless(TILE, 'set OSM2CLARION_FACTORY_TILE to a QY8 factory tile')
    def test_factory_layers_rebuild_from_their_shapes(self):
        n = 0
        with TileScan(TILE) as t:
            self.assertEqual(t.fmt, clarion_format.X08_03)
            for r in t.records(section=1):
                if r.level not in (1, 2) or r.is_road_pair: continue
                p = r.plain()
                if struct.unpack_from('>H', p, 4)[0] != 0x19: continue
                for li, g in clarion_bg.parse_record(p)['layers'].items():
                    subs = [g] + g.get('more', []) if 'raw' not in g else []
                    kinds = {s['kind'] for s in subs}
                    flat = [s for sub in subs for s in sub['shapes']]
                    # points are one mixed subgroup; layers 8 and 9 hold a type's polygons, then its lines
                    if kinds - {0x40, 0x80} or len(kinds) != 1 or {s['type'] & 0xff for s in flat} & {0xca, 0xcb}: continue
                    self.assertEqual(clarion_bg.build_group(clarion_bg.typed_group(li, subs[0]['kind'], flat)),
                                     clarion_bg.build_group(g), 'layer %d of %r' % (li, r))
                    n += len(subs) > 1
        self.assertGreater(n, 0, 'the tile has no layer with two subgroups')


if __name__ == '__main__':
    unittest.main()
