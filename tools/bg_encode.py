# SPDX-License-Identifier: GPL-3.0-or-later
"""Land polygons and coastline ways into Clarion background records and a tile. Level 2 is one directory per 4x4-mesh quadrant (parcel 7.5' x 5'), level 1 one per mesh (parcel 1.875' x 1.25'); slot pair index = 2*col + 1, parcel coordinates run 0..2047."""
import math, os, struct, sys, zlib
from dataclasses import dataclass
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shapely.geometry import box, LineString, MultiLineString, Point, Polygon, MultiPolygon, GeometryCollection
from shapely.geometry.base import BaseGeometry, BaseMultipartGeometry
from shapely.ops import unary_union
import clarion_bg, clarion_format, clarion_tile, tile_header

from clarion_bg import MESH_W, MESH_H, UNITS, LEVELS, tile_cell, mesh_to_lon, mesh_to_lat, parcel_geo
ZWBITS = 13   # 8 KiB window, as in the shipped files
FMT = clarion_format.DEFAULT   # bg_tiles.use_profile sets the profile's

def parts(g: BaseGeometry) -> list[BaseGeometry]:
    """The members of a multi-part geometry, or the geometry itself."""
    return list(g.geoms) if isinstance(g, BaseMultipartGeometry) else [g]

def quant(v, v0, span):
    return max(0, min(UNITS - 1, int(round((v - v0) / span * UNITS))))

# A names entry draws only at the scales of its band bit, and each level is shown at two
# (50/100 m and 200 m, 500 m and 1 km, 2 and 4 km). Closer band first.
LABEL_BANDS = {1: (0x8000, 0x4000), 2: (0x4000, 0x1000), 3: (0x8000, 0x2000), 4: (0x8000,), 5: (0x8000,), 6: (0x8000,)}
POINT_OFFSETS = (0x34d9, 0x69b1)   # text offset of a point label (dx, dy bytes), closer band then wider
POINT_CODES = {0x68, 0x69} | set(range(0xc8, 0xd3))   # point label codes the unit draws
# The sea's name on the stock QY8 card (2017, coarse file and five tiles). Levels 1 to 3 repeat
# it on a grid, the wider band at twice the spacing and on the near band's points. The next
# name east and north, in parcels: 0.74 and 0.64 on levels 1 and 2 (1.48 and 1.28 on the wider
# band), 1.0 and 0.68 on level 3 (2.0 and 1.36).
SEA_GRID = {1: (0.74, 0.64), 2: (0.74, 0.64), 3: (1.0, 0.68)}
SEA_GRID_LEVELS = tuple(SEA_GRID)
# No stock name stands nearer to land than this, in parcel units: 42 to 44 on the near band of
# levels 1 to 3 (26,188 names), 88 to 96 on the wider band (6,642). A parcel with a strip of
# water gets no name: of the level-1 parcels under a tenth water 32 of 722 have one.
SEA_CLEAR = (45, 90)
# Levels 4 and 5 have no grid. Level 4 names the sea in 131 of its 528 parcels with water (156
# names), level 5 in 14 of 112, nearly all along a coast: 48 of the 229 level-4 parcels of open
# sea have one. A level-4 name is 117 units from land at the least, 817 at the median and 2,318
# at the 90th percentile, and the next name of the same sea is 1.33 parcels off (10th percentile;
# median 1.57). Level 5: 300 units at the median, 561 at the 90th percentile, 2.3 parcels apart;
# its nearest are on land by the record's own coarse outline, so clear is level 4's.
# clear, aim and reach are units from land, apart is parcels.
SEA_COARSE = {4: dict(clear=120, aim=820, reach=2300, apart=1.33), 5: dict(clear=120, aim=300, reach=560, apart=2.3)}
COARSE_PARCEL = {4: (2.0, 4 / 3), 5: (8.0, 16 / 3)}      # degrees

def band_labels(level, code, x, y, text, flags=0x2800, offsets=None):
    """One names entry per scale band of the level: [(type, flags, x, y, text[, offset])]."""
    assert 0 < code < 0x100, hex(code)
    out = []
    for i, band in enumerate(LABEL_BANDS[level]):
        lab = (band | code, flags, x, y, text)
        out.append(lab + (offsets[i],) if offsets else lab)
    return out

