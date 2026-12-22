# SPDX-License-Identifier: GPL-3.0-or-later
"""version_label and navgeneral_patch: label slot read and write, name to label, the patch site."""
import os
import sys
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import navgeneral_patch as ngp
import version_label as vl


def header(label=b''):
    sec = bytearray(b'\0' * 512)
    sec[:14] = vl.MAGIC
    ver = 'DATA VERSION 14/10/20/01'.encode('utf-16be')
    sec[0x40:0x40 + len(ver)] = ver
    slot = 0x40 + len(ver)
    sec[slot:slot + 16] = (label + vl.PAD * 8)[:16]
    return bytes(sec), slot


class TestVersionLabel(unittest.TestCase):
    def test_slot_is_right_after_the_version_string(self):
        sec, slot = header()
        self.assertEqual(vl.slot_of(sec), slot)
        self.assertEqual(vl.slot_text(sec, slot), '')

    def test_write_and_read_back(self):
        sec, slot = header()
        new = vl.encode('IS-148-')
        out = sec[:slot] + new + sec[slot + 16:]
        self.assertEqual(len(new), 16)
        self.assertEqual(vl.slot_text(out, slot), 'IS-148-')
        self.assertEqual(out[:slot], sec[:slot])

    def test_other_data_in_slot_is_not_a_label(self):
        sec, slot = header(b'\x00\x01' * 8)
        self.assertIsNone(vl.slot_text(sec, slot))

    def test_not_a_map_header(self):
        self.assertIsNone(vl.slot_of(b'\0' * 512))

    def test_label_from_build_name(self):
        self.assertEqual(vl.label_for('/x/builds/IS-148-ZE0-slug.img'), 'IS-148-')
        self.assertEqual(vl.label_for('FI-027-ZE1-a.img.partial'), 'FI-027-')
        for bad in ('is-148-x.img', 'out.img', 'IS--x.img'):
            with self.assertRaises(SystemExit):
                vl.label_for(bad)

    def test_too_long_refused(self):
        with self.assertRaises(SystemExit):
            vl.label_for('IS-12345-ZE0.img')
        with self.assertRaises(SystemExit):
            vl.encode('123456789')
        with self.assertRaises(SystemExit):
            vl.encode('Ísland')

    def test_empty_label_is_padding(self):
        self.assertEqual(vl.encode(''), vl.PAD * 8)


class TestPatchSite(unittest.TestCase):
    def plain(self, patched):
        buf = bytearray(b'\0' * 0x200)
        ngp.p32(buf, 0x80, ngp.STOCK_BNE)
        if patched:
            buf[ngp.CODE_AT:ngp.TAIL_AT] = ngp.PATCH_BYTES
        return buf

    def test_patched_site(self):
        self.assertEqual(ngp.site_state(self.plain(True), 0), 'patched')

    def test_unknown_code_refused(self):
        self.assertEqual(ngp.site_state(self.plain(False), 0), 'unknown')

    def test_patch_length_fills_the_site(self):
        self.assertEqual(ngp.CODE_AT + len(ngp.PATCH_BYTES), ngp.TAIL_AT)


if __name__ == '__main__':
    unittest.main()
