#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""HOUSE001 building files: the level-0 map the unit draws at building scale, one file per
level-2 parcel (7.5' x 5'), named B<mesh y><row><1024-mesh x><col>, section 5 level 0.

--jobs N spreads the polygon unions and the files over N forked processes (default 6, or the
CPU count if lower). The files come out the same for any N.
"""
import os, struct, sys, zlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tile_header
from clarion_tile import enc_addr, pad256

UNITS = 2048
GRID = 16
AREA = 0x80
MAX_BUILDING_FLOORS = 60
METRES_PER_FLOOR = 3.0
# OSM kind -> (layer, class), read off the stock US and EUR files by locating known places
KIND_CLASSES = {'building': (6, 0x4064), 'forest': (1, 0x408c), 'park': (1, 0x40d9),
                'heath': (1, 0x40d9), 'water': (2, 0x4060), 'river': (2, 0x4060)}
# EUR has no street-area class; 0x40c7 (US port land) stands in, drawn grey
ROAD_LAYER, ROAD_CLASS = 4, 0x40c7
WIDTH = {'motorway': 14, 'trunk': 12, 'primary': 11, 'secondary': 10, 'tertiary': 8,
         'unclassified': 6, 'residential': 6, 'living_street': 5, 'service': 4}
HDR_WORDS, TABLE_PAIRS = 24, 12
DIR_OFF, TABLE_OFF = 0x1100, 0x1000


def file_name(my, r, mx, c):
    return 'B%02X%X%03X%X.DAT' % (my, r, 1024 - mx, c)


def cell_of(lon, lat):
    """(mesh y, row, mesh x, col) of the HOUSE001 file holding a point."""
    y, x = lat * 1.5, lon + 924
    my, mx = int(y), int(x)
    return my, int((y - my) * 8), mx, int((x - mx) * 8)


def box_cells(lon0, lat0, lon1, lat1):
    """Every file touching a box, south to north and west to east."""
    (ya, ra, xa, ca), (yb, rb, xb, cb) = cell_of(lon0, lat0), cell_of(lon1 - 1e-9, lat1 - 1e-9)
    return [((i >> 3), i & 7, (j >> 3), j & 7)
            for i in range(ya * 8 + ra, yb * 8 + rb + 1) for j in range(xa * 8 + ca, xb * 8 + cb + 1)]


def cell_geo(my, r, mx, c):
    """South-west corner and size in degrees of one file."""
    return mx - 924 + c / 8, (my + r / 8) / 1.5, 1 / 8, 1 / 12


def code(my, r, s, mx, c, k):
    """w0, w1 of the parcel at row s, column k (0..15) of a file."""
    R, C = my >> 1, mx >> 1
    w0 = (((C >> 8) << 7 | R) << 8) | (my & 1) << 7 | r << 4 | (s & 3) << 2 | s >> 2
    w1 = (C & 0xff) << 8 | (mx & 1) << 7 | c << 4 | (k & 3) << 2 | k >> 2
    return w0, w1


def shape_bytes(s, floors=0):
    pts = s['pts']
    fl = s.get('floors', floors)
    out = bytearray(struct.pack('>7H', len(pts), s['type'], fl, 0, 0xffff, *pts[0]))
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        out += struct.pack('>bb', x1 - x0, y1 - y0)
    return out


def group_bytes(parts):
    """One layer's group from (kind, floors, shapes) parts, a sub-group each."""
    # shipped files never split a sub-group by count: one holds 3,858 buildings
    subs = [p for p in parts if p[2]]
    bodies = [b''.join(shape_bytes(s, floors) for s in sh) for _, floors, sh in subs]
    hw = 2 + 2 * len(subs) - 1
    out = bytearray(struct.pack('>HH', len(subs), hw))
    pos = 2 * hw
    for i, ((kind, _, sh), body) in enumerate(zip(subs, bodies)):
        if len(sh) > 0xfff:
            raise ValueError('%d shapes in one sub-group, no shipped count passes 4095' % len(sh))
        out += struct.pack('>H', kind << 8 | len(sh))
        pos += len(body)
        if i < len(subs) - 1:
            out += struct.pack('>H', pos // 2)
    for body in bodies:
        out += body
    while len(out) % 8:
        out.append(0)
    return bytes(out)


def record(w0, w1, layers):
    """The even record of a parcel; layers maps a layer number to its group parts."""
    table = [(0xffff, 0)] * (TABLE_PAIRS - 1) + [(0, 0)]
    pos, groups = TABLE_PAIRS // 2, b''
    for layer in sorted(layers):
        g = group_bytes(layers[layer])
        table[layer] = (pos, len(g) // 8)
        pos += len(g) // 8
        groups += g
    geo = b''.join(struct.pack('>HH', *p) for p in table) + groups
    w = [w0, w1, 0x000f, 0x0d1c, 0x0ab9, 0, 0, HDR_WORDS // 4, len(geo) // 8] + [0xffff, 0] * 5 + [0] * 5
    return struct.pack('>%dH' % HDR_WORDS, *w) + geo


def compress(plain):
    import bg_encode
    c = zlib.compressobj(6, zlib.DEFLATED, bg_encode.ZWBITS, 8)
    comp = c.compress(plain) + c.flush()
    return comp + b'\0' * (len(comp) % 2)


def parts(g):
    return list(getattr(g, 'geoms', [g]))


def no_holes(p):
    """Hole-free pieces of a polygon, cut through each hole; the unit fills outer rings only."""
    from shapely.geometry import Polygon, box
    # repeated clipping leaves slivers with a hole of 1e-29 deg^2 on a polygon of 1e-08:
    # floating-point noise, not a real hole, and a cut can never remove one that small
    holes = [r for r in p.interiors if Polygon(r).area > max(1e-14, p.area * 1e-9)]
    if len(holes) != len(p.interiors):
        p = Polygon(p.exterior, holes)
    if not p.interiors:
        return [p]
    # a concave hole's centroid can lie outside it, and a cut there never removes the hole
    x = Polygon(p.interiors[0]).representative_point().x
    a, b, c, d = p.bounds
    out = []
    for half in (box(a - 1, b - 1, x, d + 1), box(x, b - 1, c + 1, d + 1)):
        out += [q for piece in parts(p.intersection(half)) if piece.geom_type == 'Polygon'
                for q in no_holes(piece)]
    return out


class Layer:
    """One polygon class of one layer, indexed for clipping."""
    def __init__(self, layer, cls, kind, geoms, floors=0, geom_floors=None):
        import shapely
        from shapely.strtree import STRtree
        self.layer, self.cls, self.kind, self.floors = layer, cls, kind, floors
        if geom_floors is not None:
            pairs = [(g, fl) for g, fl in zip(geoms, geom_floors) if not g.is_empty]
            self.geoms = [g for g, _ in pairs]
            self.geom_floors = [fl for _, fl in pairs]
        else:
            self.geoms = [g for g in geoms if not g.is_empty]
            self.geom_floors = None
        # the sea and the big area unions have 100k+ vertices; unprepared, each parcel's
        # intersects() walked all of them
        shapely.prepare(self.geoms)
        self.tree = STRtree(self.geoms)

    def shapes(self, rect, lon0, lat0, w, h):
        from typing import Any
        import bg_encode
        out: list[Any] = []
        for i in self.tree.query(rect):
            g = self.geoms[i]
            if not g.intersects(rect):
                continue
            inter = g.intersection(rect)
            fl = self.geom_floors[i] if self.geom_floors is not None else None
            for q in parts(inter):
                if q.geom_type != 'Polygon' or q.is_empty:
                    continue
                for piece in no_holes(q):
                    s = bg_encode.ring_shape(piece.exterior, lon0, lat0, w, h, self.cls)
                    if s:
                        if fl is not None:
                            item: dict[str, Any] = dict(s)
                            item['floors'] = fl
                            out.append(item)
                        else:
                            out.append(s)
        return out


def build_file(cell, layers, hdr, keep_empty=False, counts=None, verts=None, peak=None, hard=None, dense=0):
    """Bytes of one HOUSE001 file, or None when nothing lands in it (unless keep_empty)."""
    from shapely.geometry import box
    my, r, mx, c = cell
    lon0, lat0, cw, ch = cell_geo(*cell)
    pw, ph = cw / GRID, ch / GRID
    rows = {}
    for s in range(GRID):
        for k in range(GRID):
            x0, y0 = lon0 + k * pw, lat0 + s * ph
            rect = box(x0, y0, x0 + pw, y0 + ph)
            groups = {}
            for L in layers:
                shapes = L.shapes(rect, x0, y0, pw, ph)
                if hard and L is layers[-1] and sum(len(x['pts']) for x in shapes) > dense:
                    shapes = hard.shapes(rect, x0, y0, pw, ph)
                    if counts is not None:
                        counts[('hard', 0)] = counts.get(('hard', 0), 0) + 1
                if shapes:
                    groups.setdefault(L.layer, []).append((L.kind, L.floors, shapes))
                    if counts is not None:
                        counts[(L.layer, L.cls)] = counts.get((L.layer, L.cls), 0) + len(shapes)
                    if verts is not None:
                        verts[(L.layer, L.cls)] = verts.get((L.layer, L.cls), 0) + sum(len(x['pts']) for x in shapes)
            if groups and peak is not None:
                n = [sum(len(x['pts']) for _, _, sh in g for x in sh) for g in groups.values()]
                m = [sum(len(sh) for _, _, sh in g) for g in groups.values()]
                peak[:] = max(peak or [(0, 0, 0, 0)], [(sum(n), sum(m), s, k)])[:1]
            if groups:
                plain = record(*code(my, r, s, mx, c, k), groups)
                rows.setdefault(s, {})[k] = (plain, compress(plain))
    if not rows and not keep_empty:
        return None

    y0, x0 = r << 10 | my, c << 10 | mx
    y1, x1 = ((r + 1) & 7) << 10 | (my + 1), ((c + 1) & 7) << 10 | (mx + 1)
    d = bytearray(tile_header.author(
        [(5, [(0, 0x91, 1)])],
        [(5, [(0, 0, (my * 40 + r * 5 + 5, my * 40 + r * 5,
                      int(lon0 * 60), int((lon0 + cw) * 60)))])],
        hdr['db_bounds'], hdr['data_version'], hdr['source']))
    d[0x4ed:0x4f4] = b'\0' + b'\xff' * 6
    struct.pack_into('>IH', d, 0x800 + 6 * 14, enc_addr(TABLE_OFF), 1)
    d += b'\0' * (DIR_OFF - len(d))
    struct.pack_into('>10H', d, TABLE_OFF, 10, 2, 8, 1, y1, y0, x0, x1, 0, enc_addr(DIR_OFF))

    dirb = bytearray(struct.pack('>6H', 0x0826, GRID, GRID, y0, x0, 0x91))
    blocks = bytearray()
    pos = pad256(DIR_OFF + 12 + GRID * 260)
    for s in range(GRID):
        if s not in rows:
            dirb += b'\xff' * 260
            continue
        pairs = [b'\xff' * 8] * 32
        blk = bytearray()
        for k, (plain, comp) in sorted(rows[s].items()):
            pairs[2 * k] = struct.pack('>II', len(comp) // 2, len(plain) // 2)
            blk += comp
        dirb += struct.pack('>I', enc_addr(pos)) + b''.join(pairs)
        blk += b'\0' * (pad256(len(blk)) - len(blk))
        blocks += blk
        pos += len(blk)
    d[DIR_OFF:DIR_OFF + len(dirb)] = dirb
    d += b'\0' * (pad256(len(d)) - len(d))
    d += blocks
    return bytes(d)


def metric(lat):
    """Degrees to local metres and back, for merging and buffering."""
    import math, shapely
    kx, ky = 111320 * math.cos(math.radians(lat)), 110540
    to_m = lambda g: shapely.transform(g, lambda a: a * (kx, ky))
    to_deg = lambda g: shapely.transform(g, lambda a: a / (kx, ky))
    return to_m, to_deg


def polygons(g):
    return [p for p in parts(g) if p.geom_type == 'Polygon' and not p.is_empty]


def _parse_leading_float(raw):
    """Parse a leading decimal number (dot or comma) and trailing unit string."""
    import math
    s = str(raw).strip()
    if not s:
        return None
    i = 0
    if s[0] in '+-':
        i += 1
    has_digit = False
    has_dot = False
    while i < len(s):
        ch = s[i]
        if '0' <= ch <= '9':
            has_digit = True
            i += 1
        elif ch in '.,' and not has_dot:
            has_dot = True
            i += 1
        else:
            break
    if not has_digit:
        return None
    try:
        v = float(s[:i].replace(',', '.'))
    except ValueError:
        return None
    if not math.isfinite(v):
        return None
    return v, s[i:].strip()


def parse_building_floors(props):
    """Extract per-building floor count from OSM ``building:levels``, ``levels``, or ``height``.

    Returns ``None`` when none yields a positive value (caller falls back to default).
    """
    if not props:
        return None
    raw_levels = props.get('building:levels') or props.get('levels')
    if raw_levels is not None:
        parsed = _parse_leading_float(raw_levels)
        if parsed is not None and parsed[0] > 0.0:
            return max(1, min(MAX_BUILDING_FLOORS, int(round(parsed[0]))))
    raw_height = props.get('height')
    if raw_height is not None:
        parsed = _parse_leading_float(raw_height)
        if parsed is not None and parsed[0] > 0.0:
            u = parsed[1].lower()
            if u.startswith('ft') or u.startswith("'") or u.startswith('feet'):
                metres = parsed[0] * 0.3048
            elif u.startswith('cm'):
                metres = parsed[0] * 0.01
            else:
                metres = parsed[0]
            if metres > 0.0:
                return max(1, min(MAX_BUILDING_FLOORS, int(round(metres / METRES_PER_FLOOR))))
    return None


def load(path):
    """Polygons of a LANDUSE.json by kind."""
    import json
    from shapely.geometry import shape
    by = {}
    with open(path) as f:
        feats = json.load(f)['features']
    for ft in feats:
        by.setdefault(ft['properties'].get('kind'), []).extend(polygons(shape(ft['geometry'])))
    return by


def load_with_floors(path, default_floors=1):
    """Like ``load()``, plus ``buildings_by_floors: {floors: [Polygon, ...]}``."""
    import json
    from shapely.geometry import shape
    by = {}
    by_floors = {}
    with open(path) as f:
        feats = json.load(f)['features']
    for ft in feats:
        props = ft.get('properties') or {}
        kind = props.get('kind')
        polys = polygons(shape(ft['geometry']))
        by.setdefault(kind, []).extend(polys)
        if kind == 'building':
            fl = props.get('floors')
            if isinstance(fl, (int, float)) and not isinstance(fl, bool) and fl > 0:
                fl_i = max(1, min(MAX_BUILDING_FLOORS, int(round(fl))))
            else:
                fl_i = parse_building_floors(props) or default_floors
            by_floors.setdefault(fl_i, []).extend(polys)
    return by, by_floors


def populated_cells(path, cells, city_buffer=400, landuse_buffer=100):
    """Of a set of (my, r, mx, c) cells, the ones that meet a 'populated' extract
    (extract_landuse.py --populated): place nodes buffered city_buffer metres, or
    residential/commercial/industrial/retail landuse buffered landuse_buffer metres."""
    import json
    from shapely.geometry import box, shape
    from shapely.ops import unary_union
    places, landu = [], []
    for f in json.load(open(path))['features']:
        g, kind = shape(f['geometry']), f['properties'].get('kind')
        if kind == 'place' and g.geom_type == 'Point':
            places.append(g)
        elif kind == 'populated_landuse':
            landu.extend(polygons(g))
    if not places and not landu:
        return set()
    lat = (sum(p.centroid.y for p in places) + sum(p.centroid.y for p in landu)) / (len(places) + len(landu))
    to_m, to_deg = metric(lat)
    region = to_deg(unary_union([to_m(p).buffer(city_buffer) for p in places]
                                 + [to_m(p).buffer(landuse_buffer) for p in landu]))
    kept = set()
    for cell in cells:
        lon0, lat0, w, h = cell_geo(*cell)
        if region.intersects(box(lon0, lat0, lon0 + w, lat0 + h)):
            kept.add(cell)
    return kept


def merge_blocks(polys, to_m, to_deg, gap=0.5, tol=2.0, min_area=30):
    """Touching footprints merged into blocks, simplified, tiny ones dropped."""
    from shapely.ops import unary_union
    u = unary_union([to_m(p).buffer(gap / 2) for p in polys])
    # part by part: GEOS's time to buffer one multipolygon grows with the square of its parts
    east = sorted(polygons(u), key=lambda g: -g.bounds[2])     # the order one buffer call gave
    shrunk = [q for part in east for q in polygons(part.buffer(-gap / 2))]
    out = [p.simplify(tol, preserve_topology=True) for p in shrunk]
    return [to_deg(p) for p in out if p.area >= min_area]


def areas(polys, to_m, to_deg, tol=3.0, min_area=100, within=None):
    from shapely.ops import unary_union
    u = unary_union([to_m(p).buffer(0) for p in polys])
    if within is not None:
        u = u.intersection(to_m(within))
    return [to_deg(p) for p in polygons(simplify_apart(u, tol)) if p.area >= min_area]


def simplify_apart(g, tol):
    """g.simplify(tol, preserve_topology=True), one group of nearby parts at a time."""
    import numpy as np, shapely
    from shapely.strtree import STRtree
    ps = np.array(parts(g), dtype=object)
    if len(ps) < 2:
        return g.simplify(tol, preserve_topology=True)
    # parts over 2 * tol apart cannot cross once simplified
    x0, y0, x1, y1 = shapely.bounds(ps).T
    d = 2 * tol
    i, j = STRtree(ps).query(shapely.box(x0 - d, y0 - d, x1 + d, y1 + d))
    # dwithin is only fast when the first argument is the big, prepared one
    size = shapely.get_num_coordinates(ps)
    big = (size[i] > size[j]) | ((size[i] == size[j]) & (i < j))
    i, j = i[big], j[big]
    shapely.prepare(ps)
    near = shapely.dwithin(ps[i], ps[j], d)
    root = list(range(len(ps)))

    def find(a):
        while root[a] != a:
            root[a] = a = root[root[a]]
        return a

    for a, b in zip(i[near].tolist(), j[near].tolist()):
        root[find(a)] = find(b)
    groups = {}
    for a in range(len(ps)):
        groups.setdefault(find(a), []).append(a)
    # one call over all the parts slows down with the square of the number of rings
    out = [None] * len(ps)
    for group in groups.values():
        near_parts = shapely.geometrycollections(ps[group])
        for a, q in zip(group, parts(shapely.simplify(near_parts, tol, preserve_topology=True))):
            out[a] = q
    return shapely.geometrycollections(out)


def road_polys(path, to_m, to_deg):
    """OSM roads buffered by a width per class and merged into one street-area layer."""
    import json
    from shapely.geometry import LineString
    from shapely.ops import unary_union
    polys = [to_m(LineString(w['nodes'])).buffer(WIDTH[w['hw']] / 2, cap_style='flat')
             for w in json.load(open(path)) if w.get('hw') in WIDTH and len(w['nodes']) >= 2]
    u = unary_union(polys).simplify(0.5)
    return [to_deg(p) for p in polygons(u)]


def coast_land(path, bbox):
    """Land inside the box from coastline ways (bg_tiles.load_land), and the sea around it."""
    from shapely.geometry import box
    import bg_tiles
    land = bg_tiles.load_land(path)[0].intersection(box(*bbox).buffer(0.01))
    return land, box(*bbox).difference(land)


_SHARED = None   # what forked workers read instead of having it pickled to them


def forked(shared, fn, items, workers):
    """fn(shared, item) for each item, in order, over forked processes that inherit `shared`."""
    global _SHARED
    import sys
    if workers <= 1 or len(items) <= 1 or sys.platform == 'win32':
        return [fn(shared, i) for i in items]
    import multiprocessing
    _SHARED = shared
    try:
        with multiprocessing.get_context('fork').Pool(min(workers, len(items))) as pool:
            return pool.map(_call, [(fn, i) for i in items], chunksize=1)
    finally:
        _SHARED = None


def _call(job):
    fn, item = job
    return fn(_SHARED, item)


def run_job(jobs, i):
    _, fn, args, kw = jobs[i]
    return fn(*args, **kw)


def file_job(args, cell):
    layers, hdr, keep_empty, hard, dense = args
    cc, cv, pk = {}, {}, []
    data = build_file(cell, layers, hdr, keep_empty=keep_empty, counts=cc, verts=cv, peak=pk, hard=hard, dense=dense)
    return data, cc, cv, pk


def main(argv):
    def opt(name, default):
        if name in argv:
            i = argv.index(name); v = argv[i + 1]; del argv[i:i + 2]
            return v
        return default
    kinds = opt('--kinds', ','.join(KIND_CLASSES)).split(',')
    floors = int(opt('--floors', '1'))
    template = opt('--template', None)
    bbox = opt('--bbox', None)
    roads = opt('--roads', None)
    coast = opt('--coast', None)
    dense = int(opt('--dense', '0'))
    stats = opt('--stats', None)
    cellpath = opt('--cells', None)
    no_empty = '--no-empty' in argv
    if no_empty:
        argv.remove('--no-empty')
    use_heights = '--heights' in argv
    if use_heights:
        argv.remove('--heights')
    workers = int(opt('--jobs', str(min(6, os.cpu_count() or 1))))
    src, outdir = argv
    hdr = dict(db_bounds=(4800, 1280, -1200, 4080), data_version='17/09/01/01', source=None)
    if template:
        hdr = tile_header.fields(open(template, 'rb').read(0x1000))[0]
    if use_heights:
        by, by_floors = load_with_floors(src, default_floors=floors)
    else:
        by, by_floors = load(src), {}
    allp = [p for k in kinds for p in by.get(k, [])]
    if not allp:
        raise SystemExit('no polygons of kinds %s in %s' % (','.join(kinds), src))
    to_m, to_deg = metric(sum(p.centroid.y for p in allp) / len(allp))
    land = sea = None
    if coast:
        assert bbox, '--coast needs --bbox'
        land, sea = coast_land(coast, tuple(map(float, bbox.split(','))))
    jobs = []
    for cls in sorted({KIND_CLASSES[k] for k in kinds if k != 'building'}):
        polys = [p for k in kinds if KIND_CLASSES[k] == cls for p in by.get(k, [])]
        water = cls == KIND_CLASSES['water']
        if water and sea is not None:
            polys += polygons(sea)
        if polys:
            jobs.append((cls, areas, (polys, to_m, to_deg), dict(within=None if water else land)))
    if roads:
        jobs.append(('roads', road_polys, (roads, to_m, to_deg), {}))
    BLD = KIND_CLASSES['building']
    floor_groups = sorted(by_floors.items()) if ('building' in kinds and by_floors) else []
    if len(floor_groups) > 1:
        for fl_i, fl_polys in floor_groups:
            jobs.append((('blocks', fl_i), merge_blocks, (fl_polys, to_m, to_deg), {}))
            if dense:
                jobs.append((('hard', fl_i), merge_blocks, (fl_polys, to_m, to_deg), dict(gap=1.0, tol=4.0, min_area=60)))
    elif 'building' in kinds and by.get('building'):
        only_fl = floor_groups[0][0] if floor_groups else floors
        jobs.append(('blocks', merge_blocks, (by['building'], to_m, to_deg), {}))
        if dense:
            jobs.append(('hard', merge_blocks, (by['building'], to_m, to_deg), dict(gap=1.0, tol=4.0, min_area=60)))
        floor_groups = [(only_fl, by['building'])]
    done = dict(zip([j[0] for j in jobs], forked(jobs, run_job, range(len(jobs)), workers)))
    layers = [Layer(cls[0], cls[1], AREA, done[cls]) for cls, *_ in jobs if isinstance(cls, tuple) and isinstance(cls[0], int)]
    if roads:
        layers.append(Layer(ROAD_LAYER, ROAD_CLASS, AREA, done['roads']))
    hard = None
    if len(floor_groups) > 1:
        all_blocks, block_floors = [], []
        for fl_i, _ in floor_groups:
            blks = done[('blocks', fl_i)]
            all_blocks.extend(blks)
            block_floors.extend([fl_i] * len(blks))
        print('buildings: %d footprints in, %d blocks across %d floor group(s)'
              % (len(by['building']), len(all_blocks), len(floor_groups)))
        if all_blocks:
            layers.append(Layer(*BLD, AREA, all_blocks, floors, geom_floors=block_floors))
        if dense:
            hard_blocks, hard_floors = [], []
            for fl_i, _ in floor_groups:
                hblks = done[('hard', fl_i)]
                hard_blocks.extend(hblks)
                hard_floors.extend([fl_i] * len(hblks))
            hard = Layer(*BLD, AREA, hard_blocks, floors, geom_floors=hard_floors)
    elif 'blocks' in done:
        only_fl = floor_groups[0][0] if floor_groups else floors
        print('buildings: %d footprints in, %d blocks' % (len(by['building']), len(done['blocks'])))
        layers.append(Layer(*BLD, AREA, done['blocks'], only_fl))
        if dense:
            hard = Layer(*BLD, AREA, done['hard'], only_fl)
    cells = set(box_cells(*map(float, bbox.split(',')))) if bbox else set()
    if cellpath:
        import json
        cells &= {tuple(c) for c in json.load(open(cellpath))}
    for p in ([] if bbox else allp):
        a, b, c_, e = p.bounds
        for lon in (a, c_):
            for lat in (b, e):
                cells.add(cell_of(lon, lat))
    os.makedirs(outdir, exist_ok=True)
    from shapely.geometry import box
    from shapely.strtree import STRtree
    fp = [p.representative_point() for p in by.get('building', [])] if 'building' in kinds else []
    fptree = STRtree(fp) if fp else None
    counts, table = {}, []
    order = sorted(cells)
    keep_empty = bool(bbox) and not no_empty
    args = (layers, hdr, keep_empty, hard if layers and layers[-1].cls == BLD[1] else None, dense)
    for cell, (data, cc, cv, pk) in zip(order, forked(args, file_job, order, workers)):
        hardened = cc.pop(('hard', 0), 0)
        for k, n in cc.items():
            counts[k] = counts.get(k, 0) + n
        if data:
            name = file_name(*cell)
            open(os.path.join(outdir, name), 'wb').write(data)
            lon0, lat0, cw, ch = cell_geo(*cell)
            nin = len(fptree.query(box(lon0, lat0, lon0 + cw, lat0 + ch), predicate='contains')) if fptree else 0
            table.append(dict(file=name, lon=round(lon0, 4), lat=round(lat0, 4), footprints=nin,
                              buildings=cc.get(BLD, 0), building_verts=cv.get(BLD, 0),
                              shapes=sum(cc.values()), verts=sum(cv.values()), bytes=len(data), hardened=hardened,
                              peak_parcel=dict(zip(('verts', 'shapes', 'row', 'col'), pk[0])) if pk else None))
            print('wrote %s %d bytes: %d footprints in, %d shapes, %d vertices%s'
                  % (name, len(data), nin, sum(cc.values()), sum(cv.values()),
                     ' (%d dense parcels)' % hardened if hardened else ''))
    print('shapes out:', ', '.join('L%d/%04x %d' % (l, c, n) for (l, c), n in sorted(counts.items())))
    if stats:
        import json
        json.dump(table, open(stats, 'w'), indent=1)


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
