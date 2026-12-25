#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Add a section 4 to one of our own tiles: one record per parcel that has a signpost or a
lane list, with the route-guidance sub-records rd_build.py prepared.

Section 4 (type 0x93) is the per-parcel route guidance index. Factory tiles carry it at
level 1 only: one directory of kind 0x1046 per mesh, slot = parcel row, pair index = parcel
column, at most one record per parcel. Measured on B68R058R.DAT (Tromso) and B50R060R.DAT;
The record layout: a header,
a chain of sub-records, then a text block. The factory writes a record only where a node
record carries a guidance word (34,457 of 34,457 parcels on six tiles), so a parcel without
signposts gets none. record() still gives the 56-byte country-only form road_strip.py keeps.

    sec4_write.py in.DAT out.DAT --country 352 [--meshes y,x,y,x ...] [--signposts side.json]
                  [--parcel-countries]

The format comes from the tile's own header. A tile that already has a section 4, as
road_strip.py leaves one, keeps its records: a parcel with signposts gets its record and the
directories it needs are added. Without signposts the tile is written back unchanged.

With --parcel-countries a record names the first country its parcel's road record lists, as
the factory's does on a border; --country is then for a parcel with no road record.

side.json is what `rd_build.py --signposts side.json` writes: per parcel the sub-records,
whose node keys and link refs are word offsets into that parcel's 0x00fa record, and whose
link-word indices the road record already carries as G words. The layout here must give
every sub-record the link word rd_build computed; sub_offsets() is the one place both
sides get it from.

Only our own tiles. Do not point this at a factory tile: it calls clarion_tile.read_tile,
which is banned there.
"""
import json, os, re, struct, sys
from collections.abc import Mapping, Sequence
from typing import NotRequired, TypedDict, cast
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_format
import clarion_tile

TEMPLATE = bytes.fromhex(
    '00000000'          # w0,w1 parcel code, filled per record
    '0009'              # w2 kind
    '0013'              # w3 words from w9 to the text block (none here): 28 - 9
    'ffff0000ffff0000'  # w4..w7 offset pairs, absent
    '0000'              # w8 country, filled per record
    '00000000ffff0011'
    'ffff0000ffff0000ffff0000ffff0000ffff0000'
    '00000000000009000000')   # the empty sub-record's node key, 0 here

DIR_KIND, DIR_TYPE, SLOTS, PAIRS = 0x1046, 0x93, 32, 32
ABSENT = struct.pack('>II', 0x7fffffff, 0x7fffffff)   # factory fill, not ffffffff
FIRST_L = 11          # the first sub-record's link word
FLAG = 0x0140         # the (flag, ref) flag of a one-link approach: last pair, ref is a node
LIST_NODE = 0x0040    # a pair of an in-link list whose ref is a node record
LIST_AFTER, LIST_BEFORE = 0x0200, 0x0400   # the next ref lies later or earlier in this ref's string; neither: on another string
MAX_PAIRS = 24        # pairs of one list: the unit copies 50 words of an entry
APPROACH_FWD = 0x0800  # dir bits 11-10, the side of the in link: its far node is before the junction in storage order
APPROACH_BWD = 0x0400  # the far node is after the junction; 96,617 of 96,617 entries on B48R060R
MAX_ENTRIES = 3       # the unit reads a group's entry count from two bits
MAX_TEXT = 127        # bytes of one sign text the unit copies
MAX_NAMES = 5         # names of one field the unit can address
MAX_LANES = 7         # lanes of one approach; the unit drops an entry with none
MAX_EXITS = 16        # exits the unit reads of one lane entry
MAX_LANE_ENTRIES = 49 # lane entries of one extended record
MAX_PATH = 8          # path pairs of one lane exit


class LaneExit(TypedDict):
    hops: int
    side: int
    mask: int
    path: NotRequired[Sequence[tuple[int, int]]]


class LaneEntry(TypedDict):
    end: int
    lanes: int
    exits: Sequence[LaneExit]


class SignEntry(TypedDict):
    dir: int
    pairs: list[tuple[int, int]]
    text: str | bytes
    attr_hi: NotRequired[int]


class SignGroup(TypedDict):
    hdr: int
    entries: list[SignEntry]


class EmptySub(TypedDict):
    key: int


class ExtendedSub(EmptySub):
    ext: int


class LaneSub(EmptySub):
    lanes: Sequence[LaneEntry]
    ext: NotRequired[int]


class SignpostSub(EmptySub):
    groups: list[SignGroup]
    ext: NotRequired[int]
    lanes: NotRequired[Sequence[LaneEntry]]


type SubRecord = EmptySub | ExtendedSub | LaneSub | SignpostSub


class RecordHeader(TypedDict):
    code: tuple[int, int]
    country: int


class SignpostRecord(RecordHeader, total=False):
    subs: Sequence[SubRecord] | None
    ext: Sequence[int]


class DecodedSignpostRecord(RecordHeader):
    subs: list[EmptySub | ExtendedSub | SignpostSub]
    ext: list[int]
    toff: int
    nwords: int


type ParcelSigns = dict[tuple[int, int], list[SubRecord]]


def group_hdr(side, heading):
    """High byte of a group header. side: 1 when the out link runs on to later points of its
    string, 2 to earlier ones. heading: the out link's compass sixteenth, 0 east, counter-clockwise."""
    return side << 4 | heading & 15


