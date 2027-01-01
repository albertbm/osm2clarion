# SPDX-License-Identifier: GPL-3.0-or-later
"""Read and write REFER002/POINT<nnn>.DAT, the charging stations of an X08-02 (QY7) card.

Measured on the 15 files of the EU 2011 QY7 card (880 stations). The file is a cut-down
POINT file (point_v5), stored plain, in this order:

* 0x1000, the main frame header with no trie (the stations have no name search), and at
  0x1100 its 24-byte rows as point_v5 packs them: ladder (up to 5 halfwords, ffff-padded),
  ffff, the detailed code, category 0x77, ffff, language << 8, the FACILITY record index.
* slot 15, the nearby search: point_v5's table and parcel tree with one category, the
  table's flag word 0x8c00 and leaf width 9: a leaf entry is point_v5's 16 bytes and the
  detailed code.
* slot 7, the 768-byte definition region, then the FACILITY (1000 records a block) and
  INFORMATION (200) frames and their two tail tables.

A FACILITY record is point_v5's with 11 field lengths in its header instead of 9 (detailed
code and index after the sub-category; xy-coordinates, point of arrival and tie-up parking
after the dndc-id) and three more halfwords: the detailed code after the sub-category, and
point of arrival and tie-up parking after the address. Its tel pair is (0, INFORMATION
index).

QY7 cards from 2014 have a short form: a FACILITY record has no guide parcel words and no
references (byte 10 is 0), the records are sorted by name, and the ladders are numbered apart
from REFER001's.

An INFORMATION record is its length in halfwords, eight field lengths (postcode, telephone
number, extended string, installed facility, user limitation id, parking capacity, plug
info, image info) and the fields.
"""
import struct
import zlib
from typing import TypedDict

from addre_io import ALIGN, addr, unaddr
from point_io import _read_frame
from point_v5 import _bcd, L1_MASK, L2_MASK, pack_frame, pack_rows, read_rows, tail_table, u16, u32, up

CATEGORY = 0x77
LANG = 63
DF_LEN = 0x300
FAC_PER, INF_PER = 1000, 200
ROW_W = 12
LEAF_W = 9
# definition region: (frame address, compressed words), largest record, then per field the
# largest length; the tail descriptors hold their table's size and no address
DF_FAC, DF_INF = (0x24, 0x28), (0x174, 0x178)
DF_FAC_MAX, DF_FAC_REFS, DF_INF_MAX = 0x30, 0x32, 0x180
FAC_FIELDS = ('area code', 'category', 'sub-category', 'detailed code', 'index', 'facility name', 'address',
              'dndc-id', 'xy-coordinates', 'point of arrival', 'tie-up parking')
INF_FIELDS = ('postcode', 'telephone number', 'extended string', 'installed facility', 'user limitation id',
              'parking capacity', 'plug info', 'image info')


class Station(TypedDict):
    """A FACILITY record's fields: station_record's arguments, and what parse_station returns."""
    name: bytes
    levels: tuple[int, ...]
    detail: int
    lat: int
    lon: int
    xw: int
    y: int
    glat: int | None    # None: no guide parcel words (2014 card)
    glon: int | None
    refs: tuple[tuple[int, int, int], ...]
    info: int
    address: bytes
    items: bytes
    arrival: int
    parking: int
    flags: int


def with_info(f: Station, info: int) -> Station:
    """The station's fields with another INFORMATION index."""
    g = f.copy()
    g['info'] = info
    return g


class OtherForm(Exception):
    """The card's REFER002 is laid out in neither form this reads and writes."""


def check_form(names):
    """Raise OtherForm unless parse_station reads every FACILITY record and station_record
    gives it back byte for byte."""
    for i, r in enumerate(names):
        try:
            same = station_record(**parse_station(r)) == r
        except (AssertionError, struct.error, IndexError):
            same = False
        if not same:
            raise OtherForm('FACILITY record %d of %d does not read back' % (i, len(names)))


def reindexed(r, info):
    """A stored FACILITY record with another INFORMATION index and every
    other byte as it was."""
    o = 16 + (r[10] * 2 - 4) + r[11] * 2 + 2
    return r[:o] + struct.pack('>H', info) + r[o + 2:]


class Content:
    """What assemble needs of a file: a Stations read from a card, or one built from new records."""
    prefix: bytes
    near_head: bytes
    df: bytes
    area: int
    rows: list[bytes]
    names: list[bytes]
    infos: list[bytes]
    near: list[tuple[int, int, int, int, int, int]]


