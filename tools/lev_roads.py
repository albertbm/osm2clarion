#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Coarse roads in LEV3456R.DAT: levels 3 and 4.

Two jobs. First the section-2 level-4 and level-5 road directories are moved west, as the
backgrounds were: their box still said 904..992 after lev_coarse ran. Then road-shape
records (kind 0x00fa, the even pair next to the background record) go into the level-4 and
level-3 parcels. No graph records: both levels draw without them, and a graph is routing
data that nothing on this card reads at those levels.

    ./lev_roads.py --profile iceland IN.DAT OUT.DAT [roads.json]
    --classes motorway,trunk,primary   overrides the profile's coarse set
    --simplify METRES                  level-4 tolerance; level 3 uses a quarter of it
    --west-meshes N                    overrides the profile's

That in-place pass edits an existing coarse file, appending what it rewrites. The
clean-room coarse file is written whole by lev_build.py, which calls build() below for
its road shapes; that is the path the generated cards use.

The coarse road shape, as build() writes it and check() verifies it on stock files:
Road shapes for the coarse map file: levels 3, 4 and 5 of LEV3456R.DAT.

Level 3 draws at 2 and 4 km, level 4 at 10 and 16 km, level 5 at 64 km (docs/LEVEL5.md).
Levels 3 and 4 keep road shapes in their own record, kind 0x00fa in the even pair beside the
background record; level 5 keeps them as a road block inside the background record. All
three use the level-2 record layout: eleven layer pairs, roads of classes 3 to 7 in layer 6,
0 to 2 in layer 7 and ferries in layer 0. Labels are route numbers only, `2=REF` in the background record's
names section, one sub-table item per shape: every coarse label on the 2015 card reads that
way (3,065 at level 5, 13,231 at level 4, 64,902 at level 3).

A shape: length in words (0x2000 / 0x4000 add one / two header words), 0x8000 | points
(level 3: points alone), class << 12, word 3, the name entry's word offset or 0xffff, 0, 0,
then the start point and the links. Levels 4 and 5 open every link with its id; level 3
carries no ids. x flags, as at level 2 without the style word:

    0x2000  first point of a link (levels 4 and 5; level 3 has none)
    0x1000  the link goes on past this point, or the shape's last point
    0x0800  this point does not end a link, and the start point

A link end inside the shape clears 0x1000 and 0x0800, and at levels 4 and 5 carries 0x0800
on its y, which says a link header follows. The start's y has 0x0800 at levels 4 and 5.
encode(decode(words)) gives the factory words back for every shape decode() accepts:
check() runs it over a stock coarse file.

    ./lev_roads.py --check STOCK_LEV3456R.DAT
