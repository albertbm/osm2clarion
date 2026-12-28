# SPDX-License-Identifier: GPL-3.0-or-later
"""Read and write the Clarion ADDRE street-search family.

Decompressed form. Offsets and sizes inside the trie are 16-bit words; so are the
name-block chunk sizes in the tail table, which is what made the block look like an
unknown codec. The name blocks are zlib with a 4 KiB window.

An X08-02 (QY7) file is the V05 layout, measured on six files of the 2014 QY7 card, which
all rebuild byte for byte (Andorra, Finland, Liechtenstein, Monaco, San Marino, Vatican):

* the street records are not stored plain. Their block holds 0x4e20, a zero word, one
  u32 size in halfwords per 20,000 records, then one zlib stream per 20,000 records, each
  padded to four bytes. Inflated, the rows are the X08-03 rows without the ten-byte shift:
  ladder first, then relation, flags, ID and name index.
* the definition frame has a third field, dndc-id, so the tail-table address and size sit
  0x18 further in, and frame byte 0x1a is 0 where X08-03 writes the record width.
* a name record has two more bytes, 00 ff, between its name length and its ladder.
* names are Latin-1 and the name blocks zlib with a 32 KiB window, padded to four bytes.
"""
import math
import os
import struct
import sys
import unicodedata
import zlib
from typing import TypedDict, TypeGuard

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_bg  # noqa: E402
import clarion_format  # noqa: E402

ALIGN = 0x100
DF_LEN = 0x100
NAMES_PER_BLOCK = 500
SREC = 22
SREC_W = 11
SREC_PRE = 0x0a        # the street records start this far into their 256-byte block
V5_PER = 20000         # street records per zlib stream in a V05 file
V5_TAIL = 0x92         # the tail-table address in a V05 definition region


def u16(d, o): return struct.unpack_from('>H', d, o)[0]
def u32(d, o): return struct.unpack_from('>I', d, o)[0]


