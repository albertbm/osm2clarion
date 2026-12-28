#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Write LEV3456R.DAT from a coastline and a profile alone: sea and coast at levels 6 to 3.

No existing map file is read. The records come from bg_tiles.encode_level_fast, the
container from lev_file.write and the header from lev_file.header.

    level 6   one record for the whole database box
    level 5   one 11 x 11 directory over the database box, parcels in the region's cells
    level 4   one 44 x 44 directory the same way, the record in the odd pair of its column
    level 3   one 16 x 16 directory per 8-mesh square of the cells

Parcels outside the profile's cells are left absent. Levels 5, 4 and 3 carry the sea label;
the shipped level-6 record has none.

    lev_build.py --profile iceland [--coastline PATH]
                 [--roads roads.json --l2-tile TILE ... [--graph-bbox lon0,lat0,lon1,lat1]]
                 --data-version yy/mm/dd/nn OUT.DAT

--roads adds road shapes at levels 3, 4 and 5 (lev_roads.build): the road-shape record in the
even pair of a level-3 or level-4 column, a road block inside a level-5 record, and route
numbers in the background records' names sections. With --l2-tile it also writes the level-4
and level-5 section-2 graphs and their down-pointers (lev_graph.build), and levels 4 and 5
take their shapes from the graph's links instead. --graph-bbox keeps only the L2
links fully inside that box, for a minimal test graph; it also skips patching the L2 tiles.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shapely.geometry import Polygon, box  # noqa: E402

import bg_encode  # noqa: E402
import lev_roads  # noqa: E402
import bg_tiles  # noqa: E402
import clarion_bg  # noqa: E402
import clarion_format  # noqa: E402
import clarion_profile  # noqa: E402
import lev_file  # noqa: E402
import lev_graph  # noqa: E402
import tile_header  # noqa: E402
from clarion_bg import LEVELS, mesh_to_lat, mesh_to_lon, tile_cell  # noqa: E402

# per level: directory type, pairs per column, head x stored as x0 - 1024
DIRS = {6: (0x80, 1, False), 5: (0x90, 1, True), 4: (0x91, 2, True), 3: (0x91, 2, False)}
L6_TYPE = 0x0fa0            # level 6's record kind in every stock file
SEA6, COAST6 = 0x8012, 0x8007


def cells_box(cells):
    """(y0, y1, x0, x1) in meshes over a list of tile cells."""
    ys, xs = zip(*(tile_cell(c) for c in cells))
    return min(ys), max(ys) + 8, min(xs), max(xs) + 8


def mesh_box(y0, y1, x0, x1):
    return box(mesh_to_lon(x0), mesh_to_lat(y0), mesh_to_lon(x1), mesh_to_lat(y1))


def arcmin(y0, y1, x0, x1):
    """A mesh box as (lat max, lat min, lon min, lon max) arc-minutes."""
    return (round(mesh_to_lat(y1) * 60), round(mesh_to_lat(y0) * 60),
            round(mesh_to_lon(x0) * 60), round(mesh_to_lon(x1) * 60))


def no_holes(poly):
    """Cut a polygon at its holes until none is left: a record's polygons have no holes."""
    poly = bg_encode.solid(poly)
    if not poly.interiors:
        return [poly]
    x = bg_encode.cut_x(poly)
    x0, y0, x1, y1 = poly.bounds
    out = []
    for half in (box(x0 - 1, y0 - 1, x, y1 + 1), box(x, y0 - 1, x1 + 1, y1 + 1)):
        g = poly.intersection(half)
        for p in bg_encode.parts(g):
            if isinstance(p, Polygon) and p.area > 0:
                out += no_holes(p)
    return out


