# SPDX-License-Identifier: GPL-3.0-or-later
"""Byte layouts of small writers that no other test reads back: the master file's bounds and
level counts, a building's outline, a camera's record slot and the background's rounding."""
import contextlib
import io
import os
import struct
import sys
import tempfile
import unittest
import zlib

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import camera_write
import clarion_tile
import house_encode
import make_mmain
import tile_header
try:
    import bg_encode
except ImportError:
    bg_encode = None

BOX = (4800, 1280, -1200, 4080)


def header(groups):
    return bytes(tile_header.author(groups, [], BOX, '17/09/01/01', 'NAVTEQ 17Q2'))


class TestMasterFile(unittest.TestCase):
    def test_bounds_and_summed_level_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = {}
            for name, groups in (('card', [(1, [(1, 0x19, 900), (2, 0x19, 800)]), (2, [(1, 0x90, 700)])]),
                                 ('a', [(1, [(1, 0x19, 3), (2, 0x19, 1)]), (2, [(1, 0x90, 5)])]),
                                 ('b', [(1, [(1, 0x19, 4), (2, 0x19, 2)]), (2, [(1, 0x90, 6)])])):
                paths[name] = os.path.join(tmp, name + '.DAT')
                with open(paths[name], 'wb') as f:
                    f.write(header(groups))
            out = os.path.join(tmp, 'MMAIN001.DAT')
            old = sys.argv
            sys.argv = ['make_mmain.py', '--profile', 'iceland', paths['card'], out, paths['a'], paths['b']]
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    make_mmain.main()
            finally:
                sys.argv = old
            with open(out, 'rb') as f:
                d = f.read()
        bounds = (4800, 1280, -1680, 3600)      # profiles/iceland.toml
        self.assertEqual(struct.unpack_from('>4h', d, 0x184), bounds)
        self.assertEqual(struct.unpack_from('>2h', d, 0x5d0), bounds[1:3])
        table, _ = clarion_tile.walk(d, 0x1ac, 4)
        counts = {(sid, e[0]): struct.unpack('>H', e[2:])[0] for sid, ents in table for e in ents}
        self.assertEqual(counts, {(1, 1): 7, (1, 2): 3, (2, 1): 11})


class TestBuildingOutline(unittest.TestCase):
    def test_steps_are_x_then_y(self):
        b = house_encode.shape_bytes(dict(type=0x0102, pts=[(10, 20), (13, 18), (13, 25)]), 3)
        self.assertEqual(struct.unpack_from('>7H', b), (3, 0x0102, 3, 0, 0xffff, 10, 20))
        self.assertEqual(struct.unpack_from('>4b', b, 14), (3, -2, 0, 7))


class TestCameraRecord(unittest.TestCase):
    def test_the_slot_holds_both_lengths_in_words(self):
        plain = bytes(range(200)) * 3
        slot = dict(body=bytes(64))
        rec = dict(k=3, raw=b'', words=0)
        camera_write.write_record(slot, rec, plain)
        self.assertEqual(zlib.decompress(rec['raw']), plain)
        self.assertEqual(rec['words'], 300)
        self.assertEqual(struct.unpack_from('>II', slot['body'], 24), (len(rec['raw']) // 2, 300))
        self.assertEqual(slot['body'][:24] + slot['body'][32:], bytes(56))


@unittest.skipIf(bg_encode is None, 'needs shapely')
class TestBackgroundRounding(unittest.TestCase):
    def test_a_coordinate_rounds_to_the_nearest_unit(self):
        units = bg_encode.UNITS
        self.assertEqual(bg_encode.quant(10.6, 0, units), 11)
        self.assertEqual(bg_encode.quant(10.4, 0, units), 10)
        self.assertEqual(bg_encode.quant(-5, 0, units), 0)
        self.assertEqual(bg_encode.quant(units + 5, 0, units), units - 1)


if __name__ == '__main__':
    unittest.main()
