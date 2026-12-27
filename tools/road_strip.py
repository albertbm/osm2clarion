#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Rewrite a map tile with an empty road set: background kept, roads gone.

Kept byte for byte: every background record of section 1 (the odd pair of a parcel column,
land, water, areas and their names), its directories and their parcel boxes, and the header's
database fields. Dropped: the road-shape records of section 1 (the even pairs, with the extra
records of an extended slot), every section 2 record (the road graph) and the signposts of
section 4. Section 2 is left with one empty directory at levels 1 and 2, as rd_build.py
writes when it has no roads, since a tile that declares none hangs the first draw.
rd_build.py then puts a real road set into the result.

Section 4 keeps every directory, and each parcel that had a record keeps one in the 56-byte
form that carries only its country. A QY7 unit reads a country at its stored start position
and, failing that, at a fallback point in central London; with section 4 gone from both
tiles it drew nothing at level 1 anywhere on the card, and with country-only records it
drew. An extended slot becomes an ordinary one, since rd_build.py reads the result through
clarion_tile: a divided parcel's sub-records all name one country, and the parcel gets one
record. The node key is 0, as sec4_write.py writes it for a parcel without signposts.

LEV3456R.DAT, the coarse file, goes through lev_file. At levels 4 and 3 the first pair of a
column is the road record and is dropped, the second is the background and is kept. A level-5
record carries its roads as a block at w7/w8 in front of the background, after a list of the
countries they cross; both are cut out and the background and names move up, unchanged. Level 6 is kept and section 2 (the coarse
graph) is emptied, as lev_build.py writes it without a graph.

The tile is read through tile_scan, never whole, and the format comes from the profile; a
tile in another format is refused.

    road_strip.py --profile NAME [--cells A,B,..] SRC OUT [SRC OUT ...]

road_strip.py --only-cells A,B,.. LEV3456R.DAT OUT writes the other half: the coarse parcels over
the cells and none else, for checking them against the cells' tiles.