"""
import collections, json, math, os, sys, struct, zlib
from typing import Any
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lev_coarse, clarion_bg, clarion_profile, lev_file, rd_build
from clarion_tile import addr_of, enc_addr, pad256

# (class, route number, points, link id, level-5 link id, direction, ring): one coarse graph link
LinkShape = tuple[int, str | None, list[tuple[int, int]], int, int | None, int, bool]

L4_TAIL = 0x0318         # per-parcel token seen in a shipped level-4 pair; any value, same in both
L3_TAIL = 0x02d4
PW, PH = 2.0, 4 / 3      # level-4 parcel in degrees (2x2 meshes)
PW3, PH3 = 0.5, 1 / 3    # level-3 parcel in degrees (30' x 20')

# South-west corner of the database grid, in degrees and in meshes. Set from a profile.
LON0, LAT0 = -20.0, 32 / 1.5
Y0, X0 = 32, 904

CLASS_CODE = {'motorway': 3, 'motorway_link': 3, 'trunk': 4, 'trunk_link': 4,
              'primary': 5, 'primary_link': 5, 'secondary': 6, 'secondary_link': 6}
CLASS_CODE3 = dict(CLASS_CODE, tertiary=7, tertiary_link=7)   # main()'s old writer only; build() uses road_class


def road_class(w):
    """A way's class on a coarse level: the one it has on level 2. The factory keeps a
    road's class from level 4 down to 3: of the level-4 shapes of a QY8 factory file
    matched to a level-3 shape, class 3 is 3 on 71% and 4 on 1%, class 4 is 4 on 65% and
    5 on 3%, and a ferry is class 10 on 230 of 230."""
    import fa_encode
    return fa_encode.CLASSES.get(str(fa_encode.road_kind(w['hw'], w.get('ref'))), fa_encode.DEFAULT)[1]


def use_profile(P):
    global LON0, LAT0, Y0, X0
    Y0, X0 = P.mesh_origin
    LON0, LAT0 = clarion_bg.mesh_to_lon(X0), clarion_bg.mesh_to_lat(Y0)


def dir_of_section2(d, slot):
    a2 = addr_of(struct.unpack_from('>I', d, 0x806)[0]); nw = struct.unpack_from('>H', d, a2)[0]
    w = list(struct.unpack_from('>%dH' % nw, d, a2)); o = w[slot]
    return a2, nw, w, o


def shift_section2(d, slot, ncol, meshes):
    """Move a whole-database road directory ncol columns (meshes in all) west; rebuilt at
    the end of the file."""
    a2, nw, w, o = dir_of_section2(d, slot)
    y1, y0, x0, x1, z, t = w[o+2:o+8]; a = addr_of((z << 16) | t)
    size2, cols, rows, hy, hx, typ = struct.unpack_from('>6H', d, a); body = cols * 8
    slots = []; p = a + 12
    for r in range(rows):
        tag = struct.unpack_from('>I', d, p)[0]
        pairs = list(struct.unpack_from('>%dI' % (body // 4), d, p + 4)); recs: list[Any] = [None] * cols
        if tag != 0xffffffff:
            q = addr_of(tag)
            for k in range(cols):
                ln, X = pairs[2*k], pairs[2*k+1]
                if ln == 0xffffffff: continue
                n = 2*ln if d[q:q+2] == b'\x58\x85' else 2*(ln + X); recs[k] = bytes(d[q:q+n]); q += n
        pairs = [0xffffffff, 0] * ncol + pairs[:-2 * ncol]; recs = [None] * ncol + recs[:-ncol]
        slots.append((tag, pairs, recs)); p += 4 + body
    nx0, nx1 = x0 - meshes, x1 - meshes
    pos0 = pad256(len(d))
    out = bytearray(struct.pack('>6H', size2, cols, rows, hy, (nx0 - 1024) & 0xffff, typ))
    dsize = 12 + rows * (4 + body); blocks = bytearray(); bpos = pad256(pos0 + dsize)
    for tag, pairs, recs in slots:
        if tag == 0xffffffff:
            out += struct.pack('>I', tag) + struct.pack('>%dI' % (body // 4), *pairs); continue
        block = b''.join(r for r in recs if r is not None)
        out += struct.pack('>I', enc_addr(bpos + len(blocks))) + struct.pack('>%dI' % (body // 4), *pairs)
        blocks += block; blocks += b'\0' * (pad256(len(blocks)) - len(blocks))
    out += b'\0' * (bpos - pos0 - len(out)); out += blocks
    d += b'\0' * (pos0 - len(d)); d += out
    a = enc_addr(pos0); w[o+4], w[o+5], w[o+6], w[o+7] = nx0, nx1, a >> 16, a & 0xffff
    struct.pack_into('>%dH' % nw, d, a2, *w)
    print(f'section 2 slot {slot}: {rows}x{cols} moved to x {nx0}..{nx1}, directory at {pos0:#x}')


def shape_words_l4(pts, cls):
    """The unnamed shipped form: class in the top nibble of word 2, word 3 0x3000; start
    point, then per link an id and its end point (middle 0x2000|x, 0x4800|y; last
    0x3000|x, 0x4000|y)."""
    body = [0x8000 | len(pts), cls << 12, 0x3000, 0xffff, 0, 0, 0x0800 | pts[0][0], 0x4800 | pts[0][1]]
    for i, (x, y) in enumerate(pts[1:], start=1):
        last = i == len(pts) - 1
        body += [i, (0x3000 if last else 0x2000) | x, (0x4000 if last else 0x4800) | y]
    return [len(body) + 1] + body


def shape_words_l3(pts, cls):
    """Level-3 road shape: 0x4000|points, class, 0, no name, 0, 0, then the points
    (start 0x0800|x)."""
    body = [0x4000 | len(pts), cls << 12, 0, 0xffff, 0, 0]
    for i, (x, y) in enumerate(pts): body += [(0x0800 if i == 0 else 0x1000) | x, y]
    return [len(body) + 1] + body


def fa_record(level, code, shapes, tail):
    """A road-shape record with its shapes in layer 6, where every shipped coarse record
    of classes 3 to 6 keeps them. Layer 5 is empty throughout the shipped data."""
    unit = [0xffff, 0x0000] * 11
    unit[12], unit[13] = 11, len(shapes)          # layer 6, data at dword 11
    for s in shapes: unit += s
    if len(unit) % 2: unit.append(0)
    w = [code[0], code[1], 0x00fa, 0xffff, 0xffff, 0, 0, 11, len(unit) // 2,
         0xffff, 0, 0xffff, 0, 0xffff, 0, 0xffff, 0, 0xffff, 0, 0, tail, 0]
    plain = struct.pack('>22H', *w) + struct.pack('>%dH' % len(unit), *unit)
    c = zlib.compressobj(6, zlib.DEFLATED, 13, 8); comp = c.compress(plain) + c.flush()
    if len(comp) % 2: comp += b'\0'
    return plain, comp


def parcel4(lon, lat):
    return (int((lat - LAT0) // PH), int((lon - LON0) // PW))


def quant4(lon, lat, row, col):
    lon0, lat0 = LON0 + col * PW, LAT0 + row * PH
    return (max(0, min(2047, round((lon - lon0) / PW * 2048))),
            max(0, min(2047, round((lat - lat0) / PH * 2048))))


def parcel3(lon, lat):
    """(cell y0, cell x0, row, col) of a level-3 parcel: 16 rows by 16 columns to a cell."""
    r = int((lat - LAT0) // PH3); c = int((lon - LON0) // PW3)
    return (Y0 + 8 * (r // 16), X0 + 8 * (c // 16), r % 16, c % 16)


def quant3(lon, lat, pc):
    lon0, lat0, w, h = clarion_bg.parcel_geo(3, *pc)
    return (max(0, min(2047, round((lon - lon0) / w * 2048))),
            max(0, min(2047, round((lat - lat0) / h * 2048))))


def runs(ways, PW, PH, parcel, quant, maxpts=200):
    """Per parcel, the polyline (in parcel units) of each way's run inside it."""
    parcels = {}
    for wy in ways:
        pts = wy['nodes']; cur = None; run = []
        def flush():
            if cur is not None and len(run) > 1:
                for i in range(0, len(run) - 1, maxpts - 1):
                    piece = run[i:i + maxpts]
                    if len(piece) > 1: parcels.setdefault(cur, []).append((piece, wy['hw']))
        for a, b in zip(pts, pts[1:]):
            seg = [a]; cr = []
            for k in range(1, 50):
                lon = (math.floor((min(a[0], b[0]) - LON0) / PW) + k) * PW + LON0
                if lon >= max(a[0], b[0]): break
                if b[0] != a[0]: cr.append((lon - a[0]) / (b[0] - a[0]))
            for k in range(1, 50):
                lat = (math.floor((min(a[1], b[1]) - LAT0) / PH) + k) * PH + LAT0
                if lat >= max(a[1], b[1]): break
                if b[1] != a[1]: cr.append((lat - a[1]) / (b[1] - a[1]))
            for t in sorted(c for c in cr if 0 < c < 1):
                seg.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
            seg.append(b)
            for p, q in zip(seg, seg[1:]):
                pc = parcel((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
                if pc != cur:
                    flush(); cur = pc; run = [quant(*p, pc)]
                e = quant(*q, pc)
                if e != run[-1]: run.append(e)
        flush()
    return parcels


def add_level3(d, parcels):
    """Even-pair shape records into the level-3 cell directories. Each cell that is touched
    is rewritten at the end of the file and its section-1 entry re-pointed."""
    a1 = addr_of(struct.unpack_from('>I', d, 0x800)[0]); nw = struct.unpack_from('>H', d, a1)[0]
    w = list(struct.unpack_from('>%dH' % nw, d, a1))
    o = w[4]; cnt = w[o + 1]; entries = {}
    for i in range(cnt):
        y1, y0, x0, x1 = w[o+2+6*i:o+6+6*i]; entries[(y0, x0)] = i
    by_cell = {}
    for (y0, x0, row, col), segs in parcels.items():
        by_cell.setdefault((y0, x0), {}).setdefault(row, {})[col] = segs
    added = 0
    for cell, rows in sorted(by_cell.items()):
        if cell not in entries: continue
        i = entries[cell]; z, t = w[o+6+6*i], w[o+7+6*i]; a = addr_of((z << 16) | t)
        hdr = d[a:a+12]; body = 256; slots = []; p = a + 12
        for r in range(16):
            tag = struct.unpack_from('>I', d, p)[0]
            pairs = list(struct.unpack_from('>64I', d, p + 4)); recs: list[Any] = [None] * 32
            if tag != 0xffffffff:
                q = addr_of(tag)
                for k in range(32):
                    ln, X = pairs[2*k], pairs[2*k+1]
                    if ln in (0xffffffff, 0x7fffffff): continue
                    n = 2*ln if d[q:q+2] == b'\x58\x85' else 2*(ln + X); recs[k] = bytes(d[q:q+n]); q += n
            slots.append([tag, pairs, recs, False]); p += 4 + body
        for row, cols in rows.items():
            for col, segs in cols.items():
                if slots[row][2][2 * col + 1] is None: continue   # no background record here
                shapes = [shape_words_l3(pts, c) for pts, c in segs]
                code = clarion_bg.parcel_code(3, 2 * cell[0] + row, 2 * cell[1] + col)
                plain, comp = fa_record(3, code, shapes, L3_TAIL)
                slots[row][2][2 * col] = comp
                slots[row][1][4 * col], slots[row][1][4 * col + 1] = len(comp) // 2, len(plain) // 2
                slots[row][3] = True; added += 1
        pos0 = pad256(len(d)); out = bytearray(hdr); dsize = 12 + 16 * (4 + body)
        blocks = bytearray(); bpos = pad256(pos0 + dsize)
        for tag, pairs, recs, dirty in slots:
            if dirty:
                block = b''.join(r for r in recs if r is not None)
                tag = enc_addr(bpos + len(blocks))
                blocks += block; blocks += b'\0' * (pad256(len(blocks)) - len(blocks))
            out += struct.pack('>I', tag) + struct.pack('>64I', *pairs)
        out += b'\0' * (bpos - pos0 - len(out)); out += blocks
        d += b'\0' * (pos0 - len(d)); d += out
        na = enc_addr(pos0); w[o+6+6*i], w[o+7+6*i] = na >> 16, na & 0xffff
    struct.pack_into('>%dH' % nw, d, a1, *w)
    return added



# ---- the clean-room coarse roads: lev_build.py --roads ----

GRAMMAR_Y = 0x2800       # y bits the grammar sets: header follows (0x0800), style follows (0x2000)


def header_len(w0):
    return 7 + (1 if w0 & 0x2000 else 0) + (2 if w0 & 0x4000 else 0)


def decode(words, level):
    """A shape as dict(head, links=[(id or None, [(x, y, ybits)])]); ybits are y's bits
    outside the grammar, kept as found. None if it does not follow the grammar."""
    L = words[0] & 0x1fff
    if L != len(words): return None
    h = header_len(words[0])
    head = list(words[1:h])
    npts = words[1] & (0x3fff if level != 3 else 0x3fff)
    q = h
    sx, sy = words[q], words[q + 1]; q += 2
    if sx & 0xf800 != 0x0800: return None
    ids = level != 3
    if ids and sy & GRAMMAR_Y != 0x0800: return None
    if not ids and sy & GRAMMAR_Y: return None
    start = (sx & 0x7ff, sy & 0x7ff, sy & ~(0x7ff | GRAMMAR_Y) & 0xffff)
    links = []; prev_y = sy
    while q < L:
        lid = None
        if ids:
            if not prev_y & 0x0800 or prev_y & 0x2000: return None
            lid = words[q]; q += 1
        pts = []
        while q + 1 < L + 1:
            if q + 1 >= L: return None
            x, y = words[q], words[q + 1]; q += 2
            first = not pts
            last = q >= L
            end = not x & 0x1000
            pts.append((x & 0x7ff, y & 0x7ff, y & ~(0x7ff | GRAMMAR_Y) & 0xffff))
            prev_y = y
            if end or last: break
        links.append((lid, pts))
        if q >= L: break
    s = dict(head=head, start=start, links=links)
    return s if encode(s, level) == list(words) else None


def encode(s, level):
    """Words of a shape from decode()'s form."""
    ids = level != 3
    sx, sy, sb = s['start']
    out = list(s['head']) + [0x0800 | sx, sy | sb | (0x0800 if ids else 0)]
    n = len(s['links'])
    for i, (lid, pts) in enumerate(s['links']):
        if ids: out.append(lid)
        for k, (x, y, yb) in enumerate(pts):
            link_end = k == len(pts) - 1; chain_end = i == n - 1
            xf = (0x2000 if k == 0 and ids else 0) | (0 if link_end and not chain_end else 0x1000) \
                 | (0 if link_end else 0x0800)
            yf = 0x0800 if link_end and not chain_end and ids else 0
            out += [xf | x, y | yb | yf]
    hl = 1 + len(s['head'])
    L = len(out) + 1
    w0 = L | (0x2000 if hl == 8 else 0x4000 if hl == 9 else 0x6000 if hl == 10 else 0)
    return [w0] + out


def shape(level, cls, links, name_off=0xffff, ids=None, upper=None, direction=None, ring=False):
    """A shape from points: links is [[(x, y), ...], ...], the first point of the first link
    being the shape's start, each later link starting where the previous ended (that point
    not repeated). Named shapes carry word 3 0 and plain y words; unnamed ones word 3 0x3000
    and 0x4000 on every y, the two commonest factory forms at levels 3 and 4. ids are the
    links' numbers in the parcel's graph record; without them the links count from 1. upper
    is the level-5 link over a level-4 shape's links: one more header word, as at level 2.

    direction is the graph link's: 1 one-way along the shape, -1 against it, 0 both ways. The
    factory writes it on every y (0x4000 along, 0x8000 against, the link entry's own bits) and
    marks a one-way shape in word 3; a two-way shape has neither, named or not. Without a
    direction the older pairing stands, unnamed as one-way along."""
    named = name_off != 0xffff
    code, ybits = fa_encode_fmt().coarse_unnamed
    w3, yb = (0, 0) if named else (code, ybits)
    if direction is not None:
        yb = {1: ONEWAY_ALONG, -1: ONEWAY_AGAINST}.get(direction, 0)
        w3 = 0 if not direction else ONEWAY_NAMED if named else code
    if ring: w3 = RING   # factory: 7 where the graph link has 7, on all 102,097 level-4 ring links of QY8 and 84,451 of QY7
    start = links[0][0]
    body = [[(x, y, yb) for x, y in links[0][1:]]] + [[(x, y, yb) for x, y in l] for l in links[1:]]
    npts = 1 + sum(len(b) for b in body)
    head = [(0x8000 if level != 3 else fa_encode_fmt().l3_points) | npts, cls << 12, w3, name_off, 0, 0]
    if upper: head[5:5] = [UPPER5 | upper]
    ids = [None] * len(body) if level == 3 else list(ids) if ids else list(range(1, len(body) + 1))
    return encode(dict(head=head, start=(start[0], start[1], yb), links=list(zip(ids, body))), level)


def fa_encode_fmt():
    import fa_encode
    return fa_encode.FMT


def shapes_of(w, g):
    """(layer, words) for every shape of a level-2 layout unit starting at word g."""
    out = []
    for li in range(11):
        off, cnt = w[g + 2 * li], w[g + 1 + 2 * li]
        if off == 0xffff: continue
        q = g + 2 * off
        for _ in range(cnt):
            L = w[q] & 0x1fff
            out.append((li, w[q:q + L])); q += L
    return out


def factory_shapes(lev):
    """(level, layer, words) for every road shape of a coarse file read by lev_file.read."""
    for L in lev['sections'][0]['levels']:
        if L['level'] not in (3, 4, 5): continue
        for D in L['dirs']:
            for row in D['rows'] or []:
                if not row: continue
                for k, r in enumerate(row):
                    if r is None or 'plain' not in r: continue
                    p = r['plain']
                    if len(p) < 44: continue
                    w = struct.unpack('>%dH' % (len(p) // 2), p)
                    if w[2] != 0x00fa: continue
                    if L['level'] == 5:
                        if w[7] in (0, 0xffff): continue
                    elif D['pairs'] != 2 * D['cols'] or k % 2: continue
                    for li, s in shapes_of(w, 2 * w[7]):
                        yield L['level'], li, list(s)


# OSM highway -> coarse class is road_class above: the top nibble of shape word 2.
# Level 3 draws ferries too: 18,348 class-10 shapes in layer 0 of a QY8 factory file.
LEVEL_CLASSES = {3: {'motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'motorway_link', 'trunk_link',
                     'primary_link', 'secondary_link', 'tertiary_link', 'ferry'},
                 4: {'motorway', 'trunk', 'primary', 'secondary'},
                 5: {'motorway', 'trunk', 'primary', 'secondary'}}
# Douglas-Peucker in metres per level. The quantum is about 12 x 18 m at level 3, 48 x 72 m
# at 4 and 190 x 290 m at 5 (64 N); factory segments run a median 218, 201 and 290 m.
TOLERANCE = {3: 10.0, 4: 40.0, 5: 150.0}
MAXPTS = 60
LINK_MAXPTS = 32          # points of one graph link's shape: the factory's longest link has 32
LAYER = 6                 # classes 3 to 7 at every coarse level; 0 to 2 would go in 7
UPPER5 = 0x8000           # a level-4 shape's header word for its level-5 link, as fa_encode.UPPER_LEVEL[5]
ONEWAY_ALONG, ONEWAY_AGAINST = 0x4000, 0x8000     # y bits of a one-way link's points, the graph entry's w5 bits
RINGS = ('roundabout', 'circular')   # junction values of a ring, as fa_encode.JUNCTIONS
RING = 0x7000             # word 3 of a roundabout ring's shape, the code its graph link has in w4
ONEWAY_NAMED = 0x1000     # word 3 of a named one-way shape; an unnamed one keeps FMT.coarse_unnamed
DIR_MESHES = {3: (8, 8), 4: (88, 88), 5: (88, 88)}
GRID = {3: (16, 16), 4: (44, 44), 5: (11, 11)}


def use_grid(meshes):
    """The (rows, columns) of meshes the one directory of levels 4 and 5 spans: Europe's 88 by 88
    unless a coarse file says otherwise."""
    DIR_MESHES[4] = DIR_MESHES[5] = tuple(meshes)
    GRID[4], GRID[5] = (meshes[0] // 2, meshes[1] // 2), (meshes[0] // 8, meshes[1] // 8)


def file_grid(levels):
    """(south-west mesh, (rows, columns) of meshes) of a read coarse file's level-4 directory."""
    import fa_encode
    y1, y0, x0, x1 = levels[4][0]['box']
    return (y0, (x0 + fa_encode.FMT.x_base) & 0xffff), (y1 - y0, (x1 - x0) & 0xffff)


def chains(ways):
    """Join ways that meet end to end and share a class and a route number (or a name) into
    one run, so a route split into many OSM ways draws as a few long shapes. A run holds one
    direction: a one-way run goes the way its traffic does, and a roundabout stays apart."""
    groups = collections.defaultdict(list)
    for w in ways:
        d = w.get('dir', 0); ring = w.get('junction') in RINGS
        nodes = [tuple(p) for p in w['nodes']]
        groups[(road_class(w), w.get('ref') or w.get('name') or ('way', w['id']), bool(d), ring)].append(
            dict(w, nodes=nodes[::-1] if d < 0 else nodes))
    out = []
    for (cls, key, oneway, ring), gw in groups.items():
        ends = collections.defaultdict(list)
        for i, w in enumerate(gw):
            for e in (0, -1): ends[w['nodes'][e]].append(i)
        left = set(range(len(gw)))
        while left:
            i = next((i for i in sorted(left) if any(len(ends[gw[i]['nodes'][e]]) == 1 for e in (0, -1))),
                     min(left))
            left.discard(i)
            pts = list(gw[i]['nodes'])
            for back in (False, True):
                while True:
                    # a one-way way joins only head to tail: its first point forward, its last going back
                    nxt = [j for j in ends.get(pts[-1], []) if j in left
                           and (not oneway or gw[j]['nodes'][-1 if back else 0] == pts[-1])]
                    if not nxt: break
                    j = nxt[0]; left.discard(j)
                    seg = list(gw[j]['nodes'])
                    if seg[-1] == pts[-1] and (back or not oneway): seg.reverse()
                    pts += seg[1:]
                pts.reverse()
            out.append(dict(hw=gw[i]['hw'], cls=cls, ref=gw[i].get('ref'), nodes=pts, dir=1 if oneway else 0, ring=ring))
    return out


def parcel_runs(pts, level, origin):
    """Per parcel, the polyline's runs inside it in parcel units. A parcel key is (directory
    y0, x0, row, col)."""
    import clarion_bg
    oy, ox = origin
    lon0, lat0, w, h = clarion_bg.parcel_geo(level, oy, ox, 0, 0)
    (nr, nc), (mr, mc) = GRID[level], DIR_MESHES[level]
    def key(lon, lat):
        r, c = int((lat - lat0) // h), int((lon - lon0) // w)
        return (oy + mr * (r // nr), ox + mc * (c // nc), r % nr, c % nc)
    def q(p, k):
        x0, y0, pw, ph = clarion_bg.parcel_geo(level, *k)
        return (max(0, min(2047, round((p[0] - x0) / pw * 2048))), max(0, min(2047, round((p[1] - y0) / ph * 2048))))
    out = []; cur = None; run = []
    for a, b in zip(pts, pts[1:]):
        seg = [a]; cr = []
        for step, i, base in ((w, 0, lon0), (h, 1, lat0)):
            if a[i] == b[i]: continue
            k = math.floor((min(a[i], b[i]) - base) / step) + 1
            while base + k * step < max(a[i], b[i]):
                cr.append((base + k * step - a[i]) / (b[i] - a[i])); k += 1
        for t in sorted(c for c in cr if 0 < c < 1):
            seg.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
        seg.append(b)
        for p0, p1 in zip(seg, seg[1:]):
            k = key((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2)
            if k != cur:
                if cur is not None and len(run) > 1: out.append((cur, run))
                cur = k; run = [q(p0, k)]
            e = q(p1, k)
            if e != run[-1]: run.append(e)
    if cur is not None and len(run) > 1: out.append((cur, run))
    return out


def layer_of(cls):
    """The layer the unit looks in for a link of one class when it draws a route."""
    return 7 if cls < 3 else LAYER if cls < 8 else 5 if cls == 8 else 4 if cls == 9 else 0


def by_layer(shapes, classes=True):
    """Shapes in the order their layers are laid out, one class after another inside a layer:
    a factory layer keeps a class together (1.2 runs to a class at level 4). Without classes
    a layer keeps the order it came in."""
    return sorted(shapes, key=lambda sh: (layer_of(sh[2] >> 12), sh[2] >> 12 if classes else 0))


def road_unit(shapes):
    """The eleven layer pairs and the shapes behind them, each layer on a 4-byte boundary."""
    unit = [0xffff, 0x0000] * 11
    for layer in sorted({layer_of(sh[2] >> 12) for sh in shapes}):
        own = [sh for sh in shapes if layer_of(sh[2] >> 12) == layer]
        if len(unit) % 2: unit.append(0)
        unit[2 * layer], unit[2 * layer + 1] = len(unit) // 2, len(own)
        for sh in own: unit += sh
    if len(unit) % 2: unit.append(0)
    return unit


def parcel_countries(plain, country):
    """The countries a coarse record lists: those of its parcel's background record, else the
    profile's. On the 2014 QY7 card the two lists are the same on every record: 5,368 of 5,368
    road records of levels 3 and 4, 838 of 838 graph records of levels 4 and 5."""
    w = struct.unpack_from('>22H', plain)
    first = min([w[i] for i in (7, 9, 11, 13, 15, 17) if w[i] not in (0, 0xffff)] or [11])
    more = struct.unpack_from('>%dH' % (2 * (first - 11)), plain, 44) if first > 11 else ()
    return [c for c in w[20:22] + more if c not in (0, 0xffff)] or [country]


def record(code, shapes, country):
    """A level-3 or level-4 road-shape record: the level-2 layout, shapes in the layer of
    their class, words 20 and 21 the countries (02d4, Spain, on the Canary Islands' records).
    A third and fourth follow the header and move the unit a dword, as on levels 1 and 2."""
    import fa_encode
    unit = road_unit(shapes)
    codes = fa_encode.country_codes(country)
    more = codes[2:] + [0] * (len(codes) % 2 if len(codes) > 2 else 0)
    w = [code[0], code[1], 0x00fa, 0xffff, 0xffff, 0, 0, 11 + len(more) // 2, len(unit) // 2,
         0xffff, 0, 0xffff, 0, 0xffff, 0, 0xffff, 0, 0xffff, 0, 0, codes[0], codes[1] if len(codes) > 1 else 0]
    return struct.pack('>%dH' % (22 + len(more) + len(unit)), *w, *more, *unit)


def road_block(plain, shapes, country, where=''):
    """A level-5 background record with a road block put in front of its background, which
    moves to w9/w10; names and the rest come through as they were."""
    w = list(struct.unpack_from('>22H', plain, 0))
    if w[2] == 0xfa0 and w[7] == 0xffff:
        # 0xfa0 is a stock parcel outside the map's area: none of the 69 on QY8 has roads, QY7 has none
        raise SystemExit('level-5 parcel %s: roads cross it, but its background record is the kind for a parcel '
                         'outside the map (type 0xfa0). No stock record of that kind holds roads, so this parcel '
                         'cannot be written.' % where)
    assert w[2] == 0x00fa and w[7] == 0xffff and w[9] not in (0, 0xffff), 'not a level-5 background record'
    unit = road_unit(shapes)
    road = struct.pack('>%dH' % len(unit), *unit)
    assert w[9] == 11, 'the background must follow the header directly'
    shift = len(road) // 4
    for i in (9, 11, 13, 15, 17):
        if w[i] not in (0, 0xffff): w[i] += shift
    w[7], w[8] = 11, shift
    if country is not None: w[20] = country
    return struct.pack('>22H', *w) + road + plain[44:]


# DROP_NAMES(level, lon0, lat0, w, h) -> gone(x, y) or None: the card's place, water and POI
# labels for which gone holds are left out of a rebuilt names section (lev_add_roads.py
# --drop-names: inside the area boundary, where the background step writes OSM's). They go
# before the road labels are numbered, so no road shape's word offset has to change.
DROP_NAMES = None
DROPPED = [0]           # labels kept_names left out
NAMED = set()           # (id of the directory, row, column) of the records put() gave a names section


def drop_names_rest(levels, only=(3, 4, 5)):
    """DROP_NAMES on the background records put() did not write (no road in the parcel): their
    names section without the labels gone, where it holds no road label and no sub-table
    (nothing can point into it). Returns (records rewritten, labels dropped, records left as
    they were although a label there is gone)."""
    import clarion_bg, fa_encode, rd_build
    done = dropped = left = 0
    if DROP_NAMES is None:
        return done, dropped, left
    for level in only:
        for D in levels.get(level, []):
            ppc = D['pairs'] // D['cols']
            for row, recs in enumerate(D['rows']):
                for col in range(D['cols']):
                    r = recs[col * ppc + ppc - 1] if recs else None
                    if r is None or 'plain' not in r or (id(D), row, col) in NAMED:
                        continue
                    w = struct.unpack_from('>22H', r['plain'])
                    if w[11] == 0xffff:
                        continue
                    sec = r['plain'][4 * w[11]:4 * (w[11] + w[12])]
                    h = struct.unpack_from('>12H', sec)
                    if h[0] != 6:
                        continue
                    body = rd_build.labels_unpadded(sec[24:4 * h[4]] if h[4] != 0xffff else sec[24:])
                    gone = DROP_NAMES(level, *clarion_bg.parcel_geo(level, D['y'], (D['x'] + fa_encode.FMT.x_base) & 0xffff, row, col))
                    if gone is None:
                        continue
                    allk, n_all = rd_build.other_labels(body)
                    kept, n_kept = rd_build.other_labels(body, gone)
                    if n_kept == n_all:
                        continue
                    if h[4] != 0xffff or rd_build.count_labels(body) != n_all:
                        left += 1
                        continue
                    section, _ = fa_encode.names_section([], None, (kept, n_kept))
                    recs[col * ppc + ppc - 1] = dict(plain=rd_build.replace_names(r['plain'], section))
                    done += 1; dropped += n_all - n_kept
    return done, dropped, left


def kept_names(plain, country, gone=None):
    """What a factory background record's names section holds that a rebuild keeps: the
    place, water and POI names as (bytes, count), and the area codes most of its items carry
    for the country, or zeros. gone(x, y): a label there is left out."""
    import rd_build
    w = struct.unpack_from('>22H', plain)
    if w[11] == 0xffff: return (b'', 0), (0, 0, 0)
    sec = plain[4 * w[11]:4 * (w[11] + w[12])]; h = struct.unpack_from('>12H', sec)
    if h[0] != 6: return (b'', 0), (0, 0, 0)
    body = rd_build.labels_unpadded(sec[24:4 * h[4]] if h[4] != 0xffff else sec[24:])
    base = rd_build.other_labels(body, gone)
    if gone:
        DROPPED[0] += rd_build.other_labels(body)[1] - base[1]
    seen = collections.Counter()
    if h[4] != 0xffff:
        sub = sec[4 * h[4]:]; o = 16
        for _ in range(struct.unpack_from('>H', sub, 2)[0]):
            if o + 18 > len(sub): break
            it = struct.unpack_from('>9H', sub, o)
            if it[1] < 9: break
            if it[3:6] == (6, 0x0bc0, country): seen[it[6:9]] += 1
            o += 2 * it[1]
    return base, (seen.most_common(1)[0][0] if seen else (0, 0, 0))


RUN_LINKS, RUN_WORDS = 100, 4000   # factory longest: 75 (QY7) and 102 (QY8) links at level 4


def link_runs(items):
    """Graph links chained into shapes as the factory chains them: a run goes on, through
    junctions too, while the next link starts where the last ended under the same class,
    route number, level-5 link, one-way sense and ring flag. Factory level 4 has 2.07 (QY7)
    and 2.17 (QY8) links a shape, one header for all and the same y bits at 99% of joints.
    Of two ways on, the next link id first (the factory steps by 1 at 98% and 100% of
    joints), then the straighter. Items without a link id stay alone."""
    def key(it): return it[0], it[1], it[4], it[5], bool(it[6])
    starts, ends = collections.defaultdict(list), collections.defaultdict(set)
    for i, it in enumerate(items):
        if it[3] is not None:
            starts[(key(it), it[2][0])].append(i); ends[(key(it), it[2][-1])].add(i)
    ins = {i for i, it in enumerate(items) if it[3] is not None and ends.get((key(it), it[2][0]), set()) - {i}}

    def turn(a, b):
        (x0, y0), (x1, y1) = a[2][-2], a[2][-1]; (x2, y2) = b[2][1]
        return abs(math.remainder(math.atan2(y2 - y1, x2 - x1) - math.atan2(y1 - y0, x1 - x0), math.tau))
    used = set(); out = []
    # runs open where nothing leads in, then whatever is left (rings, loops)
    for i in sorted(range(len(items)), key=lambda i: (i in ins, i)):
        if i in used: continue
        used.add(i); run = [items[i]]
        if items[i][3] is not None:
            words = 10 + 2 * len(items[i][2])
            while len(run) < RUN_LINKS:
                last = run[-1]
                nxt = [j for j in starts.get((key(last), last[2][-1]), ()) if j not in used]
                if not nxt: break
                j = min(nxt, key=lambda j: (items[j][3] != last[3] + 1, turn(last, items[j])))
                words += 1 + 2 * (len(items[j][2]) - 1)
                if words > RUN_WORDS: break
                used.add(j); run.append(items[j])
        out.append(run)
    return out


def put(D, level, row, col, items, country, keep):
    """Write one parcel's road shapes and route labels. items are (class, ref, points, link
    id, level-5 link id, direction, ring), link id and level-5 link id None for a shape no
    graph link stands behind. Returns (shapes, points, labels), or None where the parcel has no background
    record to hang them on."""
    import fa_encode, rd_build, shape_index
    if D is None or D['rows'][row] is None: return None
    ppc = D['pairs'] // D['cols']
    bg = D['rows'][row][col * ppc + ppc - 1]
    if bg is None: return None
    number = {it[1]: shape_index.label_number(it[1]) for it in items}
    labels = list(dict.fromkeys('2=' + n for n in number.values() if n))
    gone = None
    if keep and DROP_NAMES is not None:
        import clarion_bg
        gone = DROP_NAMES(level, *clarion_bg.parcel_geo(level, D['y'], (D['x'] + fa_encode.FMT.x_base) & 0xffff, row, col))
    listed = parcel_countries(bg['plain'], country) if keep else [country]
    # a shape's own country is not known here: in a border parcel every item takes one of the list
    country = country if country in listed else listed[0]
    base, area = kept_names(bg['plain'], country, gone) if keep else ((b'', 0), None)
    NAMED.add((id(D), row, col))
    _, offs = fa_encode.names_section(labels, [], base)
    shapes = []
    for run in link_runs(items) if level != 3 else [[it] for it in items]:
        cls, ref, _, lid, up, way, ring = run[0]
        pieces = [run[0][2]] + [it[2][1:] for it in run[1:]]
        shapes.append(shape(level, cls, pieces, offs['2=%s' % number[ref]] if number[ref] else 0xffff,
                            [it[3] for it in run] if lid else None, up, way, bool(ring)))
    shapes = by_layer(shapes, level != 3)
    subs = [fa_encode.item_words(sh, 2, sh[4], country, area) for sh in shapes]
    section, _ = fa_encode.names_section(labels, None if keep and level == 5 else subs, base)
    plain = rd_build.replace_names(bg['plain'], section) if keep else rd_build.merge_names(bg['plain'], section)
    if level == 5:
        try:
            D['rows'][row][col] = dict(plain=road_block(plain, shapes, None if keep else country,
                                                        'row %d, column %d' % (row, col)))
        except struct.error:
            u_orig = len(road_unit(shapes)) // 2
            print('WARN: level 5 parcel (%d, %d) overflowed (%d shapes, w8=%d > 65535); '
                  'collapsing shape intermediates to [pts[0], pts[-1]]' % (row, col, len(shapes), u_orig),
                  flush=True)
            slim = []
            for run in link_runs(items):
                cls, ref, _, lid, up, way, ring = run[0]
                pieces = [[run[0][2][0], run[-1][2][-1]]]
                slim.append(shape(level, cls, pieces, offs['2=%s' % number[ref]] if number[ref] else 0xffff,
                                  [it[3] for it in run] if lid else None, up, way, bool(ring)))
            slim = by_layer(slim, True)
            u_slim = len(road_unit(slim)) // 2
            print('  -> after straight-line fallback: %d shapes, w8=%d (max 65535)' % (len(slim), u_slim), flush=True)
            D['rows'][row][col] = dict(plain=road_block(plain, slim, None if keep else country,
                                                        'row %d, column %d' % (row, col)))
            shapes = slim
    else:
        code = struct.unpack_from('>2H', plain, 0)
        D['rows'][row][col * ppc + ppc - 1] = dict(plain=plain)
        try:
            rec_bytes = record(code, shapes, listed)
        except struct.error:
            u_orig = len(road_unit(shapes)) // 2
            print('WARN: level %d parcel (%d, %d) overflowed (%d shapes, w8=%d > 65535); '
                  'collapsing shape intermediates to [pts[0], pts[-1]]' % (level, row, col, len(shapes), u_orig),
                  flush=True)
            slim = []
            for run in link_runs(items) if level != 3 else [[it] for it in items]:
                cls, ref, _, lid, up, way, ring = run[0]
                pieces = [[run[0][2][0], run[-1][2][-1]]]
                slim.append(shape(level, cls, pieces, offs['2=%s' % number[ref]] if number[ref] else 0xffff,
                                  [it[3] for it in run] if lid else None, up, way, bool(ring)))
            slim = by_layer(slim, level != 3)
            u_slim = len(road_unit(slim)) // 2
            print('  -> after straight-line fallback: %d shapes, w8=%d (max 65535)' % (len(slim), u_slim), flush=True)
            rec_bytes = record(code, slim, listed)
            shapes = slim
        D['rows'][row][col * ppc] = dict(plain=rec_bytes)
    return len(shapes), sum(len(it[2]) for it in items), len(labels)


def build(levels: dict[int, list[lev_file.LevDir]], ways, origin, country, keep=False, only=(3, 4, 5)):
    """Put road shapes into a coarse file's section-1 directories, as lev_build lays them
    out: levels {level: [directory]}, rows of records {'plain': bytes}, background in the
    last pair of each column. Returns {level: (records, shapes, points, labels)}.

    keep is for a factory file whose roads road_strip.py took out: a background record keeps
    its own names and its level-5 country, an item takes the record's area codes, and level
    5 gets no sub-table, as on the QY7 card.

    Levels 4 and 5 are only right from here on a card with no coarse graph. With one, the
    unit draws a route link from the shape that carries its class and id, so graph_build
    writes those two levels and this is called with only=(3,)."""
    import fa_encode, rd_build
    x_base = fa_encode.FMT.x_base
    stats = {}
    for level in only:
        sel = [dict(w) for w in ways if w['hw'] in LEVEL_CLASSES[level]]
        rd_build.derive_dir(sel)
        runs = chains(sel)
        for r in runs: r['nodes'] = rd_build.simplify([list(p) for p in r['nodes']], TOLERANCE[level])
        per = collections.defaultdict(list)
        for r in runs:
            for k, run in parcel_runs(r['nodes'], level, origin):
                for i in range(0, len(run) - 1, MAXPTS - 1):
                    piece = run[i:i + MAXPTS]
                    if len(piece) > 1: per[k].append((r['cls'], r['ref'], piece, None, None, r['dir'], r['ring']))
        dirs = {(D['y'], (D['x'] + x_base) & 0xffff) if level == 3 else tuple(origin): D for D in levels[level]}
        nrec = nsh = npt = nlab = 0
        for (y0, x0, row, col), items in sorted(per.items()):
            n = put(dirs.get((y0, x0)), level, row, col, items, country, keep)
            if n is None: continue
            nrec += 1; nsh += n[0]; npt += n[1]; nlab += n[2]
        stats[level] = (nrec, nsh, npt, nlab)
    return stats


def graph_build(levels: dict[int, list[lev_file.LevDir]], links: dict[int, dict[tuple[int, int], list[LinkShape]]],
                country: int, keep: bool = False) -> dict[int, tuple[int, int, int, int, int]]:
    """Levels 4 and 5 from the coarse graph: links is {level: {(row, col): [(class, ref,
    points, link id, level-5 link id, direction, ring)]}} from lev_graph.link_shapes, one item for
    each graph link, between its two nodes and under its class and id. Returns {level:
    (records, shapes, points, labels, links left without a shape)}."""
    stats = {}
    for level in (4, 5):
        D = levels[level][0]
        nrec = nsh = npt = nlab = lost = 0
        for (row, col), items in sorted(links[level].items()):
            n = put(D, level, row, col, items, country, keep)
            if n is None: lost += len(items); continue
            nrec += 1; nsh += n[0]; npt += n[1]; nlab += n[2]
        stats[level] = (nrec, nsh, npt, nlab, lost)
    return stats


def check(path):
    import lev_file
    lev = lev_file.read(open(path, 'rb').read())
    n = collections.Counter(); ok = collections.Counter(); forms = collections.Counter()
    for level, layer, words in factory_shapes(lev):
        n[level] += 1
        s = decode(words, level)
        if s: ok[level] += 1; forms[(level, len(s['links']) > 1)] += 1
    for level in sorted(n):
        print('level %d: %d shapes, %d re-encode to the same words (%.2f%%), %d of them multi-link'
              % (level, n[level], ok[level], 100 * ok[level] / n[level], forms[(level, True)]))
    return n, ok


def main():
    argv = sys.argv[1:]
    if argv[:1] == ['--check']:
        for p in argv[1:]: check(p)
        return
    P = clarion_profile.take_arg(argv)
    use_profile(P)
    classes = P.coarse_classes
    tol = P.coarse_simplify_metres
    west = P.west_meshes
    if '--classes' in argv:
        i = argv.index('--classes'); classes = set(argv[i+1].split(',')); del argv[i:i+2]
    if '--simplify' in argv:
        i = argv.index('--simplify'); tol = float(argv[i+1]); del argv[i:i+2]
    if '--west-meshes' in argv:
        i = argv.index('--west-meshes'); west = int(argv[i+1]); del argv[i:i+2]
    src, dest = argv[0], argv[1]
    rpath = argv[2] if len(argv) > 2 else P.roads
    if not rpath:
        raise SystemExit('no road set: set source.roads in the profile or pass roads.json')
    d = bytearray(open(src, 'rb').read())
    if west:
        shift_section2(d, 1, west // 8, west)    # level 5, 8-mesh columns
        shift_section2(d, 2, west // 2, west)    # level 4, 2-mesh columns

    ways = [w for w in json.load(open(rpath)) if w['hw'] in classes]
    for w in ways: w['nodes'] = rd_build.simplify(w['nodes'], tol)
    parcels = runs(ways, PW, PH, parcel4, lambda lon, lat, pc: quant4(lon, lat, *pc))
    D = lev_coarse.read_dir(d, 4)
    assert D['box'][2] == X0, (D['box'], X0)
    added = 0
    for (row, col), rl in sorted(parcels.items()):
        if not (0 <= row < D['rows'] and 0 <= col < D['cols']): continue
        shapes = [shape_words_l4(pts, CLASS_CODE.get(hw, 6)) for pts, hw in rl]
        code = clarion_bg.parcel_code(4, 2 * (Y0 + 2 * row), 2 * (X0 + 2 * col))
        plain, comp = fa_record(4, code, shapes, L4_TAIL)
        s = D['slots'][row]; k = 2 * col
        if s['recs'][k + 1] is None: continue     # no background record here: leave it
        s['recs'][k] = comp
        s['pairs'][2*k], s['pairs'][2*k+1] = len(comp) // 2, len(plain) // 2
        s['dirty'] = True; added += 1
    lev_coarse.write_dir(d, D)
    print(f'level-4 shape records added: {added} parcels, '
          f'{sum(len(v) for v in parcels.values())} segments')

    ways3 = [w for w in json.load(open(rpath)) if w['hw'] in CLASS_CODE3]
    for w in ways3: w['nodes'] = rd_build.simplify(w['nodes'], tol / 4)
    p3 = runs(ways3, PW3, PH3, parcel3, quant3)
    n3 = add_level3(d, {pc: [(pts, CLASS_CODE3.get(hw, 7)) for pts, hw in rl]
                        for pc, rl in p3.items()})
    print(f'level-3 shape records added: {n3}')
    open(dest, 'wb').write(d)
    print(f'wrote {dest} {len(d)} bytes')


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main()
