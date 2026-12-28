#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Put road shapes into a coarse map file that keeps its own background.

road_strip.py leaves LEV3456R.DAT with the factory's land, water and names at levels 6 to 3
and no roads. This reads that file through lev_file and gives the parcels our roads cross a
road-shape record at levels 3 and 4 and a road block at level 5, with route numbers in the
background records' names sections (lev_roads.build). A parcel the factory had no
background for gets nothing.

With --l2-tile the coarse graph goes in as well: lev_graph.build makes the level-4 and
level-5 graph records from the level-2 graph of the tiles named, as lev_build.py does for a
clean-room file, and writes the hierarchy flags into those tiles.

With --drop-names, the card's place, water and POI labels inside the boundary of a
bg_osm.py extract (a WKB file of it, or the pickle) are left out of the names sections, before the route labels
are numbered: the background step writes OSM's labels there, and no road offset moves.

    lev_add_roads.py --profile NAME [--l2-tile TILE ...] [--cells A,B] [--drop-names BOUNDARY] IN.DAT OUT.DAT [roads.json]
    --cells   the cells road_strip.py cut from IN.DAT, when not all of the profile's
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_profile
import lev_file
import lev_roads
import rd_build


def merge_dirs(old, new):
    """The coarse graph directory of a file that kept its other parcels' graph: ours fills the
    slots that road_strip emptied. A file with no graph takes ours whole."""
    if not old:
        return [new]
    if len(old) != 1 or any(old[0][k] != new[k] for k in ('box', 'cols', 'y', 'x', 'typ', 'pairs')):
        raise SystemExit('the coarse graph of the file does not share the grid of ours')
    D = old[0]
    for i, row in enumerate(new['rows']):
        if row is None: continue
        mine = D['rows'][i] or [None] * len(row)
        D['rows'][i] = [b if b is not None else a for a, b in zip(mine, row)]
    return [D]


def seal(lev, dirs, cells):
    """Seal the kept parcels' edge entries into the cells road_strip cut. The seam stats."""
    import lev_graph
    import road_strip
    squares = road_strip.cell_squares(cells)
    graph = {L['level']: L['dirs'][0] for L in lev_file.section(lev, 1)['levels'] if L['level'] in dirs and L['dirs']}
    span = {lv: [(i, c) for i, row in enumerate(D['rows']) for c in range(D['cols'])] for lv, D in graph.items()}
    cut = {lv: {(i, c) for i, c in span[lv] if road_strip.parcel_in_cells(lv, graph[lv], i, c, squares, lev['fmt'].x_base)} for lv in graph}
    ours = {lv: {(i, c) for i, row in enumerate(dirs[lv]['rows']) if row for c in range(dirs[lv]['cols'])
                 if row[2 * c if lev_graph.two_records(lev['fmt'], lv) else c] is not None} for lv in graph}
    return lev_graph.seal_seams(graph, ours, cut, lev['fmt'])


def drop_inside(path):
    """lev_roads.DROP_NAMES for the area boundary: a WKB file (build.py writes the bg_osm
    extract's), or the extract's pickle itself. The card's labels inside it go (the background
    step writes OSM's there)."""
    import pickle
    import shapely
    from shapely import wkb
    with open(path, 'rb') as f:
        raw = f.read()
    inside = wkb.loads(raw if not raw.startswith(b'\x80') else pickle.loads(raw)['inside'])
    shapely.prepare(inside)
    units = 2048

    def gone(level, lon0, lat0, w, h):
        cell = shapely.box(lon0, lat0, lon0 + w, lat0 + h)
        if not inside.intersects(cell):
            return None
        if inside.contains(cell):
            return lambda x, y: True
        return lambda x, y: bool(shapely.contains_xy(inside, lon0 + x / units * w, lat0 + y / units * h))
    return gone


def listed_countries(levels, country):
    """{(level, (row, col)): countries} of the level-4 and level-5 parcels whose background
    record names any (lev_roads.parcel_countries)."""
    out = {}
    for level in (4, 5):
        for D in levels.get(level, ()):
            per = D['pairs'] // D['cols']
            for row, recs in enumerate(D['rows']):
                for col in range(D['cols'] if recs else 0):
                    bg = recs[col * per + per - 1]
                    plain = bg.get('plain', b'') if bg else b''
                    if len(plain) >= 44: out[level, (row, col)] = lev_roads.parcel_countries(plain, country)
        if len(levels.get(level, ())) > 1: raise SystemExit('level %d has more than one directory' % level)
    return out