With --cells the coarse file keeps every parcel outside those cells whole: roads, graph and
all. Without it every parcel's roads go. A tile is always stripped whole; the caller names
only the tiles it means to rebuild.
"""
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_bg
import clarion_profile
import clarion_tile
import lev_file
import rd_encode
import sec4_write
import tile_header
from clarion_bg import tile_cell
from tile_scan import TileScan, addr_of

ROAD_ABSENT = {1: b'\x7f\xff\xff\xff' * 2, 2: b'\xff' * 8}   # level 1 marks an absent road pair 7fffffff
BG_ABSENT = b'\xff' * 8


def boxes(t):
    """{dir offset: (y1, y0, x0, x1)} from the section tables."""
    out = {}
    levels = t._walk(tile_header.LEVEL_OFF, 4)
    p = tile_header.SECT_OFF
    for sid, lv in levels:
        a = struct.unpack_from('>I', t.m, p)[0]; p += 6
        ta = addr_of(a)
        nw = struct.unpack_from('>H', t.m, ta)[0]
        w = struct.unpack_from('>%dH' % nw, t.m, ta)
        for li in range(len(lv)):
            o = w[1 + li]
            if o == 0xffff:
                continue
            for g in range(w[o + 1]):
                y1, y0, x0, x1, hi, lo = w[o + 2 + 6 * g:o + 8 + 6 * g]
                out[addr_of(hi << 16 | lo)] = (y1, y0, x0, x1)
    return out


def background_dirs(t) -> tuple[dict[int, list[clarion_tile.Dir]], int]:
    """Section 1 as {level: [directory]} in clarion_tile's form, background records only."""
    box = boxes(t)
    bg = {}
    for r in t.records(section=1):
        if not r.is_road_pair:
            bg.setdefault((r.dir_off, r.slot), []).append(r)
    dirs: dict[int, list[clarion_tile.Dir]] = {}
    nkept = 0
    cur: clarion_tile.Dir | None = None
    empty: dict[int, bytes] = {}
    for sid, lev, doff, slot, p, tag, ext, b in t.slots(section=1):
        assert lev in (1, 2), 'section 1 level %d in a tile' % lev
        if cur is None or cur.get('off') != doff:
            _, a, bb, y, x, typ = struct.unpack_from('>6H', t.m, doff)
            body = b - (512 if ext else 0)
            empty = {}
            cur = clarion_tile.Dir(off=doff, kind=(12 + 32 * (4 + body)) // 2, ab=(a, bb), y=y, x=x, typ=typ, box=box[doff],
                                   body=body, nslots=32, slots={}, empty_bodies=empty)
            dirs.setdefault(lev, []).append(cur)
        recs = bg.get((doff, slot), [])
        if not recs:
            # an empty row keeps its stored fill unless it was an extended one
            raw = bytes(t.m[p + 4:p + 4 + cur['body']]) if tag == 0xffffffff and not ext else None
            empty[slot] = raw or (ROAD_ABSENT[lev] + BG_ABSENT) * (cur['body'] // 16)
            continue
        if ext:
            body = bytearray((ROAD_ABSENT[lev] + BG_ABSENT) * (cur['body'] // 16))
        else:
            body = bytearray(t.m[p + 4:p + 4 + cur['body']])
            for k in range(0, cur['body'] // 8, 2):
                body[8 * k:8 * k + 8] = ROAD_ABSENT[lev]
        out: list[clarion_tile.Rec] = []
        for r in recs:
            assert r.sub == 0
            k = 2 * r.col + 1
            body[8 * k:8 * k + 8] = struct.pack('>II', r.n // 2 if r.is_zlib else (r.n // 2 - r.words), r.words)
            out.append(clarion_tile.Rec(k=k, raw=r.raw(), words=r.words))
        cur['slots'][slot] = clarion_tile.Slot(tag=tag, body=bytes(body), recs=out)
        nkept += len(out)
    return dirs, nkept


def country_dirs(t, fmt) -> tuple[list[clarion_tile.Dir], int]:
    """Section 4 as [directory] in clarion_tile's form, one country-only record per parcel
    that had any, and the number of records written."""
    box = boxes(t)
    had = {}
    for r in t.records(section=4):
        if r.n:   # a divided parcel's own pair is flagged with length 0
            had.setdefault((r.dir_off, r.slot), {}).setdefault(r.col, r)
    dirs: list[clarion_tile.Dir] = []
    cur: clarion_tile.Dir | None = None
    empty: dict[int, bytes] = {}
    n = 0
    for sid, lev, doff, slot, p, tag, ext, b in t.slots(section=4):
        if cur is None or cur.get('off') != doff:
            _, a, bb, y, x, typ = struct.unpack_from('>6H', t.m, doff)
            cur = sec4_write.make_dir(y, x, 0, {}, fmt=fmt)
            cur.update(off=doff, ab=(a, bb), typ=typ, box=box[doff])
            empty = cur.setdefault('empty_bodies', {})
            dirs.append(cur)
        cols = had.get((doff, slot))
        if not cols:
            if tag == 0xffffffff and not ext:
                empty[slot] = bytes(t.m[p + 4:p + 4 + b])
            continue
        body = bytearray(sec4_write.ABSENT * sec4_write.PAIRS)
        recs: list[clarion_tile.Rec] = []
        xabs = (cur['x'] + fmt.x_base) & 0xffff
        for col in sorted(cols):
            country = struct.unpack_from('>H', cols[col].plain(), 16)[0]
            plain, comp = sec4_write.record(cur['y'] * 32 + slot, xabs * 32 + col, country, fmt=fmt)
            struct.pack_into('>II', body, 8 * col, len(comp) // 2, len(plain) // 2)
            recs.append(clarion_tile.Rec(k=col, raw=comp, words=len(plain) // 2))
        cur['slots'][slot] = clarion_tile.Slot(tag=0, body=bytes(body), recs=recs)
        del empty[slot]
        n += len(recs)
    return dirs, n


def cut_road_block(plain):
    """A level-5 record without its road block, or the record itself if it has none."""
    w = list(struct.unpack_from('>22H', plain))
    if w[7] == 0xffff:
        return plain
    # units 11 to w7 list further countries after w20; shipped records without roads have none
    assert w[7] >= 11 and w[9] == w[7] + w[8], 'road block not in front of the background: %s' % w[7:13]
    assert all(w[i] == 0xffff for i in (13, 15, 17)), 'an unknown section is in use: %s' % w[13:19]
    end = w[11] + w[12] if w[11] != 0xffff else w[9] + w[10]
    assert w[11] == 0xffff or w[11] == w[9] + w[10], 'names do not follow the background'
    assert 4 * end == len(plain), 'record does not end where its sections do'
    rest = plain[4 * w[9]:]
    w[7], w[8] = 0xffff, 0     # w20, the record's country, stays
    w[9] = 11
    if w[11] != 0xffff:
        w[11] = w[9] + w[10]
    return struct.pack('>22H', *w) + rest


def cut_record(r: lev_file.LevRec | None) -> lev_file.LevRec | None:
    if r is None or 'plain' not in r:
        return r
    plain = cut_road_block(r['plain'])
    return r if plain is r['plain'] else lev_file.ZRec(plain=plain)


def cell_squares(cells):
    """The (y, x) south-west mesh of each cell; a cell is 8 by 8 meshes."""
    return [tile_cell(c) for c in cells]


def parcel_in_cells(level, D, row, col, squares, x_base):
    """Whether parcel (row, col) of a directory overlaps one of the cells. The box holds the
    directory's south-west mesh, its x less the format's x_base (the directory's own x is
    stored less 1024 at levels 4 and 5 only); level 6 is never cut."""
    if level not in (3, 4, 5):
        return False
    # the box is the directory's own extent: 88 meshes a side in Europe, 120 in North America
    y1, _, x0, x1 = D['box']
    h, w = (y1 - D['box'][1]) / len(D['rows']), ((x1 - x0) & 0xffff) / D['cols']
    y0, x0 = D['box'][1] + row * h, ((D['box'][2] + x_base) & 0xffff) + col * w
    return any(y0 < cy + 8 and cy < y0 + h and x0 < cx + 8 and cx < x0 + w for cy, cx in squares)


def cut_lev(lev, squares=None):
    """Strip the road records of a read LEV file in place: of every parcel, or with `squares`
    (cell south-west meshes) only of the parcels that overlap one of those cells. Returns the
    record counts in and kept."""
    n_in = nkept = 0
    for sec in lev['sections']:
        for L in sec['levels']:
            for D in L['dirs']:
                two = D['pairs'] == 2 * D['cols']
                for i, row in enumerate(D['rows']):
                    if not row:
                        continue
                    n_in += sum(r is not None for r in row)
                    hit = [squares is None or parcel_in_cells(L['level'], D, i, k // 2 if two else k, squares, lev['fmt'].x_base)
                           for k in range(len(row))]
                    if sec['id'] == 2:
                        if squares is not None:
                            row = [None if h else r for h, r in zip(hit, row)]
                            D['rows'][i] = row if any(r is not None for r in row) else None
                            nkept += sum(r is not None for r in row)
                        continue
                    if two:
                        row = [None if h and k % 2 == 0 else r for k, (h, r) in enumerate(zip(hit, row))]
                    elif L['level'] == 5:
                        row = [cut_record(r) if h else r for h, r in zip(hit, row)]
                    D['rows'][i] = row if any(r is not None for r in row) else None
                    nkept += sum(r is not None for r in row)
            if sec['id'] == 2 and squares is None:
                L['dirs'] = []
    if squares is None:
        fields = lev['fields'].copy()
        fields['box_rows'] = [(sid, r) for sid, r in fields['box_rows'] if sid == 1] + [(2, [])]
        lev['fields'] = fields
    return n_in, nkept


def keep_lev_cells(lev, squares):
    """Empty every parcel of levels 3 to 5 that does not overlap one of the cells, in place: the
    area's own part of a coarse file, for the checks that hold it against the area's tiles."""
    for sec in lev['sections']:
        for L in sec['levels']:
            for D in L['dirs']:
                two = D['pairs'] == 2 * D['cols']
                for i, row in enumerate(D['rows']):
                    if not row or L['level'] not in (3, 4, 5):
                        continue
                    row = [r if parcel_in_cells(L['level'], D, i, k // 2 if two else k, squares, lev['fmt'].x_base) else None
                           for k, r in enumerate(row)]
                    D['rows'][i] = row if any(r is not None for r in row) else None


def strip_lev(src, out, fmt, cells=None):
    """The coarse file without road records, whole or only over `cells`; the rest stays as it was."""
    with open(src, 'rb') as f:
        lev = lev_file.read(f.read())
    if lev['fmt'] is not fmt:
        raise SystemExit('%s is %s, the profile says %s' % (src, lev['fmt'].name, fmt.name))
    n_in, nkept = cut_lev(lev, cell_squares(cells) if cells is not None else None)
    b = lev_file.write(lev)
    with open(out, 'wb') as f:
        f.write(b)
    return 'LEV3456R', n_in, nkept, 0, len(b)


def strip(src, out, fmt, cells=None):
    if os.path.basename(src).upper().endswith('LEV3456R.DAT'):
        return strip_lev(src, out, fmt, cells)
    m = re.search(r'B[0-9A-F]{2}R[0-9A-F]{3}R', os.path.basename(src).upper())
    assert m, 'no cell name in %s' % src
    cell = m.group(0)
    with TileScan(src) as t:
        if t.fmt is not fmt:
            raise SystemExit('%s is %s, the profile says %s' % (src, t.fmt.name, fmt.name))
        fields, _ = tile_header.fields(bytes(t.m[:0x1000]))
        n_in = sum(1 for _ in t.records())
        dirs, nkept = background_dirs(t)
        sec4_dirs, ncountry = country_dirs(t, fmt) if 4 in dict(t.sections()) else (None, 0)
    sec1 = clarion_tile.Section(id=1, count=0, levels=[clarion_tile.Level(level=lv, typ=ty, dirs=dirs.get(lv, []))
                                                      for lv, ty in fmt.levels[1]])
    y0, x0 = tile_cell(cell)
    sec2 = clarion_tile.Section(id=2, count=0, levels=[
        clarion_tile.Level(level=lv, typ=ty, dirs=[rd_encode.make_dir(lv, y0, x0, {}, fmt)] if lv in (1, 2) else [])
        for lv, ty in fmt.levels[2]])
    t = clarion_tile.Tile(header=b'', sections=[sec1, sec2])     # header is set once the sections are counted
    if sec4_dirs is not None:
        t['sections'].append(clarion_tile.Section(id=4, count=0, levels=[clarion_tile.Level(level=lv, typ=ty, dirs=sec4_dirs) for lv, ty in fmt.levels[4]]))
    for sec in t['sections']:
        nw, _, _ = clarion_tile.table_words(sec)
        sec['count'] = -(-2 * nw // 256)
    rows = ([(sid, r) for sid, r in fields['box_rows'] if sid == 1] + [(2, [])]
            + [(sid, r) for sid, r in fields['box_rows'] if sid == 4 and sec4_dirs is not None])
    t['header'] = bytes(tile_header.author(tile_header.level_groups(t, fmt), rows, fields['db_bounds'],
                                           fields['data_version'], fields['source'], fmt=fmt))
    b = clarion_tile.write_tile(t, clarion_tile.default_order(t))
    with open(out, 'wb') as f:
        f.write(b)
    return cell, n_in, nkept, ncountry, len(b)


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    argv = sys.argv[1:]
    P = clarion_profile.take_arg(argv)
    cells = None
    if '--only-cells' in argv:
        i = argv.index('--only-cells'); only = argv[i + 1].split(','); del argv[i:i + 2]
        if len(argv) != 2:
            sys.exit(__doc__)
        with open(argv[0], 'rb') as f:
            lev = lev_file.read(f.read())
        keep_lev_cells(lev, cell_squares(only))
        with open(argv[1], 'wb') as f:
            f.write(lev_file.write(lev))
        sys.exit()
    if '--cells' in argv:
        i = argv.index('--cells'); cells = argv[i + 1].split(','); del argv[i:i + 2]
    if not argv or len(argv) % 2:
        sys.exit(__doc__)
    for src, out in zip(argv[::2], argv[1::2]):
        cell, n_in, nkept, ncountry, size = strip(src, out, P.fmt, cells)
        print('%s %s: %d records in, %d background and %d country records kept, %d bytes -> %s'
              % (cell, P.fmt.name, n_in, nkept, ncountry, size, out))