def addr(off):
    """KIWI 1.2.7 sector address: 2 KiB sector in the high bits, 256-byte block in the low 3."""
    assert off % ALIGN == 0, off
    return (off // 0x800) << 8 | (off % 0x800) // ALIGN


def unaddr(a):
    """The byte offset a sector address points at."""
    return (a >> 8) * 0x800 + (a & 0xff) * ALIGN


# The trie key is not the display name. Measured on 13 factory ADDRE files - Andorra,
# Belgium, Croatia, Czechia, Denmark, Germany, Hungary, Norway, Poland, Portugal,
# Serbia, Slovenia, Spain, Turkey - the key is the name with every diacritic stripped
# to its base Latin letter, hyphens turned into spaces and full stops dropped, while
# the name record keeps its accents. Á -> A and Ć -> C fall out of Unicode
# decomposition; these four letters have none, so the files give them a base letter
# outright: Ø -> O 1,858 times, Ł -> L 1,285, Æ -> A 1,011, Đ -> D 147.
#
# Greek and Cyrillic keys are not folded - Greece's root keys are Α and Β, Belarus's
# are А, Б, В - so this strips diacritics within a script rather than transliterating
# between them. Þ, Ð and ß occur in no factory name, so they have no convention here
# and a caller that needs them passes `extra`.
#
# That is the QY8 rule, where the name keeps Đ. A QY7 name has no Đ: the factory spells
# it DJ (clarion_format.NAME_FOLD) and its key follows the name. On the 2014 card, of 918
# pairs of a key and a DJ name in Croatia, the 558 keys that reach the letter all spell
# it DJ (TRG DOKTORA FRANJE TUDJMANA under DOKTORA FRANJE TUDJ). The QY7 writers get
# this by cutting the key from the card's spelling of the name, never from the OSM name:
# build_addr_country and settle fold `fmt.text(name)`, build_inter the names it reads
# back from the tiles, build_point the stored `point_v5.facility_text(name)`.
KEY_FOLD = {'Æ': 'A', 'æ': 'a', 'Ø': 'O', 'ø': 'o',
            'Đ': 'D', 'đ': 'd', 'Ł': 'L', 'ł': 'l'}

# QY8 POINT keys keep Greek and Cyrillic letters (Bulgaria, Greece, Belarus and Ukraine on the
# 2017 card, 228,897 such facility names). Accents go as above (Ё -> Е, Ў -> У, Ϊ -> Ι), but
# Й stays Й, and І, Ї -> И, Є -> Е: 55,966 Й, 80,406 І, 6,292 Ї, 1,488 Є, none otherwise.
POINT_KEY_FOLD = {'Й': 'Й', 'й': 'й', 'І': 'И', 'і': 'и', 'Ї': 'И', 'ї': 'и', 'Є': 'Е', 'є': 'е'}
# no factory name has Œ; both cards spell the words with OE (COEUR: 336 QY7, 304 QY8 names)
POINT_KEY_FOLD.update({'Œ': 'OE', 'œ': 'oe'})
# the only non-ASCII letters in those keys
POINT_KEY_LETTERS = frozenset('ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ' + ''.join(map(chr, range(0x410, 0x430))))


def fold_key(s, extra=None):
    """The search key the factory stores for a display name. `extra` adds mappings.

    Caller's job to check the result is ASCII: a key the on-screen keyboard cannot
    produce is an unreachable record, not an error this function can see.
    """
    table = dict(KEY_FOLD, **(extra or {}))
    out = []
    for ch in clarion_format.unslot_key(s):
        if ch in table:
            out.append(table[ch])
        elif ch == '-':
            out.append(' ')
        elif ch == '.':
            continue
        else:
            out.append(''.join(c for c in unicodedata.normalize('NFD', ch)
                               if unicodedata.category(c) != 'Mn'))
    return ''.join(out)


def inflate_block(d, off, cw):
    return zlib.decompress(d[off:off + cw * 2])


def deflate_block(b):
    co = zlib.compressobj(6, zlib.DEFLATED, 13, 6)
    return co.compress(b) + co.flush()


def _v5(fmt: clarion_format.Format | None) -> TypeGuard[clarion_format.Format]:
    return fmt is not None and fmt.refer_v5


class Addre:
    """Parsed file. `keys` and `names` are the content; everything else is derived."""

    def __init__(self, d):
        self.d = d
        self.fmt = clarion_format.of_header(d)
        self.cr = d[0x1032] * 2
        self.kw = d[0x1033]
        self.area = u16(d, 0x103a)
        self.nodew = u32(d, 0x1006)
        self.node_end = 0x1100 + self.nodew * 2
        self.nsrec = u32(d, 0x1016) // SREC_W
        if self.fmt.refer_v5:
            self._v5()
            self._trie()
            return
        # 0x1012 is the street-record block's own sector address, exact on all seven
        # factory files, and the records sit 10 bytes into it. Searching for the first
        # 7f7f instead lands two records late on Denmark and Norway, whose leading
        # records carry a real street ID in place of the 7f7f relation.
        self.srec_off = unaddr(u32(d, 0x1012)) + SREC_PRE
        self.srec_pre = d[self.srec_off - SREC_PRE:self.srec_off]
        self.srec_end = self.srec_off + self.nsrec * SREC
        self.nb = (self.srec_end + DF_LEN + ALIGN - 1) // ALIGN * ALIGN
        self.df = d[self.nb - DF_LEN:self.nb]
        self.ntier = self.df[0x49] - 2  # definition frame +0x29; exact on all 7 factory files
        self._tail()
        self._trie()

    def _v5(self):
        """The V05 layout: inflate the street records into the X08-03 row stream."""
        d = self.d
        o = unaddr(u32(d, 0x1012))
        assert u16(d, o) == V5_PER, hex(u16(d, o))
        n = -(-self.nsrec // V5_PER)
        p = o + 4 + 4 * n
        rows = b''
        for i in range(n):
            size = u32(d, o + 4 + 4 * i) * 2
            rows += zlib.decompress(d[p:p + size])
            p += size
        assert len(rows) == self.nsrec * SREC, (len(rows), self.nsrec)
        self.srec_pre = rows[:SREC_PRE]
        self.rows = rows[SREC_PRE:] + b'\0' * SREC_PRE
        dfr = unaddr(u32(d, 0x800 + 6 * 7))
        self.nb = dfr + DF_LEN
        self.df = d[dfr:self.nb]
        self.ntier = self.df[0x49] - 2
        self._blocks(unaddr(u32(self.df, V5_TAIL)))

    def _tail(self):
        d = self.d
        t = self.nb
        while d[t:t + 4] != b'\x01\xf4\x00\x00':
            t = (t // ALIGN + 1) * ALIGN
        self._blocks(t)

    def _blocks(self, t):
        d = self.d
        self.tail_off = t
        self.blocks = []
        o = t + 4
        while o + 12 <= len(d):     # the table can end flush with the file, with no zero entry
            st, cw, uw = struct.unpack_from('>III', d, o)
            if cw == 0:
                break
            self.blocks.append((st, cw, uw))
            o += 12
        raw = b''.join(inflate_block(d, self.nb + st * 2, cw) for st, cw, uw in self.blocks)
        self.names = []
        q = 0
        while q < len(raw):
            L = (u16(raw, q) & 0x7ff) * 2
            if L == 0:
                break
            self.names.append(raw[q:q + L])
            q += L

    def _crec(self, o):
        d = self.d
        return (u32(d, o), u16(d, o + 4), d[o + 8:o + 8 + self.kw],
                int.from_bytes(d[o + 8 + self.kw:o + self.cr], 'big'))

    def _trie(self):
        d = self.d
        o = 0x1100
        root = []
        # a V05 root can open on a leaf at record 0, so the all-ones key ends it there
        while d[o + 8:o + 8 + self.kw] != b'\xff' * self.kw if self.fmt.refer_v5 else u32(d, o):
            root.append(self._crec(o))
            o += self.cr
        self.nroot = len(root)
        keys = []
        stack = [(c, b'') for c in root]
        while stack:
            c, pfx = stack.pop()
            k = pfx + c[2]
            if c[1] == 0:
                keys.append((k, c[0] // SREC_W, c[3]))
                continue
            fo = 0x1100 + c[0] * 2
            n = c[1] * 2 // self.cr - 1
            # the node tail is a child record with an all-ones key: its count field is
            # the node's own record count and is as wide as a child record's, not one
            # byte. Denmark's ADDRE and POINT both carry owns past 255.
            own = int.from_bytes(d[fo + n * self.cr + 8 + self.kw:
                                   fo + (n + 1) * self.cr], 'big')
            if own:
                keys.append((k, u32(d, fo + n * self.cr) // SREC_W, own))
            for i in range(n):
                stack.append((self._crec(fo + i * self.cr), k))
        keys.sort()
        self.keys = keys

    def srec(self, i):
        if self.fmt.refer_v5:
            return self.rows[i * SREC:(i + 1) * SREC]
        return self.d[self.srec_off + i * SREC:self.srec_off + (i + 1) * SREC]


def build_trie(keys, cr, kw, recw=SREC_W, at=None):
    """keys: sorted [(key bytes, first street-record index, count)]. A leaf names its first
    record by its start in halfwords: index * recw, or at[index] where records differ in length."""
    def ptr(i):
        return at[i] if at is not None else i * recw
    class N:
        __slots__ = ('cnt', 'first', 'kids', 'off', 'own', 'size')

        def __init__(self):
            self.kids = {}
            self.own = 0
            self.first = None
            self.cnt = 0
    root = N()
    for k, idx, cnt in keys:
        n = root
        for i in range(0, len(k), kw):
            n.cnt += cnt
            if n.first is None:
                n.first = idx
            n = n.kids.setdefault(k[i:i + kw], N())
        n.cnt += cnt
        if n.first is None:
            n.first = idx
        n.own += cnt
    order = []

    def visit(n):
        order.append(n)
        for u in sorted(n.kids):
            visit(n.kids[u])
    for u in sorted(root.kids):
        visit(root.kids[u])
    pos = (len(root.kids) * cr + cr + 3) // 4 * 4
    first = pos // 2
    for n in order:
        if not n.kids:
            continue
        n.off = pos // 2
        n.size = (len(n.kids) + 1) * cr // 2
        pos = (pos + n.size * 2 + 3) // 4 * 4
    buf = bytearray(pos)

    def crec(o, n, key):
        if n.kids:
            struct.pack_into('>IHH', buf, o, n.off, n.size, 0)
        else:
            struct.pack_into('>IHH', buf, o, ptr(n.first), 0, 0)
        buf[o + 8:o + 8 + kw] = key
        buf[o + 8 + kw:o + cr] = n.cnt.to_bytes(cr - 8 - kw, 'big')

    def tail(o, n, parent_off):
        struct.pack_into('>II', buf, o, ptr(n.first), parent_off)
        pad = bytearray(cr - 8)
        pad[:kw] = b'\xff' * kw
        pad[kw:] = n.own.to_bytes(cr - 8 - kw, 'big')
        buf[o + 8:o + 8 + cr - 8] = pad

    def emit(n, parent_off):
        o = n.off * 2
        ks = sorted(n.kids)
        for i, u in enumerate(ks):
            crec(o + i * cr, n.kids[u], u)
        tail(o + len(ks) * cr, n, parent_off)
        for u in ks:
            if n.kids[u].kids:
                emit(n.kids[u], n.off)
    ks = sorted(root.kids)
    for i, u in enumerate(ks):
        crec(i * cr, root.kids[u], u)
    struct.pack_into('>II', buf, len(ks) * cr, 0, 0xffffffff)
    pad = bytearray(cr - 8)
    pad[:kw] = b'\xff' * kw
    pad[kw:] = root.own.to_bytes(cr - 8 - kw, 'big')
    buf[len(ks) * cr + 8:len(ks) * cr + 8 + cr - 8] = pad
    for u in ks:
        if root.kids[u].kids:
            emit(root.kids[u], 0)
    return bytes(buf), first, len(ks)


def _name_blocks(out, names, deflate):
    """Append the name blocks and the tail table. Returns (blocks, tail-table offset)."""
    blocks = []
    cmp_parts = []
    st = 0
    for i in range(0, len(names), NAMES_PER_BLOCK):
        plain = b''.join(names[i:i + NAMES_PER_BLOCK])
        c = deflate(plain)
        c += b'\x00' * (-len(c) % 4)
        blocks.append((st, len(c) // 2, len(plain) // 2))
        cmp_parts.append(c)
        st += len(c) // 2
    out += b''.join(cmp_parts)
    tail = (len(out) + ALIGN - 1) // ALIGN * ALIGN
    out += b'\x00' * (tail - len(out))
    t = bytearray((4 + 12 * len(blocks) + ALIGN - 1) // ALIGN * ALIGN)
    struct.pack_into('>I', t, 0, 0x01f40000)
    o = 4
    for b in blocks:
        struct.pack_into('>III', t, o, *b)
        o += 12
    out += t
    return blocks, tail


def _assemble_v5(fmt, prefix, keys, srecs, names, df, srec_pre, cr, kw, area, ntier, maxkey_hint, namewidth_hint):
    node, first, _nroot = build_trie(keys, cr, kw)
    out = bytearray(prefix)
    out[0x1032] = cr // 2
    out[0x1033] = kw
    struct.pack_into('>H', out, 0x103a, area)
    struct.pack_into('>I', out, 0x1006, len(node) // 2)
    struct.pack_into('>H', out, 0x100e, first)
    struct.pack_into('>I', out, 0x1016, len(srecs) * SREC_W)
    out += node
    out += b'\x00' * (-len(out) % ALIGN)
    struct.pack_into('>I', out, 0x1012, addr(len(out)))
    rows = (srec_pre + b''.join(srecs))[:len(srecs) * SREC]     # undo the ten-byte shift
    parts = [fmt.deflate(rows[i:i + V5_PER * SREC]) for i in range(0, len(rows), V5_PER * SREC)]
    out += struct.pack('>HH', V5_PER, 0) + b''.join(struct.pack('>I', len(c) // 2) for c in parts)
    out += b''.join(parts)
    out += b'\x00' * (-len(out) % ALIGN)
    dfr = len(out)
    out += df
    nb = len(out)
    blocks, tail = _name_blocks(out, names, fmt.deflate)
    struct.pack_into('>I', out, dfr + 0x24, addr(nb))
    struct.pack_into('>I', out, dfr + 0x28, sum(b[1] for b in blocks))
    struct.pack_into('>H', out, dfr + 0x30, max(len(n) for n in names) // 2)
    if maxkey_hint is not None:
        struct.pack_into('>H', out, dfr + 0x32, maxkey_hint)
    out[dfr + 0x49] = 2 + ntier
    if namewidth_hint is not None:
        out[dfr + 0x63] = namewidth_hint
    struct.pack_into('>I', out, dfr + V5_TAIL, addr(tail))
    struct.pack_into('>I', out, dfr + V5_TAIL + 4, (4 + 12 * len(blocks)) // 2)
    struct.pack_into('>I', out, 0x824 + 6, addr(dfr))
    return bytes(out), blocks


def assemble(prefix, keys, srecs, names, df, srec_pre, cr, kw, area, ntier,
             maxkey_hint=None, namewidth_hint=None, fmt=None):
    """prefix: bytes 0..0x1100 from a donor; patched in place. Returns (file, blocks).

    Fills every definition-frame field that has a known formula (
    verified exact on all seven factory ADDRE files). D and the name-width hint have
    none, so they pass through from `df` unless `maxkey_hint`/`namewidth_hint` override
    them - needed whenever `df` is a donor's, not this content's own, as for Iceland.
    `fmt` is the card's clarion_format; an X08-02 card gets the V05 layout.
    """
    if _v5(fmt):
        return _assemble_v5(fmt, prefix, keys, srecs, names, df, srec_pre, cr, kw, area, ntier,
                            maxkey_hint, namewidth_hint)
    node, first, _nroot = build_trie(keys, cr, kw)
    out = bytearray(prefix)
    out[0x1032] = cr // 2
    out[0x1033] = kw
    struct.pack_into('>H', out, 0x103a, area)
    struct.pack_into('>I', out, 0x1006, len(node) // 2)
    struct.pack_into('>H', out, 0x100e, first)
    struct.pack_into('>I', out, 0x1016, len(srecs) * SREC_W)
    struct.pack_into('>H', out, 0x101a, SREC_W)
    out += node
    srb = len(out) + (-len(out)) % ALIGN             # street-record block, 256-aligned
    struct.pack_into('>I', out, 0x1012, addr(srb))
    out += b'\x00' * (srb - len(out))
    out += srec_pre
    for s in srecs:
        out += s
    nb = (len(out) + DF_LEN + ALIGN - 1) // ALIGN * ALIGN
    out += b'\x00' * (nb - DF_LEN - len(out))
    out += df
    assert len(out) == nb
    dfo = nb - DF_LEN + 0x20          # the definition frame proper, inside the definition region
    blocks, tail = _name_blocks(out, names, deflate_block)

    cmpw = sum(b[1] for b in blocks)
    struct.pack_into('>I', out, dfo + 4, addr(nb))                           # A: name-block address
    struct.pack_into('>I', out, dfo + 8, cmpw)                               # B: total compressed words
    struct.pack_into('>H', out, dfo + 16, max(len(n) for n in names) // 2)    # C: longest name, words
    if maxkey_hint is not None:
        struct.pack_into('>H', out, dfo + 18, maxkey_hint)                   # D
    out[dfo + 0x29] = 2 + ntier
    if namewidth_hint is not None:
        out[dfo + 0x43] = namewidth_hint                                     # the name-width hint
    struct.pack_into('>I', out, dfo + 0x5a, addr(tail))                      # P: tail-table address
    struct.pack_into('>I', out, dfo + 0x5e, (4 + 12 * len(blocks)) // 2)      # Q: tail words
    # 0x82a is addr(nb - 0x100), the definition region's own address, not A - 1 -
    # that held by coincidence on small files and breaks on Germany
    struct.pack_into('>I', out, 0x824 + 6, addr(nb - ALIGN))                  # slot 7
    return bytes(out), blocks


SIDE_RIGHT = 0x54      # of the record's own direction, first reference to last
SIDE_LEFT = 0x58
SIDE_MIXED = 0x30      # xor, giving 0x64 and 0x68: a side that holds odd and even numbers


def house_item(first, last, side=SIDE_RIGHT):
    """One side's house numbers along a record, as the factory's plain text ':13:;:5:'.

    `first` is the number at the record's first reference and `last` the one at its last,
    so a side can run downwards. Measured on the Finnish files of the 2014 QY7 and QY8
    cards against register house positions: 0x54 lies right of the direction the
    references run in and 0x58 left (97%), and the first number is the one nearer the
    first reference (99%). A record with both sides holds the 0x54 item first. Neither
    byte says odd or even. 0x64 and 0x68 are rare (4,267 of 2.5 million items) and every
    item that runs from an odd number to an even one has them.
    """
    s = (':%d:;:%d:' % (first, last)).encode('ascii')
    s += b'\0' * (len(s) % 2)
    return bytes([(4 + len(s)) // 2, side, 0, 0]) + s


def side_byte(left, numbers):
    """The side byte of the numbers on one side of a record."""
    mixed = len({n % 2 for n in numbers}) > 1
    return (SIDE_LEFT if left else SIDE_RIGHT) ^ (SIDE_MIXED if mixed else 0)


def parse_items(items):
    """[(side, first, last)] of a name record's house-number items."""
    out, p = [], 0
    while p < len(items) and items[p]:
        n = items[p] * 2
        first, last = items[p + 4:p + n].rstrip(b'\0').decode('ascii').strip(':').split(':;:')
        out.append((items[p + 1], int(first), int(last)))
        p += n
    return out


def parcel_point(lat, lon):
    """(LA, LO, y, x) for a position: the level-1 parcel code of the parcel holding it,
    which is what a name record's lat and lon words carry,
    and the position inside that parcel in 11-bit units. The words are not a linear
    coordinate: Reykjavik (64.1466, -21.9426) is b01f c30d."""
    fy, fx = lat * 48, (lon + 924) * 32         # level-1 parcels: 1.25' rows, 1.875' columns
    row, col = math.floor(fy), math.floor(fx)
    la, lo = clarion_bg.parcel_code(1, row, col)
    return la, lo, min(2047, int((fy - row) * 2048)), min(2047, int((fx - col) * 2048))


def parcel_words(lat, lon):
    return parcel_point(lat, lon)[:2]


def street_refs(k, i, k_node=True, i_node=True):
    """The two reference groups of a one-link range: K and I are word offsets from the
    record's geometry unit to the x words of the range's two end points. Tags 2/3 when
    the range runs with the digitising direction (K < I), 4/5 against it; flag 0x40
    marks a graph node, 0x00 an interior vertex."""
    a, b = (2, 3) if k < i else (4, 5)
    return ((a, 0x40 if k_node else 0, k), (b, 0x40 if i_node else 0, i))


CLAMPED = set()     # the area ladders last_level() has warned about


def last_level(levels):
    """The last level as the byte it is written in, 0xff when it does not fit. What the unit
    does with 0xff there is not known, so it is said once per area."""
    if 0 <= levels[-1] < 256: return levels[-1]
    if tuple(levels) not in CLAMPED:
        CLAMPED.add(tuple(levels))
        print('WARN: area %s: its last number does not fit a byte and is written as 255' % (tuple(levels),), flush=True)
    return 0xff


def name_record(name, lat, lon, levels, items=b'', refs=((2, 0x40, 0), (3, 0x40, 0)),
                flags=0x18, fmt: clarion_format.Format | None = None):
    """One ADDRE name record. `lat`, `lon` are the parcel code of the level-1 shape
    record the references point into (parcel_words), not a linear coordinate.

    `levels` is the whole area ladder, country first, as long as the country's ISO entry
    has tier labels. All but the last go in as little-endian halfwords behind the name
    length; the last rides in a byte of its own. Measured: Andorra's three labels give
    (name words, country, parish) and a settlement byte, Italy's five give three more
    halfwords. A level the data does not know is set to the parent's child count, which
    is the factory's own out-of-range marker - 208 of Andorra's 905 records use it.

    A V05 record (`fmt` X08-02) has the name in Latin-1 and 00 ff ahead of the ladder,
    in a continuation record too.
    """
    v5 = _v5(fmt)
    nm = (fmt.text(name) if v5 else name.encode('utf-8')) if isinstance(name, str) else name
    nm += b'\0' * (len(nm) % 2)
    ref = b''.join(struct.pack('>BBH', *r) for r in refs)
    if v5:
        ladder = bytes([len(levels), len(nm) // 2, 0, 0xff]) + struct.pack('>%dH' % len(levels), *levels) + nm
    elif levels:
        ladder = (bytes([len(levels)]) + struct.pack('<%dH' % len(levels), len(nm) // 2, *levels[:-1])
                  + bytes([last_level(levels)]) + nm)
    else:
        ladder = b'\0\0'
    body = (bytes([(4 + len(ref)) // 2, len(items) // 2])
            + struct.pack('>HH', lat, lon) + ref + items + ladder)
    total = 2 + len(body)
    assert total % 2 == 0 and total // 2 < 0x800, (name, total)
    return struct.pack('>H', flags << 11 | total // 2) + body


class AddrName(TypedDict):
    flags: int
    lat: int
    lon: int
    refs: list[tuple[int, int, int]]
    items: bytes
    levels: tuple[int, ...]
    name: str | None


class RangeRec(TypedDict):
    rel: int
    flags: int
    lo: int
    hi: int
    name_idx: int
    levels: tuple[int, ...]


def parse_name_record(r, fmt: clarion_format.Format | None = None) -> AddrName:
    """name_record read back: dict(flags, lat, lon, refs [(tag, flag, v)], items, levels,
    name). A record with no ladder continues the previous street; name is None then."""
    refw, itw = r[2], r[3]
    lat, lon = struct.unpack_from('>HH', r, 4)
    refb = r[8:8 + refw * 2 - 4]
    refs = [struct.unpack_from('>BBH', refb, i) for i in range(0, len(refb) - 3, 4)]
    p = 8 + len(refb)
    items = r[p:p + itw * 2]; p += itw * 2
    nl = r[p]
    out = AddrName(flags=u16(r, 0) >> 11, lat=lat, lon=lon, refs=refs, items=items, levels=(), name=None)
    if _v5(fmt):
        if nl:
            out['levels'] = struct.unpack_from('>%dH' % nl, r, p + 4)
            q = p + 4 + 2 * nl
            out['name'] = r[q:q + r[p + 1] * 2].rstrip(b'\0').decode(fmt.codec)
        return out
    if nl:
        lv = struct.unpack_from('<%dH' % nl, r, p + 1)
        q = p + 1 + 2 * nl
        out['levels'] = lv[1:] + (r[q],)
        out['name'] = r[q + 1:q + 1 + lv[0] * 2].rstrip(b'\0').decode('utf-8', 'replace')
    return out


def street_name_record(names, street, fmt: clarion_format.Format | None = None):
    """The first name record of a street, by its whole name: HLÍÐ is not BARMAHLÍÐ."""
    for n in names:
        if parse_name_record(n, fmt)['name'] == street:
            return n
    raise SystemExit('no street named %s in the ADDRE file' % street)


def street_record(flags, name_idx, levels, rel=0x7f7f, sid=0xffffffff):
    """One 22-byte ADDRE street record: the trie's leaf, pointing at a name record.

    Unlike the name record, every level is a halfword here and 0xff pads the rest.
    Measured on the Vatican, Andorra, Belarus, Greece and Italy, whose five levels fill
    the record exactly.

    `rel` and `sid` are KIWI's 'BFRL'/'NFRL' neighbour displacements and 'STID' street
    ID. All 97 Vatican records and 1,527 of Andorra's 3,472 carry 0x7f7f and a null ID,
    which is what lights the keyboard; the rest, and most of Greece's, carry 0x0000 and
    a real ID instead. What the ID groups is not settled, so the defaults are the form
    that is known to work.
    """
    out = (struct.pack('>HH', rel, flags) + struct.pack('>I', sid)
           + struct.pack('>I', name_idx) + struct.pack('>%dH' % len(levels), *levels))
    assert len(out) <= SREC, levels
    return out + b'\xff' * (SREC - len(out))


def range_record(flags, lo, hi, name_idx, levels, rel=0):
    """One 22-byte ADDRE house-number range row: lo/hi replace street_record's sid,
    flags 0000/8000 for a range's first/continuation row."""
    out = (struct.pack('>HHHHI', rel, flags, lo, hi, name_idx)
           + struct.pack('>%dH' % len(levels), *levels))
    assert len(out) <= SREC, levels
    return out + b'\xff' * (SREC - len(out))


def parse_range_record(r) -> RangeRec:
    """range_record read back: dict(rel, flags, lo, hi, name_idx, levels)."""
    assert len(r) == SREC, len(r)
    rel, flags, lo, hi, name_idx = struct.unpack_from('>HHHHI', r)
    return RangeRec(rel=rel, flags=flags, lo=lo, hi=hi, name_idx=name_idx,
                levels=struct.unpack_from('>5H', r, 12))
