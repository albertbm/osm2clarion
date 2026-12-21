# SPDX-License-Identifier: GPL-3.0-or-later
"""The font step of [build] map_letters: a language's glyphs copied into Latin-1 symbol rooms."""
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools'))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import build
import clarion_format
import clarion_profile
import map_font

ROOM = 24       # bytes of every glyph of the made-up font but the ones a test resizes


def glyph(cp, kind, n=ROOM):
    """A glyph of n bytes that names its code point; kind 3 carries its four extra bytes."""
    tail = bytes([cp & 0xFF, cp >> 8]) * 8
    body = bytes([2]) + (b'\xb8\xff\xd6\x03' if kind == 3 else b'') + tail
    return body[:n].ljust(n, b'\x55')


def rom(sizes=None, lacking=()):
    """A ROM image whose map font has the Latin-1 range as kind 1 and every letter of every
    set as kind 3, behind a decoy font; sizes gives some code points another length."""
    sizes = sizes or {}
    letters = {cp for name in clarion_format.MAP_SLOTS for cp in clarion_format.map_glyphs(name).values()} - set(lacking)
    data, entries = bytearray(), []
    for cp in range(map_font.FIRST, map_font.FIRST + map_font.ENTRIES):
        kind = 1 if cp < 0x100 else 3 if cp in letters else 0
        if kind:
            data += glyph(cp, kind, sizes.get(cp, ROOM + (4 if kind == 3 else 0)))
        entries.append(len(data) << 8 | kind)
    font = map_font.MAGIC + bytes(map_font.INDEX_AT - 8) + struct.pack('<%dI' % map_font.ENTRIES, *entries) + data
    body = b'code' * 8 + map_font.MAGIC + b'another font, too short to be the one' + b'\0' * 3 + font
    body += bytes(-len(body) % 4)
    head = bytearray(map_font.HEADER)
    struct.pack_into('<I', head, map_font.LEN_AT, len(body))
    head[map_font.TAG_AT:map_font.TAG_AT + 4] = b'SUM4'
    out = bytearray(head + body)
    struct.pack_into('<I', out, map_font.SUM_AT, map_font.sum4(out))
    return out


def card(path, roms):
    with open(path, 'wb') as f:
        for base, r in zip(map_font.COPIES, roms):
            f.seek(base)
            f.write(r)
        f.write(b'the rest of the card')


class FontTest(unittest.TestCase):
    def test_a_letter_goes_into_its_slot_in_the_latin1_form(self):
        r = rom()
        font = map_font.Font(r)
        self.assertEqual(font.glyph(0x141), (glyph(0x141, 3, ROOM + 4), 3))
        before = {cp: font.glyph(cp) for cp in range(0x20, 0x180)}
        offsets = [font.entry(cp) >> 8 for cp in range(0x20, 0x180)]
        self.assertEqual(font.write(clarion_format.map_glyphs('pl')), 8)
        self.assertEqual(font.glyph(0xa3), (glyph(0x141, 1), 1))                 # Ł, without the four bytes
        self.assertEqual(font.glyph(0xb3), (glyph(0x17b, 1), 1))                 # Ż
        slots = set(clarion_format.map_glyphs('pl'))
        for cp, was in before.items():
            if cp not in slots:
                self.assertEqual(font.glyph(cp), was)
        self.assertEqual([font.entry(cp) >> 8 for cp in range(0x20, 0x180)], offsets)      # nothing moved
        self.assertEqual(map_font.sum4(r), struct.unpack_from('<I', r, map_font.SUM_AT)[0])
        map_font.Font(r)                                                         # and it still reads as a ROM image

    def test_a_shorter_glyph_leaves_the_rest_of_the_room_zero(self):
        font = map_font.Font(rom(sizes={0x141: 20}))
        font.write(clarion_format.map_glyphs('pl'))
        self.assertEqual(font.glyph(0xa3)[0], glyph(0x141, 3, 20)[:1] + glyph(0x141, 3, 20)[5:] + bytes(ROOM - 16))

    def test_a_second_run_changes_nothing(self):
        r = rom()
        map_font.Font(r).write(clarion_format.map_glyphs('cs'))
        once = bytes(r)
        self.assertEqual(map_font.Font(r).write(clarion_format.map_glyphs('cs')), 0)
        self.assertEqual(bytes(r), once)

    def test_a_glyph_that_does_not_fit_stops_the_run_before_anything_is_written(self):
        r = rom(sizes={0x17b: ROOM + 5})        # Ż one byte too long for its room
        was = bytes(r)
        with self.assertRaises(map_font.FontError) as e:
            map_font.Font(r).write(clarion_format.map_glyphs('pl'))
        self.assertIn('Ż needs 25 bytes, the room of byte 0xB3 has 24', str(e.exception))
        self.assertEqual(bytes(r), was)

    def test_a_letter_the_font_lacks(self):
        with self.assertRaises(map_font.FontError) as e:
            map_font.Font(rom(lacking={0x14a})).plan(clarion_format.map_glyphs('se'))
        self.assertIn('Ŋ (U+014A) is not in the font', str(e.exception))

    def test_a_rom_image_that_does_not_add_up_is_refused(self):
        r = rom()
        r[-1] ^= 1
        self.assertRaises(map_font.FontError, map_font.Font, r)
        self.assertRaises(map_font.FontError, map_font.Font, bytearray(0x400))


class CardTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, 'card.img')

    def test_both_copies_are_written_and_nothing_else(self):
        card(self.path, [rom(), rom()])
        with open(self.path, 'rb') as f:
            was = f.read()
        plan, changed = map_font.write_card(self.path, 'lv')
        self.assertEqual((len(plan), changed), (11, 11))
        with open(self.path, 'rb') as f:
            now = f.read()
        self.assertEqual(len(now), len(was))
        want = rom()
        map_font.Font(want).write(clarion_format.map_glyphs('lv'))
        for base in map_font.COPIES:
            self.assertEqual(now[base:base + len(want)], bytes(want))
            now = now[:base] + was[base:base + len(want)] + now[base + len(want):]
        self.assertEqual(now, was)

    def test_a_dry_run_writes_nothing(self):
        card(self.path, [rom(), rom()])
        with open(self.path, 'rb') as f:
            was = f.read()
        self.assertEqual(map_font.write_card(self.path, 'pl', dry_run=True)[1], 8)
        with open(self.path, 'rb') as f:
            self.assertEqual(f.read(), was)

    def test_copies_that_differ_are_refused_whole(self):
        card(self.path, [rom(), rom(sizes={0x141: 20})])
        with open(self.path, 'rb') as f:
            was = f.read()
        self.assertRaises(map_font.FontError, map_font.write_card, self.path, 'pl')
        with open(self.path, 'rb') as f:
            self.assertEqual(f.read(), was)

    def test_a_card_without_rom_images(self):
        with open(self.path, 'wb') as f:
            f.write(bytes(0x1000))
        self.assertRaises(map_font.FontError, map_font.write_card, self.path, 'pl')


PROFILE = ('name = "demo"\ncountry = 246\nformat = "%s"\n[build]\nmode = "area"\nupper_names = true\n%s'
           '[source]\nosm = "x.osm.pbf"\n[areas.demo]\nrelations = [1]\ncells = ["B58R050R"]\n'
           'bbox = [25.0, 61.0, 26.0, 62.0]\n[grid]\ncells = ["B58R050R"]\n')


