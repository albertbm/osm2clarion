# SPDX-License-Identifier: GPL-3.0-or-later
"""Write the Clarion ZCODE postcode-search family (decompressed form).

Same letter trie as ADDRE, digits for keys, 16-byte records and no name block.
"""
import struct

from addre_io import ALIGN, addr, build_trie, unaddr

ZREC = 16
ZREC_W = 8


def assemble(prefix, codes, levels, cr=12, kw=1):
    """codes: sorted postcode strings. `levels` maps each code to its area ladder.

    One 16-byte record per code: the ladder as big-endian halfwords, country first,
    0xff for a level the code does not reach, then two zero bytes. Measured on
    `ZCODE002`, where each of Andorra's seven codes carries (country, parish) and
    leaves the settlement 0xffff, and on `ZCODE013`, where Italy's 12,900 carry up to
    all five. So this is what ties a postcode to a town.
    """
    codes = sorted(codes)
    keys = [(c.encode('ascii'), i, 1) for i, c in enumerate(codes)]
    node, first, _nroot = build_trie(keys, cr, kw, ZREC_W)
    out = bytearray(prefix)
    out[0x1032] = cr // 2
    out[0x1033] = kw
    struct.pack_into('>I', out, 0x1006, len(node) // 2)
    struct.pack_into('>H', out, 0x100e, first)
    struct.pack_into('>I', out, 0x1016, len(keys) * ZREC_W)
    struct.pack_into('>H', out, 0x101a, ZREC_W)
    out += node
    out += b'\x00' * ((-len(out)) % ALIGN)
    # 0x1012 is the record block's own sector address. It is exact on all 36 factory
    # ZCODE files and the donor prefix carries the donor's value, which points past
    # the end of a smaller file.
    struct.pack_into('>I', out, 0x1012, addr(len(out)))
    for c in codes:
        lv = levels[c]
        body = struct.pack('>%dH' % len(lv), *lv)
        rec = body + b'\xff' * (ZREC - 2 - len(body)) + b'\x00\x00'
        assert len(rec) == ZREC, (c, len(rec))
        out += rec
    out += b'\x00' * ((-len(out)) % ALIGN)
    return bytes(out)


def records_at(d):
    """(offset, count) of the 16-byte records of a ZCODE file: the frame header (at 0x1000
    or a later 256-byte slot, the X08-02 files open on an empty one) whose node size is set
    gives the record block's sector address at +0x12 and its size in halfwords at +0x16.
    Measured on the EU 2011 card's ZCODE021 (Poland: frame at 0x1100, 45,736 records)."""
    for h in range(0x1000, 0x1800, ALIGN):
        if struct.unpack_from('>I', d, h + 6)[0] in (0, 0xffffffff):
            continue
        off = unaddr(struct.unpack_from('>I', d, h + 0x12)[0])
        n = struct.unpack_from('>I', d, h + 0x16)[0] // ZREC_W
        if off + n * ZREC <= len(d):
            return off, n
    raise ValueError('no ZCODE frame with records')


def remap(d, fn):
    """The ZCODE file with every record's ladder sent through fn (a ladder without its 0xffff
    tail, country first, to the new one). The keys and the trie stay: only the records name
    other rows."""
    off, n = records_at(d)
    out = bytearray(d)
    for i in range(n):
        o = off + i * ZREC
        hw = struct.unpack_from('>7H', d, o)
        k = hw.index(0xffff) if 0xffff in hw else 7
        lv = tuple(fn(hw[:k]))
        assert len(lv) <= 7, lv
        out[o:o + ZREC - 2] = struct.pack('>%dH' % len(lv), *lv) + b'\xff' * (ZREC - 2 - 2 * len(lv))
    return bytes(out)