def dir_word(hops, side):
    """An entry's dir word. hops: steps along the identical-node keys from the out link's node
    record to the in link's (the unit counts them, Navi.exe 0x53a63c). side: APPROACH_FWD or _BWD."""
    assert 0 <= hops < 16
    return hops << 12 | side


def exit_word(hops, side):
    """Word a of a lane exit. hops: ring steps from the in link's node record to the out
    link's (Navi.exe 0x53b440). side: 1 when the out link runs on to later points, 2 to earlier."""
    assert 0 <= hops < 16 and side in (1, 2)
    return 0x1000 | hops << 5 | side << 3


def lane_words(entries: Sequence[LaneEntry], fmt=clarion_format.DEFAULT):
    """An extended record that holds one lane list. entries = [dict(end, lanes,
    exits=[dict(hops, side, mask)])]: end is 1 when the in node is the last point of its
    string and 2 when the first, mask has bit 15 for the leftmost lane. An exit may carry
    path=[(node record, side << 14)], the links after the out link; the unit steps over at
    most MAX_PATH of them. Offsets count from the record's first word."""
    assert 0 < len(entries) <= MAX_LANE_ENTRIES
    tail, zeros = fmt.lane_tail
    w = [0xffff, 0] * 4 + [12, len(entries), 0xffff, 0]
    for n, e in enumerate(entries):
        assert e['end'] in (1, 2) and 0 < e['lanes'] <= MAX_LANES and 0 < len(e['exits']) <= MAX_EXITS
        paths = [x.get('path', ()) for x in e['exits']]
        assert all(len(p) <= MAX_PATH for p in paths)
        nxt = len(w) + 11 + 4 * len(e['exits']) + 2 * sum(map(len, paths)) if n + 1 < len(entries) else 0xffff
        w += [nxt, e['end'] << 14, e['lanes'] << 12, 0, 0, 0, 0, 0, fmt.lane_dist, len(e['exits'])]
        for x, path in zip(e['exits'], paths):
            w += [exit_word(x['hops'], x['side']), x['mask'], len(path) << 8 | 0x00ff, tail]
            for pair in path: w += pair
        w.append(0)   # after every entry, 6,144 of 6,144 lists
    return w + [0] * (zeros - 1)


def lane_entries(w, E):
    """The lane list of the extended record at word E of a section-4 record, as lane_words
    takes it, or None when it has none. Each entry also has dist (word 8) and each exit its
    words a and b and its path pairs, so a caller can tell what lane_words would not rebuild."""
    off, n = w[E + 8], w[E + 9]
    if off == 0xffff or not n: return None
    out = []; q = E + off
    for _ in range(n):
        e = dict(end=w[q + 1] >> 14, lanes=w[q + 2] >> 12, dist=w[q + 8], exits=[])
        p = q + 10
        for _ in range(w[q + 9]):
            a, mask, c, b = w[p:p + 4]
            e['exits'].append(dict(hops=a >> 5 & 15, side=a >> 3 & 3, mask=mask, a=a, b=b,
                                   path=[(w[p + 4 + 2 * i], w[p + 5 + 2 * i]) for i in range(c >> 8)]))
            p += 4 + 2 * (c >> 8)
        out.append(e)
        if w[q] == 0xffff: break
        q = E + w[q]
    return out


