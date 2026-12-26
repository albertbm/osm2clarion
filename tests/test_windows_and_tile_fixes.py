#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for Windows compatibility helpers and tile/DRSTR header fixes."""
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent / 'tools'
sys.path.insert(0, str(TOOLS))

import bg_encode  # noqa: E402
import cardcopy  # noqa: E402
import clarion_format  # noqa: E402
import doctor  # noqa: E402
import drstr_add  # noqa: E402
import drstr_refresh  # noqa: E402


class WindowsHelpersTest(unittest.TestCase):
    def test_cardcopy_clone_win32_skips_cp_and_chmod(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / 'src.img'
            dst = Path(td) / 'dst.img'
            src.write_bytes(b'clarion-test')
            with (
                mock.patch.object(sys, 'platform', 'win32'),
                mock.patch.object(cardcopy.subprocess, 'run') as m_run,
                mock.patch.object(cardcopy.os, 'chmod') as m_chmod,
            ):
                cardcopy.clone(str(src), str(dst))
            m_run.assert_not_called()
            m_chmod.assert_not_called()
            self.assertEqual(dst.read_bytes(), b'clarion-test')

    def test_doctor_skips_cp_check_on_win32(self):
        with mock.patch.object(sys, 'platform', 'win32'):
            res = doctor.check_tools({}, which=lambda _name: None, py=(3, 12, 0), uv_version='0.5.0')
        names = [r.name for r in res]
        self.assertNotIn('cp', names)


class BgEncodeTemplateCleanTest(unittest.TestCase):
    def test_assemble_tile_clears_stale_sec4_and_extra_slots(self):
        fmt = clarion_format.get('x08-03')
        tmpl = bytearray(0x1000)
        ver = fmt.ident[0xA0].encode('ascii')
        tmpl[0xA0 : 0xA0 + len(ver)] = ver
        tmpl[0xE0 : 0xE0 + 42] = 'DATA VERSION 18/02/05/01'.encode('utf-16-be')[:42]
        tmpl[0x1AC:0x3AC] = b'\xAA' * (0x3AC - 0x1AC)
        for si in range(2, 6):
            struct.pack_into('>IH', tmpl, 0x800 + 6 * si, 0x123456, 7)

        y0, x0 = 57, 888
        plain, comp = bg_encode.build_parcel_record(1, y0, x0, 0, 0, [], [], [])
        d1 = bg_encode.make_dir(1, y0, x0, {0: {0: (plain, comp)}})
        d1['_recs'] = {0: {0: (plain, comp)}}
        with mock.patch.object(bg_encode, 'FMT', fmt):
            out = bg_encode.assemble_tile('B38R080R', bytes(tmpl), {1: [d1], 2: []})

        self.assertNotIn(b'\xAA', out[0x1AC:0x3AC])
        for si in range(2, min(fmt.sect_slots, 16)):
            off, cnt = struct.unpack_from('>IH', out, 0x800 + 6 * si)
            self.assertEqual((off, cnt), (0xFFFFFFFF, 0))


class DrstrRefreshMapalLastTest(unittest.TestCase):
    def test_drstr_add_keeps_lev3456r_last_for_mapal001(self):
        def node(name, own, parent, count, offset):
            return (
                name.encode('ascii').ljust(20, b'\0')
                + struct.pack('<HHH', own, parent, count)
                + b'\0' * 10
                + struct.pack('<I', offset)
            )

        def entry(name, typ, val):
            return name.encode('ascii').ljust(20, b'\0') + struct.pack('<H', typ) + b'\0' * 6 + struct.pack('<I', val)

        raw = (
            node('/', 0, 0, 1, 80)
            + node('MAPAL001', 1, 0, 1, 112)
            + entry('MAPAL001', 1, 1)
            + entry('LEV3456R.DAT', 0, 100)
        )
        updated = drstr_add.add(raw, 'MAPAL001', [('B38R080R.DAT', 200)], last='LEV3456R.DAT')[0]
        rec = [r for r in drstr_add.dir_records(updated) if r['name'] == 'MAPAL001'][0]
        names = [n for n, _t, _s in drstr_add.children(updated, rec)]
        self.assertEqual(names, ['B38R080R.DAT', 'LEV3456R.DAT'])
        self.assertIn(
            "last='LEV3456R.DAT' if d == 'MAPAL001' else None",
            Path(drstr_refresh.__file__).read_text(encoding='utf-8'),
        )


if __name__ == '__main__':
    unittest.main()
