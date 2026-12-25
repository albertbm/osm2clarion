# SPDX-License-Identifier: GPL-3.0-or-later
"""Read and write FRWAY<nnn>.DAT (X08-02), the list behind Destination > M-way Entrance/Exit.

Measured on the 28 FRWAY files of the 2011 European QY7 card: assemble() gives 27 of them back
byte for byte from what Frway reads; FRWAY029 has another slot table and comes out different,
so a builder must check its own country's file first. The file is laid out as an
ADM frame of a POINT file is (point_v5), with two name frames:

* 0x1000  the type block: trie words (u32 at +6), root size (+0xe), row address (+0x12),
          row words (+0x16), the country's ordinal (+0x3a).
* 0x1100  the letter trie over the route numbers (12-byte nodes, one-byte keys). A key is
          the shortest start of a route number no other number shares (1 for 14, S for S3;
          A1 stays whole beside A12), with a space for every byte that is no letter or
          digit (A1(M) is keyed A1 M).
* rows    18 bytes, in zlib streams: the ladder of the route's first record in 5 halfwords
          (a shorter one padded with ffff), ffff, 0, the FREEWAY-NAME record index (u32). One row per route, in key order.
* slot 7  the 512-byte definition region. It names the two frames and their fields:
          FREEWAY-NAME (area code, route number) and ENTRANCE/EXIT (area code, attribute
          code, index, Entrance/Exit name).
* FREEWAY-NAME records (2500 a block): a0 words, first ENTRANCE/EXIT record (u32), their
          count (u16), 05, name words, the ladder, the route number.
* ENTRANCE/EXIT records (1200 a block), a route's in one run sorted by position: the head
          of a POINT FACILITY record (parcel code, x word, y, reference words, item words,
          parcel code, references), then 05 01 01, name words, 00 ff, the ladder, the
          attribute (0x1000 entrance, 0x1800 exit), the index in the route's run, the name.
          The first record of a route has flags 0x0c, the others 0x0d. The references list
          every point of one link from its start node to its end node: tag 2 ... 3 where
          the word offsets ascend, 4 ... 5 where they descend, flag 0x40 on the two nodes.
* two tail tables, as in POINT.

The unit shows a record as its name and, in brackets, the place its ladder names.
"""
import struct
import zlib
from typing import NotRequired, TypedDict

from addre_io import ALIGN, addr, build_trie, unaddr
from point_v5 import pack_frame, pack_rows, read_rows, tail_table, trie_keys

CR, KW = 12, 1
ROW, ROW_W = 18, 9
LADDER_MAX = 5         # a row has room for five levels; a shorter ladder is padded with ffff
DF_LEN = 0x200
ROUTE_PER, MAIN_PER = 2500, 1200
TRIE_AT = 0x1100
DF_ROUTE, DF_MAIN = (0x24, 0x28), (0x82, 0x86)
DF_ROUTE_TAIL, DF_MAIN_TAIL = 0x132, 0x152
DF_ROUTE_MAX, DF_MAIN_MAX, DF_REF_MAX = 0x30, 0x8e, 0x90
# Measured on the 2014 card against OSM: Denmark's 0x1800 records lie on a link that leaves
# the route 608 times and on one that joins it 9 times, its 0x1000 records 6 and 422; Norway alike.
EXIT, ENTRANCE = 0x1800, 0x1000
NAME_MAX = 38          # the definition region allows 0x13 words (Poland; name_limit() reads a file's own)
DF_NAME_WORDS = 0xfd
ROUTE_MAX = 4          # and two words of route number (Poland; other countries' regions allow more)


class Ramp(TypedDict):
    """An ENTRANCE/EXIT record's fields: main_record's arguments, and what parse_main returns."""
    name: bytes
    levels: tuple[int, ...]
    attr: int
    lat: int
    lon: int
    xw: int
    y: int
    refs: tuple[tuple[int, int, int], ...]
    glat: NotRequired[int | None]
    glon: NotRequired[int | None]
    index: NotRequired[int]
    first: NotRequired[bool]


class Route(TypedDict):
    number: bytes
    levels: tuple[int, ...]
    first: int
    count: int


def numbered(f: Ramp, index: int) -> Ramp:
    """The record's fields as the index-th of its route's run."""
    g = f.copy()
    g['index'], g['first'] = index, index == 0
    return g


def u16(d, o): return struct.unpack_from('>H', d, o)[0]
def u32(d, o): return struct.unpack_from('>I', d, o)[0]