def point_labels(level, code, x, y, text):
    """A place or landmark name beside its point, in both bands of the level."""
    assert code in POINT_CODES, hex(code)
    return band_labels(level, code, x, y, text, flags=0x4800, offsets=POINT_OFFSETS)

def grid_points(lon0, lat0, w, h, sx, sy):
    """Points of a grid anchored at 0,0 that fall inside a parcel."""
    eps = 1e-9
    xs = range(math.ceil(lon0 / sx - eps), math.ceil((lon0 + w) / sx - eps))
    ys = range(math.ceil(lat0 / sy - eps), math.ceil((lat0 + h) / sy - eps))
    return [(i * sx, j * sy) for j in ys for i in xs]

def sea_labels(level, lon0, lat0, w, h, text, clear=None, points=()):
    """Sea name entries for a parcel. Levels 1 to 3 repeat the name on a grid, as the shipped
    tiles do; clear(lon, lat, dx, dy) says whether a box that far around a point holds no land.
    Levels 4 and 5 take the points of coarse_sea_points that lie in the parcel."""
    if level not in SEA_GRID:
        return [lab for lon, lat in points if lon0 <= lon < lon0 + w and lat0 <= lat < lat0 + h
                for lab in band_labels(level, 0x89, quant(lon, lon0, w), quant(lat, lat0, h), text)]
    out = []
    sx, sy = SEA_GRID[level]
    for i, band in enumerate(LABEL_BANDS[level]):
        dx, dy = SEA_CLEAR[i] * w / UNITS, SEA_CLEAR[i] * h / UNITS
        pts = [p for p in grid_points(lon0, lat0, w, h, sx * w * 2 ** i, sy * h * 2 ** i)
               if clear is None or clear(*p, dx, dy)]
        out += [(band | 0x89, 0x2800, quant(lon, lon0, w), quant(lat, lat0, h), text) for lon, lat in pts]
    return out

def clear_of(land):
    """A test for sea_labels: no land within a box around a point."""
    from shapely.prepared import prep
    pl = prep(land)
    return lambda lon, lat, dx, dy: not pl.intersects(box(lon - dx, lat - dy, lon + dx, lat + dy))

def coarse_sea_points(level, land, cover, text):
    """[(lon, lat)] where level 4 or 5 names the sea inside cover: off a coast at the distance
    stock keeps (SEA_COARSE), the names apart as stock's are, and where there is a choice with
    the whole text over water."""
    import numpy, shapely
    c, (w, h) = SEA_COARSE[level], COARSE_PARCEL[level]
    if not text or land.is_empty:
        return []
    x0, y0, x1, y1 = cover.bounds
    sx, sy = w / 4, h / 6
    cand = numpy.array([(i * sx, j * sy) for j in range(math.ceil(y0 / sy), math.ceil(y1 / sy))
                        for i in range(math.ceil(x0 / sx), math.ceil(x1 / sx))])
    if not len(cand):
        return []
    unit = numpy.array([w / UNITS, h / UNITS])
    land_u = shapely.transform(land, lambda a: a / unit)
    shapely.prepare(land_u)
    pts = cand / unit
    d = shapely.distance(shapely.points(pts), land_u)
    stretch = math.cos(math.radians(clarion_bg.LETTER_LAT)) / numpy.cos(numpy.radians(numpy.minimum(numpy.abs(cand[:, 1]), 80)))
    half = len(text) * clarion_bg.LETTER[0] / 2 * stretch
    high = clarion_bg.LETTER[1] / 2
    on_land = shapely.intersects(shapely.box(pts[:, 0] - half, pts[:, 1] - high, pts[:, 0] + half, pts[:, 1] + high), land_u)
    order = sorted((i for i in range(len(cand)) if c['clear'] <= d[i] <= c['reach']),
                   key=lambda i: (bool(on_land[i]), abs(d[i] - c['aim']), cand[i][1], cand[i][0]))
    out = []
    for i in order:
        if all(math.hypot((cand[i][0] - lon) / w, (cand[i][1] - lat) / h) >= c['apart'] for lon, lat in out):
            out.append((float(cand[i][0]), float(cand[i][1])))
    return out