class StepTest(unittest.TestCase):
    """The area build's font step, between card and cws."""

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.addCleanup(clarion_format.map_letters, '')
        self.d = Path(d.name)

    def profile(self, build_lines='', fmt='x08-02'):
        (self.d / 'profiles').mkdir(exist_ok=True)
        p = self.d / 'profiles' / 'demo.toml'
        p.write_text(PROFILE % (fmt, build_lines))
        return clarion_profile.load(str(p))

    def plan(self, build_lines=''):
        P = self.profile(build_lines)
        out, base = str(self.d / 'o.img'), str(self.d / 'b.img')
        card(base, [rom(), rom()])
        return dict(build.area_steps(P, P.path, base, out, str(self.d), 'demo', None)), out + '.partial'

    def test_the_step_writes_the_profiles_set_into_the_card_in_progress(self):
        plan, part = self.plan('map_letters = "se"\n')
        self.assertEqual(clarion_format.get('x08-02').label('Ŋuorggán'), b'\xa3uorgg\xe1n')
        card(part, [rom(), rom()])
        with mock.patch('builtins.print'):
            plan['font']()
        with open(part, 'rb') as f:
            font = map_font.Font(map_font.read_roms(f)[1])
        self.assertEqual(font.glyph(0xa3), (glyph(0x14a, 1), 1))        # Ŋ where the label's byte 0xA3 points

    def test_no_set_leaves_the_card_alone(self):
        plan, part = self.plan()
        card(part, [rom(), rom()])
        before = Path(part).read_bytes()
        with mock.patch('builtins.print') as said:
            plan['font']()
        self.assertEqual(Path(part).read_bytes(), before)
        self.assertIn('no [build] map_letters', said.call_args[0][0])

    def test_another_set_or_none_leaves_nothing_of_an_earlier_run(self):
        plan, part = self.plan('map_letters = "se"\n')
        card(part, [rom(), rom()])
        map_font.write_card(part, 'pl')         # an earlier run with another set
        with mock.patch('builtins.print'):
            plan['font']()
        with open(part, 'rb') as f:
            font = map_font.Font(map_font.read_roms(f)[0])
        self.assertEqual(font.glyph(0xa4), (glyph(0xa4, 1), 1), "pl's Ą gone: the base's ¤ again")
        self.assertEqual(font.glyph(0xa3), (glyph(0x14a, 1), 1))
        plan, part = self.plan()                # the option taken out
        with mock.patch('builtins.print'):
            plan['font']()
        self.assertEqual(Path(part).read_bytes(), Path(self.d / 'b.img').read_bytes())

    def test_a_card_font_laid_out_unlike_the_base_is_refused(self):
        plan, part = self.plan('map_letters = "pl"\n')
        card(part, [rom(sizes={0xa0: 20})] * 2)        # every room after 0xA0 four bytes earlier
        with self.assertRaisesRegex(SystemExit, 'laid out unlike the base'):
            plan['font']()

    def test_a_font_without_room_stops_the_build(self):
        plan, part = self.plan('map_letters = "pl"\n')
        card(part, [rom(sizes={0x17b: ROOM + 5})] * 2)
        with self.assertRaisesRegex(SystemExit, 'font step: .*needs 25 bytes'):
            plan['font']()

    def test_no_card_in_progress_is_said(self):
        plan, _ = self.plan('map_letters = "pl"\n')
        with self.assertRaisesRegex(SystemExit, 'card step'):
            plan['font']()

    def test_a_profile_is_refused_for_an_unknown_set_or_a_utf8_card(self):
        self.assertRaisesRegex(SystemExit, 'unknown set', self.profile, 'map_letters = "xx"\n')
        self.assertRaisesRegex(SystemExit, 'Latin-1 card', self.profile, 'map_letters = "pl"\n', 'x08-03')


class SetsTest(unittest.TestCase):
    def test_every_set_keeps_to_the_symbol_bytes_and_one_letter_a_slot(self):
        for name, slots in clarion_format.MAP_SLOTS.items():
            glyphs = clarion_format.map_glyphs(name)
            self.assertEqual(len(glyphs), len({c for c in slots if c not in clarion_format.MAP_GLYPH}), name)
            for slot, cp in glyphs.items():
                self.assertTrue(0xa1 <= slot <= 0xbf, name)        # a symbol, never a Latin-1 letter
                self.assertGreater(cp, 0xff, name)                 # a letter Latin-1 lacks
                self.assertEqual(chr(cp), chr(cp).upper(), name)

    def test_a_letter_the_font_lacks_shares_the_slot_of_its_look_alike(self):
        ro = clarion_format.MAP_SLOTS['ro']
        self.assertEqual((ro['Ș'], ro['Ț']), (ro['Ş'], ro['Ţ']))
        self.assertEqual(sorted(map(chr, clarion_format.map_glyphs('ro').values())), ['Ă', 'Ş', 'Ţ'])


if __name__ == '__main__':
    unittest.main()