def level6(dbm, land):
    """The whole-database record: sea everywhere but the land, and the coast."""
    y0, y1, x0, x1 = dbm
    lon0, lat0 = mesh_to_lon(x0), mesh_to_lat(y0)
    w, h = float(x1 - x0), (y1 - y0) / 1.5
    land6, coast6, _ = bg_tiles.clean_land(land, 6)
    sea = mesh_box(*dbm).difference(land6)
    polys = [s for g in bg_encode.parts(sea) if isinstance(g, Polygon)
             for p in no_holes(g) for s in [bg_encode.ring_shape(p.exterior, lon0, lat0, w, h, SEA6)] if s]
    coast = [s for ln in coast6 for s in bg_encode.line_shapes(ln, lon0, lat0, w, h, COAST6)]
    assert len(polys) <= 255 and len(coast) <= 255, (len(polys), len(coast))
    hdr = [0] * 22
    hdr[0], hdr[1] = clarion_bg.parcel_code(6, 2 * y0, 2 * x0)
    hdr[2], hdr[3], hdr[4] = L6_TYPE, 0xffff, 0xffff
    hdr[7], hdr[13], hdr[15], hdr[17], hdr[20] = 0xffff, 0xffff, 0xffff, 0xffff, 0xffff
    layers: dict[int, clarion_bg.Group] = {1: clarion_bg.Sub(kind=0x80, shapes=polys)}
    if coast:
        layers[11] = clarion_bg.Sub(kind=0x40, shapes=coast)
    rec = clarion_bg.build_record(clarion_bg.Record(hdr=hdr, nlayers=26, layers=layers, sections={}))
    return rec + bytes(len(rec) % 2), len(polys), len(coast)


def directory(level, y0, x0, recs, box=(0, 0, 0, 0)) -> lev_file.LevDir:
    """recs {row: {col: (plain, comp)}} as a lev_file directory over box."""
    L = LEVELS.get(level, dict(rows=1, cols=1, dir_meshes=None))
    typ, ppc, xoff = DIRS[level]
    rows, cols = L['rows'], L['cols']
    D = lev_file.LevDir(box=box, cols=cols, y=y0, x=(x0 - 1024) & 0xffff if xoff else x0, typ=typ,
                        pairs=cols * ppc, rows=[None] * rows)
    for row, byc in recs.items():
        pairs: list[lev_file.LevRec | None] = [None] * (cols * ppc)
        for col, (plain, _) in byc.items():
            pairs[col * ppc + ppc - 1] = lev_file.zrec(plain)
        D['rows'][row] = pairs
    return D