def solid(p):
    """p without the holes clipping noise leaves (1e-29 deg^2 on a 1e-08 polygon): a cut can
    never remove one that small, and no_holes would recurse until the stack runs out."""
    holes = [r for r in p.interiors if Polygon(r).area > max(1e-14, p.area * 1e-9)]
    return p if len(holes) == len(p.interiors) else Polygon(p.exterior, holes)


def cut_x(p):
    """Where to cut p so its first hole opens to the outside; strictly inside the hole's span."""
    ring = p.interiors[0]
    x, (a, _, c, _) = ring.centroid.x, ring.bounds
    return x if a < x < c else (a + c) / 2


def no_holes(p):
    """Hole-free pieces of a polygon: ring_shape fills only an exterior."""
    p = solid(p)
    if not p.interiors:
        return [p]
    x = cut_x(p)
    a, b, c, d = p.bounds
    out = []
    for half in (box(a - 1, b - 1, x, d + 1), box(x, b - 1, c + 1, d + 1)):
        g = p.intersection(half)
        for q in parts(g):
            if isinstance(q, Polygon) and not q.is_empty:
                out += no_holes(q)
    return out

def densify(pts):
    """Insert points so every step fits an int8 delta."""
    out = [pts[0]]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        n = max(1, math.ceil(max(abs(x1 - x0), abs(y1 - y0)) / 127))
        for i in range(1, n + 1):
            p = (x0 + round((x1 - x0) * i / n), y0 + round((y1 - y0) * i / n))
            if p != out[-1]: out.append(p)
    return out

MAX_VERTS = 600   # shipped sea polygons never exceed 677; the unit stops filling long ones

@dataclass
class Counts:
    oversize: int = 0   # units over MAX_VERTS that shipped anyway
    dropped: int = 0    # rings under four points

COUNTS = Counts()

def to_parcel(coords, lon0, lat0, w, h, closed=False):
    """Quantise to parcel units; simplify until it fits the vertex budget."""
    from shapely.geometry import LineString, LinearRing
    units = [((lon - lon0) / w * UNITS, (lat - lat0) / h * UNITS) for lon, lat in coords]
    tol = 0.7
    while True:
        g = LinearRing(units) if closed and len(units) >= 4 else LineString(units)
        simp = list(g.simplify(tol, preserve_topology=True).coords)
        pts = [(max(0, min(UNITS - 1, round(x))), max(0, min(UNITS - 1, round(y)))) for x, y in simp]
        dedup = [pts[0]] + [p for a, p in zip(pts, pts[1:]) if p != a]
        out = densify(dedup)
        if len(out) <= MAX_VERTS or tol > 64:
            if len(out) > MAX_VERTS: COUNTS.oversize += 1   # the unit stops filling it; we ship it anyway
            return out
        tol *= 2

def ring_shape(ring, lon0, lat0, w, h, typ) -> clarion_bg.Shape | None:
    coords = list(ring.coords)
    if ring.is_ccw: coords.reverse()      # shipped sea polygons run clockwise
    pts = to_parcel(coords, lon0, lat0, w, h, closed=True)
    if pts[0] != pts[-1]: pts.append(pts[0])
    if len(pts) < 4:
        COUNTS.dropped += 1
        return None
    return clarion_bg.Shape(type=typ, ref=0xffff, pts=pts)

def line_shapes(geom, lon0, lat0, w, h, typ) -> list[clarion_bg.Shape]:
    lines: list[clarion_bg.Shape] = []
    if geom.is_empty: return lines
    for g in parts(geom):
        if isinstance(g, LineString) and len(g.coords) >= 2:
            pts = to_parcel(list(g.coords), lon0, lat0, w, h)
            if len(pts) >= 2: lines.append(clarion_bg.Shape(type=typ, ref=0xffff, pts=pts))
    return lines

def parse_labels(spec):
    """'TYPE:FLAGS:lon,lat:TEXT[:ID];...' -> [(type, flags, lon, lat, text, id)]"""
    out = []
    for item in spec.split(';'):
        if not item: continue
        parts = item.split(':')
        typ, flags = int(parts[0], 0), int(parts[1], 0); lon, lat = (float(v) for v in parts[2].split(','))
        text = parts[3]; idw = int(parts[4], 0) if len(parts) > 4 else 0x35d8
        out.append((typ, flags, lon, lat, text, idw))
    return out