def row(levels, name_idx, detail):
    lv = tuple(levels) + (0xffff,) * (5 - len(levels))
    return struct.pack('>5HHHHHHI', *lv, 0xffff, detail, CATEGORY, 0xffff, LANG << 8, name_idx)


def _even(b):
    return b + b'\0' * (len(b) % 2)


def _strip(b, stored):
    """A text without the pad byte an odd length takes."""
    return stored[:-1] if stored[-1:] == b'\0' and len(stored.rstrip(b'\0')) % 2 else stored


def station_record(name, levels, detail, lat, lon, xw, y, glat, glon, refs, info, address=b'', items=b'',
                   arrival=0, parking=0, flags=0x0c):
    """One FACILITY record; name and address as stored (Latin-1), info the INFORMATION index."""
    nm, ad = _even(name), _even(address)
    ref = b''.join(struct.pack('>BBH', *r) for r in refs)
    # glat None: the short form, which has neither
    assert glat is not None or not refs
    guide = b'' if glat is None else struct.pack('>HH', glat, glon)
    body = (struct.pack('>HHHH', lat, lon, xw, y) + bytes([(len(guide) + len(ref)) // 2, len(items) // 2])
            + guide + ref + items + struct.pack('>HH', 0, info)
            + bytes([len(levels), 1, 1, 1, 0, len(nm) // 2, len(ad) // 2, 0, 0, 1, 1, 0xff])
            + struct.pack('>%dH' % len(levels), *levels) + struct.pack('>HHH', CATEGORY, 0xffff, detail)
            + nm + ad + struct.pack('>HH', arrival, parking))
    total = 2 + len(body)
    assert total // 2 < 0x800, (name, total)
    return struct.pack('>H', flags << 11 | total // 2) + body


def parse_station(r) -> Station:
    """station_record's arguments back."""
    lat, lon, xw, y = struct.unpack_from('>4H', r, 2)
    nref = (r[10] * 2 - 4) // 4 if r[10] else 0
    glat, glon = struct.unpack_from('>HH', r, 12) if r[10] else (None, None)
    refs = tuple((r[16 + 4 * i], r[17 + 4 * i], u16(r, 18 + 4 * i)) for i in range(nref))
    o = 16 + 4 * nref if r[10] else 12
    items = r[o:o + r[11] * 2]
    o += r[11] * 2
    zero, info = struct.unpack_from('>HH', r, o)
    o += 4
    nl, nmw, adw = r[o], r[o + 5], r[o + 6]
    assert zero == 0 and r[o + 1:o + 5] == b'\1\1\1\0' and r[o + 7:o + 12] == b'\0\0\1\1\xff', r[o:o + 12].hex()
    o += 12
    levels = struct.unpack_from('>%dH' % nl, r, o)
    o += 2 * nl
    cat, sub, detail = struct.unpack_from('>HHH', r, o)
    assert (cat, sub) == (CATEGORY, 0xffff)
    o += 6
    name, address = r[o:o + 2 * nmw], r[o + 2 * nmw:o + 2 * (nmw + adw)]
    o += 2 * (nmw + adw)
    arrival, parking = struct.unpack_from('>HH', r, o)
    assert o + 4 == len(r)
    return Station(name=_strip(name, name), levels=levels, detail=detail, lat=lat, lon=lon, xw=xw, y=y, glat=glat,
                   glon=glon, refs=refs, info=info, address=_strip(address, address), items=items, arrival=arrival,
                   parking=parking, flags=r[0] >> 3)


def info_record(postcode=b'', phone=b'', extended=b'', installed=b'', limitation=b'', capacity=b'\0\0',
                plug=b'\0' * 6, image=b'\0\0'):
    """One INFORMATION record; every field as stored bytes."""
    f = [_even(x) for x in (postcode, phone, extended, installed, limitation, capacity, plug, image)]
    body = bytes(len(x) // 2 for x in f) + b''.join(f)
    return struct.pack('>H', 1 + len(body) // 2) + body


def parse_info(r):
    assert u16(r, 0) * 2 == len(r)
    o, out = 10, {}
    for k, w in zip(('postcode', 'phone', 'extended', 'installed', 'limitation', 'capacity', 'plug', 'image'), r[2:10]):
        out[k] = r[o:o + 2 * w]
        o += 2 * w
    assert o == len(r)
    for k in ('postcode', 'phone', 'extended', 'installed', 'limitation'):
        out[k] = _strip(out[k], out[k])
    return out


def nearby_frame(items, names):
    """The slot-15 parcel tree; items [(record index, la, lo, xw, y, detail)], names the
    stored name of every record. A leaf is in x, y, then name order."""
    tree = {}
    for it in items:
        la, lo = it[1], it[2]
        tree.setdefault((la & L1_MASK, lo & L1_MASK), {}).setdefault(
            (la & L2_MASK, lo & L2_MASK), {}).setdefault((la, lo), []).append(it)
    blocks = []     # [entries, parent, entry width]

    def add(keys, parent):
        blocks.append([[[la, lo] for la, lo in keys], parent, 16])
        return len(blocks) - 1

    def leaf(group, parent):
        rows = sorted(group, key=lambda t: (t[3] & 0x7ff, t[4] & 0x7ff, names[t[0]], t[0]))
        blocks.append([[struct.pack('>HIHHHHHH', LEAF_W, n, 0, 0, _bcd(CATEGORY), (LANG >> 5) << 15 | xw & 0x7fff,
                                    (LANG & 0x1f) << 11 | y, detail)
                        for n, _la, _lo, xw, y, detail in rows], parent, 2 * LEAF_W])
        return len(blocks) - 1

    l1 = add(sorted(tree), None)
    for e1, k1 in zip(blocks[l1][0], sorted(tree)):
        l2 = add(sorted(tree[k1]), l1)
        e1.append(l2)
        for e2, k2 in zip(blocks[l2][0], sorted(tree[k1])):
            l3 = add(sorted(tree[k1][k2]), l2)
            e2.append(l3)
            for e3, k3 in zip(blocks[l3][0], sorted(tree[k1][k2])):
                e3.append(leaf(tree[k1][k2][k3], l3))
    at, pos = [], 0
    for entries, _parent, width in blocks:
        at.append(pos)
        pos += up(width * len(entries) + 10)
    out = bytearray()
    for entries, parent, _width in blocks:
        for e in entries:
            if isinstance(e, list):
                la, lo, child = e
                kids, width = blocks[child][0], blocks[child][2] // 2
                out += struct.pack('>HIHHHHH', 8, at[child] // 2, width * len(kids) + 5, la, lo, 0, 0)
            else:
                out += e
        out += struct.pack('>HHHI', 5, 0xffff, 0xffff, 0xffffffff if parent is None else at[parent] // 2)
        out += b'\0' * (-len(out) % ALIGN)
    return bytes(out)


def parse_nearby(d, base, nl1):
    """nearby_frame's items, leaves in stored order."""
    def walk(off, n, depth):
        out = []
        for i in range(n):
            w = struct.unpack_from('>HIHHHHH', d, off + 16 * i)
            assert w[0] == 8, (hex(off), w)
            child = base + 2 * w[1]
            if depth < 3:
                out += walk(child, (w[2] - 5) // 8, depth + 1)
                continue
            for j in range((w[2] - 5) // LEAF_W):
                it = struct.unpack_from('>HIHHHHHH', d, child + 2 * LEAF_W * j)
                assert it[0] == LEAF_W and it[4] == _bcd(CATEGORY), it
                out.append((it[1], w[3], w[4], it[5] & 0x7fff, it[6] & 0x7ff, it[7]))
        return out
    return walk(base, nl1, 1)


class Stations(Content):
    """Parsed file: every frame as content, enough for assemble to give the file back."""

    def __init__(self, d):
        assert d[0x1036:0x1040] == b'\x06\x00\x00\x01REGION' and u32(d, 0x1002) == 0xffffffff
        self.prefix = d[:0x1100]
        self.area = u16(d, 0x1040)
        self.rows = read_rows(d, unaddr(u32(d, 0x1012)), u32(d, 0x1016) // ROW_W)
        o = unaddr(u32(d, 0x800 + 6 * 15))
        self.near_head = d[o:o + ALIGN]
        w = struct.unpack_from('>HIIHHHHHHHHH', d, o)
        assert w[0] == 0xffff and w[6:] == (0x8c00, LEAF_W, 0, 0, 1, CATEGORY), w
        self.near = parse_nearby(d, unaddr(w[1]), (w[5] - 5) // 8)
        dfr = unaddr(u32(d, 0x800 + 6 * 7))
        self.df = d[dfr:dfr + DF_LEN]
        ftail = up(unaddr(u32(self.df, DF_INF[0])) + 2 * u32(self.df, DF_INF[1]))
        self.names, fb, _ = _read_frame(d, unaddr(u32(self.df, DF_FAC[0])), ftail)
        self.infos, _, _ = _read_frame_plain(d, unaddr(u32(self.df, DF_INF[0])), ftail + up(8 + 12 * len(fb)))


def _read_frame_plain(d, base, tail_off):
    """An INFORMATION frame: its records start with a plain length, no flag bits."""
    blocks, o, end = [], tail_off + 4, 0
    while o + 12 <= len(d):
        st, cw, uw = struct.unpack_from('>III', d, o)
        # as point_io._read_frame: a block starts where the last one ended, and a table of
        # 512 bytes (42 blocks) has no zero word behind it
        if cw == 0 or st != end:
            break
        blocks.append((st, cw, uw))
        end = st + cw
        o += 12
    raw = b''.join(zlib.decompress(d[base + st * 2:base + st * 2 + cw * 2]) for st, cw, uw in blocks)
    out, q = [], 0
    while q < len(raw):
        n = u16(raw, q) * 2
        out.append(raw[q:q + n])
        q += n
    return out, blocks, u16(d, tail_off)


def _dictionary(f, at, fields, largest):
    """Set the largest length of each named field of the dictionary that starts at at."""
    o = at
    for name in fields:
        n = f[o + 14]
        assert bytes(f[o + 16:o + 16 + n]) == name.encode(), (name, bytes(f[o + 16:o + 16 + n]))
        struct.pack_into('>I', f, o + 2, largest[name])
        o += 16 + n + n % 2
    return o


def definition(df, names, infos):
    """The definition region with its content fields set."""
    f = bytearray(df)
    fac = [parse_station(r) for r in names]
    inf = [parse_info(r) for r in infos]
    struct.pack_into('>H', f, DF_FAC_MAX, max(len(r) for r in names) // 2)
    struct.pack_into('>H', f, DF_FAC_REFS, 2 * (max(r[10] + r[11] for r in names) + 1) + 12)
    big = dict.fromkeys(FAC_FIELDS, 1)
    big.update({'area code': max(len(x['levels']) for x in fac), 'index': 0, 'dndc-id': 0, 'xy-coordinates': 0,
                'facility name': max(len(_even(x['name'])) for x in fac) // 2,
                'address': max(len(_even(x['address'])) for x in fac) // 2})
    _dictionary(f, f.index(b'FACILITY') + 8, FAC_FIELDS, big)
    struct.pack_into('>H', f, DF_INF_MAX, max(len(r) for r in infos) // 2)
    keys = ('postcode', 'phone', 'extended', 'installed', 'limitation', 'capacity', 'plug', 'image')
    _dictionary(f, f.index(b'INFORMATION') + 12, INF_FIELDS,
                {n: max(len(_even(x[k])) for x in inf) // 2 for n, k in zip(INF_FIELDS, keys)})
    return bytes(f)


def assemble(p, deflate):
    """Bytes of the file from a Stations' content; every address and size is set here."""
    out = bytearray(p.prefix)
    struct.pack_into('>H', out, 0x1040, p.area)
    struct.pack_into('>I', out, 0x1012, addr(0x1100))
    struct.pack_into('>I', out, 0x1016, len(p.rows) * ROW_W)
    out += pack_rows(p.rows, deflate)
    out += b'\0' * (-len(out) % ALIGN)
    nb = nearby_frame(p.near, [parse_station(r)['name'] for r in p.names])
    last = len(nb) - len(nb.rstrip(b'\0'))
    head = bytearray(p.near_head)
    nl1 = len({(it[1] & L1_MASK, it[2] & L1_MASK) for it in p.near})
    struct.pack_into('>HIIHHH', head, 0, 0xffff, addr(len(out) + ALIGN), (len(nb) - (last - last % 2)) // 2, 0, 0,
                     8 * nl1 + 5)
    struct.pack_into('>IH', out, 0x800 + 6 * 15, addr(len(out)), 1)
    out += head + nb
    dfr = len(out)
    struct.pack_into('>IH', out, 0x800 + 6 * 7, addr(dfr), DF_LEN // ALIGN)
    out += definition(p.df, p.names, p.infos)
    frames = []
    for recs, per, (fa, fw) in ((p.names, FAC_PER, DF_FAC), (p.infos, INF_PER, DF_INF)):
        cmp_, blocks = pack_frame(recs, per, deflate)
        struct.pack_into('>II', out, dfr + fa, addr(len(out)), sum(b[1] for b in blocks))
        out += cmp_
        out += b'\0' * (-len(out) % ALIGN)
        frames.append((blocks, per))
    for (blocks, per), label in zip(frames, (b'FACILITY', b'INFORMATION')):
        t = tail_table(blocks, per)
        # the tail descriptor is the second place the frame's name stands
        at = dfr + bytes(out[dfr:dfr + DF_LEN]).rindex(label) - 20
        struct.pack_into('>IIH', out, at, addr(len(out)), len(t) // 2 - 2, per)
        out += t
        out += b'\0' * (-len(out) % ALIGN)
    return bytes(out)