def add(src, out, P, ways, l2_tiles=(), cells=None):
    """cells: the cells cut from src, the profile's when None. A kept parcel inside them is
    taken for cut and is not sealed, so an area build passes the area's."""
    with open(src, 'rb') as f:
        lev = lev_file.read(f.read())
    if lev['fmt'] is not P.fmt:
        raise SystemExit('%s is %s, the profile says %s' % (src, lev['fmt'].name, P.fmt.name))
    rd_build.use_profile(P)
    lev_roads.STRAIGHT_LINES = P.coarse_straight_lines
    levels = {L['level']: L['dirs'] for L in lev_file.section(lev, 0)['levels']}
    origin, meshes = lev_roads.file_grid(levels)
    if origin != tuple(P.mesh_origin) or meshes != P.coarse_meshes:
        raise SystemExit('%s covers %d by %d meshes from mesh %s; the profile\'s [grid] bounds give %d by %d from %s'
                         % (src, *meshes, origin, *P.coarse_meshes, tuple(P.mesh_origin)))
    lev_roads.use_grid(meshes)
    stats = lev_roads.build(levels, ways, P.mesh_origin, P.country, keep=True,
                            only=(3,) if l2_tiles else (3, 4, 5))
    if l2_tiles:
        import lev_build
        import lev_graph
        dirs, gstats = lev_graph.build(ways, P, list(l2_tiles), listed=listed_countries(levels, P.country))
        # the route line is drawn from the shape of each graph link, so both come from one graph
        stats.update({k: v[:4] for k, v in lev_roads.graph_build(levels, gstats.shapes, P.country, keep=True).items()})
        had_graph = any(L['dirs'] for L in lev_file.section(lev, 1)['levels'])
        for L in lev_file.section(lev, 1)['levels']:
            if L['level'] in dirs: L['dirs'] = merge_dirs(L['dirs'], dirs[L['level']])
        if had_graph and (cells or P.cells):
            stats.update({'seam %s' % k: v for k, v in seal(lev, dirs, cells or P.cells).items()})
        if not had_graph:   # a file that kept its graph keeps its boxes
            fields = lev['fields'].copy()
            fields['box_rows'] = [(sid, r) for sid, r in fields['box_rows'] if sid != 2] + [
                (2, [(5, 0, tuple(P.bounds)), (4, 0, lev_build.arcmin(*lev_build.cells_box(P.cells)))])]
            lev['fields'] = fields
        stats.update({'graph %d' % k: gstats.counts[k] for k in (4, 5)})
    if lev_roads.DROP_NAMES is not None:
        stats['names dropped'] = lev_roads.drop_names_rest(levels)
    b = lev_file.write(lev)
    with open(out, 'wb') as f:
        f.write(b)
    return stats, len(b)


def main(argv):
    P = clarion_profile.take_arg(argv)
    l2_tiles, cells = [], None
    while '--l2-tile' in argv:
        i = argv.index('--l2-tile'); l2_tiles.append(argv[i + 1]); del argv[i:i + 2]
    if '--drop-names' in argv:
        i = argv.index('--drop-names'); lev_roads.DROP_NAMES = drop_inside(argv[i + 1]); del argv[i:i + 2]
    if '--cells' in argv:
        i = argv.index('--cells'); cells = [c for c in argv[i + 1].split(',') if c]; del argv[i:i + 2]
    if len(argv) not in (2, 3):
        sys.exit(__doc__)
    rpath = argv[2] if len(argv) > 2 else P.roads
    if not rpath:
        raise SystemExit('no road set: set source.roads in the profile or pass roads.json')
    with open(rpath) as f:
        ways = json.load(f)
    stats, size = add(argv[0], argv[1], P, ways, l2_tiles, cells)
    for level in (3, 4, 5):
        print('level %d roads: %d records, %d shapes, %d points, %d route labels' % ((level,) + tuple(stats[level])))
    for k in sorted(k for k in stats if isinstance(k, str) and k.startswith('seam ')):
        print('%s: %d' % (k, stats[k]))
    for level in (4, 5):
        if 'graph %d' % level in stats:
            print('level %d graph: %d records, %d nodes, %d links' % ((level,) + tuple(stats['graph %d' % level])))
    if 'names dropped' in stats:
        n = stats['names dropped']
        print('card labels inside the boundary: %d dropped in road records\' names sections; records without roads: '
              '%d rewritten (%d labels), %d left with theirs (a road label or sub-table there)'
              % (lev_roads.DROPPED[0], n[0], n[1], n[2]))
    print('wrote %s %d B' % (argv[1], size))


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