def labels_in(labels, lon0, lat0, w, h):
    """Labels inside a parcel, as name_section entries with parcel coordinates."""
    out = []
    for typ, flags, lon, lat, text, idw in labels:
        if lon0 <= lon < lon0 + w and lat0 <= lat < lat0 + h:
            out.append((typ, flags, quant(lon, lon0, w), quant(lat, lat0, h), text, idw))
    return out

def name_section(labels):
    """labels: list of (type, flags, x, y, text)."""
    body = bytearray()
    for lab in labels:
        typ, flags, x, y, text = lab[:5]
        raw = text.encode('utf-8')   # shipped names are UTF-8 (VIA NICÀ)
        if len(raw) % 2: raw += b'\0'
        if flags & 0x4000:   # point labels carry a text offset (dx, dy bytes) before the length
            body += struct.pack('>HHHHHH', typ, flags, x, y, lab[5] if len(lab) > 5 else 0x35d8, len(raw)) + raw
        else:
            body += struct.pack('>HHHHH', typ, flags, x, y, len(raw)) + raw
    hdr = struct.pack('>HH', 6, len(labels)) + b'\xff\xff\x00\x00' * 5
    out = hdr + body
    while len(out) % 4: out += b'\0'
    return bytes(out)

def build_parcel_record(level, y0, x0, row, col, sea_polys, coast, labels, nlayers=26, area_polys=(), extra_layers=None,
                        icons=()) -> tuple[bytes, bytes]:
    """(y0, x0) the directory's south-west mesh, (row, col) the parcel inside it; icons are
    facility icon points [(x, y, code)] for layer 25 and the point side section."""
    L = LEVELS[level]
    if level in (4, 5):   # code units are 20'/30' (2 per mesh); parcels are 2 (level 4) or 8 (level 5) meshes
        m = {4: 2, 5: 8}[level]
        w = [0] * 22
        w[0], w[1] = clarion_bg.parcel_code(level, 2 * (y0 + m * row), 2 * (x0 + m * col))
    else:
        per_row, per_col = L['rows'] // L['dir_meshes'], L['cols'] // L['dir_meshes']
        w = [0] * 22
        w[0], w[1] = clarion_bg.parcel_code(level, y0 * per_row + row, x0 * per_col + col)
    # level 5 is 0xfa on every stock parcel inside the map's area, all-land ones too; 0xfa0 is
    # outside it (QY8 only). Level 4 is 0x3e8 throughout
    w[2] = {4: 0x3e8, 5: 0xfa}.get(level, 0x19); w[3], w[4] = L['w34']
    w[7], w[8] = 0xffff, 0
    w[13], w[14] = 0xffff, 0; w[15], w[16] = 0xffff, 0; w[17], w[18] = 0xffff, 0
    w[19], w[20] = 0, 0xffff
    layers: dict[int, clarion_bg.Group] = {}
    if area_polys: layers[0] = clarion_bg.Sub(kind=0x80, shapes=area_polys)
    if sea_polys: layers[1] = clarion_bg.Sub(kind=0x80, shapes=sea_polys)
    if coast: layers[11] = clarion_bg.Sub(kind=0x40, shapes=coast)
    for li, shapes in (extra_layers or {}).items():
        # shipped records never split a subgroup by count: one holds 676 polygons
        if shapes: layers[li] = clarion_bg.typed_group(li, 0x80, shapes) if FMT.bg_by_type else clarion_bg.Sub(kind=0x80, shapes=shapes)
    sections: dict[str, bytes] = {'names': name_section(labels)} if labels else {}   # shipped records omit it when empty
    if icons:
        layers[25] = clarion_bg.icon_layer(icons)
        sections['points'] = clarion_bg.icon_side(icons)
    # every stock level-5 record has the layer table, so an all-land one keeps it empty
    rec = clarion_bg.Record(hdr=w, nlayers=nlayers if layers or level == 5 else 0, layers=layers, sections=sections)
    plain = clarion_bg.build_record(rec)
    c = zlib.compressobj(6, zlib.DEFLATED, ZWBITS, 8)
    comp = c.compress(plain) + c.flush()
    if len(comp) % 2: comp += b'\0'      # the shipped files pad odd streams with a zero byte
    return plain, comp

