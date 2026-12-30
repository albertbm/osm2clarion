# SPDX-License-Identifier: GPL-3.0-or-later
"""Read and write the Clarion ZCODE postcode-search family (decompressed form).

Same letter trie as ADDRE, digits (and letters where the country uses them) for keys,
16-byte records and no name block. A postcode key may map to one or more 16-byte ladder
records when a code spans several settlements.
"""
import struct

from addre_io import ALIGN, addr, build_trie, unaddr

ZREC = 16
ZREC_W = 8


def _encode_key(code: str, kw: int) -> bytes:
    b = code.encode('ascii')
    if kw == 1:
        return b
    return b''.join(bytes([ch]) + b'\x00' * (kw - 1) for ch in b)


def _decode_key(raw: bytes, kw: int) -> str:
    if kw == 1:
        return raw.decode('ascii')
    return bytes(raw[i] for i in range(0, len(raw), kw)).decode('ascii')


def _ladders(val) -> list[tuple[int, ...]]:
    """Normalize a single ladder tuple or a sequence of ladder tuples to list[tuple[int, ...]]."""
    if val and isinstance(val[0], (tuple, list)):
        return [tuple(lv) for lv in val]
    return [tuple(val)]


def _trie_keys(d: bytes, base: int, cr: int, kw: int) -> list[tuple[bytes, int, int]]:
    """[(key bytes, first record index, count)] of a ZCODE trie rooted at `base`."""
    def crec(o: int) -> tuple[int, int, bytes, int]:
        return (struct.unpack_from('>I', d, o)[0],
                struct.unpack_from('>H', d, o + 4)[0],
                d[o + 8:o + 8 + kw],
                int.from_bytes(d[o + 8 + kw:o + cr], 'big'))

    o, root = base, []
    while o + cr <= len(d) and d[o + 8:o + 8 + kw] != b'\xff' * kw:
        root.append(crec(o))
        o += cr
    keys: list[tuple[bytes, int, int]] = []
    stack = [(c, b'') for c in root]
    while stack:
        c, pfx = stack.pop()
        k = pfx + c[2]
        if c[1] == 0:
            keys.append((k, c[0] // ZREC_W, c[3]))
            continue
        fo = base + c[0] * 2
        n = c[1] * 2 // cr - 1
        own = int.from_bytes(d[fo + n * cr + 8 + kw:fo + (n + 1) * cr], 'big')
        if own:
            keys.append((k, struct.unpack_from('>I', d, fo + n * cr)[0] // ZREC_W, own))
        for i in range(n):
            stack.append((crec(fo + i * cr), k))
    keys.sort()
    return keys


def frame_at(d: bytes) -> tuple[int, int, int, int, int, int]:
    """(frame_off, trie_off, rec_off, nrec, cr, kw) of the live ZCODE frame.

    The frame header sits at 0x1000 or a later 256-byte slot (X08-02 files open on an empty
    slot). Measured on the EU 2011 card's ZCODE021 (Poland: frame at 0x1100, 45,736 records).
    """
    end = min(0x1800, len(d) - 0x40)
    for h in range(0x1000, end, ALIGN):
        if struct.unpack_from('>I', d, h + 6)[0] in (0, 0xffffffff):
            continue
        recw = struct.unpack_from('>H', d, h + 0x1a)[0]
        if recw not in (0, ZREC_W):
            raise ValueError('unsupported ZCODE record width %d halfwords at 0x%x '
                             '(expected %d; 8-byte UK/NL ZCODE files are not supported yet)' % (recw, h, ZREC_W))
        trie_raw = struct.unpack_from('>I', d, h + 2)[0]
        trie_off = unaddr(trie_raw) if trie_raw not in (0, 0xffffffff) else h + ALIGN
        rec_off = unaddr(struct.unpack_from('>I', d, h + 0x12)[0])
        nrec = struct.unpack_from('>I', d, h + 0x16)[0] // ZREC_W
        cr = d[h + 0x32] * 2
        kw = d[h + 0x33]
        if cr > 0 and kw > 0 and trie_off <= len(d) and rec_off + nrec * ZREC <= len(d):
            return h, trie_off, rec_off, nrec, cr, kw
    raise ValueError('no ZCODE frame with records')


def _checked_keys(d: bytes, h: int, trie_off: int, cr: int, kw: int, nrec: int) -> list[tuple[bytes, int, int]]:
    keys = _trie_keys(d, trie_off, cr, kw)
    total = sum(cnt for _kb, _start, cnt in keys)
    if total != nrec:
        raise ValueError('ZCODE trie references %d records, block holds %d 16-byte records at 0x%x '
                         '(8-byte UK/NL ZCODE files are not supported yet)' % (total, nrec, h))
    return keys


class Zcode:
    """Parsed ZCODE file, preserving multiple 16-byte ladder records per postcode key."""

    def __init__(self, d: bytes):
        self.d = d
        self.frame_off, self.trie_off, self.rec_off, self.nrec, self.cr, self.kw = frame_at(d)
        self.prefix = d[:self.trie_off]
        self.area = struct.unpack_from('>H', d, self.frame_off + 0x42)[0]
        self.entries: dict[str, list[tuple[int, ...]]] = {}
        for kb, start, cnt in _checked_keys(d, self.frame_off, self.trie_off, self.cr, self.kw, self.nrec):
            code = _decode_key(kb, self.kw)
            lads: list[tuple[int, ...]] = []
            for i in range(start, start + cnt):
                o = self.rec_off + i * ZREC
                hw = struct.unpack_from('>7H', d, o)
                k = hw.index(0xffff) if 0xffff in hw else 7
                lads.append(hw[:k])
            self.entries[code] = lads


def assemble(prefix: bytes, codes, levels, cr: int = 12, kw: int = 1, frame_off: int = 0x1000) -> bytes:
    """codes: sorted postcode strings. `levels` maps each code to its area ladder (or a list
    of ladders for multi-record postcodes).

    Each 16-byte record carries the ladder as big-endian halfwords, country first, 0xff for
    a level the code does not reach, then two zero bytes. Measured on `ZCODE002`, where each
    of Andorra's seven codes carries (country, parish) and leaves the settlement 0xffff, and
    on `ZCODE013`, where Italy's 12,900 carry up to all five. So this is what ties a postcode
    to a town.
    """
    codes = sorted(codes)
    keys: list[tuple[bytes, int, int]] = []
    recs: list[bytes] = []
    for c in codes:
        lads = _ladders(levels[c])
        if not lads:
            continue
        keys.append((_encode_key(c, kw), len(recs), len(lads)))
        for lv in lads:
            assert len(lv) <= 7, (c, lv)
            body = struct.pack('>%dH' % len(lv), *lv)
            rec = body + b'\xff' * (ZREC - 2 - len(body)) + b'\x00\x00'
            assert len(rec) == ZREC, (c, len(rec))
            recs.append(rec)
    node, first, _nroot = build_trie(keys, cr, kw, ZREC_W)
    out = bytearray(prefix)
    out[frame_off + 0x32] = cr // 2
    out[frame_off + 0x33] = kw
    struct.pack_into('>I', out, frame_off + 0x06, len(node) // 2)
    struct.pack_into('>H', out, frame_off + 0x0e, first)
    struct.pack_into('>I', out, frame_off + 0x16, len(recs) * ZREC_W)
    if frame_off == 0x1000 or out[frame_off + 0x1a:frame_off + 0x1c] != b'\x00\x00':
        struct.pack_into('>H', out, frame_off + 0x1a, ZREC_W)
    out += node
    out += b'\x00' * ((-len(out)) % ALIGN)
    # +0x12 is the record block's own sector address. It is exact on all 36 factory
    # ZCODE files and the donor prefix carries the donor's value, which points past
    # the end of a smaller file.
    struct.pack_into('>I', out, frame_off + 0x12, addr(len(out)))
    for rec in recs:
        out += rec
    out += b'\x00' * ((-len(out)) % ALIGN)
    return bytes(out)


def records_at(d: bytes) -> tuple[int, int]:
    """(offset, count) of the 16-byte records of a ZCODE file."""
    h, trie_off, rec_off, nrec, cr, kw = frame_at(d)
    _checked_keys(d, h, trie_off, cr, kw, nrec)
    return rec_off, nrec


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