def parcel_code(row, col):
    """Level-1 parcel code, as clarion_bg.parcel_code writes it for a background record."""
    w0 = 0x8000 | (row >> 6) << 8 | ((row & 63) >> 2) << 4 | 0xc | (row & 3)
    w1 = ((col >> 6) & 0xff) << 8 | ((col & 63) >> 2) << 4 | 0xc | (col & 3)
    return w0, w1


def text_bytes(text: str | bytes) -> bytes:
    """UTF-8, NUL-padded to a word; attr carries this padded length."""
    b = text if isinstance(text, bytes) else text.encode('utf-8')
    return b + b'\0' * (len(b) % 2)


def sub_size(sub: SubRecord) -> int:
    """Words of one sub-record including its link word."""
    if 'groups' in sub:
        return 17 + ('ext' in sub or 'lanes' in sub) + sum(2 + sum(4 + 1 + 2 * len(e['pairs']) for e in g['entries']) for g in sub['groups'])
    return 18 if 'ext' in sub or 'lanes' in sub else 17


def sub_offsets(subs: Sequence[SubRecord] | None) -> list[int]:
    """Link word L of each sub-record, in the order given; the first is FIRST_L."""
    out = []; L = FIRST_L
    for s in subs or [EmptySub(key=0)]:
        out.append(L); L += sub_size(s)
    return out