def _pad(t):
    return t + b'\0' * (len(t) % 2)


def route_record(number, levels, first, count):
    nm = _pad(number)
    body = struct.pack('>IH', first, count) + bytes([len(levels), len(nm) // 2]) \
        + struct.pack('>%dH' % len(levels), *levels) + nm
    return struct.pack('>H', 0x14 << 11 | (2 + len(body)) // 2) + body


def parse_route(r) -> Route:
    first, count = struct.unpack_from('>IH', r, 2)
    nl, nmw = r[8], r[9]
    levels = struct.unpack_from('>%dH' % nl, r, 10)
    return Route(number=r[10 + 2 * nl:10 + 2 * nl + 2 * nmw].rstrip(b'\0'), levels=levels, first=first, count=count)


def main_record(name: bytes, levels, attr: int, index: int, lat: int, lon: int, xw: int, y: int, refs,
                glat: int | None = None, glon: int | None = None, first: bool = False):
    nm = _pad(name)
    ref = b''.join(struct.pack('>BBH', *r) for r in refs)
    body = (struct.pack('>HHHH', lat, lon, xw, y) + bytes([(4 + len(ref)) // 2, 0])
            + struct.pack('>HH', lat if glat is None else glat, lon if glon is None else glon) + ref
            + bytes([len(levels), 1, 1, len(nm) // 2, 0, 0xff])
            + struct.pack('>%dH' % len(levels), *levels) + struct.pack('>HH', attr, index) + nm)
    total = 2 + len(body)
    assert total // 2 < 0x400, (name, total)
    return struct.pack('>H', (0x0c if first else 0x0d) << 11 | total // 2) + body


def parse_main(r) -> Ramp:
    """main_record's arguments back."""
    lat, lon, xw, y = struct.unpack_from('>4H', r, 2)
    assert r[11] == 0, r[:16].hex()
    nref = (r[10] * 2 - 4) // 4
    glat, glon = struct.unpack_from('>HH', r, 12)
    refs = tuple((r[16 + 4 * i], r[17 + 4 * i], u16(r, 18 + 4 * i)) for i in range(nref))
    o = 16 + 4 * nref
    nl, nmw = r[o], r[o + 3]
    assert r[o + 1:o + 3] == b'\1\1' and r[o + 4:o + 6] == b'\0\xff', r[o:o + 6].hex()
    o += 6
    levels = struct.unpack_from('>%dH' % nl, r, o)
    o += 2 * nl
    attr, index = struct.unpack_from('>HH', r, o)
    o += 4
    name = r[o:o + 2 * nmw]
    assert o + 2 * nmw == len(r), (len(r), o, nmw)
    if name[-1:] == b'\0' and len(name.rstrip(b'\0')) % 2:
        name = name[:-1]
    return Ramp(name=name, levels=levels, attr=attr, index=index, lat=lat, lon=lon, xw=xw, y=y, refs=refs,
                glat=glat, glon=glon, first=r[0] >> 3 == 0x0c)


def _split(raw):
    out, q = [], 0
    while q < len(raw):
        n = (u16(raw, q) & 0x7ff) * 2
        if not n:
            break
        out.append(raw[q:q + n])
        q += n
    return out


def _frame(d, base, tail):
    blocks, o = [], tail + 4
    while True:
        st, cw, uw = struct.unpack_from('>III', d, o)
        if cw == 0:
            break
        blocks.append((st, cw, uw))
        o += 12
    return _split(b''.join(zlib.decompress(d[base + 2 * st:base + 2 * st + 2 * cw]) for st, cw, uw in blocks))


def key_text(number):
    """A route number as the trie spells it: a space for every byte that is no letter or digit
    (A1(M) is keyed A1 M, A-231 A 231)."""
    return bytes(c if chr(c).isalnum() else 0x20 for c in number)


def route_keys(numbers):
    """{number: key}: the shortest start of each number that no other number starts with;
    a number that another one starts with keeps its whole self."""
    out = {}
    for n in numbers:
        others = [m for m in numbers if m != n]
        out[n] = next((n[:i] for i in range(1, len(n)) if not any(m.startswith(n[:i]) for m in others)), n)
    return out


class Frway:
    """Parsed file. `routes` is [(number, [main record fields])], in file order."""

    def __init__(self, d):
        self.prefix = d[:TRIE_AT]
        self.area = u16(d, 0x103a)
        self.keys = trie_keys(d, TRIE_AT, ROW_W, CR, KW)
        nrows = u32(d, 0x1016) // ROW_W
        self.rows = read_rows(d, unaddr(u32(d, 0x1012)), nrows, ROW)
        dfo = unaddr(u32(d, 0x800 + 6 * 7))
        self.df = d[dfo:dfo + DF_LEN]
        self.route_recs = _frame(d, unaddr(u32(self.df, DF_ROUTE[0])), unaddr(u32(self.df, DF_ROUTE_TAIL)))
        self.main_recs = _frame(d, unaddr(u32(self.df, DF_MAIN[0])), unaddr(u32(self.df, DF_MAIN_TAIL)))
        self.routes: list[tuple[bytes, list[Ramp]]] = []
        for r in self.route_recs:
            f = parse_route(r)
            self.routes.append((f['number'], [parse_main(m) for m in self.main_recs[f['first']:f['first'] + f['count']]]))


def content(routes):
    """(keys, rows, route records, main records) of [(number, [main record fields])]. The
    routes go in key order, a route's records in the order given, indexed from 0."""
    routes = sorted(routes, key=lambda t: t[0])
    keys_of = route_keys([key_text(n) for n, _ in routes])
    keys, rows, rrecs, mrecs = [], [], [], []
    for i, (number, recs) in enumerate(routes):
        assert recs, number
        lv = tuple(recs[0]['levels'])
        assert 0 < len(lv) <= LADDER_MAX, (number, lv)
        keys.append((keys_of[key_text(number)], i, 1))
        rows.append(struct.pack('>%dH' % LADDER_MAX, *lv + (0xffff,) * (LADDER_MAX - len(lv)))
                    + struct.pack('>HHI', 0xffff, 0, i))
        assert len(rows[-1]) == ROW
        rrecs.append(route_record(number, lv, len(mrecs), len(recs)))
        for j, f in enumerate(recs):
            mrecs.append(main_record(**numbered(f, j)))
    return keys, rows, rrecs, mrecs


def name_limit(df):
    """The longest entrance or exit name a file's definition region allows, in bytes: 28 in
    the 2014 Danish and Norwegian files, 32 Finnish, 34 Swedish, 38 in the 2011 Polish."""
    return 2 * df[DF_NAME_WORDS] or NAME_MAX


def assemble(template, routes, deflate):
    """Bytes of a FRWAY file with these routes; template is a Frway of the same country,
    which gives the header, the type block and the definition region."""
    keys, rows, rrecs, mrecs = content(routes)
    node, first, _ = build_trie(keys, CR, KW, ROW_W)
    out = bytearray(template.prefix)
    struct.pack_into('>I', out, 0x1006, len(node) // 2)
    struct.pack_into('>H', out, 0x100e, first)
    struct.pack_into('>I', out, 0x1016, len(rows) * ROW_W)
    out += node
    out += b'\0' * (-len(out) % ALIGN)
    struct.pack_into('>I', out, 0x1012, addr(len(out)))
    out += pack_rows(rows, deflate)
    out += b'\0' * (-len(out) % ALIGN)
    dfr = len(out)
    struct.pack_into('>IH', out, 0x800 + 6 * 7, addr(dfr), DF_LEN // ALIGN)
    df = bytearray(template.df)
    struct.pack_into('>H', df, DF_ROUTE_MAX, max(len(r) for r in rrecs) // 2)
    struct.pack_into('>H', df, DF_MAIN_MAX, max(len(r) for r in mrecs) // 2)
    struct.pack_into('>H', df, DF_REF_MAX, 2 * max(r[10] for r in mrecs) + 10)
    out += df
    frames = []
    for recs, per, (fa, fw) in ((rrecs, ROUTE_PER, DF_ROUTE), (mrecs, MAIN_PER, DF_MAIN)):
        cmp_, blocks = pack_frame(recs, per, deflate)
        struct.pack_into('>II', out, dfr + fa, addr(len(out)), sum(b[1] for b in blocks))
        out += cmp_
        out += b'\0' * (-len(out) % ALIGN)
        frames.append((blocks, per))
    for (blocks, per), ta in zip(frames, (DF_ROUTE_TAIL, DF_MAIN_TAIL)):
        t = tail_table(blocks, per)
        struct.pack_into('>IIH', out, dfr + ta, addr(len(out)), len(t) // 2 - 2, per)
        out += t
        out += b'\0' * (-len(out) % ALIGN)
    return bytes(out)
