#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A language's letters in the map font of a QY7 card: the font side of [build] map_letters.

    map_font.py CARD.img                 # what the card's font has for every set
    map_font.py CARD.img --set pl        # what would be written (a dry run)
    map_font.py CARD.img --set pl --write

A QY7 tile spells its labels in Latin-1 bytes, so ŁÓDŹ can only be written LODZ. The font
the unit draws them with has the letters all the same: `dig_pfont_ucs_iso88591_hei_wx`, an
`FDL Font` file in the CE ROM image the card carries twice (at 0x200000 and 0x2000000, each
under a 512-byte header: u32 length at +0x00, `SUM4` at +0x30, at +0x34 the sum of the
little-endian u32 words of the length bytes after the header).

The font, as read from the 2011 EU card (QSD-309-101): after a 0xC8-byte header an index
of 12,258 little-endian u32, one per code point from 0x20, then the glyph data. An entry
is `end offset << 8 | kind`: a glyph runs from the end of the code point before it to its
own end, and a code point the font lacks repeats that end with kind 0. Kind 1 is a Latin-1
glyph; kind 3 (Latin Extended-A) has four more bytes after its first.

With `--set` each letter of the set (clarion_format.MAP_SLOTS) is copied, in the kind-1
form, into the room of the Latin-1 symbol whose byte the labels then use, and the rest of
that room is zeroed. No offset moves, so every other glyph stays where it was; a glyph
that does not fit its room stops the run before anything is written. Both ROM copies and
both sums are written. The symbols given up (¢ £ ¤ ¥ § © ® ° ± ³ µ ¸ ¹ ¼ ½) are then
drawn as letters everywhere the unit uses this font, the menus included.

Running it again changes nothing. The card's other set, if it has one, is not undone:
start from the base card.
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_format  # noqa: E402

COPIES = (0x200000, 0x2000000)      # the two ROM images, from the start of the card
HEADER = 0x200                      # a ROM image's header: its length, SUM4 and the sum
LEN_AT, TAG_AT, SUM_AT = 0x00, 0x30, 0x34
MAX_LEN = COPIES[1] - COPIES[0] - HEADER
MAGIC = b'FDL Font'
INDEX_AT = 0xC8
ENTRIES = 12258
FIRST = 0x20


class FontError(Exception):
    pass