def build(P, coast_path, data_version, ways=None, l2_tiles=None, graph_bbox=None):
    bg_tiles.use_profile(P)
    lev_roads.STRAIGHT_LINES = P.coarse_straight_lines
    land, _, _ = bg_tiles.load_land(coast_path)
    dby0, dbx0 = P.mesh_origin
    dbm = (dby0, dby0 + 88, dbx0, dbx0 + 88)
    cy0, cy1, cx0, cx1 = cells_box(P.cells)
    cover = mesh_box(cy0, cy1, cx0, cx1)
    dbbox = (dbm[1], dbm[0], dbm[2], dbm[3])      # (y1, y0, x0, x1), the table's order
    levels = {}

    plain6, npoly, ncoast = level6(dbm, land)
    D6 = lev_file.LevDir(box=dbbox, cols=1, y=dby0, x=dbx0, typ=0x80, pairs=1, rows=[[lev_file.rawrec(plain6)]])
    levels[6] = [D6]
    print('level 6: %d sea polygons, %d coast lines, %d B' % (npoly, ncoast, len(plain6)))

    for level in (5, 4):
        land_l, coast_l, tree_l = bg_tiles.clean_land(land, level)
        recs = bg_tiles.encode_level_fast(level, dby0, dbx0, land_l, coast_l, tree_l, cover)
        D = directory(level, dby0, dbx0, recs, dbbox)
        levels[level] = [D]
        print('level %d: %d parcels' % (level, sum(len(c) for c in recs.values())))

    land3, coast3, tree3 = bg_tiles.clean_land(land, 3)
    levels[3] = []
    for y0 in range(cy0, cy1, 8):
        for x0 in range(cx0, cx1, 8):
            recs = bg_tiles.encode_level_fast(3, y0, x0, land3, coast3, tree3, cover)
            if recs:
                D = directory(3, y0, x0, recs, (y0 + 8, y0, x0, x0 + 8))
                levels[3].append(D)
    print('level 3: %d directories, %d parcels' % (
        len(levels[3]), sum(r is not None for D in levels[3] for row in D['rows'] if row for r in row)))

    graph_dirs = {}
    if ways:
        # with a coarse graph, levels 4 and 5 take their shapes from its links, further down
        only = (3,) if l2_tiles else (3, 4, 5)
        for level, (nrec, nsh, npt, nlab) in sorted(lev_roads.build(levels, ways, (dby0, dbx0), P.country, only=only).items()):
            print('level %d roads: %d records, %d shapes, %d points, %d route labels' % (level, nrec, nsh, npt, nlab))
    # Off unless --l2-tile is given: the graph crashed the unit on three test cards, and it
    # rewrites the L2 tiles.
    if ways and l2_tiles:
        graph_dirs, graph_stats = lev_graph.build(ways, P, l2_tiles, bbox=graph_bbox)
        for level in (4, 5):
            nrec, nnodes, nlinks = graph_stats.counts[level]
            print('level %d routing: %d records, %d nodes, %d links' % (level, nrec, nnodes, nlinks))
        print('level 2 hierarchy flags: %s' % ', '.join('%#x=%d' % x for x in sorted(graph_stats.l2_flags.items())))
        print('level 2 tiles patched: %s' % graph_stats.l2_patched)
        print('coarse link words: %s' % (', '.join('%s %d' % x for x in sorted(graph_stats.coarse_words.items())) or 'none'))
        for level, st in sorted(lev_roads.graph_build(levels, graph_stats.shapes, P.country).items()):
            print('level %d roads: %d records, %d shapes, %d points, %d route labels, %d links without a shape' % ((level,) + st))

    cells = arcmin(cy0, cy1, cx0, cx1)
    sec1 = lev_file.LevSection(id=1, levels=[lev_file.LevLevel(level=l, typ=t, dirs=levels.get(l, []))
                                             for l, t in tile_header.LEVELS[1]])
    sec2 = lev_file.LevSection(id=2, levels=[lev_file.LevLevel(level=l, typ=t, dirs=([graph_dirs[l]] if l in graph_dirs else []))
                                             for l, t in tile_header.LEVELS[2]])
    # box rows: the database box at levels 6 and 5, as stock files have; the data at 4 and 3
    boxes = [(6, 0, tuple(P.bounds)), (5, 0, tuple(P.bounds)), (4, 0, cells), (3, 0, cells)]
    boxes2 = [(5, 0, tuple(P.bounds)), (4, 0, cells)] if graph_dirs else []
    # write() fills in level_groups
    fields = tile_header.Fields(level_groups=[], box_rows=[(1, boxes), (2, boxes2)], db_bounds=tuple(P.bounds),
                                data_version=data_version, source=None)
    return lev_file.write(lev_file.Lev(fields=fields, sections=[sec1, sec2], fmt=clarion_format.DEFAULT))


def main(argv):
    P = clarion_profile.take_arg(argv)
    coast = P.coastline
    if '--coastline' in argv:
        i = argv.index('--coastline')
        coast = argv[i + 1]
        del argv[i:i + 2]
    ways = None
    if '--roads' in argv:
        import json
        i = argv.index('--roads')
        ways = json.load(open(argv[i + 1]))
        del argv[i:i + 2]
    l2_tiles = []
    while '--l2-tile' in argv:
        i = argv.index('--l2-tile')
        l2_tiles.append(argv[i + 1])
        del argv[i:i + 2]
    graph_bbox = None
    if '--graph-bbox' in argv:
        i = argv.index('--graph-bbox')
        graph_bbox = tuple(float(v) for v in argv[i + 1].split(','))
        del argv[i:i + 2]
    i = argv.index('--data-version')
    version = argv[i + 1]
    del argv[i:i + 2]
    out = build(P, coast, version, ways, l2_tiles, graph_bbox)
    with open(argv[0], 'wb') as f:
        f.write(out)
    print('wrote %s %d B' % (argv[0], len(out)))


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