def encode_level(level, y0, x0, land, coast_lines, coverage, sea_name) -> dict[int, dict[int, tuple[bytes, bytes]]]:
    """Records for one directory. Returns {row: {col: (plain, comp)}}."""
    L = LEVELS[level]
    out: dict[int, dict[int, tuple[bytes, bytes]]] = {}
    clear = clear_of(land)
    for row in range(L['rows']):
        for col in range(L['cols']):
            lon0, lat0, w, h = parcel_geo(level, y0, x0, row, col)
            rect = box(lon0, lat0, lon0 + w, lat0 + h)
            if rect.intersection(coverage).area <= 0: continue
            sea = rect.difference(land)
            sea_polys = []
            polys = parts(sea)
            for p in polys:
                if not isinstance(p, Polygon) or p.is_empty: continue
                for piece in no_holes(p):
                    s = ring_shape(piece.exterior, lon0, lat0, w, h, L['seatype'])
                    if s: sea_polys.append(s)
            coast = []
            for way in coast_lines:
                if way.intersects(rect):
                    coast += line_shapes(way.intersection(rect), lon0, lat0, w, h, L['coasttype'])
            labels = []
            if sea_polys and sea_name:
                labels = sea_labels(level, lon0, lat0, w, h, sea_name, clear)
            if not sea_polys and not coast: continue
            out.setdefault(row, {})[col] = build_parcel_record(level, y0, x0, row, col, sea_polys, coast, labels)
    return out