def sum4(rom):
    """The sum a ROM image's header holds: its body as little-endian u32 words."""
    n = struct.unpack_from('<I', rom, LEN_AT)[0]
    return sum(struct.unpack_from('<%dI' % (n // 4), rom, HEADER)) & 0xFFFFFFFF


class Font:
    """The map font inside one ROM image (a bytearray: header and body)."""

    def __init__(self, rom):
        n = struct.unpack_from('<I', rom, LEN_AT)[0]
        if rom[TAG_AT:TAG_AT + 4] != b'SUM4' or n % 4 or HEADER + n > len(rom):
            raise FontError('no ROM image with a SUM4 header (not a QY7 card?)')
        if sum4(rom) != struct.unpack_from('<I', rom, SUM_AT)[0]:
            raise FontError('the ROM image does not add up to its SUM4')
        self.rom = rom
        at = rom.find(MAGIC, HEADER, HEADER + n)
        while at >= 0 and not self._is_map_font(at, HEADER + n):
            at = rom.find(MAGIC, at + 1, HEADER + n)
        if at < 0:
            raise FontError('no map font in the ROM image')
        self.at, self.index = at, at + INDEX_AT
        self.glyphs = self.index + ENTRIES * 4

    def _is_map_font(self, at, end):
        """The font with the long index whose space and A are Latin-1 glyphs: the ROM has others."""
        if at + INDEX_AT + ENTRIES * 4 > end:
            return False
        space, a = (struct.unpack_from('<I', self.rom, at + INDEX_AT + (c - FIRST) * 4)[0] for c in (0x20, 0x41))
        return space & 0xFF == 1 and a & 0xFF == 1 and 0 < space >> 8 < a >> 8

    def entry(self, cp):
        return struct.unpack_from('<I', self.rom, self.index + (cp - FIRST) * 4)[0]

    def room(self, cp):
        """(offset in the glyph data, bytes) of a code point's glyph."""
        start = self.entry(cp - 1) >> 8 if cp > FIRST else 0
        return start, (self.entry(cp) >> 8) - start

    def glyph(self, cp):
        """(bytes, kind) of a code point's glyph; no bytes and kind 0 when the font lacks it."""
        off, n = self.room(cp)
        return bytes(self.rom[self.glyphs + off:self.glyphs + off + n]), self.entry(cp) & 0xFF

    def as_latin1(self, cp):
        """A glyph in the kind-1 form, or None when the font lacks it."""
        g, kind = self.glyph(cp)
        if not g or kind not in (1, 3):
            return None
        return g[:1] + g[5:] if kind == 3 else g

    def plan(self, glyphs):
        """[(slot, letter, glyph bytes, room)] for {slot: letter} code points. A slot that holds
        its letter already (a second run) is planned as it is."""
        out, bad = [], []
        for slot, cp in sorted(glyphs.items()):
            new = self.as_latin1(cp)
            _, room = self.room(slot)
            if new is None:
                bad.append('%s (U+%04X) is not in the font' % (chr(cp), cp))
            elif len(new) > room:
                bad.append('%s needs %d bytes, the room of byte 0x%02X has %d' % (chr(cp), len(new), slot, room))
            else:
                out.append((slot, cp, new, room))
        if bad:
            raise FontError('; '.join(bad))
        return out

    def slot(self, cp):
        """(entry, glyph bytes) of a code point: what a slot holds."""
        off, n = self.room(cp)
        return self.entry(cp), bytes(self.rom[self.glyphs + off:self.glyphs + off + n])

    def restore(self, base, slots):
        """The slots as the base card's font has them (a run with another set, or none, leaves
        nothing of an earlier one). Refused when the rooms lie elsewhere than in the base's."""
        for cp in slots:
            if self.room(cp) != base.room(cp) or self.glyphs - self.at != base.glyphs - base.at:
                raise FontError("the card's map font is laid out unlike the base card's (0x%02X): "
                                'run from the card step' % cp)
            entry, body = base.slot(cp)
            off, n = self.room(cp)
            self.rom[self.glyphs + off:self.glyphs + off + n] = body
            struct.pack_into('<I', self.rom, self.index + (cp - FIRST) * 4, entry)
        struct.pack_into('<I', self.rom, SUM_AT, sum4(self.rom))

    def write(self, glyphs):
        """Copy the letters into their slots and fix the sum; the number of slots changed."""
        changed = 0
        for slot, _, new, room in self.plan(glyphs):
            off, _ = self.room(slot)
            a = self.glyphs + off
            body, entry = new + bytes(room - len(new)), (off + room) << 8 | 1
            if self.rom[a:a + room] != body or self.entry(slot) != entry:
                changed += 1
            self.rom[a:a + room] = body
            struct.pack_into('<I', self.rom, self.index + (slot - FIRST) * 4, entry)
        struct.pack_into('<I', self.rom, SUM_AT, sum4(self.rom))
        return changed


def read_roms(f):
    """The card's two ROM images as bytearrays."""
    roms = []
    for base in COPIES:
        f.seek(base)
        head = f.read(HEADER)
        n = struct.unpack_from('<I', head, LEN_AT)[0] if len(head) == HEADER else 0
        if head[TAG_AT:TAG_AT + 4] != b'SUM4' or not 0 < n <= MAX_LEN:
            raise FontError('no ROM image at 0x%x (not a QY7 card?)' % base)
        roms.append(bytearray(head + f.read(n)))
    return roms


# every byte any set writes a letter into
SLOTS = sorted({ord(v) for s in clarion_format.MAP_SLOTS.values() for v in s.values()})


def write_card(path, name, dry_run=False, base=None):
    """Write the set's letters into both font copies of a card image; returns
    [(slot, letter, bytes, room)] and the number of slots that changed in the first copy.
    With base (the card the build started from) every slot of every set is first put back as
    the base has it, so another set, or none (name empty), leaves nothing of an earlier run."""
    glyphs = clarion_format.map_glyphs(name) if name else {}
    with open(path, 'rb' if dry_run else 'r+b') as f:
        fonts = [Font(rom) for rom in read_roms(f)]
        before = [fonts[0].slot(cp) for cp in SLOTS]
        plan = fonts[0].plan(glyphs)
        if fonts[1].plan(glyphs) != plan:
            raise FontError('the two ROM images hold different fonts')
        if base is not None:
            with open(base, 'rb') as b:
                was = [Font(rom) for rom in read_roms(b)]
            for font, old in zip(fonts, was):
                font.restore(old, SLOTS)
        for font in fonts:      # both planned before either is written
            font.write(glyphs)
        changed = sum(a != fonts[0].slot(cp) for a, cp in zip(before, SLOTS))
        if not dry_run:
            for base, font in zip(COPIES, fonts):
                f.seek(base)
                f.write(font.rom)
            f.flush()
            os.fsync(f.fileno())
    return plan, changed


def report(name, plan, changed):
    if not name:
        print('no [build] map_letters: every slot of the map font as the base card has it, %d changed' % changed)
        return
    print('map font, set %s: %s' % (name, '  '.join('%s in 0x%02X (%d of %d bytes)' % (chr(cp), slot, len(new), room)
                                                    for slot, cp, new, room in plan)))
    print('%d of %d slots changed' % (changed, len(plan)))


def survey(path):
    """Per set, whether this card's font holds it."""
    with open(path, 'rb') as f:
        font = Font(read_roms(f)[0])
    for name in clarion_format.MAP_SLOTS:
        try:
            plan = font.plan(clarion_format.map_glyphs(name))
            print('%s: fits  %s' % (name, ' '.join(chr(cp) for _, cp, _, _ in plan)))
        except FontError as e:
            print('%s: does not fit: %s' % (name, e))


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    ap.add_argument('image')
    ap.add_argument('--set', dest='name', choices=sorted(clarion_format.MAP_SLOTS), help='the letters to write (as [build] map_letters)')
    ap.add_argument('--write', action='store_true', help='write the card; without it a dry run')
    a = ap.parse_args(argv)
    try:
        if not a.name:
            survey(a.image)
            return 0
        report(a.name, *write_card(a.image, a.name, dry_run=not a.write))
    except FontError as e:
        raise SystemExit('map_font: %s' % e)
    if not a.write:
        print('dry run: add --write')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