def encode(rec: SignpostRecord | DecodedSignpostRecord, fmt=clarion_format.DEFAULT) -> bytes:
    """Record bytes from a decoded or prepared record: dict(code, country, subs, ext=[words]).

    A sub-record is dict(key, groups=[dict(hdr, entries=[dict(dir, pairs=[(flag, ref)], text,
    attr_hi=0x4000)])]) for a signpost, dict(key, ext=E) for the extended type, or dict(key)
    for the empty type; a signpost sub-record with ext=E too has E after its key (190 of
    30,943 on B48R060R). rec['ext'] holds the raw extended records between the chain and the
    text block, addressed by the E words. A sub-record with lanes=[entries] instead gets
    its extended record from lane_words, after the two zero words the factory puts between
    the chain and the first one. Texts are shared by value, in the format's order."""
    subs: Sequence[SubRecord] = rec.get('subs') or [EmptySub(key=0)]
    Ls = sub_offsets(subs)
    ext = list(rec.get('ext', ()))
    if any('lanes' in s for s in subs):
        assert not ext, 'raw extended records and lane lists in one record'
        subs = [s.copy() for s in subs]
        ext = [0, 0]
        for s in subs:
            if 'lanes' not in s: continue
            s['ext'] = Ls[-1] + sub_size(subs[-1]) + len(ext)
            ext += lane_words(s['lanes'], fmt)
    order = []
    for s in subs:
        if 'groups' not in s: continue
        for g in s['groups']:
            for e in g['entries']:
                b = text_bytes(e['text'])
                if b not in order: order.append(b)
    if fmt.sign_sorted: order.sort()
    texts = {}; block = b''
    for b in order: texts[b] = len(block) // 2; block += b
    body = []
    for n, s in enumerate(subs):
        nxt = Ls[n + 1] if n + 1 < len(subs) else 0xffff
        w = [nxt, sub_size(s)]
        if 'groups' in s:
            w += [0xffff, 0, 0xffff, 0, 16, len(s['groups']), 0xffff, 0, 0xffff, 0, 0x4000 if 'ext' in s else 0, 0, 0, 0]
            for g in s['groups']:
                w += [(g['hdr'] << 8) | len(g['entries']), 0]
                for e in g['entries']:
                    b = text_bytes(e['text'])
                    w += [e.get('attr_hi', 0x4000) | len(b), 1 + 2 * len(e['pairs']), 0, e['dir']]
                    for flag, ref in e['pairs']: w += [flag, ref]
                    w.append(texts[b])
            w.append(s['key'])
            if 'ext' in s: w.append(s['ext'])
        elif 'ext' in s:
            w += [0xffff, 0] * 5 + [0x4000, 0, 0, 0, s['key'], s['ext']]
        else:
            w += [0xffff, 0] * 5 + [0, 0, 0, 0x0900, s['key']]
        assert len(w) == sub_size(s)
        body += w
    body += ext
    toff = FIRST_L + len(body)
    hdr = [rec['code'][0], rec['code'][1], 0x0009, toff - 9, 0xffff, 0,
           toff if block else 0xffff, len(block) // 2, rec['country'], 0, 0]
    out = struct.pack('>%dH' % (11 + len(body)), *hdr, *body) + block
    return out + bytes(-len(out) % fmt.sec4_pad)


def decode(plain: bytes) -> DecodedSignpostRecord:
    """The record as encode() takes it, plus toff and nwords. Text per entry is the padded bytes."""
    w = struct.unpack('>%dH' % (len(plain) // 2), plain)
    assert w[2] == 0x0009, 'not a section-4 record: kind %#x' % w[2]
    toff, tlen = w[6], w[7]
    block = plain[2 * toff:2 * (toff + tlen)] if toff != 0xffff else b''
    subs: list[EmptySub | ExtendedSub | SignpostSub] = []
    L = FIRST_L
    while True:
        nxt, size = w[L], w[L + 1]
        pairs = [(w[L + 2 + 2 * i], w[L + 3 + 2 * i]) for i in range(5)]
        key = w[L + size - 1]
        if pairs[2][0] != 0xffff:
            assert pairs[2][0] == 16, 'pair-3 offset %d at L=%d' % (pairs[2][0], L)
            if w[L + 12] & 0x4000:
                sign = SignpostSub(key=w[L + size - 2], ext=key, groups=[])
            else:
                sign = SignpostSub(key=key, groups=[])
            p = L + 16
            for _ in range(pairs[2][1]):
                g = SignGroup(hdr=w[p] >> 8, entries=[]); n = w[p] & 0xff; p += 2
                for _ in range(n):
                    attr, N, _, d = w[p:p + 4]; p += 4
                    k = (N - 1) // 2
                    refs = [(w[p + 2 * i], w[p + 1 + 2 * i]) for i in range(k)]
                    to = w[p + 2 * k]; p += N
                    e = SignEntry(dir=d, pairs=refs, text=block[2 * to:2 * to + (attr & 0x3fff)])
                    if attr & 0xc000 != 0x4000: e['attr_hi'] = attr & 0xc000
                    g['entries'].append(e)
                sign['groups'].append(g)
            subs.append(sign)
        elif w[L + 12] & 0x4000:
            subs.append(ExtendedSub(key=w[L + 16], ext=w[L + 17]))
        else:
            subs.append(EmptySub(key=key))
        if nxt == 0xffff: break
        L = nxt
    end = L + size
    ext_end = toff if toff != 0xffff else w[3] + 9   # not len(w): a QY7 record is padded
    return DecodedSignpostRecord(code=(w[0], w[1]), country=w[8], subs=subs,
                                 ext=list(w[end:ext_end]), toff=toff, nwords=len(w))


def sign_number(v):
    """One road number as a sign writes it, or None: E 45 is E45, and 8Ø (Danish for route 8
    east) is 8. On two 2014 QY7 tiles 10,401 of 10,438 number fields are capitals and digits
    alone; the rest add a compass letter after a space (E4 N), which is not written here."""
    v = re.sub(r'\s+', '', v).upper()
    if len(v) > 1 and v[-1] in 'ÆØÅÄÖ': v = v[:-1]
    return v if re.fullmatch(r'[A-Z0-9]+', v) else None


def _refs(values):
    """Road numbers as the factory writes them, bare numbers before E-roads (2=4:E75 on 1,174
    Finnish signs against 93 the other way)."""
    out = list(dict.fromkeys(n for n in map(sign_number, values) if n))
    return [v for v in out if not re.match(r'E\d', v)] + [v for v in out if re.match(r'E\d', v)]


def sign_text(dest, upper=False, fmt=clarion_format.DEFAULT):
    """KIWI name syntax from OSM destination tags: `0=PLACE\\x1fPLACE;2=REF;4=EXIT`, or None
    when the tags name nothing. destination:ref:to, the road the exit leads to, goes in
    parentheses among the places, as the factory writes a via road: 1,951 of 18,307 texts
    on a QY8 factory tile have one in field 0, none in field 2. Names are dropped from the
    end until the text fits what the unit copies."""
    def names(*keys):
        out = []
        for k in keys:
            for v in re.split(r'[;|]', dest.get(k) or ''):
                v = ' '.join(re.sub(r'[:=\x1f\t]', ' ', v).split())
                # none and rest_area are OSM's words for no name, not text on the sign
                if v and v.lower() != 'none' and '_' not in v and v not in out: out.append(v)
        return out
    via = ['(%s)' % r for r in _refs(names('destination:ref:to'))]
    places = (via + names('destination', 'destination:street'))[:MAX_NAMES]
    refs = _refs(names('destination:ref', 'destination:int_ref'))[:MAX_NAMES]
    # the unit reads digits and one letter (Navi.exe 0x5e09ac)
    exits = [v for v in names('junction:ref') if re.fullmatch(r'\d+(?:[ -]?[A-Za-z])?', v)][:1]
    while True:
        text = ';'.join('%d=%s' % (t, fmt.sign_sep.join(v)) for t, v in ((0, places), (2, refs), (4, exits)) if v)
        if not text: return None
        if upper: text = text.upper()
        if len(text_bytes(fmt.text(text, list_name=False))) <= MAX_TEXT: return text
        if len(places) > 1:
            # the last place goes first, but the one place left outlasts the via roads
            vias = sum(1 for v in places if v in via)
            places.pop(-1 if len(places) - vias != 1 else vias - 1)
        else: (refs if len(refs) > 1 else places or refs or exits).pop()


def record(row, col, country, subs: Sequence[SubRecord] | None = None, fmt=clarion_format.DEFAULT):
    """(plain, compressed) for one parcel; without subs the 56-byte country-only form."""
    p = encode(SignpostRecord(code=parcel_code(row, col), country=country, subs=subs), fmt)
    return p, fmt.deflate(p)


def road_parcels(t: clarion_tile.Tile):
    """{(mesh y, mesh x): {slot: [column, ...]}} for section 2 level 1."""
    out = {}
    sec2 = [s for s in t['sections'] if s['id'] == 2][0]
    for L in sec2['levels']:
        if L['level'] != 1:
            continue
        for D in L['dirs']:
            rows = out.setdefault((D['y'], D['x']), {})
            for slot, s in D['slots'].items():
                rows.setdefault(slot, []).extend(r['k'] for r in s['recs'])
    return {m: {s: sorted(set(c)) for s, c in rows.items() if c} for m, rows in out.items()}


def parcel_countries(t: clarion_tile.Tile, fmt):
    """{(mesh y, mesh x): {(slot, column): code}}: the first country each level-1 road record
    lists. The factory's record names that one in a parcel on a border (46 of 46 on B60R050R,
    B50R050R and B50R060R of the 2014 QY7 card; a road record lists them rising)."""
    out = {}
    sec2 = [s for s in t['sections'] if s['id'] == 2][0]
    for L in sec2['levels']:
        if L['level'] != 1: continue
        for D in L['dirs']:
            per = out.setdefault((D['y'], D['x']), {})
            for slot, s in D['slots'].items():
                for r in s['recs']:
                    per[(slot, r['k'])] = struct.unpack_from('>H', fmt.inflate(r['raw']), 52)[0]
    return out


def make_dir(y, x, country, signs: Mapping[tuple[int, int], Sequence[SubRecord] | None],
             fmt=clarion_format.DEFAULT, lands=None) -> clarion_tile.Dir:
    """One level-1 section-4 directory for mesh (y, x), x as a directory stores it;
    signs = {(row, col): subs}."""
    D = clarion_tile.Dir(off=0, kind=DIR_KIND, ab=(SLOTS, PAIRS), y=y, x=x, typ=DIR_TYPE,
             box=(y + 1, y, x, (x + 1) & 0xffff), body=256, slots={}, nslots=SLOTS,
             empty_bodies={i: ABSENT * PAIRS for i in range(SLOTS)})
    add_records(D, country, signs, fmt, lands)
    return D


def add_records(D: clarion_tile.Dir, country, signs: Mapping[tuple[int, int], Sequence[SubRecord] | None],
                fmt=clarion_format.DEFAULT, lands=None):
    """Write a record for each parcel in signs = {(slot, col): subs}, replacing one already
    there, and return how many were written. lands: parcel_countries() of the tile, for one
    with the roads of several countries."""
    own = (lands or {}).get((D['y'], D['x']), {})
    y, x, n = D['y'], (D['x'] + fmt.x_base) & 0xffff, 0
    for slot in sorted({s for s, _ in signs}):
        s = D['slots'].get(slot) or clarion_tile.Slot(tag=0, body=ABSENT * PAIRS, recs=[])
        body, recs = bytearray(s['body']), {r['k']: r for r in s['recs']}
        for col in sorted(c for r, c in signs if r == slot):
            plain, comp = record(y * 32 + slot, x * 32 + col, own.get((slot, col), country), signs[(slot, col)], fmt)
            struct.pack_into('>II', body, 8 * col, len(comp) // 2, len(plain) // 2)
            recs[col] = clarion_tile.Rec(k=col, raw=comp, words=len(plain) // 2); n += 1
        D['slots'][slot] = clarion_tile.Slot(tag=0, body=bytes(body), recs=[recs[k] for k in sorted(recs)])
        D.get('empty_bodies', {}).pop(slot, None)
    return n


def bbox_minutes(parcels):
    """Arc-minute box tight around the parcels written, as rd_build.py does for section 2.

    A level-1 parcel is 1.25' by 1.875'; done in integers so the edges land exactly where
    the factory's do. Checked against B68R058R.DAT's own section-4 box: rows 3339..3344,
    columns 30169..30175 give (4182, 4173, 1126, 1140), which is what the tile carries.
    """
    rows = [r for r, c in parcels]
    cols = [c for r, c in parcels]
    y0 = min(rows) * 5 // 4
    y1 = -(-(max(rows) + 1) * 5 // 4)
    x0 = min(cols) * 15 // 8 - 55440
    x1 = -(-(max(cols) + 1) * 15 // 8) - 55440
    return y1, y0, x0, x1


def patch_header(hdr, ndirs, box, fmt=clarion_format.DEFAULT):
    """Append a section-4 group to the level table at 0x1ac and the box table at 0x2ac."""
    hdr = bytearray(hdr)
    fill = bytes([fmt.table_fill])
    n = struct.unpack_from('>H', hdr, 0x1ac)[0]
    p = 0x1ae
    for _ in range(n):
        p += 2 + 4 * hdr[p + 1]
    assert p + 6 <= 0x2ac, 'level table would run into the box table'
    assert hdr[p:p + 6] == fill * 6, 'level table slack is not free: %s' % hdr[p:p + 6].hex()
    hdr[p:p + 6] = struct.pack('>BBBBH', 4, 1, 1, DIR_TYPE, ndirs)
    struct.pack_into('>H', hdr, 0x1ac, n + 1)

    n = struct.unpack_from('>H', hdr, 0x2ac)[0]
    p = 0x2ae
    for _ in range(n):
        p += 2 + 10 * hdr[p + 1]
    assert hdr[p:p + 12] == fill * 12, 'box table slack is not free: %s' % hdr[p:p + 12].hex()
    hdr[p:p + 12] = struct.pack('>BBBB4h', 4, 1, 1, 0, *box)
    struct.pack_into('>H', hdr, 0x2ac, n + 1)

    # the section table at 0x800 gains one entry; write_tile fills it, so only the
    # terminator has to move out of the way
    p = 0x800
    while struct.unpack_from('>I', hdr, p)[0] != 0xffffffff:
        p += 6
    assert p + 12 <= 0x1000
    struct.pack_into('>IH', hdr, p + 6, 0xffffffff, 0)
    return bytes(hdr)


def update_header(hdr, ndirs, box):
    """Set the directory count of an existing section-4 group and widen its box to take in box."""
    hdr = bytearray(hdr)
    p = 0x1ae
    for _ in range(struct.unpack_from('>H', hdr, 0x1ac)[0]):
        if hdr[p] == 4:
            assert hdr[p + 1] == 1 and hdr[p + 2] == 1, 'section 4 has more than level 1'
            struct.pack_into('>H', hdr, p + 4, ndirs)
        p += 2 + 4 * hdr[p + 1]
    p = 0x2ae
    for _ in range(struct.unpack_from('>H', hdr, 0x2ac)[0]):
        if hdr[p] == 4:
            assert hdr[p + 1] == 1, 'section 4 has more than one box row'
            y1, y0, x0, x1 = struct.unpack_from('>4h', hdr, p + 4)
            struct.pack_into('>4h', hdr, p + 4, max(y1, box[0]), min(y0, box[1]), min(x0, box[2]), max(x1, box[3]))
        p += 2 + 10 * hdr[p + 1]
    return bytes(hdr)


def load_signs(path, fmt=clarion_format.DEFAULT):
    """{(mesh y, mesh x): {(row, col): subs}} from rd_build's sidecar, entry texts as bytes."""
    side = json.load(open(path))
    out: dict[tuple[int, int], ParcelSigns] = {}
    for P in side['parcels']:
        subs = P['subs']
        for s in subs:
            for g in s.get('groups', ()):
                g['entries'] = [e for e in g['entries'] if e['text'] is not None]   # a blank sign names nothing
                for e in g['entries']:
                    e['pairs'] = [tuple(p) for p in e['pairs']]
                    e['text'] = fmt.text(e['text'], list_name=False)      # signposts keep plain letters
        # The sidecar's pairs and texts now match the encoder's schema.
        out.setdefault((P['y'], P['x']), {})[(P['row'], P['col'])] = cast(list[SubRecord], subs)
    return side, out


def main(argv):
    country = 352
    if '--country' in argv:
        i = argv.index('--country'); country = int(argv[i + 1]); del argv[i:i + 2]
    only = None
    if '--meshes' in argv:
        i = argv.index('--meshes')
        v = [int(x) for x in argv[i + 1].split(',')]
        only = {(v[j], v[j + 1]) for j in range(0, len(v), 2)}
        del argv[i:i + 2]
    by_parcel = '--parcel-countries' in argv
    if by_parcel: argv.remove('--parcel-countries')
    signs_path = None
    if '--signposts' in argv:
        i = argv.index('--signposts'); signs_path = argv[i + 1]; del argv[i:i + 2]
    src, dest = argv[0], argv[1]

    data = open(src, 'rb').read()
    t = clarion_tile.read_tile(data)
    fmt = clarion_format.of_header(t['header'])
    signs = {}
    if signs_path:
        side, signs = load_signs(signs_path, fmt)
        if side.get('country') not in (None, country):
            raise SystemExit('sidecar country %s, tile country %d' % (side.get('country'), country))
        # the sidecar names a mesh by its own x; a QY7 directory stores it less x_base
        signs = {(y, (x - fmt.x_base) & 0xffff): v for (y, x), v in signs.items()}
    if only is not None:
        signs = {m: v for m, v in signs.items() if m in only}
    signs = {m: v for m, v in signs.items() if v}
    nsigns = sum(len(s) for m in signs.values() for s in m.values())
    if not signs:
        open(dest, 'wb').write(data)
        print('%s -> %s  no signposts, written unchanged' % (src.split('/')[-1], dest.split('/')[-1]))
        return
    rows = road_parcels(t)
    lands = parcel_countries(t, fmt) if by_parcel else None
    for m, per in signs.items():
        for (slot, col) in per:
            assert m in rows and col in rows[m].get(slot, ()), 'signposts for a parcel without roads: %s %s' % (m, (slot, col))
    covered = {(y * 32 + slot, ((x + fmt.x_base) & 0xffff) * 32 + col)
               for (y, x), per in signs.items() for slot, col in per}
    box = bbox_minutes(covered)
    have = [s for s in t['sections'] if s['id'] == 4]
    if have:
        sec = have[0]
        dirs = sec['levels'][0]['dirs']
        old = {(D['y'], D['x']): D for D in dirs}
        nrec = 0
        for y, x in sorted(signs):
            if (y, x) in old:
                nrec += add_records(old[(y, x)], country, signs[(y, x)], fmt, lands)
            else:
                dirs.append(make_dir(y, x, country, signs[(y, x)], fmt, lands))
                nrec += sum(len(s['recs']) for s in dirs[-1]['slots'].values())
        t['header'] = update_header(t['header'], len(dirs), box)
    else:
        dirs = [make_dir(y, x, country, signs[(y, x)], fmt, lands) for y, x in sorted(signs)]
        nrec = sum(len(s['recs']) for D in dirs for s in D['slots'].values())
        sec = clarion_tile.Section(id=4, count=0, taddr=0,
                                   levels=[clarion_tile.Level(level=1, typ=DIR_TYPE, dirs=dirs)], table_words=0)
        t['sections'].append(sec)
        t['header'] = patch_header(t['header'], len(dirs), box, fmt)
    nw, _, _ = clarion_tile.table_words(sec)
    sec['count'] = -(-2 * nw // 256)
    out = clarion_tile.write_tile(t, clarion_tile.default_order(t))
    open(dest, 'wb').write(out)
    print('%s -> %s  %d dirs, %d records, %d signpost sub-records, country %d, box %s, %d -> %d bytes'
          % (src.split('/')[-1], dest.split('/')[-1], len(dirs), nrec, nsigns, country,
             box, len(data), len(out)))


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