def make_dir(level, y0, x0, recs) -> clarion_tile.Dir:
    """A directory object for clarion_tile.write_tile."""
    L = LEVELS[level]
    body, nslots = L['body'], L['slots']
    npairs = body // 8
    def empty_pair(k):
        return b'\x7f\xff\xff\xff\x7f\xff\xff\xff' if (level == 1 and k % 2 == 0) else b'\xff' * 8
    slots: dict[int, clarion_tile.Slot] = {}
    for row, cols in sorted(recs.items()):
        pairs = [empty_pair(k) for k in range(npairs)]
        rlist: list[clarion_tile.Rec] = []
        for col, (plain, comp) in sorted(cols.items()):
            assert len(comp) % 2 == 0 and len(plain) % 2 == 0
            pairs[2 * col + 1] = struct.pack('>II', len(comp) // 2, len(plain) // 2)
            rlist.append(clarion_tile.Rec(k=2 * col + 1, raw=comp, words=len(plain) // 2))
        slots[row] = clarion_tile.Slot(body=b''.join(pairs), recs=rlist)
    empty = b''.join(empty_pair(k) for k in range(npairs))
    n = L['dir_meshes']
    return clarion_tile.Dir(kind=L['kind'], ab=L['ab'], y=y0, x=x0, typ=L['typ'], body=body, nslots=nslots, slots=slots,
                empty_bodies={i: empty for i in range(nslots) if i not in slots},
                box=(y0 + n, y0, x0, x0 + n))

def data_box_arcmin(level, dirs: list[clarion_tile.Dir]):
    lat0 = lat1 = lon0 = lon1 = None
    for D in dirs:
        recs = D.get('_recs')
        assert recs is not None     # build_tile and build_cell set it on every directory
        for row, cols in recs.items():
            for col in cols:
                a, b, w, h = parcel_geo(level, D['y'], D['x'], row, col)
                lon0 = a if lon0 is None else min(lon0, a); lon1 = a + w if lon1 is None else max(lon1, a + w)
                lat0 = b if lat0 is None else min(lat0, b); lat1 = b + h if lat1 is None else max(lat1, b + h)
    if lat0 is None or lat1 is None or lon0 is None or lon1 is None:
        raise ValueError('level %d has no populated record to take a box from' % level)
    # parcel edges are whole fractions of a minute; round the float noise off before floor and ceil
    lat1, lat0, lon0, lon1 = (round(v * 60, 6) for v in (lat1, lat0, lon0, lon1))
    return math.ceil(lat1), math.floor(lat0), math.floor(lon0), math.ceil(lon1)

def build_tile(name, template, land, coast_lines, coverage, sea_name, db_bounds=None):
    """Return tile bytes. template: bytes of a real tile whose 0x1000 header is reused."""
    yb, xb = tile_cell(name)
    dirs: dict[int, list[clarion_tile.Dir]] = {2: [], 1: []}
    for level in (2, 1):
        n = LEVELS[level]['dir_meshes']
        for y0 in range(yb, yb + 8, n):
            for x0 in range(xb, xb + 8, n):
                area = box(mesh_to_lon(x0), mesh_to_lat(y0), mesh_to_lon(x0 + n), mesh_to_lat(y0 + n))
                if area.intersection(coverage).area <= 0: continue
                recs = encode_level(level, y0, x0, land, coast_lines, coverage, sea_name)
                if not recs: continue
                D = make_dir(level, y0, x0, recs); D['_recs'] = recs
                dirs[level].append(D)
    return assemble_tile(name, template, dirs, db_bounds)

def assemble_tile(name, template, dirs: dict[int, list[clarion_tile.Dir]], db_bounds=None, data_version=None, road_section=True):
    """Header, section tables and container for directories from make_dir. With a
    template its 0x1000 header is reused; with None, tile_header writes one."""
    sec1 = clarion_tile.Section(id=1, count=0, levels=[clarion_tile.Level(level=l, typ=t, dirs=dirs.get(l, [])) for l, t in tile_header.LEVELS[1]])
    sec2 = clarion_tile.Section(id=2, count=0, levels=[clarion_tile.Level(level=l, typ=t, dirs=[]) for l, t in tile_header.LEVELS[2]])
    t = clarion_tile.Tile(header=b'', sections=[sec1, sec2] if road_section else [sec1])   # header set below
    for sec in t['sections']:
        nw, _, _ = clarion_tile.table_words(sec); sec['count'] = -(-2 * nw // 256)
    boxes = [(l, 0, data_box_arcmin(l, dirs[l])) for l in (2, 1) if dirs.get(l)]
    if template is None:
        assert db_bounds and data_version, 'an authored header needs db_bounds and data_version'
        rows = [(1, boxes)] + ([(2, [])] if road_section else [])
        t['header'] = tile_header.author(tile_header.level_groups(t), rows, db_bounds, data_version)
        return clarion_tile.write_tile(t)
    header = bytearray(template[:0x1000])
    # level table: section 1 counts, section 2 empty
    lv = struct.pack('>H', 2) + bytes([1, 6]) + b''.join(struct.pack('>BBH', l, t, c) for l, t, c in
         [(6, 0x80, 0), (5, 0x90, 0), (4, 0x91, 0), (3, 0x91, 0), (2, 0x91, len(dirs[2])), (1, 0x92, len(dirs[1]))]) \
         + bytes([2, 4]) + b''.join(struct.pack('>BBH', l, t, 0) for l, t in [(5, 0x81), (4, 0x81), (2, 0x81), (1, 0x90)])
    fill = bytes([FMT.table_fill])
    header[0x1ac:0x2ac] = fill * (0x2ac - 0x1ac)
    header[0x1ac:0x1ac + len(lv)] = lv
    bb = struct.pack('>H', 2) + bytes([1, 2]) + b''.join(struct.pack('>BB4h', *b[:2], *b[2]) for b in boxes) + bytes([2, 0])
    header[0x2ac:0x3ac] = fill * (0x3ac - 0x2ac)
    header[0x2ac:0x2ac + len(bb)] = bb
    for _si in range(len(t['sections']), min(FMT.sect_slots, 16)):
        struct.pack_into('>IH', header, 0x800 + 6 * _si, 0xffffffff, 0)
    if db_bounds:
        struct.pack_into('>hhhh', header, 0x184, *db_bounds)
        struct.pack_into('>hh', header, 0x5d0, db_bounds[1], db_bounds[2])
    t['header'] = header
    return clarion_tile.write_tile(t)

def load_geojson_lines(path):
    import json
    g = json.load(open(path))
    lines = []
    for f in g['features']:
        geom = f['geometry']
        if geom['type'] == 'LineString': lines.append(LineString(geom['coordinates']))
        elif geom['type'] == 'MultiLineString': lines += [LineString(c) for c in geom['coordinates']]
    return lines

def land_from_coastline(lines):
    """OSM coastline ways form closed rings; polygonize them."""
    from shapely.ops import linemerge, polygonize
    merged = linemerge(MultiLineString(lines))
    polys = list(polygonize(merged))
    if not polys: raise SystemExit('coastline does not form closed rings')
    return unary_union(polys)
