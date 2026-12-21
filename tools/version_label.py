#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Write a build label into the map file headers, for the Navigation Version screen.

    version_label.py status IMAGE
    version_label.py label IMAGE TEXT

Every map file on partition 1 whose first sector carries "DATA VERSION YY/MM/DD/NN" (UTF-16BE) has
8 characters right after it, 0xffff in a stock file. LABEL writes TEXT there (at most 8 ASCII
characters, padded with 0xffff); DATA VERSION is not touched. The unit shows the label only with
the getMapVersion patch from navgeneral_patch.py; without it the screen shows the year range as
before. Never mounts.
"""
import collections
import os
import re
import struct
import sys

import navgeneral_patch

SECTOR = 512
MAGIC = 'CLARION'.encode('utf-16be')
VERSION = 'DATA VERSION '.encode('utf-16be')
VERSION_CHARS, LABEL_CHARS = 24, 8
PAD = b'\xff\xff'
NAME = re.compile(r'([A-Z]{2})-(\d{1,4})-')


def label_for(name):
    """'IS-148-' from a build file name such as IS-148-ZE0-slug.img."""
    m = NAME.match(os.path.basename(name))
    if not m:
        raise SystemExit('%r does not start with XX-NNN-: no label to derive' % name)
    label = '%s-%s-' % m.groups()
    if len(label) > LABEL_CHARS:
        raise SystemExit('label %r is longer than %d characters' % (label, LABEL_CHARS))
    return label


def encode(text):
    if len(text) > LABEL_CHARS or not all(0x20 <= ord(ch) < 0x7f for ch in text):
        raise SystemExit('label must be at most %d printable ASCII characters' % LABEL_CHARS)
    return text.encode('utf-16be') + PAD * (LABEL_CHARS - len(text))


def slot_of(sec):
    """Offset of the label slot in a header sector, or None when it is not a map header."""
    i = sec.find(VERSION)
    if not sec.startswith(MAGIC) or i < 0 or i % 2:
        return None
    slot = i + VERSION_CHARS * 2
    if slot + LABEL_CHARS * 2 > SECTOR:
        raise SystemExit('version string too close to the sector end')
    return slot


def slot_text(sec, slot):
    """The label in a slot, '' when it is padding, None when it holds something else."""
    chars = struct.unpack_from('>%dH' % LABEL_CHARS, sec, slot)
    n = next((k for k, ch in enumerate(chars) if ch == 0xffff), LABEL_CHARS)
    if any(ch != 0xffff for ch in chars[n:]) or not all(0x20 <= ch < 0x7f for ch in chars[:n]):
        return None
    return ''.join(map(chr, chars[:n]))


def fat32_files(f):
    """Yield (path, image offset of the first cluster, size) for every file on partition 1."""
    f.seek(SECTOR)
    mbr = f.read(SECTOR)            # the real table is at sector 1
    if mbr[510:] != b'\x55\xaa':
        f.seek(0)
        mbr = f.read(SECTOR)
    ptype, lba = mbr[446 + 4], struct.unpack_from('<I', mbr, 446 + 8)[0]
    base = lba * SECTOR
    f.seek(base)
    bs = f.read(SECTOR)
    if ptype not in (0x0b, 0x0c) or bs[82:87] != b'FAT32':
        raise SystemExit('partition 1 is not FAT32')
    bps, spc, reserved, nfats = struct.unpack_from('<HBHB', bs, 11)
    fatsz, root = struct.unpack_from('<I', bs, 36)[0], struct.unpack_from('<I', bs, 44)[0]
    f.seek(base + reserved * bps)
    fat = f.read(fatsz * bps)
    heap, csize = base + (reserved + nfats * fatsz) * bps, bps * spc

    def chain(c):
        seen = set()
        while 2 <= c < 0x0ffffff8 and c not in seen:
            seen.add(c)
            yield c
            c = struct.unpack_from('<I', fat, c * 4)[0] & 0x0fffffff

    def walk(c, path):
        for cl in chain(c):
            f.seek(heap + (cl - 2) * csize)
            d = f.read(csize)
            for i in range(0, csize, 32):
                e = d[i:i + 32]
                if e[0] == 0:
                    return
                if e[0] == 0xe5 or e[11] & 0x08 or e[:1] == b'.':   # deleted, long name or volume label, dot entries
                    continue
                name = e[:8].rstrip().decode('ascii', 'replace')
                if e[8:11].strip():
                    name += '.' + e[8:11].rstrip().decode('ascii', 'replace')
                first = struct.unpack_from('<H', e, 20)[0] << 16 | struct.unpack_from('<H', e, 26)[0]
                if e[11] & 0x10:
                    yield from walk(first, path + '/' + name)
                elif first >= 2:
                    yield path + '/' + name, heap + (first - 2) * csize, struct.unpack_from('<I', e, 28)[0]

    yield from walk(root, '')


def headers(f):
    """Yield (path, image offset of the header sector, sector, label slot offset) of every map file."""
    for path, at, size in fat32_files(f):
        if size < SECTOR:
            continue
        f.seek(at)
        sec = f.read(SECTOR)
        slot = slot_of(sec)
        if slot is not None:
            yield path, at, sec, slot


def write_label(f, text):
    """Write text into every map header's slot and read each back; returns how many headers."""
    new = encode(text)
    found = list(headers(f))
    if not found:
        raise SystemExit('no map file header with DATA VERSION found')
    for p, at, sec, slot in found:
        if slot_text(sec, slot) is None:
            raise SystemExit('refusing: %s has other data after DATA VERSION' % p)
    for p, at, sec, slot in found:
        f.seek(at + slot)
        f.write(new)
    f.flush()
    for p, at, sec, slot in found:
        f.seek(at)
        if f.read(SECTOR) != sec[:slot] + new + sec[slot + len(new):]:
            raise SystemExit('%s: read-back differs' % p)
    return len(found)


def labels(f):
    """Counter of label text ('' = none, None = other data) over the map headers."""
    return collections.Counter(slot_text(sec, slot) for _, _, sec, slot in headers(f))


def write_card(image, text):
    with open(image, 'r+b') as f:
        return write_label(f, text)


def dll_state(image):
    """'patched', 'stock', 'unknown' or 'no lz4' for the card's nav image."""
    try:
        navgeneral_patch.lz4_block()
    except SystemExit:
        return 'no lz4'
    with open(image, 'rb') as f:
        return navgeneral_patch.card_state(f) or 'unknown'


def main(argv):
    if len(argv) < 3 or argv[1] not in ('status', 'label') or (argv[1] == 'label') != (len(argv) == 4):
        raise SystemExit(__doc__)
    mode, image = argv[1], argv[2]
    if mode == 'label':
        n = write_card(image, argv[3])
        print('label %r written to %d map file headers' % (argv[3], n) if argv[3] else 'label cleared in %d map file headers' % n)
        return
    with open(image, 'rb') as f:
        found = labels(f)
    print('map file headers with DATA VERSION: %d' % sum(found.values()))
    for t, n in found.items():
        print('  %d x %s' % (n, 'no label (padding)' if t == '' else 'slot holds other data' if t is None else 'label %r' % t))
    print('getMapVersion patch: %s' % dll_state(image))


if __name__ == '__main__':
    main(sys.argv)
