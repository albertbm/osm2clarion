#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check a built card's road graph and coarse routing file against every format rule
measured off factory tiles, and diff a card against the previous one field by field.

    card_check.py --card A.img [--cells C,C...] [--roads roads.json] [--profile P] [--prev B.img]
                  [--factory TILE ... [--factory-lev LEV3456R.DAT]] [--json]
    card_check.py --tiles TILE ... [--lev LEV3456R.DAT] [--roads roads.json] [--profile P]
                  [--factory TILE ... [--factory-lev LEV3456R.DAT]] [--json]
    card_check.py --card A.img --base BASE.img --cells C,C... [--borders NAME=OUTLINE.wkb ...]

With --base (an area-mode card and the card it was made from) only the rules against the base
run: the coarse graph's child-grid selectors equal the base card's for the parcels both have,
and nothing outside the cells differs from the base, tile by tile and parcel by parcel. With
--borders, the outline of each built country, level 5 also crosses every border the base
card's level 5 crosses.

With --card, MAPAL001/*.DAT and LEV3456R.DAT are read straight off the FAT image (no
mount, no full-image load). With --tiles, the files are given directly - useful for a
quick check against a factory tile with no card to extract from.

Each rule below started as a one-off measurement script, checked against factory
tiles and a built card before being folded in here. A rule that fails on factory
data is a rule bug, not a card bug - run --factory and
read the factory column before trusting a FAIL on the card under test.

--roads names the roads.json the tiles were built from. Level 1 is then held against the
OSM ways too, so a road OSM has whole and the card draws in pieces fails at any level.

--profile names the profile the card was built from. The parts rule then holds the km outside
each level's largest connected part to the profile's [roads] cut_off_km; without them, or
without a profile, to the stock card's share. The time zone rule needs the profile's country.

--cells names the road cells the card must carry; a missing one, one with no L1 or L2
records, or any record that does not parse is a FAIL.

Exit status: 0 if every rule passes on the card under test, 1 otherwise (factory and
--prev results never affect the exit status).
"""
import argparse
import collections
import gc
import json
import math
import os
import re
import struct
import sys
from typing import Any, TypedDict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_bg
import clarion_format
import clarion_rd
import fa_encode
import lev_file
import rd_check
import rd_encode
import shape_index
from tile_scan import TileScan

SIDE = {0x8000: (1, 0), 0xa000: (0, 1), 0xc000: (-1, 0), 0xe000: (0, -1)}   # top, right, bottom, left
OPPOSITE = {0x8000: 0xc000, 0xc000: 0x8000, 0xa000: 0xe000, 0xe000: 0xa000}
MAXSTEPS = 400


# Loading: tiles and LEV3456R.DAT into the record dicts every rule below reads.

def two_records(fmt, level):
    """QY7 (X08-02) stores a graph record's part A and part B as zlib records of their own, in
    the pairs 2c and 2c + 1 of a column, at levels 2, 4 and 5; QY8 ships one record."""
    return clarion_format.slot_body(2, dict(fmt.levels[2])[level]) == 512


def cut_short(a):
    """A parsed graph record whose node list stops before its unit does."""
    return 'nnodes' in a and ('error' in a or a['consumed'] != a['unit_len'])


def shape_plain(rec, level, errors):
    """The plain bytes of a road-shape record, or None when it does not inflate or the pair
    holds something else. A record that does not inflate, or with a shape that does not end
    where its length word says, is counted in `errors`."""
    try:
        pl = rec.plain()
    except Exception:
        errors['SH%d' % level] += 1
        return None
    if len(pl) < 44 or struct.unpack_from('>H', pl, 4)[0] != 0x00fa:
        return None
    try:
        whole = all(s['ok'] for s in fa_encode.parse_record(pl, level)[2])
    except Exception:
        whole = False
    if not whole:
        errors['SH%d' % level] += 1
    return pl


def load_road_tiles(paths, errors=None):
    """L1 {(row,col): parsed record}, L2 {(row,col): (parsed a, parsed part-b)},
    SH1 {(row,col): section-1 0x00fa Rec} over a set of tile files or bytes. Records that do
    not parse are counted in `errors` (a Counter) when one is given."""
    L1, L2, SH1 = {}, {}, {}
    errors = collections.Counter() if errors is None else errors
    for p in paths:
        with TileScan(p) as t:
            for r in t.records(section=2, level=1):
                try:
                    a = clarion_rd.parse_record(rd_check.part_a(r.plain(), 1))
                except Exception:
                    errors['L1'] += 1
                    continue
                if cut_short(a):
                    errors['L1'] += 1
                if 'nnodes' in a:
                    L1[clarion_bg.parcel_rowcol(1, *a['code'])] = a
            two = two_records(t.fmt, 2)
            parts = {}
            for r in t.records(section=2, level=2):
                pl = r.plain()
                if two:
                    parts.setdefault((r.dir_off, r.slot, r.k // 2), {})[r.k % 2] = pl
                    continue
                try:
                    pa_b = rd_check.part_a(pl, 2)
                    a = clarion_rd.parse_record(pa_b)
                    b = clarion_rd.parse_part_b(pl[len(pa_b):])
                except Exception:
                    errors['L2'] += 1
                    continue
                if cut_short(a):
                    errors['L2'] += 1
                if 'nnodes' in a:
                    L2[clarion_bg.parcel_rowcol(2, *a['code'])] = (a, b)
            for ab in parts.values():
                try:
                    a = clarion_rd.parse_record(ab[0])
                    b = clarion_rd.parse_part_b(ab[1])
                except Exception:
                    errors['L2'] += 1
                    continue
                if cut_short(a):
                    errors['L2'] += 1
                if 'nnodes' in a:
                    L2[clarion_bg.parcel_rowcol(2, *a['code'])] = (a, b)
            for level in (1, 2):
                for rec in t.records(section=1, level=level, even_only=True):
                    # the bytes, not the Rec: its mmap closes with the TileScan
                    pl = shape_plain(rec, level, errors)
                    if pl and level == 1:
                        try:
                            SH1[clarion_bg.parcel_rowcol(1, *struct.unpack_from('>HH', pl))] = pl
                        except AssertionError:
                            errors['SH1'] += 1
    return L1, L2, SH1


def load_l2_shapes(paths):
    """{(row, col): plain record} of the level-2 road shapes of tile files or bytes."""
    out = {}
    for p in paths:
        with TileScan(p) as t:
            for pc, rec in rd_check.shape_records(t, 2).items():
                try:
                    out[clarion_bg.parcel_rowcol(2, *pc)] = rec.plain()
                except Exception:
                    continue
    return out


def tiles_format(paths):
    """The format of the first tile, or None when there is none: the tiles of a card share one."""
    for p in paths:
        with TileScan(p) as t:
            return t.fmt


def load_lev(path):
    """{level: {(row,col): (parsed a, parsed part-b)}} for LEV3456R.DAT levels 4 and 5,
    or {} for every level when path is None."""
    if path is None:
        return {}
    data = path if isinstance(path, (bytes, bytearray)) else open(path, 'rb').read()
    lev = lev_file.read(data, decode=True)
    sec = next((s for s in lev['sections'] if s['id'] == 2), None)
    out = {}
    if sec is None:
        return out
    for layer in sec['levels']:
        if layer['level'] not in (4, 5):
            continue
        recs = {}
        two = two_records(lev['fmt'], layer['level'])
        for d in layer['dirs']:
            for row, rr in enumerate(d['rows']):
                rr = rr or []
                if two:
                    for col in range(len(rr) // 2):
                        ra, rb = rr[2 * col], rr[2 * col + 1]
                        if ra and rb:
                            recs[row, col] = (clarion_rd.parse_record(lev_file.plain_of(ra)),
                                              clarion_rd.parse_part_b(lev_file.plain_of(rb)))
                    continue
                for col, rec in enumerate(rr):
                    if rec:
                        a, b = lev_file.raw_of(rec)
                        recs[row, col] = (clarion_rd.parse_record(a), clarion_rd.parse_part_b(b))
        out[layer['level']] = recs
        if layer['level'] == 4 and layer['dirs']:
            # the mesh the level-4 grid starts at; x is stored less 1024
            out['origin'] = (layer['dirs'][0]['y'], (layer['dirs'][0]['x'] + 1024) & 0xffff)
    return out


def load_lev_shapes(path, errors=None):
    """{level: {(row, col): [(layer, class, links, level-5 word or None, named)]}}, and under
    'codes' {level: {(row, col): {(class, link id): word-3 code}}}, of the
    level-4 and level-5 road shapes, walked as the unit walks them (Navi.exe 0x516604), a
    link as (id, first point, last point, y bits, points), or {} when path is None. Under
    'places', what level3_direction compares: {3: [([(lon, lat)], [y bits])] of each level-3
    shape, 4: [((lon, lat), y bits)] of each level-4 link's middle point}. A record that ends
    inside a shape is counted in `errors` (a Counter) when one is given."""
    if path is None:
        return {}
    errors = collections.Counter() if errors is None else errors
    data = path if isinstance(path, (bytes, bytearray)) else open(path, 'rb').read()
    out = {}
    lev = lev_file.read(data, decode=True)
    out['countries'] = coarse_countries(lev)
    for layer in lev_file.section(lev, 0)['levels']:
        level = layer['level']
        if level not in (3, 4, 5):
            continue
        recs = out.setdefault(level, {}) if level != 3 else {}
        codes = out.setdefault('codes', {}).setdefault(level, {})
        places = out.setdefault('places', {}).setdefault(level, [])
        for d in layer['dirs']:
            per = d['pairs'] // d['cols']
            x0 = (d['x'] + (lev['fmt'].x_base if level == 3 else 1024)) & 0xffff   # levels 4 and 5 store x less 1024
            for row, rr in enumerate(d['rows']):
                if not rr:
                    continue
                for col in range(d['cols']):
                    r = rr[col * per]
                    if r is None or 'plain' not in r or len(r['plain']) < 44:
                        continue
                    w = struct.unpack('>%dH' % (len(r['plain']) // 2), r['plain'])
                    if w[2] != 0x00fa or w[7] in (0, 0xffff):
                        continue
                    try:
                        walked = list(coarse_walk(w[2 * w[7]:2 * (w[7] + w[8])]))
                        recs[row, col] = list(coarse_shapes(w[2 * w[7]:2 * (w[7] + w[8])]))
                    except (IndexError, ValueError):
                        recs[row, col] = []
                        errors['LEV3456R level %d' % level] += 1
                        continue
                    codes[row, col] = {(cls, lid): code for _, cls, _, _, ids, _, _, code in walked for lid, _ in ids}
                    if level == 5:
                        continue
                    lon0, lat0, pw, ph = clarion_bg.parcel_geo(level, d['y'], x0, row, col)
                    for _, _, _, _, ids, pts, way, _ in walked:
                        geo = [(lon0 + x / 2048 * pw, lat0 + y / 2048 * ph) for x, y in pts]
                        if level == 3:
                            places.append((geo, way))
                            continue
                        for (lid, at), nxt in zip(ids, ids[1:] + [None]):
                            end = nxt[1] if nxt else len(pts) - 1
                            if end - at >= 2:
                                places.append((geo[(at + end) // 2], way[(at + end) // 2]))
    return out


def coarse_countries(lev):
    """[(kind, level, row, col, the record's countries, its parcel's background record's)] of
    the road records of levels 3 and 4 and the graph records of levels 4 and 5, where the
    background record names a country."""
    import lev_roads
    out, ground = [], {}
    for layer in lev_file.section(lev, 0)['levels']:
        level = layer['level']
        if level not in (3, 4, 5):
            continue
        for k, d in enumerate(layer['dirs']):
            per = d['pairs'] // d['cols']
            for row, rr in enumerate(d['rows']):
                if not rr:
                    continue
                for col in range(d['cols']):
                    road, bg = rr[col * per], rr[col * per + per - 1]
                    plain = bg.get('plain', b'') if bg else b''
                    listed = lev_roads.parcel_countries(plain, 0) if len(plain) >= 44 else [0]
                    if listed == [0]:
                        continue
                    if level != 3 and k == 0:
                        ground[level, row, col] = listed
                    plain = road.get('plain', b'') if road else b''
                    if level != 5 and per > 1 and len(plain) >= 44:
                        out.append(('road', level, row, col, lev_roads.parcel_countries(plain, 0), listed))
    sec = next((x for x in lev['sections'] if x['id'] == 2), None)
    for layer in sec['levels'] if sec else ():
        level = layer['level']
        if level not in (4, 5):
            continue
        two = two_records(lev['fmt'], level)
        for d in layer['dirs'][:1]:
            for row, rr in enumerate(d['rows']):
                rr = rr or []
                for col in range(len(rr) // 2 if two else len(rr)):
                    rec = rr[2 * col] if two else rr[col]
                    if not rec or (level, row, col) not in ground:
                        continue
                    a = clarion_rd.parse_record(lev_file.plain_of(rec) if two else lev_file.raw_of(rec)[0])
                    out.append(('graph', level, row, col, [c for c in a['countries'] if c], ground[level, row, col]))
    return out


def coarse_walk(u):
    """(layer, class, name word, level-5 words, [(link id, index of its first point)], points,
    y bits, word-3 code) of each shape of one coarse road unit, layer by layer."""
    for layer in range(11):
        p, count = 2 * u[2 * layer], u[2 * layer + 1]
        if u[2 * layer] == 0xffff:
            continue
        for _ in range(count):
            w0, w1, w2, w3, name = u[p:p + 5]
            q = p + 6 + (w3 & 3)
            above = [x for x in u[q:q + (w0 >> 13 & 3)] if x & 0xe000 == fa_encode.UPPER_LEVEL[5]]
            q += (w0 >> 13 & 3) + 1
            ids, pts, way = [], [], []
            for _ in range(w1 & 0xfff):
                x, y = u[q], u[q + 1]
                q += 2 + (1 if y & 0x2000 else 0)
                if y & 0x0800:
                    ids.append((u[q] & 0x1fff, len(pts)))
                    q += 1
                pts.append((x & 0x7ff, y & 0x7ff))
                way.append(y & 0xc000)
            yield layer, w2 >> 12, name, above, ids, pts, way, w3 >> 12
            p += w0 & 0x1fff


def coarse_shapes(u):
    """The shapes of one coarse road unit, layer by layer."""
    for layer, cls, name, above, ids, pts, way, _ in coarse_walk(u):
        links = [(lid, pts[at], pts[nxt[1] if nxt else -1], set(way[at + 1:nxt[1] + 1 if nxt else None]),
                  (nxt[1] if nxt else len(pts) - 1) - at + 1) for (lid, at), nxt in zip(ids, ids[1:] + [None])]
        yield layer, cls, links, above[0] & 0x1fff if above else None, name != 0xffff


# Shared L1 walk (rules 1 and 6): follow the L2 part-B triple's w4 hop through L1.

def l1_parcel(pc2, cell):
    return (pc2[0] * 4 + (cell >> 14), pc2[1] * 4 + ((cell >> 6) & 3))


def graph_len(word, units=rd_encode.LENGTH_UNITS):
    return rd_encode.unscaled(word, units)


def cross(L1, pc, e):
    d = SIDE[e['cls'] & 0xe000]
    npc = (pc[0] + d[0], pc[1] + d[1])
    k = e['other'] & 0x3fff
    if npc not in L1 or k >= len(L1[npc]['nodes']):
        return None
    return (npc, k)


def walk_l1(L1, start, nxt, target, budget, across=None):
    """Follow L1 from start via the first hop nxt to target. (status, path, length_m).
    across: the parcel of nxt where the triple names the twin over a level-1 line (QY7)."""
    pc, k = start
    cn = L1[pc]['nodes'][k]
    e0 = [e for e in cn['entries'] if (e['other'] & 0x3fff) == nxt]
    if across is not None:
        e0 = [e for e in e0 if e['cls'] & 0x8000 and cross(L1, pc, e) == (across, nxt)]
    if not e0:
        return 'w4 not adjacent', [start], 0
    e0 = next((e for e in e0 if not e['cls'] & 0x8000), e0[0])
    if e0['cls'] & 0x8000:
        cur = cross(L1, pc, e0)
        if cur is None:
            return 'edge twin missing', [start], 0
        prev, total = start, 0
    else:
        prev, cur, total = start, (pc, nxt), graph_len(e0['b'])
    path = [start, cur]
    cls_path = {e0['cls'] & 0xf}
    for _ in range(MAXSTEPS):
        if cur == target:
            return 'ok', path, total
        pc, k = cur
        n = L1[pc]['nodes'][k]
        if n['nflags'] & 0x2000 and len(path) > 1:
            return 'through another L2 node', path, total

        def back(e):
            return cross(L1, pc, e) == prev if e['cls'] & 0x8000 else (pc, e['other'] & 0x3fff) == prev
        ents = [e for e in n['entries'] if not back(e)]
        real = [e for e in ents if not e['cls'] & 0x8000]
        edges = [e for e in ents if e['cls'] & 0x8000]
        if len(real) > 1:
            same = [e for e in real if (e['cls'] & 0xf) in cls_path]
            if len(same) == 1:
                real = same
            else:
                return 'ambiguous', path, total
        if real:
            e = real[0]
            prev, cur = cur, (pc, e['other'] & 0x3fff)
            total += graph_len(e['b']); cls_path.add(e['cls'] & 0xf)
        elif edges:
            tw = cross(L1, pc, edges[0])
            if tw is None:
                return 'edge twin missing', path, total
            prev, cur = cur, tw
        else:
            return 'dead end', path, total
        path.append(cur)
        if total > budget:
            return 'over budget', path, total
    return 'too long', path, total


def expand_l2_links(L1, L2):
    """Walk every L2 link's L1 path once. Yields (pc2, k, f, status, l1len, l2len, path, cls)
    for links whose own and far block resolve, and with the status 'no block' for a link with
    an end that has none; shared by rules 1 and 6."""
    for pc2, (a, b) in sorted(L2.items()):
        blocks = {x['upper'] & 0x3fff: x for x in b['nodes']}
        for k, n in enumerate(a['nodes']):
            x = blocks.get(k)
            if x is None:
                for e in n['entries']:
                    if not e['cls'] & 0x8000:
                        yield pc2, k, e['other'] & 0x3fff, 'no block', 0, graph_len(e['b']), [], e['cls'] & 0xf
                continue
            own = (l1_parcel(pc2, x['parcel']), x['child'])
            if own[0] not in L1 or x['child'] >= len(L1[own[0]]['nodes']):
                continue
            for e, (w0, w2, w4) in zip(n['entries'], x['entries']):
                if e['cls'] & 0x8000:
                    continue
                f = e['other'] & 0x3fff
                fx = blocks.get(f)
                if fx is None:
                    yield pc2, k, f, 'no block', 0, graph_len(e['b']), [], e['cls'] & 0xf
                    continue
                tgt = (l1_parcel(pc2, fx['parcel']), fx['child'])
                if tgt[0] not in L1 or fx['child'] >= len(L1[tgt[0]]['nodes']):
                    continue
                l2len = graph_len(e['b'])
                status, path, l1len = walk_l1(L1, own, w4 & 0x3fff, tgt, max(3 * l2len, l2len + 400),
                                              l1_parcel(pc2, w2) if w2 != x['parcel'] else None)
                yield pc2, k, f, status, l1len, l2len, path, e['cls'] & 0xf


# The ten rules.

def result(name, ok, counts, notes=()):
    return dict(name=name, passed=bool(ok), counts=dict(counts), notes=list(notes))


EXPANSION_BAD = 191 / 34976     # the factory's worst tile, QY7 B60R050R; QY8 B50R068R has 22 of 100,658


def check_expansion(L1, L2):
    """Every L2 link unfolds into a continuous, same-class L1 path of about the same
    length. The factory has a few that pass another L2 node or fork on the way, and none
    that ends in a dead end: 0 of 372,268 links on four tiles of both formats. None has an
    end with no part-B block either (check_l2_block_order)."""
    st = collections.Counter()
    for pc2, k, f, status, l1len, l2len, path, cls in expand_l2_links(L1, L2):
        st['links'] += 1
        if status == 'ok':
            r = l1len / l2len if l2len else 0
            if not 0.8 <= r <= 1.25:
                status = 'length off'
        st[status] += 1
    total = st['links']
    bad = total - st['ok']
    ok = bad <= EXPANSION_BAD * total and not st['dead end'] and not st['no block']
    return result('expansion', ok, st, [
        'bad/total = %d/%d (%.2f%%), pass at the factory share of %.2f%% and no dead end (%d)'
        % (bad, total, 100 * bad / total if total else 0, 100 * EXPANSION_BAD, st['dead end'])])


def check_l2_triple_w4(L1, L2, fmt=None):
    """L2 part-B link triples: w4 is a real entry of the L1 child the triple names, in the
    child's own cell. Factory QY8 is 100%. QY7 has a second form where the child is an edge
    node and the link runs on across the line: the next parcel's cell and the node at the
    child's point there (4,539 of 4,539 triples with a foreign cell on B60R050R and B50R068R)."""
    across = fmt is not None and fmt.next_across
    st = collections.Counter()
    bad = []
    for pc, (a, b) in L2.items():
        for x in b['nodes']:
            k = x['upper'] & 0x3fff
            own_pc = (pc[0] * 4 + (x['parcel'] >> 14), pc[1] * 4 + (x['parcel'] >> 6 & 3))
            own1 = L1.get(own_pc)
            cn = own1['nodes'][x['child']] if own1 and x['child'] < len(own1['nodes']) else None
            if k >= len(a['nodes']):
                continue
            for e, (w0, w2, w4) in zip(a['nodes'][k]['entries'], x['entries']):
                if e['cls'] & 0x8000:
                    continue
                st['link'] += 1
                if across and cn is not None and w2 != x['parcel']:
                    there = (pc[0] * 4 + (w2 >> 14), pc[1] * 4 + (w2 >> 6 & 3))
                    n = L1[there]['nodes'][w4] if there in L1 and w4 < len(L1[there]['nodes']) else None
                    twin = (n is not None and l1_units(there, n['x'], n['y']) == l1_units(own_pc, cn['x'], cn['y'])
                            and any(z['cls'] & 0x8000 and z['other'] & 0x3fff == w4 for z in cn['entries']))
                    st['names the twin across a parcel line'] += twin
                    if not twin:
                        bad.append((pc, k, x['child'], w2, w4))
                    continue
                st['w2==own cell'] += w2 == x['parcel']
                if cn is None:
                    st['child unresolved'] += 1
                    bad.append((pc, k))
                    continue
                ok = any((z['other'] & 0x3fff) == w4 for z in cn['entries'])
                st['w4 adjacent to own L1 child'] += ok
                if not ok:
                    bad.append((pc, k, x['child'], w4))
    plain = st['link'] - st['names the twin across a parcel line']
    passed = not bad and st['w4 adjacent to own L1 child'] == plain and st['w2==own cell'] == plain
    return result('l2_triple_w4', passed, st, ['bad examples: %r' % bad[:5]])


def check_edges(L1, L2, lev4, lev5):
    """Edge entries: travel-time value zero at L2/L4/L5 (not required at L1), exactly one
    real link per edge node, and the part-B edge triple's w2/w4 name the mirrored block
    (L1/L2 mirroring, L4/L5 w2/w4, and the time field)."""
    st = collections.Counter()
    bad = []

    def degree(level, recs):
        for pc, a in recs.items():
            for i, n in enumerate(a['nodes']):
                ends = [e for e in n['entries'] if e['cls'] & 0x8000]
                if not ends:
                    continue
                real = len(n['entries']) - len(ends)
                st['%d:border nodes' % level] += 1
                st['%d:border nodes >1 real link' % level] += real > 1
                if real > 1 and len(bad) < 20:
                    bad.append((level, pc, i, 'real', real))
                for e in ends:
                    st['%d:edge entries' % level] += 1
                    if level != 1:
                        st['%d:edge time zero' % level] += (e['a'] & 0xfff) == 0

    def mirror_l1l2(level, recs):
        for pc, a in recs.items():
            for i, n in enumerate(a['nodes']):
                for e in n['entries']:
                    if not e['cls'] & 0x8000:
                        continue
                    dr, dc = SIDE[e['cls'] & 0xe000]
                    far = recs.get((pc[0] + dr, pc[1] + dc))
                    fi = e['other'] & 0x3fff
                    if far is None or fi >= len(far['nodes']):
                        # neighbour parcel not in the given tile set (tile/database edge) -
                        # not a defect by itself, only reported, since a single tile or a
                        # database boundary legitimately has no record on the other side
                        st['%d:edges off the given tiles' % level] += 1
                        continue
                    back = [z for z in far['nodes'][fi]['entries']
                            if z['cls'] & 0x8000 and (z['cls'] & 0xe000) == OPPOSITE[e['cls'] & 0xe000]
                            and (z['other'] & 0x3fff) == i]
                    if not back:
                        st['%d:edges unmirrored' % level] += 1
                        if len(bad) < 20:
                            bad.append((level, pc, i, 'unmirrored'))

    def mirror_l45(level, recs):
        for (row, col), (a, b) in recs.items():
            blocks = {x['upper'] & 0x3fff: x for x in b['nodes']}
            for k, n in enumerate(a['nodes']):
                x = blocks.get(k)
                if x is None:
                    continue
                for e, (w0, w2, w4) in zip(n['entries'], x['entries']):
                    if not e['cls'] & 0x8000:
                        continue
                    dr, dc = SIDE[e['cls'] & 0xe000]
                    far = recs.get((row + dr, col + dc))
                    if far is None:
                        st['%d:edge far missing' % level] += 1
                        continue
                    fb = {y['upper'] & 0x3fff: y for y in far[1]['nodes']}.get(w0 & 0x3fff)
                    if fb is None:
                        st['%d:edge far missing' % level] += 1
                        continue
                    st['%d:edge w2/w4==twin' % level] += (w2 == fb['parcel'] and w4 == fb['child'])
                    st['%d:edge entries' % level] += 1
                    st['%d:edge time zero' % level] += (e['a'] & 0xfff) == 0

    degree(1, L1); degree(2, L2nodes(L2))
    mirror_l1l2(1, L1); mirror_l1l2(2, L2nodes(L2))
    for level, recs in ((4, lev4), (5, lev5)):
        for (row, col), (a, b) in recs.items():
            for i, n in enumerate(a['nodes']):
                ends = [e for e in n['entries'] if e['cls'] & 0x8000]
                if not ends:
                    continue
                real = len(n['entries']) - len(ends)
                st['%d:border nodes' % level] += 1
                st['%d:border nodes >1 real link' % level] += real > 1
        mirror_l45(level, recs)

    multi = sum(st[k] for k in st if k.endswith('border nodes >1 real link'))
    unmirrored = sum(st[k] for k in st if k.endswith('edges unmirrored'))
    time_edges = sum(st[k] for k in st if k.endswith('edge entries') and not k.startswith('1:'))
    time_zero = sum(st[k] for k in st if k.endswith('edge time zero'))
    w2w4 = sum(st[k] for k in st if k.endswith('w2/w4==twin'))
    w2w4_total = sum(st[k] for k in st if k.endswith('edge entries') and (k.startswith('4:') or k.startswith('5:')))
    ok = multi == 0 and unmirrored == 0 and time_zero == time_edges and (w2w4_total == 0 or w2w4 == w2w4_total)
    return result('edge_entries', ok, st, list(bad[:5]))


def check_l2_edge_triples(L2):
    """A level-2 edge triple names the far node's own part-B block: its cell word and its
    level-1 child. Factory QY7 B58R048R, B58R050R, B60R048R, B60R050R: 31,826 of 31,826,
    330 of them across a tile line. QY8 B50R068R, B58R060R, B58R068R, B60R060R: 5,324 of 5,324."""
    st = collections.Counter()
    bad = []
    for pc, (a, b) in L2.items():
        if b is None:
            continue
        blocks = {x['upper'] & 0x3fff: x for x in b['nodes']}
        for k, n in enumerate(a['nodes']):
            x = blocks.get(k)
            for j, e in enumerate(n['entries']):
                if not e['cls'] & 0x8000:
                    continue
                st['edge triples'] += 1
                dr, dc = SIDE[e['cls'] & 0xe000]
                far = L2.get((pc[0] + dr, pc[1] + dc))
                if far is None or far[1] is None:
                    st['far parcel off the given tiles'] += 1
                    continue
                fb = {y['upper'] & 0x3fff: y for y in far[1]['nodes']}.get(e['other'] & 0x3fff)
                if x is not None and fb is not None and j < len(x['entries']) and tuple(x['entries'][j][1:]) == (fb['parcel'], fb['child']):
                    st['the far block'] += 1
                else:
                    st['not the far block'] += 1
                    bad.append((pc, k, j))
    return result('l2_edge_triples', not bad, st, ['wrong: %r' % bad[:5]])


def check_l2_block_order(L2):
    """A level-2 record's part-B blocks run by cell, then by child node, in both formats.
    Factory: 2,948 of 2,948 records of QY7 B58R050R, 2,005 of 2,005 of QY8 B48R060R.
    Each node has one block: 86 of 86 records of QY8 B30R058R, 3,803 nodes."""
    st = collections.Counter()
    bad = []
    for pc, (a, b) in L2.items():
        if b is None:
            continue
        keys = [(x['parcel'], x['child']) for x in b['nodes']]
        st['records'] += 1
        if keys != sorted(keys):
            st['out of child order'] += 1
            bad.append(pc)
        if sorted(x['upper'] & 0x3fff for x in b['nodes']) != list(range(len(a['nodes']))):
            st['not one block a node'] += 1
            bad.append(pc)
    return result('l2_block_order', not bad, st, ['wrong: %r' % bad[:5]])


def L2nodes(L2):
    """L2's (a) parts keyed the same way mirror_l1l2 wants: {pc: parsed record}."""
    return {pc: a for pc, (a, b) in L2.items()}


LINE_SIDE = {0xe: ('x', 0), 0xa: ('x', 0x7ff), 0xc: ('y', 0), 0x8: ('y', 0x7ff)}


def line_node_failures(recs):
    """Nodes of {parcel: parsed record} that break the factory's parcel-line rule: a node on a line
    is exactly [in-parcel entry, edge entry] with the edge side matching the coordinate, and a
    node with an edge entry is on a line. [(parcel, node index, x, y)]."""
    bad = []
    for pc, a in recs.items():
        for i, n in enumerate(a['nodes']):
            x, y = n['x'] & 0x7ff, n['y'] & 0x7ff
            on = x in (0, 0x7ff) or y in (0, 0x7ff)
            edges = [j for j, e in enumerate(n['entries']) if e['cls'] & 0x8000]
            if on:
                ok = len(n['entries']) == 2 and edges == [1]
                if ok:
                    axis, v = LINE_SIDE.get(n['entries'][1]['cls'] >> 12, ('?', -1))
                    ok = (x if axis == 'x' else y) == v
            else:
                ok = not edges
            if not ok:
                bad.append((pc, i, x, y))
    return bad


def check_line_nodes(L1, L2, lev4, lev5, base=None):
    """The parcel-line rule at levels 1, 2, 4 and 5 (Navi.exe 0x33b814 takes a node with under three
    entries on a line for a parcel-line node, so an ordinary one there sends a search into the west
    parcel). A node that fails on the base card too is not held against the card, {level: the
    base's line_node_failures}; a generated card may have none."""
    st = collections.Counter()
    notes = []
    for level, recs in ((1, L1), (2, L2nodes(L2)), (4, {pc: a for pc, (a, b) in lev4.items()}),
                        (5, {pc: a for pc, (a, b) in lev5.items()})):
        bad = line_node_failures(recs)
        st['L%d nodes' % level] = sum(len(a['nodes']) for a in recs.values())
        st['L%d failing' % level] = len(bad)
        theirs = set((base or {}).get(level, ()))
        new = [f for f in bad if f not in theirs]
        if new:
            notes.append('L%d: %d nodes break the parcel-line rule, %d of them not on the base; first %s'
                         % (level, len(bad), len(new), new[:3]))
    return result('line_nodes', not notes, st, notes)


def check_hierarchy_blocks(lev4, lev5):
    """A level-4 node carries a hierarchy flag (0x2000) exactly when a level-5 block names it as its
    child, as in the factory (0 of 82,982 flagged without one). Of two nodes either side of a line
    inside one level-5 parcel only one has the block."""
    st = collections.Counter()
    notes = []
    blocks = {(child_parcel(5, par, x['parcel'], (0, 0)), x['child']) for par, (a, b) in lev5.items() for x in b['nodes']}
    for pc, (a, b) in sorted(lev4.items()):
        for i, n in enumerate(a['nodes']):
            flag = bool(n['nflags'] & 0xe000)
            st['flagged'] += flag
            if flag != ((pc, i) in blocks):
                st['flag without a block' if flag else 'block without a flag'] += 1
                if len(notes) < 5:
                    notes.append('L4 %s node %d: flag %#x, %s' % (pc, i, n['nflags'] & 0xe000, 'no block' if flag else 'a block'))
    return result('hierarchy_blocks', not (st['flag without a block'] or st['block without a flag']), st, notes)


def lev_seam_failures(level, recs):
    """Edge entries of {parcel: parsed part A} that lead nowhere: no parcel there, a far index past
    its nodes, or a far node with no edge entry back on the opposite side. An entry whose far
    index is 0x3fff says the parcel is not there, as the factory writes it. [(parcel, node, why)]"""
    bad = []
    for pc, a in recs.items():
        for i, n in enumerate(a['nodes']):
            for e in n['entries']:
                if not e['cls'] & 0x8000 or e['other'] & 0x3fff == 0x3fff:
                    continue
                side = e['cls'] & 0xe000
                far = recs.get((pc[0] + SIDE[side][0], pc[1] + SIDE[side][1]))
                j = e['other'] & 0x3fff
                if far is None:
                    bad.append((pc, i, 'no parcel'))
                elif j >= len(far['nodes']):
                    bad.append((pc, i, 'index past the far nodes'))
                elif not any(z['cls'] & 0xe000 == OPPOSITE[side] and z['cls'] & 0x8000 and z['other'] & 0x3fff == i
                             for z in far['nodes'][j]['entries']):
                    bad.append((pc, i, 'no entry back'))
    return bad


def check_lev_seams(lev_card, lev_base=None):
    """No level-4 or level-5 edge entry of the card leads into a parcel, node or entry that is not
    there: the factory parcels beside a rebuilt area held indexes of the nodes it replaced. A node
    whose entry leads nowhere on the base card too is not held against the card."""
    st = collections.Counter()
    notes = []
    for level in (4, 5):
        bad = lev_seam_failures(level, {pc: a for pc, (a, b) in lev_card.get(level, {}).items()})
        theirs = {f[:2] for f in lev_seam_failures(level, {pc: a for pc, (a, b) in (lev_base or {}).get(level, {}).items()})}
        new = [f for f in bad if f[:2] not in theirs]
        st['L%d failing' % level] = len(bad)
        if new:
            notes.append('L%d: %d edge entries lead nowhere, %d of them not on the base; first %s'
                         % (level, len(bad), len(new), new[:3]))
    return result('lev_seams', not notes, st, notes)


def check_no_junction_on_parcel_line(L1, L2):
    """No junction (a node with more than one real link) sits on a parcel boundary - it
    would need an edge entry there and the factory never gives a border node more than
    one real link (the generic form of an earlier card's 'junctions quantized onto
    a parcel line' bug, without Iceland-specific coordinates)."""
    st = collections.Counter()
    bad = []
    for level, recs in ((1, L1), (2, L2nodes(L2))):
        for pc, a in recs.items():
            for i, n in enumerate(a['nodes']):
                ends = [e for e in n['entries'] if e['cls'] & 0x8000]
                if not ends:
                    continue
                real = len(n['entries']) - len(ends)
                st['%d:border nodes' % level] += 1
                if real > 1:
                    st['%d:junctions on a parcel line' % level] += 1
                    if len(bad) < 10:
                        bad.append((level, pc, i, n['x'], n['y'], real))
    bad_total = sum(v for k, v in st.items() if 'junctions on a parcel line' in k)
    return result('no_junction_on_parcel_line', bad_total == 0, st, bad)


COARSE_ORDERED = 509 / 513      # QY8 level-4 records in class-then-x order; level 5 has 42 of 42


def check_node_order(lev4, lev5, L1=None, L2=None):
    """Nodes of a record are in class order, and ours by x then y within a class.
    Factory, class: every level-1 and level-2 record of five tiles in both formats, 509 of
    513 and 380 of 385 at level 4. QY8 orders a class by x as well (47,192 of 47,192 level-1
    records with y after it, 1,689 of 1,689 at level 2, 509 of 513 at level 4, y unordered
    from level 2 up). QY7 does not order a class by x; the writer does on both."""
    st = collections.Counter()
    bad = []
    for level, recs in ((1, L1 or {}), (2, L2nodes(L2 or {})),
                        (4, {pc: a for pc, (a, b) in lev4.items()}),
                        (5, {pc: a for pc, (a, b) in lev5.items()})):
        for pc, a in recs.items():
            keys = [(n['ncls'], n['x'], n['y']) for n in a['nodes']]
            st['%d:records' % level] += 1
            if keys == sorted(keys):
                st['%d:ordered' % level] += 1
            elif len(bad) < 10:
                bad.append((level, pc))
    fine = sum(st['%d:ordered' % lv] == st['%d:records' % lv] for lv in (1, 2))
    coarse = st['4:records'] + st['5:records']
    ok = fine == 2 and st['4:ordered'] + st['5:ordered'] >= COARSE_ORDERED * coarse
    return result('node_order', ok, st, bad)


def check_l1_link_direction(L1, L2):
    """L1 link direction: an entry on a chain a successfully-expanded L2 link walks
    through carries w4 & 0x6 != 0; an off-chain side link at the same node has it clear;
    classes 8, 9 and 12 (level-1-only roads, never carried at level 2) never carry it.
    (correlation measured, not a factory-coded rule, so
    the threshold here is a ratio, not exact)."""
    chain_set = chain_clear = side_set = side_clear = 0
    for pc2, k, f, status, l1len, l2len, path, cls in expand_l2_links(L1, L2):
        if status != 'ok':
            continue
        for i in range(len(path) - 1):
            pc, kk = path[i]
            npc, nk = path[i + 1]
            if pc != npc:
                continue
            nd = L1[pc]['nodes'][kk]
            for z in nd['entries']:
                if z['cls'] & 0x8000:
                    continue
                o = z['other'] & 0x3fff
                if o == nk:
                    if z['w4'] & 6:
                        chain_set += 1
                    else:
                        chain_clear += 1
                elif i > 0 and (pc, o) != path[i - 1]:
                    if z['w4'] & 6:
                        side_set += 1
                    else:
                        side_clear += 1
    never = collections.Counter()
    for pc, a in L1.items():
        for nd in a['nodes']:
            for z in nd['entries']:
                if z['cls'] & 0x8000:
                    continue
                cls = z['cls'] & 0xf
                if cls in (8, 9, 12) and z['w4'] & 6:
                    never[cls] += 1
    st = collections.Counter(chain_w4_set=chain_set, chain_w4_clear=chain_clear,
                              side_w4_set=side_set, side_w4_clear=side_clear,
                              never_classes_violations=sum(never.values()))
    chain_total = chain_set + chain_clear
    side_total = side_set + side_clear
    ok = (sum(never.values()) == 0 and
          (chain_total == 0 or chain_set / chain_total >= 0.9) and
          (side_total == 0 or side_set / side_total <= 0.1))
    return result('l1_link_direction', ok, st,
                  ['classes 8/9/12 with w4&6 set: %r (want 0)' % dict(never)])


def check_class_directions(L1):
    """No motorway link runs both ways and no class-8 street is one-way.

    The 13 Nordic tiles of the 2014 QY7 card have 0 two-way ends among 19,646 of class 1 and
    0 one-way ends among 10,496,562 of class 8: where a motorway's carriageways come together
    the stock card goes on as class 3, and a one-way local street is class 9."""
    st = collections.Counter()
    for a in L1.values():
        for nd in a['nodes']:
            for z in nd['entries']:
                if z['cls'] & 0x8000:
                    continue
                cls, one_way = z['cls'] & 0xf, bool(z['w5'] & 0xc000)
                if cls < 2:
                    st['motorway link ends'] += 1
                    st['motorway link ends that run both ways'] += not one_way
                elif cls == 8:
                    st['class-8 link ends'] += 1
                    st['class-8 link ends that are one-way'] += one_way
    bad = st['motorway link ends that run both ways'], st['class-8 link ends that are one-way']
    return result('class directions', not any(bad), st,
                  ['motorway link ends that run both ways: %d, class-8 link ends that are one-way: %d (want none of either)' % bad])


def check_l2_nflags(L2, fmt=None):
    """L2 nodes carry the hierarchy flags 0x4000/0x2000 (lev_graph.patch_l2_flags). Report
    counts; fail if the tile has L2 nodes at all but neither flag ever appears - a bug
    an earlier card had - or if a QY7 tile has 0x4000, which its factory tiles never do
    on a node with a level above (0 of 49,840 on B48R060R)."""
    st = collections.Counter()
    for pc, a in L2nodes(L2).items():
        for n in a['nodes']:
            st['nodes'] += 1
            st['nflags 0x4000'] += bool(n['nflags'] & 0x4000)
            st['nflags 0x2000'] += bool(n['nflags'] & 0x2000)
            st['nflags other bits'] += bool(n['nflags'] & ~0x6000)
    ok = st['nodes'] == 0 or st['nflags 0x4000'] + st['nflags 0x2000'] > 0
    if fmt is not None and not fmt.level_count:
        ok = ok and not st['nflags 0x4000']
    return result('l2_nflags', ok, st)


RING_CLASSES = {6, 7, 9}  # a ring's class is its level's: 6 on level 4, 7 on level 2 only, 9 on level 1 only
RING_ODD = 0.005          # factory worst: 117 of 85,782 ring links on QY7 B48R060R are class 2 or 12


def check_roundabouts(L1, L2, SH1, fmt=None):
    """Roundabout ring entries carry w4 & 0x7000 == 0x7000 at L1 and L2, and a section-1
    ring string's header word 3 (fa_encode.shape_words: cls, ring-flag, name, ...) is
    0x7004 on QY8 and 0x7000 on QY7. Not a clean 100%% invariant even on factory - Koln and a UK tile disagree
    on it - so this reports counts and passes if the two sides are at least mutually
    consistent where both are present. A ring link is class 6, 7 or 9, never its road's
    class: 0 of 4,485 on QY7 B58R050R and 0 of 148,880 on QY8 B40R060R are class 3, 4, 5 or 8."""
    st = collections.Counter()
    ring_nodes = {1: set(), 2: set()}
    for level, recs in ((1, L1), (2, L2nodes(L2))):
        for pc, a in recs.items():
            for n in a['nodes']:
                ring = any(e['w4'] & 0x7000 == 0x7000 for e in n['entries'] if not e['cls'] & 0x8000)
                for e in n['entries']:
                    if not e['cls'] & 0x8000 and e['w4'] & 0x7000 == 0x7000:
                        st['%d:ring link ends' % level] += 1
                        st['%d:ring link ends of a road class' % level] += e['cls'] & 0xf not in RING_CLASSES
                st['%d:nodes' % level] += 1
                st['%d:ring nodes (w4 mask)' % level] += ring
                if ring:
                    ring_nodes[level].add((pc, n['x'], n['y']))
    for pc, plain in SH1.items():
        try:
            code, g, shapes = fa_encode.parse_record(plain, 1)
        except Exception:
            continue
        w = struct.unpack('>%dH' % (len(plain) // 2), plain)
        for sh in shapes:
            if not sh['ok']:
                continue
            hdr3 = w[sh['at'] + 3] if sh['at'] + 3 < len(w) else None
            # 0x7004 on QY8, 0x7000 on QY7 and in a country without daylight saving
            flagged = hdr3 is not None and hdr3 & ~0x0004 == 0x7000
            st['1:section-1 shapes'] += 1
            st['1:section-1 ring strings (code 7 in word 3)'] += flagged
            if flagged:
                ends = sh['ends']
                both_ring = all((pc, *p) in ring_nodes[1] for pair in ends for p in pair)
                st['1:ring strings with ring-flagged entries at both ends'] += both_ring
    # the w4&0x7000 mask and the header-word-3 flag should agree on every ring string this
    # writer produced; whether the factory's OWN two fields agree is unsettled (Koln and
    # a UK tile disagree), so this only gates on our own internal consistency
    total_rings = st['1:section-1 ring strings (code 7 in word 3)']
    consistent = st['1:ring strings with ring-flagged entries at both ends']
    ok = total_rings == 0 or consistent == total_rings
    odd = sum(st['%d:ring link ends of a road class' % lv] for lv in (1, 2))
    ok = ok and odd <= RING_ODD * sum(st['%d:ring link ends' % lv] for lv in (1, 2))
    return result('roundabouts', ok, st, ['ring link ends of a class other than 6, 7 and 9: %d (want %.1f%% or less)' % (odd, 100 * RING_ODD)])


def check_shape_link_codes(L1, L2, SH1, SH2):
    """A shape's link code, the top nibble of word 3, is the w4 code of each of its links
    in the graph, at levels 1 and 2. Factory: 3,812,205 of 3,812,205 level-1 links and
    187,373 of 187,373 level-2 links on five tiles of both formats, codes 0 to 9. The
    junction field under it, word 3 bits 11-9, is in w4 too: 660,878 of 660,878 level-1 link
    ends and 38,810 of 38,810 at level 2 on QY8 B30R070R."""
    st = collections.Counter()
    bad = []
    l1 = {pc: (w, shapes) for pc, w, shapes in road_shapes(SH1)}
    l2 = {}
    for pc, pl in (SH2 or {}).items():
        try:
            l2[pc] = (struct.unpack('>%dH' % (len(pl) // 2), pl), fa_encode.parse_record(pl, 2)[2])
        except Exception:
            continue
    for level, recs, drawn in ((1, L1, l1), (2, L2nodes(L2), l2)):
        for pc, (w, shapes) in drawn.items():
            if pc not in recs:
                continue
            code = {(e['cls'] & 0xf, e['id'] & 0x1fff): e['w4'] >> 12
                    for n in recs[pc]['nodes'] for e in n['entries'] if not e['cls'] & 0x8000}
            field = {(e['cls'] & 0xf, e['id'] & 0x1fff): e['w4'] >> 9 & 7
                     for n in recs[pc]['nodes'] for e in n['entries'] if not e['cls'] & 0x8000}
            for S in shapes:
                for lid in S['links'] if S['length'] else ():
                    g = code.get((S['cls'], lid & 0x1fff))
                    if g is None:
                        st['%d:shape links of no graph link' % level] += 1
                        continue
                    st['%d:shape links' % level] += 1
                    if g != w[S['at'] + 3] >> 12:
                        st['%d:code differs' % level] += 1
                        bad.append((level, pc, S['cls'], lid & 0x1fff, w[S['at'] + 3] >> 12, g))
                    if field[S['cls'], lid & 0x1fff] != w[S['at'] + 3] >> 9 & 7:
                        st['%d:junction field differs' % level] += 1
                        bad.append((level, pc, S['cls'], lid & 0x1fff, w[S['at'] + 3] >> 9 & 7, field[S['cls'], lid & 0x1fff]))
    return result('shape_link_codes', not bad, st, ['wrong (level, parcel, class, link, shape code, graph code): %r' % bad[:5]])


INSIDE_UNITS = 34     # rd_build marks up to 30 units; the rest is rounding


def check_junction_marks(L1, L2, SH1):
    """The mark on a link inside a junction, shape word 3 bits 11-9 = 1. A level-2 link has the
    field of every level-1 link under it (factory: 35,804 of 35,804 on QY8 B30R070R, 14,956 of
    14,956 on QY7 B58R048R). And the writer sets it only on a short link that joins two
    one-way roads running in opposite directions. The factory marks more kinds and has the
    fields 2 and 3 as well, so on a tile with those the second part only counts."""
    st = collections.Counter()
    bad = []
    for pc2, (a, b) in sorted(L2.items()):
        f2 = {(k, e['other'] & 0x3fff): e['w4'] >> 9 & 7
              for k, n in enumerate(a['nodes']) for e in n['entries'] if not e['cls'] & 0x8000}
        for _, k, f, status, _, _, path, _ in expand_l2_links(L1, {pc2: (a, b)}):
            if status != 'ok' or (k, f) not in f2:
                continue
            under = {e['w4'] >> 9 & 7 for (pa, ka), (pb, kb) in zip(path, path[1:]) if pa == pb
                     for e in L1[pa]['nodes'][ka]['entries'] if not e['cls'] & 0x8000 and e['other'] & 0x3fff == kb}
            st['2:links walked'] += 1
            if under - {f2[k, f]}:
                st['2:field differs from a level-1 link under it'] += 1
                bad.append((pc2, k, f, f2[k, f], sorted(under)))

    def apart(p, q):
        return abs((p - q + 180) % 360 - 180)
    odd = []
    for pc, pl in SH1.items():
        try:
            strings = fa_encode.link_strings(pl)
        except Exception:
            continue
        kx = 1.5 * math.cos(math.radians((pc[0] + 0.5) * 1.25 / 60))

        def head(p, q):
            return math.degrees(math.atan2(q[2] - p[2], (q[1] - p[1]) * kx))
        links, at = [], collections.defaultdict(list)
        for s in strings:
            pts, k0 = s['pts'], 0
            for k in range(1, len(pts)):
                if pts[k][5] is None:
                    continue
                seg = pts[k0:k + 1]
                way = seg[1][4] >> 3                  # 1 runs first to last, 2 last to first
                if way:
                    for end, h in ((0, head(seg[0], seg[1])), (-1, head(seg[-2], seg[-1]))):
                        at[seg[end][1:3]].append((len(links), (h + 180) % 360 if way == 2 else h, (way == 1) == (end == 0)))
                links.append((s['hdr'][1] >> 9 & 7, seg))
                k0 = k
        for n, (field, seg) in enumerate(links):
            if field != 1:
                st['1:links of the other junction fields'] += field > 1
                continue
            st['1:marked links'] += 1

            def through(p):
                return [h for m, h, leaves in at[p] if m != n and not leaves
                        if any(m2 != n and out and apart(h, h2) < 60 for m2, h2, out in at[p])]
            length = sum(math.hypot((q[1] - p[1]) * kx, q[2] - p[2]) for p, q in zip(seg, seg[1:]))
            if length <= INSIDE_UNITS and any(apart(ha, hb) > 120 for ha in through(seg[0][1:3]) for hb in through(seg[-1][1:3])):
                st['1:marked links between opposite one-way roads'] += 1
            else:
                odd.append((pc, seg[0][1:3], seg[-1][1:3], round(length)))
    notes = []
    if bad:
        notes.append('level-2 link over another field (parcel, node, far node, field, level-1 fields): %r' % bad[:5])
    if odd:
        notes.append('marked and not between opposite one-way roads (parcel, from, to, units): %r' % odd[:5])
    ours = not st['1:links of the other junction fields']      # we write 1 only
    return result('junction_marks', not bad and (not ours or 20 * len(odd) <= st['1:marked links']), st, notes)


def check_graph_words(L1, L2, lev4, lev5, fmt=None):
    """A link entry's class word and regulation words have the format's form at every level.
    X08-03: bit 7 set in the class word where the country has daylight saving, 0x10 under
    class 10, exit nibble 0, the arriving end of a one-way link barred from every entry (f0ff). X08-02: bit 7 clear, 0x10 under class 11,
    exit nibble 3, no word on an arriving end and none from a leaving end to itself (stock
    LEV3456R and B58R050R: 402,607 of 402,608 arriving ends, 293,371 of 293,374 words)."""
    fmt = fmt or clarion_format.DEFAULT
    st = collections.Counter()
    bad = []
    levels = ((1, L1), (2, L2nodes(L2)), (4, {pc: a for pc, (a, b) in lev4.items()}), (5, {pc: a for pc, (a, b) in lev5.items()}))
    for level, recs in levels:
        for pc, a in recs.items():
            flags = {clarion_format.road_zone(fmt, c)[2] for c in a.get('countries') or [None]}
            for k, nd in enumerate(a['nodes']):
                for j, e in enumerate(nd['entries']):
                    if e['cls'] & 0x8000:
                        continue
                    st['L%d entries' % level] += 1
                    cls = e['cls'] & 0xf
                    wrong = []
                    if e['cls'] & 0xf0 not in {f | (0x10 if cls < fmt.class_plain else 0) for f in flags}:
                        wrong.append('class word')
                    words = e['extra'][:clarion_rd.reg_count(e['w5'])]
                    if any(w >> 8 & 0xf != fmt.reg_exit for w in words):
                        wrong.append('regulation exit nibble')
                    arriving, leaving = e['w5'] & 0xc000 == 0x8000, e['w5'] & 0xc000 == 0x4000
                    if fmt.oneway_end_words:
                        if arriving and not any(w >> 12 == 15 for w in words):
                            wrong.append('arriving end with no word from every entry')
                    else:
                        if arriving and words:
                            wrong.append('arriving end with a word')
                        if leaving and any(w >> 12 == j for w in words):
                            wrong.append('leaving end with a word from itself')
                    for what in wrong:
                        st['L%d %s' % (level, what)] += 1
                    if wrong and len(bad) < 5:
                        bad.append((level, pc, k, j, wrong))
    return result('graph_words', not any(' entries' not in k and v for k, v in st.items()), st, ['wrong: %r' % bad])


def check_length_time_units(L1, L2):
    """Length/time words use a doubling multiplier (1,2,4,20 m; 1,2,4,40 x0.1s -
    rd_encode.LENGTH_UNITS/TIME_UNITS, travel-time-encoding memory note), and an L2
    word's value should read back close to the summed L1 path under that table.
    (LEV L4/L5 vs straight-line distance, needs each record's own
    parcel geometry and is not ported here - this covers the L2-vs-L1 half only.)"""
    ratios = []
    for pc2, k, f, status, l1len, l2len, path, cls in expand_l2_links(L1, L2):
        if status == 'ok' and l1len >= 20:
            ratios.append(l1len / l2len if l2len else 0)
    st = collections.Counter()
    n = len(ratios)
    med = sorted(ratios)[n // 2] if n else None
    ok = med is None or 0.85 <= med <= 1.2
    st['l2_vs_l1_links_compared'] = n
    if med is not None:
        st['median_ratio_x1000'] = round(med * 1000)
    return result('length_time_units', ok, st)


def check_coarse_graph_present(L2, lev4, lev5):
    """LEV3456R.DAT carries L4 and L5 routing records once the tile's roads span more
    than one L2 parcel (a graph should exist wherever there
    is more than one L2 window of road data to connect)."""
    l2_windows = len(L2nodes(L2))
    st = collections.Counter(l2_windows=l2_windows, l4_records=len(lev4), l5_records=len(lev5))
    needs_graph = l2_windows > 1
    ok = (not needs_graph) or (len(lev4) > 0 and len(lev5) > 0)
    return result('coarse_graph_present', ok, st)


def check_link_pairs(L1, L2, lev4, lev5):
    """No two links join one pair of nodes, at any level. The unit finds the link it came in
    on by the far node and takes the first entry that leads there (Navi.exe 0x339af4), so it
    reads the second link of a pair as the first: its one-way bits, turn bans and cost. The
    stock QY8 card has no pair in the 2,303,228 level-1 and 100,658 level-2 link ends of
    B50R068R, nor in its 1,398,594 level-4 and 194,588 level-5 ones."""
    st = collections.Counter(); notes = []
    levels = ((1, L1), (2, L2nodes(L2)), (4, L2nodes(lev4)), (5, L2nodes(lev5)))
    for level, recs in levels:
        for pc, a in sorted(recs.items()):
            for i, n in enumerate(a['nodes']):
                far = collections.Counter(e['other'] & 0x3fff for e in n['entries'] if not e['cls'] & 0x8000)
                st['L%d link ends' % level] += sum(far.values())
                for j, count in far.items():
                    if count > 1 and i <= j:
                        st['L%d pairs' % level] += 1
                        notes.append('level %d parcel %r: %d links between nodes %d and %d' % (level, pc, count, i, j))
    return result('link_pairs', not notes, st, notes[:20])


def upper_shapes(SH1, code=0x2000, span=4, origin=(0, 0)):
    """{(parcel above, class, link id): [(start, end)]} of the level-1 shapes whose header names
    the link with this level code, in level-1 units counted from parcel (0, 0). span is the
    upper parcel's side in level-1 parcels and origin the level-1 parcel its grid starts at.
    A point on a parcel's far edge is the next parcel's 0."""
    out = collections.defaultdict(list)
    for pc, w, shapes in road_shapes(SH1):
        above = (pc[0] - origin[0]) // span, (pc[1] - origin[1]) // span
        for S in shapes:
            q = S['at'] + 6 + (w[S['at'] + 3] & 3)
            ids = [u & 0x1fff for u in w[q:q + (w[S['at']] >> 13)] if u & 0xe000 == code]
            if ids and S['ends']:
                out[above + (S['cls'], ids[0])].append((l1_units(pc, *S['ends'][0][0]), l1_units(pc, *S['ends'][-1][1])))
    return out


def road_shapes(SH1):
    """(parcel, record words, shapes) of each level-1 road-shape record. One whose layer table
    gives a shape of no length is of another form and is left out: 31 of 14,367 on factory
    B50R068R, none of ours."""
    for pc, pl in SH1.items():
        try:
            shapes = fa_encode.parse_record(pl, 1)[2]
        except Exception:
            continue
        if all(S['length'] for S in shapes):
            yield pc, struct.unpack('>%dH' % (len(pl) // 2), pl), shapes


def l1_units(pc, x, y):
    return pc[1] * 2048 + x + (x == 2047), pc[0] * 2048 + y + (y == 2047)


def blocks_of(b):
    return {x['upper'] & 0x3fff: x for x in b['nodes']} if b else {}


def l1_node(L1, pc2, block):
    """Where the level-1 node under a level-2 node sits (l1_units), or None when its record
    is not loaded."""
    pc1 = l1_parcel(pc2, block['parcel']) if block else None
    if pc1 not in L1 or block['child'] >= len(L1[pc1]['nodes']):
        return None
    m = L1[pc1]['nodes'][block['child']]
    return l1_units(pc1, m['x'], m['y'])


def child_parcel(level, par, word, origin):
    """The parcel a level-4 or level-5 part-B block names, one level down."""
    if level == 4:
        return par[0] * 16 + origin[0] * 8 + (word >> 12), par[1] * 16 + origin[1] * 8 + (word >> 4 & 0xf)
    return par[0] * 4 + (word >> 14), par[1] * 4 + (word >> 6 & 3)


def walk_shapes(shapes, first, loaded=None):
    """Follow the shapes naming one upper link from the level-1 node under its first node,
    the way the unit does: the shape that starts where the last one ended (Navi.exe 0x34d2b8).
    With the loaded level-1 parcels given, a walk that ends at one not loaded, with no shape
    left that is near, says so."""
    left = list(shapes)
    pos = first
    if not any(s == pos for s, e in left):
        return 'backwards' if any(e == pos for s, e in left) else 'no shape at the first node'
    while True:
        nxt = next((g for g in left if g[0] == pos), None)
        if nxt is None:
            break
        left.remove(nxt)
        pos = nxt[1]
    if not left:
        return 'walked'
    off = loaded is not None and any(((pos[1] - dy) // 2048, (pos[0] - dx) // 2048) not in loaded for dx in (0, 1) for dy in (0, 1))
    if off and not any(max(abs(p[0] - pos[0]), abs(p[1] - pos[1])) <= GAP for g in left for p in g):
        return 'walk leaves the loaded tiles'
    return 'backwards' if any(e == pos for s, e in left) else 'walk stops short'


def first_ends(a):
    """[(class, link id, node index)] of the first node of each link of one graph record."""
    return [(e['cls'] & 0xf, e['id'] & 0x1fff, k) for k, nd in enumerate(a['nodes']) for e in nd['entries']
            if not e['cls'] & 0x8000 and not e['id'] & 0x2000]


def upper_link_walks(L1, L2, SH1, loaded=None):
    """(level-2 parcel, class, link id, how the walk ends) of each level-2 link over loaded
    level-1 records: walk_shapes over the level-1 shapes naming it, or 'not named'."""
    named = upper_shapes(SH1)
    for pc2, (a, b) in L2.items():
        blocks = blocks_of(b)
        for cls, lid, k in first_ends(a):
            node = l1_node(L1, pc2, blocks.get(k))
            if node:
                key = pc2 + (cls, lid)
                yield pc2, cls, lid, walk_shapes(named[key], node, loaded) if key in named else 'not named'


def check_time_zones(SH1, country=None, fmt=None):
    """A level-1 road record of the built country carries its time zone, in word 19 and in word
    5 of each shape. Stock QY8 card: one zone per country, 1,153,141 records of 41 countries.
    Without a profile there is no country to hold the records to."""
    fmt = fmt or clarion_format.DEFAULT
    st = collections.Counter()
    bad = []
    want19 = clarion_format.record_zone(fmt, [country])
    want5 = clarion_format.road_zone(fmt, country)[1]
    for pc, plain in SH1.items() if country else ():
        w = struct.unpack('>%dH' % (len(plain) // 2), plain)
        if len(w) < 22 or w[2] != 0x00fa or w[20] != country or w[21]:
            continue
        st['records'] += 1
        words = [w[sh['at'] + 5] for sh in fa_encode.parse_record(plain, 1)[2] if sh['ok']]
        wrong = sum(x != want5 for x in words)
        st['shapes'] += len(words)
        if w[19] != want19 or wrong:
            bad.append('%s: word 19 %04x, want %04x; %d of %d shapes in another zone' % (pc, w[19], want19, wrong, len(words)))
    return result('time_zones', not bad, st, bad[:10])


def check_upper_link_shapes(L1, L2, SH1):
    """The level-1 shapes naming a level-2 link run the way the link runs: the unit takes
    the shape that starts where the last one ended (Navi.exe 0x34d2b8), so one drawn
    backwards ends its walk. Factory B50R068R: none backwards on 46,835 links."""
    st = collections.Counter()
    for pc2, cls, lid, status in upper_link_walks(L1, L2, SH1):
        if status != 'not named':
            st['links named'] += 1
            st[status] += 1
    return result('upper_link_shapes', st['backwards'] == 0, st,
                  ['level-2 links with a level-1 shape drawn backwards: %d (want 0)' % st['backwards']])


def shape_headers(SH1):
    """(level-1 parcel, class, point-count word, upper-link words) of every level-1 road shape."""
    for pc, w, shapes in road_shapes(SH1):
        for S in shapes:
            q = S['at'] + 6 + (w[S['at'] + 3] & 3)
            yield pc, S['cls'], w[S['at'] + 1], w[q:q + (w[S['at']] >> 13)]


def check_l2_nodes_on_l1(L1, L2, tol=8):
    """Every level-2 node sits on the level-1 node its block names, and that node carries
    0x2000: a level-2 link is whole level-1 links. Factory B50R068R: 41,875 of 41,875 within
    8 level-1 units, all flagged."""
    st = collections.Counter()
    for pc2, (a, b) in L2.items():
        blocks = {x['upper'] & 0x3fff: x for x in b['nodes']}
        for k, n in enumerate(a['nodes']):
            x = blocks.get(k)
            if x is None:
                continue
            pc1 = l1_parcel(pc2, x['parcel'])
            if pc1 not in L1 or x['child'] >= len(L1[pc1]['nodes']):
                continue
            m = L1[pc1]['nodes'][x['child']]
            st['nodes'] += 1
            off = max(abs(m['x'] - 4 * n['x'] + 2048 * (pc1[1] - 4 * pc2[1])),
                      abs(m['y'] - 4 * n['y'] + 2048 * (pc1[0] - 4 * pc2[0])))
            if off > tol:
                st['inside a level-1 link'] += 1
            elif not m['nflags'] & 0x2000:
                st['level-1 node not flagged'] += 1
    bad = st['inside a level-1 link'] + st['level-1 node not flagged']
    return result('l2_nodes_on_l1', bad <= 0.0005 * st['nodes'], st,
                  ['level-2 nodes off their level-1 node or on an unflagged one: %d (factory 0, pass at 0.05%%)' % bad])


def check_traffic_shapes(SH1, none=0.01, some=0.4, streets=0.02):
    """Bit 14 of a shape's point-count word marks a road of the country's traffic (TMC)
    location table; the traffic module lists only such shapes (Navi.exe 0x4de924). Factory
    class 0-6 shapes: 50% to 100% set in thirteen countries with a table, 0.2% to 0.6% in
    Belarus, Albania and North Macedonia, which have none; class 8 and up 0.02% to 1.2%.
    A card is one or the other."""
    st = collections.Counter()
    for pc, cls, w1, words in shape_headers(SH1):
        grp = 'main' if cls <= 6 else 'street' if cls >= 8 and cls != 10 else None
        if grp:
            st[grp] += 1
            st[grp + ' set'] += bool(w1 & fa_encode.TRAFFIC)
    ok = (st['main set'] <= none * st['main'] or st['main set'] >= some * st['main']) and st['street set'] <= streets * st['street']
    return result('traffic_shapes', ok, st, ['set on %d of %d class 0-6 shapes (want under %d%% or over %d%%), %d of %d class 8+ (want %d%% or less)'
                                             % (st['main set'], st['main'], 100 * none, 100 * some, st['street set'], st['street'], 100 * streets)])


def check_hierarchy_codes(L1, SH1, fmt=None):
    """Bits 1-2 of a level-1 link's w4 count the levels above that have the link: the number
    of upper-link words in its shape header. Factory B50R068R: 2,192,458 of 2,192,458 entries.
    On QY7 the code is 1 for any number of words: 4,750,926 of 4,750,926 on factory B58R050R,
    72,090 of them with two or three words."""
    count = fmt is None or fmt.level_count
    words = {}
    for pc, w, shapes in road_shapes(SH1):
        for S in shapes:
            for lid in S['links']:
                words[pc, S['cls'], lid & 0x1fff] = w[S['at']] >> 13
    st = collections.Counter()
    for pc, a in L1.items():
        for nd in a['nodes']:
            for e in nd['entries']:
                n = words.get((pc, e['cls'] & 0xf, e['id'] & 0x1fff))
                if e['cls'] & 0x8000 or n is None:
                    continue
                st['entries'] += 1
                st['code is not the word count'] += (e['w4'] >> 1 & 3) != (n if count else min(n, 1))
    return result('hierarchy_codes', not st['code is not the word count'], st,
                  ['link entries whose w4 code is not %s: %d (factory 0 of 7,573,540 on four tiles, pass at none)'
                   % ('their shape\'s word count' if count else '1 under a shape with words, else 0', st['code is not the word count'])])


COARSE_SPAN = {4: 64, 5: 256}      # a coarse parcel's side in level-1 parcels


def coarse_link_walks(L1, L2, SH1, lev4, lev5, origin, loaded=None):
    """(level, parcel, class, link id, how the walk ends) of each level-4 and level-5 link
    over loaded tiles: walk_shapes over the level-1 shapes naming it, or 'not named'."""
    def under(level, par, k):
        """The level-1 node under node k of a level-4 or level-5 record."""
        rec = (lev4 if level == 4 else lev5).get(par)
        block = blocks_of(rec[1]).get(k) if rec else None
        if block is None:
            return None
        child = child_parcel(level, par, block['parcel'], origin)
        if level == 5:
            return under(4, child, block['child'])
        return l1_node(L1, child, blocks_of(L2[child][1]).get(block['child'])) if child in L2 else None

    for lv, recs in ((4, lev4), (5, lev5)):
        named = upper_shapes(SH1, fa_encode.UPPER_LEVEL[lv], COARSE_SPAN[lv], (origin[0] * 32, origin[1] * 32))
        for par, (a, b) in recs.items():
            for cls, lid, k in first_ends(a):
                node = under(lv, par, k)
                if node is not None:
                    key = par + (cls, lid)
                    yield lv, par, cls, lid, walk_shapes(named[key], node, loaded) if key in named else 'not named'


def check_coarse_link_words(L1, L2, SH1, lev4, lev5, origin):
    """A level-1 shape names its level-5, level-4 and level-2 links, highest first, each
    level-4 link is named from below, and the shapes naming a coarse link run its way."""
    st = collections.Counter()
    if not lev4 or origin is None:
        return result('coarse_link_words', True, st, ['no coarse graph loaded, nothing to check'])
    order = {0x8000: 0, 0x6000: 1, 0x2000: 2}
    for pc, cls, w1, words in shape_headers(SH1):
        if not words:
            continue
        codes = [u & 0xe000 for u in words]
        st['shapes with words'] += 1
        if codes != sorted(codes, key=lambda c: order.get(c, 3)) or codes[-1] != 0x2000 or (0x8000 in codes and 0x6000 not in codes):
            st['words out of order'] += 1

    for lv, recs in ((4, lev4), (5, lev5)):
        named = upper_shapes(SH1, fa_encode.UPPER_LEVEL[lv], COARSE_SPAN[lv], (origin[0] * 32, origin[1] * 32))
        links = {par + key for par, (a, b) in recs.items() for key in {(cls, lid) for cls, lid, k in first_ends(a)}}
        st['L%d names of no link' % lv] = sum(key[:2] in recs and key not in links for key in named)
    for lv, par, cls, lid, status in coarse_link_walks(L1, L2, SH1, lev4, lev5, origin):
        st['L%d links' % lv] += 1
        st['L%d %s' % (lv, status)] += 1
    n = st['L4 links'] + st['L5 links']
    # factory, QY7 B60R050R and QY8 B50R068R: no words out of order on 136,011 shapes, no name
    # of no link, none backwards; 852 of 9,067 level-4 links unnamed on the QY8 tile, 0 on the other
    ok = (not st['words out of order']
          and not st['L4 names of no link'] + st['L5 names of no link']
          and not st['L4 backwards'] + st['L5 backwards']
          and st['L4 not named'] <= 852 / 9067 * st['L4 links'])
    return result('coarse_link_words', ok, st,
                  ['level-4 links no level-1 shape names: %d of %d (want the factory share of 9.4%% or less); coarse links with a shape drawn backwards: %d (want none)'
                   % (st['L4 not named'], st['L4 links'], st['L4 backwards'] + st['L5 backwards'])])


LINK_POINTS = 32          # the most one coarse link has on the factory card
# the stock cards' own shares, levels 4 and 5 together: QY8 (796,572 links) and QY7 (547,701)
LOOSE = 335 / 796572      # links without a shape, shapes without a link; QY7 224
APART = 416 / 547701      # shape links not between their link's nodes; QY8 329
NO_LEVEL5_WORD = 8 / 138453   # level-4 shapes without or with a wrong level-5 word; QY8 1 of 198,137
WRONG_WAY = {False: 11 / 547701, True: 12283 / 796572}   # one-way bits not the link's, QY7 and QY8


def check_coarse_shapes(lev4, lev5, coarse, fmt=None):
    """The level-4 and level-5 road shapes are the graph's links, drawn: every graph link has
    a shape link of its class and id running between its two nodes and every shape link a
    graph link, so no road the graph carries has a gap. A level-4 shape names its level-5
    link when the graph says level 5 has it, a layer keeps each class together, the points
    of a link carry its one-way bits and number 32 at most, and the numbered classes carry
    their route numbers."""
    st = collections.Counter()
    if not coarse or not lev4:
        return result('coarse_shapes', True, st, ['no coarse road shapes loaded, nothing to check'])
    keys5 = {par + (e['cls'] & 0xf, e['id'] & 0x1fff) for par, (a, b) in lev5.items()
             for nd in a['nodes'] for e in nd['entries'] if not e['cls'] & 0x8000}
    for lv, recs in ((4, lev4), (5, lev5)):
        for par, (a, b) in recs.items():
            ends = collections.defaultdict(dict)
            for nd in a['nodes']:
                for e in nd['entries']:
                    if not e['cls'] & 0x8000:
                        ends[e['cls'] & 0xf, e['id'] & 0x1fff]['E' if e['id'] & 0x2000 else 'S'] = ((nd['x'], nd['y']), e['w4'] >> 1 & 3, e['w5'] & 0xc000)
            seen, layers = set(), collections.defaultdict(list)
            for layer, cls, links, above, named in coarse.get(lv, {}).get(par, ()):
                layers[layer].append(cls)
                for lid, first, last, way, npts in links:
                    st['L%d shape links' % lv] += 1
                    st['links of more than %d points' % LINK_POINTS] += npts > LINK_POINTS
                    if cls in (3, 4, 5):
                        st['L%d numbered-class links' % lv] += 1
                        st['L%d with a route number' % lv] += named
                    g = ends.get((cls, lid))
                    if g is None or (cls, lid) in seen:
                        st['L%d shape links of no graph link' % lv] += 1
                        continue
                    seen.add((cls, lid))
                    if g.get('S', (None,))[0] != first or g.get('E', (None,))[0] != last:
                        st['L%d not node to node' % lv] += 1
                    if 'S' in g and way != {g['S'][2]}:
                        st['L%d one-way bits not the link\'s' % lv] += 1
                    if lv == 4:
                        has5 = (g['S'] if 'S' in g else g['E'])[1] > 0
                        st['L4 links level 5 has'] += has5
                        if has5 and above is None:
                            st['L4 shapes not naming their level-5 link'] += 1
                        elif above is not None and (par[0] // 4, par[1] // 4, cls, above) not in keys5:
                            st['L4 shapes naming no level-5 link'] += 1
            st['L%d graph links' % lv] += len(ends)
            st['L%d graph links without a shape' % lv] += len(set(ends) - seen)
            for classes in layers.values():
                st['classes in a layer'] += len(set(classes))
                st['class runs'] += 1 + sum(p != q for p, q in zip(classes, classes[1:]))
    n = st['L4 graph links'] + st['L5 graph links']
    loose = sum(st['L%d %s' % (lv, k)] for lv in (4, 5) for k in ('shape links of no graph link', 'graph links without a shape'))
    apart = st['L4 not node to node'] + st['L5 not node to node']
    words = st['L4 shapes not naming their level-5 link'] + st['L4 shapes naming no level-5 link']
    numbered = st['L4 with a route number'] >= 0.4 * st['L4 numbered-class links']
    ways = st['L4 one-way bits not the link\'s'] + st['L5 one-way bits not the link\'s']
    wrong_way = WRONG_WAY[fmt is None or fmt.level_count]
    ok = (loose <= LOOSE * n and apart <= APART * n and words <= NO_LEVEL5_WORD * st['L4 links level 5 has']
          and st['class runs'] <= 2 * st['classes in a layer'] and numbered and ways <= wrong_way * n
          and not st['links of more than %d points' % LINK_POINTS])
    return result('coarse_shapes', ok, st,
                  ['links without a shape or shapes without a link: %d of %d (want %.3f%% or less); not node to node: %d (%.3f%%)' % (loose, n, 100 * LOOSE, apart, 100 * APART),
                   'level-4 shapes without or with a wrong level-5 word: %d of %d (want %.3f%% or less)' % (words, st['L4 links level 5 has'], 100 * NO_LEVEL5_WORD),
                   'class runs %d for %d classes in their layers (want at most two a class)' % (st['class runs'], st['classes in a layer']),
                   'links drawn with more than %d points: %d (want none)' % (LINK_POINTS, st['links of more than %d points' % LINK_POINTS]),
                   'shape links whose one-way bits are not the graph link\'s: %d (want %.3f%% or less)' % (ways, 100 * wrong_way),
                   'level-4 links of classes 3 to 5 with a route number: %d of %d (want 40%% or more)' % (st['L4 with a route number'], st['L4 numbered-class links'])])


def check_coarse_ring_codes(lev4, lev5, coarse):
    """A level-4 or level-5 shape link has code 7 in word 3 where its graph link has 7 in w4,
    and nowhere else. Factory QY8: 699,013 of 699,013 links at level 4, 97,294 of 97,294 at
    level 5. QY7: 498,917 of 498,919 and 48,472 of 48,472."""
    st = collections.Counter()
    bad = []
    for lv, recs in ((4, lev4), (5, lev5)):
        for par, (a, b) in recs.items():
            shape = (coarse or {}).get('codes', {}).get(lv, {}).get(par, {})
            for nd in a['nodes']:
                for e in nd['entries']:
                    key = e['cls'] & 0xf, e['id'] & 0x1fff
                    if e['cls'] & 0x8000 or e['id'] & 0x2000 or key not in shape:
                        continue
                    ring = e['w4'] >> 12 == 7
                    st['L%d links with a shape' % lv] += 1
                    st['L%d ring links' % lv] += ring
                    if ring != (shape[key] == 7):
                        st['L%d ring code in one of the two only' % lv] += 1
                        bad.append((lv, par) + key)
    return result('coarse_ring_codes', not bad, st, ['wrong: %r' % bad[:5]])


NEAR_M = 60               # a level-3 shape this near a level-4 link's middle point is the same road


def check_level3_direction(coarse):
    """A level-3 shape is one-way where the level-4 link at the same place is, and two-way
    where that is. Places with no level-3 shape within NEAR_M, or with both kinds, are left
    out. Factory, whole card: QY8 30,685 of 31,114 one-way and 36,933 of 37,037 two-way; QY7
    27,538 of 27,583 and 30,569 of 30,589. The limits are the QY8 shares, the lower."""
    import math
    st = collections.Counter()
    places = (coarse or {}).get('places', {})
    cell = 0.004
    segs = collections.defaultdict(list)
    for geo, way in places.get(3, ()):
        for i, (a, b) in enumerate(zip(geo, geo[1:])):
            for cx in range(int(min(a[0], b[0]) // cell), int(max(a[0], b[0]) // cell) + 1):
                for cy in range(int(min(a[1], b[1]) // cell), int(max(a[1], b[1]) // cell) + 1):
                    segs[cx, cy].append((a, b, way[i + 1] != 0))
    for p, bits in places.get(4, ()):
        k = 111320 * math.cos(math.radians(p[1]))
        kinds = set()
        cx, cy = int(p[0] // cell), int(p[1] // cell)
        for a, b, oneway in (s for i in (-1, 0, 1) for j in (-1, 0, 1) for s in segs.get((cx + i, cy + j), ())):
            ax, ay, bx, by = (a[0] - p[0]) * k, (a[1] - p[1]) * 111320, (b[0] - p[0]) * k, (b[1] - p[1]) * 111320
            dx, dy = bx - ax, by - ay
            t = max(0, min(1, -(ax * dx + ay * dy) / (dx * dx + dy * dy))) if dx or dy else 0
            if math.hypot(ax + t * dx, ay + t * dy) <= NEAR_M:
                kinds.add(oneway)
        if len(kinds) == 1:
            st['%s at level 4' % ('one-way' if bits else 'two-way')] += 1
            st['%s at both' % ('one-way' if bits else 'two-way')] += (bits != 0) == kinds.pop()
    ok = (st['one-way at both'] * 31114 >= st['one-way at level 4'] * 30685 and
          st['two-way at both'] * 37037 >= st['two-way at level 4'] * 36933)
    return result('level3_direction', ok, st, ['pass at the factory share: 30,685 of 31,114 one-way and 36,933 of 37,037 two-way'])


GAP = 8                   # level units between two pieces of a road before it counts as a break; at level 1 any gap does
# The limits are none, or the factory's own share on B50R068R where it has some.
NAMED_BREAKS = {1: 0, 2: 3 / 7044, 4: 0, 5: 0}          # roads broken where level 1 names the level's links, or OSM has the way
CLASS_BREAKS = {2: 0, 4: 0, 5: 0}                       # factory 6 of 7,046, 2 of 254, 1 of 91: it picks links one by one, we take whole classes
OPEN_ENDS = {1: 3 / 162392, 2: 0, 4: 4 / 11124, 5: 0}   # shape ends on a parcel line with nothing across
UPPER_CODE = {code: level for level, code in fa_encode.UPPER_LEVEL.items()}

Road = collections.namedtuple('Road', 'label cls points parcel above')    # above: the levels a level-1 shape names a link of


def shape_labels(plain, codec):
    """{word offset: label text} of the names section of a background record."""
    w = struct.unpack_from('>22H', plain)
    sec = plain[4 * w[11]:4 * (w[11] + w[12])] if w[11] != 0xffff else b''
    out, p = {}, 24
    for _ in range(struct.unpack_from('>H', sec, 2)[0] if len(sec) >= 24 else 0):
        if p + 10 > len(sec):
            break
        q = p + 8 + (2 if struct.unpack_from('>H', sec, p + 2)[0] & 0x4000 else 0)
        n = struct.unpack_from('>H', sec, q)[0]
        out[p // 2] = sec[q + 2:q + 2 + n].rstrip(b'\0').decode(codec, 'replace')
        p = q + 2 + n + (n & 1)
    return out


def far_edge(v):
    """2047 is the far parcel line, the next parcel's 0."""
    return v + (v == 2047)


class RoadLevel(TypedDict):
    scale: tuple[float, float] | None
    roads: list[Road]
    parcels: set[tuple[int, int]]
    base: tuple[int, int]
    long: int


def load_drawn_roads(tile_paths, lev_path, osm=None):
    """{level: dict(scale, roads, parcels, base, long)} of the road shapes drawn at levels 1, 2, 4 and 5.

    Points are in the level's units from longitude -924 and the equator; scale is the degrees
    a unit spans, base the parcel the coarse graph's (0, 0) is. A coarse shape is cut into its
    links. A link of more than LINK_POINTS points is counted in long, not drawn, since the unit
    left all four such links on our Iceland card undrawn. osm is a roads.json to hold level 1
    against."""
    out: dict[int | str, Any] = {'osm': load_osm_roads(osm, tiles_format(tile_paths))} if osm else {}
    for level in (1, 2):
        per_lon, per_lat = clarion_bg.PARCELS_PER_DEG[level]
        D = out[level] = RoadLevel(scale=(1 / (2048 * per_lon), 1 / (2048 * per_lat)), roads=[], parcels=set(), base=(0, 0), long=0)
        for path in tile_paths:
            with TileScan(path) as t:
                cols = collections.defaultdict(dict)
                for r in t.records(section=1, level=level):
                    if not r.sub:
                        cols[r.dir_off, r.slot, r.col][r.k % r.per_col == 0] = r
                for c in cols.values():
                    try:
                        pl = c[True].plain()
                        if len(pl) < 44 or struct.unpack_from('>H', pl, 4)[0] != 0x00fa:
                            continue
                        code, _, shapes = fa_encode.parse_record(pl, level)
                        names = shape_labels(c[False].plain(), t.fmt.codec) if False in c else {}
                    except Exception:
                        continue
                    if not all(S['length'] for S in shapes):
                        continue
                    w = struct.unpack('>%dH' % (len(pl) // 2), pl)
                    row, col = clarion_bg.parcel_rowcol(level, *code)
                    D['parcels'].add((row, col))
                    for S in shapes:
                        pts = [(col * 2048 + far_edge(w[i] & 0x7ff), row * 2048 + far_edge(w[i + 1] & 0x7ff)) for i in S['points']]
                        q = S['at'] + 6 + (w[S['at'] + 3] & 3)
                        above = {UPPER_CODE.get(u & 0xe000) for u in w[q:q + (w[S['at']] >> 13)]}
                        D['roads'].append(Road(names.get(S['name'], ''), S['cls'], pts, (row, col), above))
    if lev_path is None:
        return out
    data = lev_path if isinstance(lev_path, (bytes, bytearray)) else open(lev_path, 'rb').read()
    lev = lev_file.read(data, decode=True)
    for layer in lev_file.section(lev, 0)['levels']:
        if layer['level'] not in (4, 5):
            continue
        D = out[layer['level']] = RoadLevel(scale=None, roads=[], parcels=set(), base=(0, 0), long=0)
        for d in layer['dirs']:
            per = d['pairs'] // d['cols']
            lon0, lat0, pw, ph = clarion_bg.parcel_geo(layer['level'], d['y'], (d['x'] + 1024) & 0xffff, 0, 0)
            D['scale'], D['base'] = (pw / 2048, ph / 2048), (round(lat0 / ph), round((lon0 + 924) / pw))
            for row, rr in enumerate(d['rows']):
                if not rr:
                    continue
                for col in range(d['cols']):
                    r, bg = rr[col * per], rr[col * per + per - 1]
                    if r is None or 'plain' not in r or len(r['plain']) < 44:
                        continue
                    w = struct.unpack('>%dH' % (len(r['plain']) // 2), r['plain'])
                    if w[2] != 0x00fa or w[7] in (0, 0xffff):
                        continue
                    try:
                        shapes = list(coarse_walk(w[2 * w[7]:2 * (w[7] + w[8])]))
                        names = shape_labels(bg['plain'], lev['fmt'].codec) if bg and 'plain' in bg else {}
                    except Exception:
                        continue
                    pc = (row + D['base'][0], col + D['base'][1])
                    D['parcels'].add(pc)
                    for _, cls, name, above, ids, pts, way, _ in shapes:
                        pts = [(pc[1] * 2048 + far_edge(x), pc[0] * 2048 + far_edge(y)) for x, y in pts]
                        cuts = [at for lid, at in ids] or [0]
                        for a, b in zip(cuts, cuts[1:] + [len(pts) - 1]):
                            if b - a + 1 > LINK_POINTS:
                                D['long'] += 1
                            else:
                                D['roads'].append(Road(names.get(name, ''), cls, pts[a:b + 1], pc, ()))
    return out


def load_osm_roads(path, fmt=None):
    """The ways of a roads.json as a level for road_breaks, in level-1 units, labelled as
    rd_build labels them."""
    per_lon, per_lat = clarion_bg.PARCELS_PER_DEG[1]
    text = (lambda t: fmt.text(t).decode(fmt.codec, 'replace')) if fmt else str
    with open(path) as f:
        ways = json.load(f)
    number = shape_index.label_number
    roads = [Road(text('2=%s' % number(w['ref']) if number(w.get('ref')) else '1=' + (w.get('name') or '')), None,
                  [(round((lon + 924) * per_lon * 2048), round(lat * per_lat * 2048)) for lon, lat in w['nodes']], None, ()) for w in ways]
    # two ways meet where they share a node, not where two nodes round to one unit
    exact = [[round(lon * 1e7) << 32 | round(lat * 1e7) & 0xffffffff for lon, lat in w['nodes']] for w in ways]
    return dict(scale=(1 / (2048 * per_lon), 1 / (2048 * per_lat)), roads=roads, parcels=set(), base=(0, 0), long=0, exact=exact)


def road_key(label):
    """What names a road across shapes and levels: its route number, or else its name (a
    map_letters slot read back as its letter, as the OSM names are spelt)."""
    parts = dict(p.split('=', 1) for p in clarion_format.unslot(label).split(';') if '=' in p)
    return '2=' + parts['2'] if parts.get('2') else '1=' + parts['1'].upper() if parts.get('1') else None


class Joined:
    """Sets of things joined pair by pair."""

    def __init__(self):
        self.up = {}

    def find(self, a):
        up = self.up
        while up.setdefault(a, a) != a:
            up[a] = a = up[up[a]]
        return a

    def join(self, a, b):
        self.up[self.find(a)] = self.find(b)


def road_pieces(roads, exact=None):
    """{road key: [points of one piece]}: shapes of a road that share a point are one piece.
    exact gives, per road, what tells its points apart when two that are not one share a place."""
    sets, place = Joined(), {}
    for n, r in enumerate(roads):
        k = road_key(r.label)
        if k:
            ids = exact[n] if exact else r.points
            for a, pt in zip(ids, r.points):
                sets.join((k, ids[0]), (k, a))
                place[k, a] = pt
    out = collections.defaultdict(lambda: collections.defaultdict(list))
    for k, a in list(sets.up):
        out[k][sets.find((k, a))].append(place[k, a])
    return {k: list(v.values()) for k, v in out.items()}


def road_breaks(D, ref, tol=2):
    """(roads both have, [(gap in units, road key, point, point)]) of roads drawn in pieces the reference joins.

    The reference joins its own pieces only where they share a point. One of our points within
    tol of two of them goes to the nearest, so a gap the reference has is not ours: the Finland
    card had 32 places where two OSM ways of one name end a unit or two apart.

    Where the reference tells its points apart (OSM nodes), two of its ways that end in one unit
    without sharing a node are two pieces, and a piece of ours is held against the one most of
    its points lie on: the first whole-Poland card had 7 such places listed as breaks, each a
    road OSM has in two ways a metre apart, joined by a link of another name or by none."""
    exact = ref.get('exact')
    mine, below = road_pieces(D['roads']), road_pieces(ref['roads'], exact)
    fx, fy = D['scale'][0] / ref['scale'][0], D['scale'][1] / ref['scale'][1]
    breaks = []
    for k, ps in mine.items():
        if len(ps) < 2 or k not in below:
            continue
        at = collections.defaultdict(set)
        for n, pts in enumerate(below[k]):
            for x, y in pts:
                at[int(x / fx), int(y / fy)].add(n)
        sets = Joined()
        for n, pts in enumerate(ps):
            votes = collections.Counter()
            for x, y in pts:
                near = {}
                for dx in range(-tol, tol + 1):
                    for dy in range(-tol, tol + 1):
                        for m in at.get((x + dx, y + dy), ()):
                            near[m] = min(near.get(m, tol + 1), max(abs(dx), abs(dy)))
                for m, d in near.items():
                    if d == min(near.values()): votes[m] += 1
            for m, v in votes.items():
                if not exact or v == max(votes.values()): sets.join(('piece', n), ('below', m))
        groups = collections.defaultdict(list)
        for n in range(len(ps)):
            if ('piece', n) in sets.up:
                groups[sets.find(('piece', n))].append(n)
        for g in groups.values():
            g.sort(key=lambda n: -len(ps[n]))
            for n in g[1:]:
                rest = [q for o in g if o != n for q in ps[o]]
                breaks.append(min((max(abs(p[0] - q[0]), abs(p[1] - q[1])), k, p, q) for p in ps[n] for q in rest))
    return len(set(mine) & set(below)), sorted(breaks, reverse=True)


def open_ends(D, dead_ends=(), tol=2):
    """(shape ends on a parcel line, [(label, point)] of those with nothing across).

    An end another shape shares, one whose far parcel is not loaded and one on a graph node
    with no link across are left out: a junction or a dead end the grid rounded onto the line."""
    near, ends = collections.defaultdict(set), collections.Counter()
    for r in D['roads']:
        ends.update({r.points[0], r.points[-1]})
        for a in r.points:
            if min(a[0] % 2048, -a[0] % 2048, a[1] % 2048, -a[1] % 2048) <= tol:
                near[a].add(r.parcel)
    n, bad = 0, []
    for label, cls, pts, pc, above in D['roads']:
        for a in {pts[0], pts[-1]}:
            if a[0] % 2048 and a[1] % 2048:
                continue
            n += 1
            across = {((a[1] - dy) // 2048, (a[0] - dx) // 2048) for dx in (0, 1) for dy in (0, 1)} - {pc}
            met = any(near.get((a[0] + dx, a[1] + dy), set()) - {pc} for dx in range(-tol, tol + 1) for dy in range(-tol, tol + 1))
            if not met and across & D['parcels'] and ends[a] == 1 and a not in dead_ends:
                bad.append((label, a))
    return n, bad


def graph_dead_ends(recs, base=(0, 0)):
    """Where a graph node has no link to the next parcel, in the units of load_drawn_roads."""
    return {((pc[1] + base[1]) * 2048 + far_edge(nd['x']), (pc[0] + base[0]) * 2048 + far_edge(nd['y']))
            for pc, a in recs.items() for nd in a['nodes'] if not any(e['cls'] & 0x8000 for e in nd['entries'])}


def check_road_continuity(drawn, L1, L2, lev4, lev5):
    """A road is drawn whole at every level.

    A shape end on a parcel line needs a shape across it. At levels 2, 4 and 5 a road may fall
    into pieces only where level 1 has it in pieces, read both from the level-1 shapes that
    name a link of the level and from those in a class the road itself has there (a way put on
    the level to join it brings its class for that road alone). Level 1 is held against
    the OSM ways the same way when they are given. At level 1 any gap is a break: each one on
    our Iceland card was a road cut in the graph beside a parcel corner. Above it a gap of GAP
    units passes, as 1,711 of the 1,725 gaps on factory B50R068R are that narrow (a slip road
    or a crossing left out). By name the factory has no wider break in 223 roads at level 4 or
    49 at level 5; its other shares are in the limits above."""
    st, notes, ok = collections.Counter(), [], True
    if not drawn or not drawn[1]['roads']:
        return result('road_continuity', True, st, ['no road shapes loaded, nothing to check'])
    graphs = {1: L1, 2: {pc: a for pc, (a, b) in L2.items()}, 4: {pc: a for pc, (a, b) in lev4.items()},
              5: {pc: a for pc, (a, b) in lev5.items()}}

    def where(level, p):
        sx, sy = drawn[level]['scale']
        return '%.4f,%.4f' % (p[1] * sy, p[0] * sx - 924)

    keys = {}

    def key_of(label):
        if label not in keys:
            keys[label] = road_key(label)
        return keys[label]

    for level in (1, 2, 4, 5):
        D = drawn.get(level)
        if not D or not D['roads']:
            continue
        ends, bad = open_ends(D, graph_dead_ends(graphs[level], D['base']))
        st['L%d ends on a parcel line' % level], st['L%d with nothing across' % level] = ends, len(bad)
        st['L%d links too long to draw' % level] = D['long']
        notes += ['level %d: %s ends on a parcel line at %s with no shape across' % (level, label or 'an unnamed road', where(level, a))
                  for label, a in bad[:20]]
        ok = ok and len(bad) <= OPEN_ENDS[level] * ends
        own = collections.defaultdict(set)
        for r in D['roads']:
            own[key_of(r.label)].add(r.cls)
        refs = ([('against OSM', 'OSM has whole', drawn['osm']['roads'], NAMED_BREAKS[1])] if 'osm' in drawn else []) if level == 1 else [
            ('by name', 'level 1 names whole', [r for r in drawn[1]['roads'] if level in r.above], NAMED_BREAKS[level]),
            ('by class', 'level 1 has whole in the classes it has here',
             [r for r in drawn[1]['roads'] if r.cls in own.get(key_of(r.label), ())], CLASS_BREAKS[level])]
        told = set()
        for tag, what, roads, share in refs:
            n, breaks = road_breaks(D, dict(drawn[1], roads=roads, exact=drawn['osm'].get('exact') if level == 1 else None))
            wide = [b for b in breaks if b[0] > GAP * (level > 1)]
            for key, v in (('roads', n), ('gaps', len(breaks)), ('breaks', len(wide))):
                st['L%d %s %s' % (level, key, tag)] = v
            notes += ['level %d: %s is broken between %s and %s (%d units), a road %s' % (level, k, where(level, p), where(level, q), gap, what)
                      for gap, k, p, q in wide[:20] if (k, p, q) not in told]
            told.update((k, p, q) for gap, k, p, q in wide)
            ok = ok and len(wide) <= share * n
    notes.append('a break is a gap of more than %d units, at level 1 any gap; pass at none, or the factory share where it has some: '
                 '3 of 7,044 roads by name at level 2, 3 of 162,392 ends with nothing across at level 1 and 4 of 11,124 at level 4' % GAP)
    return result('road_continuity', ok, st, notes)


# Rules against the card an area-mode build started from, which the builder's own formulas
# do not touch.

PART_LISTED_KM = 5       # a part this long is listed with its place
# km outside the largest part as a share of all km, 2014 QY7 card over Finland, Sweden, Norway and
# Denmark: level 1 2,775 of 1,311,274, level 2 623 of 292,922, levels 4 and 5 one part each
CUT_OFF_SHARE = {1: 2775 / 1311274, 2: 623 / 292922, 4: 0.0, 5: 0.0}
# A ferry line that meets no road of its level is no fault on level 4: 877 of the 1,136 on the QY8
# stock card are so (Stockholm to Turku, both ends). Level 5 has 66 and each lands on a level-5 road;
# level 2 of the QY7 tiles B50R058R and B50R060R has no loose ferry end.
FERRY_APART = {4}


def net_parts(recs, span=1, base=(0, 0)):
    """[(km, ferry km, (lat, lon))] of the connected parts of one level's graph, longest first.

    recs is {parcel: parsed record}; span and base place a parcel in level-1 parcels. A ferry
    joins like any other link. The place is an end of the part's longest link."""
    parts, km, ferry, longest = Joined(), collections.Counter(), collections.Counter(), {}
    links = []
    for pc, a in recs.items():
        nodes = a['nodes']
        for i, nd in enumerate(nodes):
            parts.find((pc, i))
            for e in nd['entries']:
                k = e['other'] & 0x3fff
                if e['cls'] & 0x8000:
                    d = SIDE[e['cls'] & 0xe000]
                    far = pc[0] + d[0], pc[1] + d[1]
                    if far in recs and k < len(recs[far]['nodes']):
                        parts.join((pc, i), (far, k))
                elif not e['other'] & 0x4000 and k < len(nodes):
                    parts.join((pc, i), (pc, k))
                    # every link has an entry at both ends
                    links.append(((pc, i), graph_len(e['b']) / 2000, e['cls'] & 0xf, nd))
    for node, length, cls, nd in links:
        p = parts.find(node)
        km[p] += length
        if cls >= FERRY_CLASS:
            ferry[p] += length
        if length > longest.get(p, (0, None))[0]:
            pc = node[0]
            longest[p] = (length, ((base[0] + (pc[0] + nd['y'] / 2048) * span) / clarion_bg.PARCELS_PER_DEG[1][1],
                                   (base[1] + (pc[1] + nd['x'] / 2048) * span) / clarion_bg.PARCELS_PER_DEG[1][0] - 924))
    return [(v, ferry[p], longest[p][1]) for p, v in km.most_common()]


def over_tiles(recs, L2, span, base):
    """The coarse records over the level-2 parcels read, all of them when none was read.

    A card built over part of a stock card keeps the stock roads elsewhere, and those are not
    one net: the 2014 QY7 card has 6,292 km of level 4 outside its largest part."""
    if not L2:
        return recs
    own = {((4 * r - base[0]) // span, (4 * c - base[1]) // span) for r, c in L2}
    return {pc: a for pc, a in recs.items() if pc in own}


def check_parts(L1, L2, lev4, lev5, origin=None, limits=None):
    """Each level's graph is one net: the km outside its largest connected part stay within a limit.

    limits is {level: km}, a profile's [roads] cut_off_km, for a country no stock card covers.
    Without it the limit is the stock card's share of all km. A road outside the largest part
    cannot be routed to, whatever is drawn. On level 4 a part that is all ferry is counted
    apart and held to no limit (FERRY_APART). A record the reader skips splits the net:
    level 2 of a QY8 stock tile reads as many parts for that reason. Levels 4 and 5 are
    counted over the tiles read (over_tiles)."""
    st: dict[str, float] = {}
    notes, ok = [], True
    base = (origin[0] * 32, origin[1] * 32) if origin else (0, 0)
    for level, recs, span, at in ((1, L1, 1, (0, 0)), (2, L2nodes(L2), 4, (0, 0)), (4, L2nodes(lev4), COARSE_SPAN[4], base),
                                  (5, L2nodes(lev5), COARSE_SPAN[5], base)):
        if level in COARSE_SPAN:
            recs = over_tiles(recs, L2, span, at)
        found = net_parts(recs, span, at)
        if not found:
            continue
        lines = [p for p in found[1:] if level in FERRY_APART and p[0] - p[1] < 0.001]
        found = [p for p in found if p not in lines]
        total, out = sum(p[0] for p in found), sum(p[0] for p in found[1:])
        limit = limits[level] if limits and level in limits else CUT_OFF_SHARE[level] * total
        st['L%d parts' % level] = len(found)
        st['L%d km' % level] = round(total)
        st['L%d km outside' % level] = round(out, 1)
        st['L%d limit km' % level] = round(limit, 1)
        if level in FERRY_APART:
            st['L%d ferry lines on no road' % level] = len(lines)
        over = out > limit
        ok = ok and not over
        if over:
            notes.append('level %d: %.1f km outside the largest part, the limit is %.1f km' % (level, out, limit))
        for length, ferry, (lat, lon) in found[1:]:
            if length >= PART_LISTED_KM:
                notes.append('level %d part of %.1f km, %.1f km of it ferry, at %.4f,%.4f' % (level, length, ferry, lat, lon))
    notes.append('pass at the km outside the largest part within the limit on every level; the limit is %s'
                 % ('the profile\'s cut_off_km' if limits else 'the stock card\'s share of all km'))
    return result('parts', ok, st, notes)


# A road number as shape_index.label_number leaves it, colon-joined. The 1,550,375 level-1 and 162,589 level-2
# road labels of the 2014 QY7 card's Nordic tiles have capitals and digits only; levels 4 and 5 of the whole
# card add the signs of NUMBER_PART, and never a space between a number's letters and its digits.
ROAD_NUMBER = re.compile(r'%s(:%s)*' % ((shape_index.NUMBER_PART.pattern,) * 2))
LETTERS_APART = re.compile(r'[A-Z] +[0-9]')
LABELS_LISTED = 5


def check_road_labels(drawn):
    """Road labels are spelt as the stock card spells them.

    A label is `1=NAME;2=NUMBER`. The number is capitals and digits and the few signs the stock
    card writes with them (ROAD_NUMBER), several joined by a colon (E18:E20:50), so a `;` from
    an OSM ref fails, and so does a space after a number's letters (E 20). A '?' fails
    anywhere: it is what a letter the card's codec lacks is written as, and no stock label has one."""
    st, notes = collections.Counter(), []
    for level in (1, 2, 4, 5):
        seen = {r.label for r in (drawn or {}).get(level, {}).get('roads', ()) if r.label}
        bad = collections.defaultdict(list)
        for text in sorted(seen):
            parts = text.split(';')
            keyed = dict(p.split('=', 1) for p in parts if '=' in p)
            if len(keyed) < len(parts):
                bad['a part without a key'].append(text)
            elif '2' in keyed and (not ROAD_NUMBER.fullmatch(keyed['2']) or LETTERS_APART.search(keyed['2'])
                                   or any(shape_index.LINK_NUMBER.fullmatch(n) for n in keyed['2'].split(':'))):
                bad['a number the stock card does not write'].append(text)
            if '?' in text:
                bad['a question mark'].append(text)
        st['L%d labels' % level] = len(seen)
        for why, texts in bad.items():
            st['L%d %s' % (level, why)] = len(texts)
            notes.append('level %d, %s: %d, such as %s' % (level, why, len(texts), ', '.join(map(repr, texts[:LABELS_LISTED]))))
    return result('road labels', not notes, st, notes)


def check_coarse_countries(coarse):
    """A coarse record lists the countries of its parcel's background record.

    On the 2014 QY7 card the lists are the same on every road record of levels 3 and 4 (5,368)
    and every graph record of levels 4 and 5 (838). A parcel whose background record names no
    country is not compared: a card of one country on a base without it has those."""
    st, notes = collections.Counter(), []
    for kind, level, row, col, listed, ground in (coarse or {}).get('countries', ()):
        st['L%d %s records' % (level, kind)] += 1
        if list(listed) != list(ground):
            st['L%d %s records with other countries' % (level, kind)] += 1
            if len(notes) < LABELS_LISTED:
                notes.append('level %d %s record, row %d column %d: lists %s, its background record %s'
                             % (level, kind, row, col, list(listed), list(ground)))
    return result('coarse countries', not notes, st, notes)


def rec_bytes(r):
    return None if r is None else r.get('plain') or b''.join(r['raw'])


def check_marker_vs_base(lev_card, lev_base):
    """Every level-4 and level-5 part B of the card carries the selector the base card has
    for the same parcel. A parcel the base lacks is not held against anything."""
    st = collections.Counter()
    notes = []
    if lev_card.get('origin') != lev_base.get('origin'):
        notes.append('the card grid starts at %s, the base at %s' % (lev_card.get('origin'), lev_base.get('origin')))
    for level in (4, 5):
        for pc, (a, b) in sorted(lev_card.get(level, {}).items()):
            other = lev_base.get(level, {}).get(pc)
            if other is None:
                st['L%d without a base record' % level] += 1
                continue
            st['L%d compared' % level] += 1
            if b['marker'] != other[1]['marker']:
                st['L%d differing' % level] += 1
                if len(notes) < 10:
                    notes.append('L%d parcel %s: selector %#06x, the base has %#06x' % (level, pc, b['marker'], other[1]['marker']))
    if not st['L4 compared'] and not st['L5 compared']:
        notes.append('no parcel is on both cards, nothing is held against the base')
    return result('marker_vs_base', not notes, st, notes)


def seam_only(x, y, part=None):
    """Whether record x differs from base record y only where edge entries were given the far
    index 0x3fff (lev_graph.seal_seams), in part A and in the part B triples. part is 0 or 1 for
    one half of a two-part record, None for a record that holds both."""
    if x is None or y is None:
        return False
    def halves(r):
        if 'raw' in r:
            return list(r['raw'])
        return [r['plain']]
    xs, ys = halves(x), halves(y)
    if len(xs) != len(ys):
        return False
    for h, (bx, by) in enumerate(zip(xs, ys)):
        b_side = (h == 1) if part is None else part == 1
        if bx == by:
            continue
        try:
            if b_side:
                px, py = clarion_rd.parse_part_b(bx), clarion_rd.parse_part_b(by)
                if [(n['flags'], n['upper'], n['parcel'], n['child']) for n in px['nodes']] != [(n['flags'], n['upper'], n['parcel'], n['child']) for n in py['nodes']]:
                    return False
                pairs = [(ex, ey) for nx, ny in zip(px['nodes'], py['nodes']) for ex, ey in zip(nx['entries'], ny['entries'])]
                if sum(len(n['entries']) for n in px['nodes']) != len(pairs) or sum(len(n['entries']) for n in py['nodes']) != len(pairs):
                    return False
                if any(ex != ey and not (ex[0] == 0x3fff and ex[1:] == ey[1:]) for ex, ey in pairs):
                    return False
                if px['tail'] != py['tail'] or px['marker'] != py['marker']:
                    return False
            else:
                px, py = clarion_rd.parse_record(bx), clarion_rd.parse_record(by)
                if len(px['nodes']) != len(py['nodes']):
                    return False
                for nx, ny in zip(px['nodes'], py['nodes']):
                    if {k: v for k, v in nx.items() if k != 'entries'} != {k: v for k, v in ny.items() if k != 'entries'} or len(nx['entries']) != len(ny['entries']):
                        return False
                    for ex, ey in zip(nx['entries'], ny['entries']):
                        if ex != ey and not (ey['cls'] & 0x8000 and ex['other'] & 0x3fff == 0x3fff and ex['other'] | 0x3fff == ey['other'] | 0x3fff
                                             and {k: v for k, v in ex.items() if k != 'other'} == {k: v for k, v in ey.items() if k != 'other'}):
                            return False
        except Exception:
            return False
    return True


def lev_outside_cells(card, base, squares, redrawn: 'set[int] | frozenset[int]' = frozenset()):
    """Slots of LEV3456R.DAT outside the cells that differ between two read files: [(section, level, row, slot)].
    The levels in `redrawn` are left out: with [build] background_level6 the background step draws
    level 6, one record for the whole card, from OSM (bg_osm.py --level6), so it differs on every such card."""
    import road_strip
    diff = []
    for sa, sb in zip(card['sections'], base['sections']):
        for la, lb in zip(sa['levels'], sb['levels']):
            if la['level'] in redrawn:
                continue
            if len(la['dirs']) != len(lb['dirs']):
                diff.append((sa['id'], la['level'], 'dirs', len(la['dirs'])))
                continue
            for da, db in zip(la['dirs'], lb['dirs']):
                two = da['pairs'] == 2 * da['cols']
                for i, (ra, rb) in enumerate(zip(da['rows'], db['rows'])):
                    ra, rb = ra or [None] * da['pairs'], rb or [None] * da['pairs']
                    for k, (x, y) in enumerate(zip(ra, rb)):
                        if road_strip.parcel_in_cells(la['level'], da, i, k // 2 if two else k, squares, card['fmt'].x_base):
                            continue
                        if rec_bytes(x) != rec_bytes(y) and not (sa['id'] == 2 and la['level'] in (4, 5) and seam_only(x, y, k % 2 if two else None)):
                            diff.append((sa['id'], la['level'], i, k))
    return diff


def check_area_untouched(card_img, base_img, cells, redrawn: 'set[int] | frozenset[int]' = frozenset()):
    """In area mode only the cells' tiles, and the coarse parcels over them, may differ from the
    base card, and the LEV3456R levels in `redrawn` (level 6 with [build] background_level6)."""
    import fatread
    import road_strip

    def take(img):
        fs = fatread.Fat32(img)
        out = {path.upper(): (size, fs.md5(clus, size)) for path, size, clus, mt in fs.walk()
               if size is not None and path.upper().startswith('/MAPAL001/') and path.upper().endswith('.DAT')}
        lev = fs.read(next(p for p in out if p.endswith('/LEV3456R.DAT')))
        fs.close()
        return out, lev
    (a, lev_a), (b, lev_b) = take(card_img), take(base_img)
    ours = {'/MAPAL001/%s.DAT' % c.upper() for c in cells}
    st = collections.Counter(tiles=len(b))
    notes = []
    for path in sorted(set(b) - {'/MAPAL001/LEV3456R.DAT'}):
        if path in ours:
            st['rebuilt'] += 1
        elif path not in a:
            notes.append('%s: gone from the card' % path)
        elif a[path] != b[path]:
            st['tiles outside the cells that differ'] += 1
            notes.append('%s: differs from the base card' % path)
    notes += ['%s: not on the base card' % p for p in sorted(set(a) - set(b))]
    la, lb = lev_file.read(lev_a), lev_file.read(lev_b)
    bad = lev_outside_cells(la, lb, road_strip.cell_squares(cells), redrawn)
    for lv in sorted(redrawn):
        st['LEV3456R level %d redrawn from OSM' % lv] = 1
    st['LEV3456R slots outside the cells that differ'] = len(bad)
    st['LEV3456R bytes'], st['base LEV3456R bytes'] = len(lev_a), len(lev_b)
    notes += ['LEV3456R section %d level %d row %s slot %s differs from the base card' % d for d in bad[:10]]
    return result('area_untouched', not notes, st, notes)


BORDER_KM = 10.0     # how far round a crossing the roads are read
BORDER_DEEP = 2.0    # km past the border a road must run to count as on that side
BORDER_NEAR = 2.0    # km between the base card's crossing and ours
FERRY_CLASS = 10


def check_border_level5(card5, base5, outlines):
    """Where the base card's level 5 runs across a border of a built country, ours does too.

    A route is searched and its line drawn from level 5 at the far scales, so a road that is on
    level 5 up to a border and on level 4 alone beyond it breaks the line there: E4 from Tornio
    to Keminmaa on a Finland and Sweden card, where OSM has the E number in int_ref.

    A crossing is a point where a road link of the base card's level 5 meets the outline of a
    built country, with roads joined to it that run BORDER_DEEP km in on both sides, so a road
    along a border river is none. There our level 5 must have roads joined to one another that
    come within BORDER_NEAR km of the point and run as deep into every built country the base
    card's do. The far side of an outer border is not held to this: the build leaves it as it
    is. Ferries are left out. card5, base5: level 5 of load_drawn_roads; outlines: {name: shape}."""
    import numpy
    import shapely
    from shapely.geometry import LineString, Point, box
    from shapely.ops import unary_union
    st, notes = collections.Counter(crossings=0), []

    def lines(D):
        sx, sy = D['scale']
        return [(r.label, LineString([(x * sx - 924, y * sy) for x, y in r.points]), (r.points[0], r.points[-1]))
                for r in D['roads'] if r.cls != FERRY_CLASS and len(r.points) > 1]

    def km_round(X):
        k = math.cos(math.radians(X[1])) * 111.32
        return lambda g: shapely.transform(g, lambda a: numpy.column_stack(((a[:, 0] - X[0]) * k, (a[:, 1] - X[1]) * 111.32)))

    def window(X, r):
        k = math.cos(math.radians(X[1])) * 111.32
        return box(X[0] - r / k, X[1] - r / 111.32, X[0] + r / k, X[1] + r / 111.32)

    def joined(links, tree, X):
        """The links round X in sets joined end to end, each as one shape in km round X."""
        to_km, up = km_round(X), Joined()
        near = [int(n) for n in tree.query(window(X, BORDER_KM))]
        for n in near:
            up.join(('link', n), links[n][2][0])
            up.join(('link', n), links[n][2][1])
        sets = collections.defaultdict(list)
        for n in near:
            sets[up.find(('link', n))].append(to_km(links[n][1]))
        disc = Point(0, 0).buffer(BORDER_KM)
        return [g for g in (unary_union(v).intersection(disc) for v in sets.values())
                if not g.is_empty and g.distance(Point(0, 0)) <= BORDER_NEAR]

    def deep(X):
        """{name: the country BORDER_DEEP km in from its outline, round X}; None: outside them all."""
        to_km, w = km_round(X), window(X, 1.5 * BORDER_KM)
        here = {name: to_km(shapely.clip_by_rect(g, *w.bounds)) for name, g in outlines.items()}
        out = {name: g.buffer(-BORDER_DEEP) for name, g in here.items()}
        out[None] = to_km(w).difference(unary_union([g.buffer(BORDER_DEEP) for g in here.values()]))
        return out

    base, card = lines(base5), lines(card5)
    base_tree, card_tree = shapely.STRtree([l[1] for l in base]), shapely.STRtree([l[1] for l in card])
    found = []
    for name, g in outlines.items():
        shapely.prepare(g)
        for n in base_tree.query(box(*g.bounds)):
            ln = base[int(n)][1]
            if g.contains(ln) or g.disjoint(ln):
                continue
            x = ln.intersection(g.boundary)
            found += [(p.representative_point(), base[int(n)][0]) for p in getattr(x, 'geoms', [x]) if not p.is_empty]
    seen = []
    for p, label in found:
        X = (p.x, p.y)
        if any(math.hypot((X[0] - Y[0]) * math.cos(math.radians(X[1])) * 111.32, (X[1] - Y[1]) * 111.32) < BORDER_KM / 2 for Y in seen):
            continue
        sides = deep(X)
        reach = lambda g: {name for name, s in sides.items() if not g.intersection(s).is_empty}
        across = max((reach(g) for g in joined(base, base_tree, X)), key=len, default=set())
        if len(across) < 2:
            continue
        seen.append(X)
        want = across - {None}
        st['crossings'] += 1
        got = max((reach(g) & want for g in joined(card, card_tree, X)), key=len, default=set())
        if got == want:
            st['ours across' if len(want) > 1 else 'ours to an outer border'] += 1
        else:
            st['not reached'] += 1
            notes.append('%.4f,%.4f: level 5 does not reach the border in %s; the base card has %s across it there'
                         % (X[1], X[0], ', '.join(sorted(want - got)), label.replace('2=', 'route ') or 'a road'))
    notes.append('a crossing: a road link of the base card\'s level 5 on a country outline, its roads %g km in on both sides; '
                 'ours must come within %g km of it and run as deep' % (BORDER_DEEP, BORDER_NEAR))
    return result('border_level5', not st['not reached'], st, sorted(notes[:-1]) + notes[-1:])


def run_all(L1, L2, SH1, lev4, lev5, origin=None, coarse=None, fmt=None, drawn=None, SH2=None, cut_off=None, country=None):
    out = []
    out.append(check_expansion(L1, L2))
    out.append(check_l2_triple_w4(L1, L2, fmt))
    out.append(check_edges(L1, L2, lev4, lev5))
    out.append(check_l2_edge_triples(L2))
    out.append(check_l2_block_order(L2))
    out.append(check_no_junction_on_parcel_line(L1, L2))
    out.append(check_line_nodes(L1, L2, lev4, lev5))
    out.append(check_hierarchy_blocks(lev4, lev5))
    out.append(check_node_order(lev4, lev5, L1, L2))
    out.append(check_l1_link_direction(L1, L2))
    out.append(check_class_directions(L1))
    out.append(check_l2_nflags(L2, fmt))
    out.append(check_roundabouts(L1, L2, SH1, fmt))
    out.append(check_shape_link_codes(L1, L2, SH1, SH2))
    out.append(check_junction_marks(L1, L2, SH1))
    out.append(check_graph_words(L1, L2, lev4, lev5, fmt))
    out.append(check_time_zones(SH1, country, fmt))
    out.append(check_upper_link_shapes(L1, L2, SH1))
    out.append(check_l2_nodes_on_l1(L1, L2))
    out.append(check_traffic_shapes(SH1))
    out.append(check_coarse_link_words(L1, L2, SH1, lev4, lev5, origin))
    out.append(check_hierarchy_codes(L1, SH1, fmt))
    out.append(check_length_time_units(L1, L2))
    out.append(check_coarse_graph_present(L2, lev4, lev5))
    out.append(check_link_pairs(L1, L2, lev4, lev5))
    out.append(check_coarse_shapes(lev4, lev5, coarse, fmt))
    out.append(check_coarse_ring_codes(lev4, lev5, coarse))
    out.append(check_level3_direction(coarse))
    out.append(check_road_continuity(drawn, L1, L2, lev4, lev5))
    out.append(check_parts(L1, L2, lev4, lev5, origin, cut_off))
    out.append(check_road_labels(drawn))
    out.append(check_coarse_countries(coarse))
    return out


def check_tiles(expected, per_tile, errors):
    """Every expected road cell is on the card with L1 and L2 records, and every record
    parses. The ten rules pass on nothing, so this is the one that fails an empty card."""
    st = collections.Counter(tiles=len(per_tile), L1=sum(n[0] for n in per_tile.values()),
                             L2=sum(n[1] for n in per_tile.values()))
    notes = []
    for c in expected:
        if c not in per_tile:
            notes.append('%s: not on the card' % c)
        elif not per_tile[c][0] or not per_tile[c][1]:
            notes.append('%s: L1 %d, L2 %d records' % (c, per_tile[c][0], per_tile[c][1]))
    if not st['L1'] or not st['L2']:
        notes.append('no road records on the card at all')
    for name, n in sorted(errors.items()):
        st['parse_errors'] += n
        notes.append('%s: %d records do not parse' % (name, n))
    return result('tiles', not notes, st, notes)


# Card extraction (FAT, read-only) and the whole-card / field-level diff.

def extract_card(img):
    """{'MAPAL001/NAME.DAT': bytes, ...} plus 'LEV3456R.DAT': bytes, read off a card image."""
    import fatread
    fs = fatread.Fat32(img)
    out = {}
    for path, size, clus, mt in fs.walk():
        if size is None:
            continue
        up = path.upper()
        if up.startswith('/MAPAL001/') and up.endswith('.DAT') or up.endswith('/LEV3456R.DAT'):
            out[path.lstrip('/')] = fs.read(path)
    fs.close()
    return out


def whole_card_diff(img_a, img_b):
    """(only_in_a, only_in_b, [(path, size_a, size_b, md5_a, md5_b)] differing, common_count),
    like imgcmp. common_count is len(files in both cards), so identical = common_count - len(diff)."""
    import fatread

    def take(p):
        fs = fatread.Fat32(p)
        out = {}
        for path, size, clus, mt in fs.walk():
            out[path] = (size, None if size is None else fs.md5(clus, size))
        fs.close()
        return out
    a, b = take(img_a), take(img_b)
    ka, kb = set(a), set(b)
    diff = [(k, a[k][0], b[k][0], a[k][1], b[k][1]) for k in sorted(ka & kb) if a[k] != b[k]]
    return sorted(ka - kb), sorted(kb - ka), diff, len(ka & kb)


def section_sizes(path):
    """{(section, level): (records, plain_bytes, raw_bytes)} over every section/level a tile
    has, not just section 2 - a whole-file size change with no section-2 field change (a
    compression-size effect of changed bits, or a change outside the ten rules' own fields)
    needs this to find which section actually grew, instead of staying unexplained."""
    out = {}
    with TileScan(path) as t:
        for sec in range(1, 5):
            for lvl in range(1, 6):
                recs = list(t.records(section=sec, level=lvl))
                if recs:
                    out[(sec, lvl)] = (len(recs), sum(len(r.plain()) for r in recs),
                                        sum(len(r.raw()) for r in recs))
    return out


def section_size_diff(name, path_a, path_b):
    """[(label, differs, (recs_a, plain_a, raw_a), (recs_b, plain_b, raw_b))] for every
    (section, level) present in either tile, in section/level order."""
    a, b = section_sizes(path_a), section_sizes(path_b)
    rows = []
    for key in sorted(set(a) | set(b)):
        va, vb = a.get(key), b.get(key)
        rows.append(('%s sec%d lvl%d' % (name, key[0], key[1]), va != vb, va, vb))
    return rows


ENTRY_FIELDS = ('w4', 'w5', 'id', 'cls', 'a', 'b')
NODE_FIELDS = ('ncls', 'nflags', 'x', 'y')


def field_diff(name, recs_a, recs_b, level):
    """[(field, changed_count, consistent_bit_note)] between two {pc: record-or-(a,b)} maps
    for one tile and level, entries/nodes compared positionally per matching parcel."""
    out = []
    node_changed = collections.Counter()
    entry_changed = collections.Counter()
    entry_bit_xor = collections.Counter()
    node_bit_xor = collections.Counter()
    common = set(recs_a) & set(recs_b)
    for pc in common:
        ra, rb = recs_a[pc], recs_b[pc]
        a = ra[0] if isinstance(ra, tuple) else ra
        b = rb[0] if isinstance(rb, tuple) else rb
        for na, nb in zip(a['nodes'], b['nodes']):
            for f in NODE_FIELDS:
                if na[f] != nb[f]:
                    node_changed[f] += 1
                    node_bit_xor[f] |= (na[f] ^ nb[f])
            for ea, eb in zip(na['entries'], nb['entries']):
                for f in ENTRY_FIELDS:
                    if ea[f] != eb[f]:
                        entry_changed[f] += 1
                        entry_bit_xor[f] |= (ea[f] ^ eb[f])
    for f, n in sorted(node_changed.items()):
        out.append(('%s L%d node.%s' % (name, level, f), n, node_bit_xor[f]))
    for f, n in sorted(entry_changed.items()):
        out.append(('%s L%d entry.%s' % (name, level, f), n, entry_bit_xor[f]))
    return out


def bit_note(xor):
    if xor == 0:
        return ''
    bits = [hex(1 << i) for i in range(16) if xor & (1 << i)]
    return ' (bit%s %s set)' % ('s' if len(bits) > 1 else '', '/'.join(bits))


# CLI

def load_for_check(tile_paths, lev_path):
    L1, L2, SH1 = load_road_tiles(tile_paths)
    lev = load_lev(lev_path)
    return L1, L2, SH1, lev.get(4, {}), lev.get(5, {}), lev.get('origin')


def print_report(title, checks):
    print('== %s ==' % title)
    for c in checks:
        mark = 'PASS' if c['passed'] else 'FAIL'
        print('[%s] %s  %s' % (mark, c['name'], ' '.join('%s=%s' % kv for kv in c['counts'].items())))
        for n in c['notes']:
            print('    ' + str(n))


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--card')
    ap.add_argument('--prev')
    ap.add_argument('--tiles', nargs='*', default=[])
    ap.add_argument('--lev')
    ap.add_argument('--roads', help='the roads.json the tiles were built from: level 1 is then held against the OSM ways')
    ap.add_argument('--factory', nargs='*', default=[])
    ap.add_argument('--factory-lev')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--base', help='the card an area-mode build started from: run the rules against it, and no others')
    ap.add_argument('--cells', default='', help='road cells the card must carry, comma-separated')
    ap.add_argument('--profile', help='the profile the card was built from: its [roads] cut_off_km are the limits of the parts rule, its country the one of the time zone rule')
    ap.add_argument('--redrawn', default='', help='with --base: LEV3456R levels the build drew whole from OSM (6 with [build] background_level6), comma-separated')
    ap.add_argument('--borders', nargs='*', default=[], metavar='NAME=OUTLINE.wkb',
                    help='with --base: the outline of each built country; where the base card\'s level 5 crosses one, ours must too')
    args = ap.parse_args(argv)

    report = {}
    tiles = {}
    cut_off = country = None
    if args.profile:
        import clarion_profile
        prof = clarion_profile.load(args.profile)
        cut_off, country = prof.cut_off_km, prof.country

    if args.base:
        if not args.card:
            ap.error('--base needs --card')
        cells = [c for c in args.cells.split(',') if c]
        cards, levs = {}, {}
        for tag, img in (('card', args.card), ('base', args.base)):
            import fatread
            fs = fatread.Fat32(img)
            levs[tag] = fs.read(next(p for p, size, clus, mt in fs.walk()
                                     if size is not None and p.upper().endswith('/LEV3456R.DAT')))
            cards[tag] = load_lev(levs[tag])
            fs.close()
        base_bad = {lv: line_node_failures({k: v[0] for k, v in cards['base'].get(lv, {}).items()}) for lv in (4, 5)}
        checks = [check_marker_vs_base(cards['card'], cards['base']), check_area_untouched(args.card, args.base, cells, {int(v) for v in args.redrawn.split(',') if v}),
                  check_line_nodes({}, {}, cards['card'].get(4, {}), cards['card'].get(5, {}), base_bad),
                  check_hierarchy_blocks(cards['card'].get(4, {}), cards['card'].get(5, {})),
                  check_link_pairs({}, {}, cards['card'].get(4, {}), cards['card'].get(5, {})),
                  check_lev_seams(cards['card'], cards['base'])]
        if args.borders:
            from shapely import wkb
            outlines = {}
            for pair in args.borders:
                name, _, path = pair.rpartition('=')
                with open(path, 'rb') as f:
                    outlines[name or os.path.basename(path)] = wkb.loads(f.read())
            checks.append(check_border_level5(load_drawn_roads([], levs['card'])[5], load_drawn_roads([], levs['base'])[5], outlines))
        print_report(os.path.basename(args.card), checks)
        return 0 if all(c['passed'] for c in checks) else 1

    if args.card:
        files = extract_card(args.card)
        tiles = {k: v for k, v in files.items() if k.upper().startswith('MAPAL001/') and k.upper() != 'MAPAL001/LEV3456R.DAT'}
        lev = files.get('MAPAL001/LEV3456R.DAT') or next((v for k, v in files.items() if k.upper().endswith('LEV3456R.DAT')), None)
        L1, L2, SH1 = {}, {}, {}
        errors, per_tile = collections.Counter(), {}
        for name in sorted(tiles):
            e = collections.Counter()
            l1, l2, sh1 = load_road_tiles([tiles[name]], e)
            cell = os.path.basename(name)[:-4]
            per_tile[cell] = (len(l1), len(l2))
            errors.update({'%s %s' % (cell, k): n for k, n in e.items()})
            L1.update(l1); L2.update(l2); SH1.update(sh1)
        levd = load_lev(lev)
        checks = run_all(L1, L2, SH1, levd.get(4, {}), levd.get(5, {}), levd.get('origin'), load_lev_shapes(lev, errors),
                         tiles_format(tiles[k] for k in sorted(tiles)), load_drawn_roads([tiles[k] for k in sorted(tiles)], lev, args.roads),
                         load_l2_shapes(tiles[k] for k in sorted(tiles)), cut_off, country)
        checks.append(check_tiles([c for c in args.cells.split(',') if c], per_tile, errors))
    else:
        errors = collections.Counter()
        L1, L2, SH1 = load_road_tiles(args.tiles, errors)
        levd = load_lev(args.lev)
        checks = run_all(L1, L2, SH1, levd.get(4, {}), levd.get(5, {}), levd.get('origin'), load_lev_shapes(args.lev, errors),
                         tiles_format(args.tiles), load_drawn_roads(args.tiles, args.lev, args.roads), load_l2_shapes(args.tiles), cut_off, country)
        checks.append(check_tiles([], {'tiles': (len(L1), len(L2))}, errors))

    print_report(os.path.basename(args.card or 'tiles'), checks)
    report['card'] = dict(title=args.card or 'tiles', checks=checks)

    if args.factory:
        L1f, L2f, SH1f = load_road_tiles(args.factory)
        levf = load_lev(args.factory_lev)
        fchecks = run_all(L1f, L2f, SH1f, levf.get(4, {}), levf.get(5, {}), levf.get('origin'), load_lev_shapes(args.factory_lev),
                          tiles_format(args.factory), load_drawn_roads(args.factory, args.factory_lev), load_l2_shapes(args.factory))
        print_report('factory (%s)' % ', '.join(os.path.basename(f) for f in args.factory), fchecks)
        report['factory'] = dict(checks=fchecks)

    if args.prev and args.card:
        print('== diff: whole card, %s -> %s ==' % (args.prev, args.card))
        only_a, only_b, diff, common_count = whole_card_diff(args.card, args.prev)
        print('only in %s: %r' % (args.card, only_a))
        print('only in %s: %r' % (args.prev, only_b))
        for path, sa, sb, ma, mb in diff:
            print('  DIFFERS %-26s size %s -> %s  md5 %s -> %s' % (path, sb, sa, mb, ma))

        # identical here is whole-card: common_count minus the DIFFERS above, not scoped to
        # extract_card()'s MAPAL001/LEV3456R-only subset (that mismatch used to make this
        # number meaningless - e.g. 5 road/lev files in common, 4 REFER001 files differing,
        # reported as "1 identical" with no road tile involved in either number)
        print('identical: %d files' % (common_count - len(diff)))
        prev_files = extract_card(args.prev)
        prev_tiles = {k: v for k, v in prev_files.items() if k.upper().startswith('MAPAL001/') and 'LEV3456R' not in k.upper()}
        common = set(tiles) & set(prev_tiles)
        field_rows = []
        for name in sorted(common):
            L1a, L2a, _ = load_road_tiles([tiles[name]])
            L1b, L2b, _ = load_road_tiles([prev_tiles[name]])
            field_rows += field_diff(os.path.basename(name), L1a, L1b, 1)
            field_rows += field_diff(os.path.basename(name), L2nodes(L2a), L2nodes(L2b), 2)
        print('== diff: field-level, by tile and level ==')
        for label, n, xor in field_rows:
            print('%s: %d changed%s' % (label, n, bit_note(xor)))

        # Field-level diff above only decodes section 2 (the road graph). A tile's whole-card
        # size can change through section 1 (background/shapes), section 4 (signposts) or
        # compression alone (same bits, different entropy) with no section-2 field touched -
        # that's a size change the field diff would otherwise hide. This checks every
        # section/level's record count and both plain and raw (compressed) byte totals.
        size_rows = []
        for name in sorted(common):
            size_rows += section_size_diff(os.path.basename(name), tiles[name], prev_tiles[name])
        print('== diff: section sizes, by tile, section and level ==')
        for label, differs, va, vb in size_rows:
            mark = '  <-- DIFFERS' if differs else ''
            print('%s: card(recs,plain,raw)=%s prev=%s%s' % (label, va, vb, mark))

        report['diff'] = dict(only_in_card=only_a, only_in_prev=only_b,
                              files_differing=[d[0] for d in diff],
                              fields=[dict(field=l, changed=n, xor=xor) for l, n, xor in field_rows],
                              section_sizes=[dict(label=l, differs=d, card=va, prev=vb)
                                             for l, d, va, vb in size_rows])

    if args.json:
        print(json.dumps(report, indent=2, default=str))

    return 0 if all(c['passed'] for c in checks) else 1


if __name__ == '__main__':
    gc.disable()    # millions of live records, collected over and over; the peak is the same without
    sys.exit(main(sys.argv[1:]))
