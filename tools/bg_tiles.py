#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Background tiles (sea and land, levels 2 and 1) for a region's cells, from an OSM coastline. Roads go in afterwards with rd_build.py; lev_* tools reuse load_land, clean_land and encode_level_fast for levels 3-6. --pois pois.json (extract_pois.py) draws facility icons at both levels."""
import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shapely.geometry import box, LineString, MultiLineString, Polygon
from shapely.ops import unary_union, linemerge, polygonize
from shapely.strtree import STRtree
from shapely.prepared import prep
import bg_encode, clarion_bg, clarion_profile
from clarion_tile import Dir
from clarion_bg import LEVELS, tile_cell, mesh_to_lon, mesh_to_lat, parcel_geo

BOUNDS = clarion_profile.EUROPE_BOUNDS
LAND = dict(clarion_profile.LAND)
SEA = ''
# extra features drawn into every level: areas (polygon, label), lines (LineString),
# points (lon, lat, text[, code]) with code 0x68 (place) unless given
MARKERS = dict(areas=[], lines=[], points=[])
LANDUSE = {'items': [], 'tree': None}   # [(polygon, layer, class)] and an STRtree, set by load_landuse
WATER_NAMES = {}                        # index into LANDUSE['items'] -> (label code, name)
NAME_SHAPES = {}                        # index -> the named water less the smaller named water inside it
NAME_CODES = {'water': 0x88, 'bay': 0x87}   # kind -> label code: lakes, and bays and fjords
SEA_ITEMS = set()                       # indexes of the items that lie in the sea (bays)
NOWHERE = box(0, 0, 0, 0)               # an empty land, for a parcel that is all sea
# Smallest lake that gets a name, per (level, band), in level-1 parcel areas. Measured on a
# shipped tile: half the lakes of that size carry the entry.
NAME_MIN = {(1, 0x8000): 0.005, (1, 0x4000): 0.04, (2, 0x4000): 1.0, (2, 0x1000): 1.0}
L1_PARCEL = clarion_bg.MESH_W / 32 * clarion_bg.MESH_H / 32   # square degrees
WATER_CLASSES = (0x014, 0x015)          # bays and rivers, lakes
LANDUSE_MIN = {1: 1e-7, 2: 4e-6}        # smallest land-use polygon drawn per level, in square degrees
POIS = {}                               # (level, row, col) -> [(x, y, code)], set by load_pois
DROPPED = dict(sea_polys=0, coastl=0, landuse=0, empty_sea_label=0)   # silent drops, counted for the build log

t0 = time.time()


def use_profile(P):
    """Install a profile's region settings. Every entry point here reads these."""
    global BOUNDS, LAND, SEA
    BOUNDS, LAND, SEA = P.bounds, P.land, P.sea
    bg_encode.FMT = P.fmt


def load_land(path):
    """Coastline ways -> (land multipolygon, ways, STRtree of ways)."""
    coast = bg_encode.load_geojson_lines(path)
    merged = linemerge(MultiLineString(coast))
    parts = bg_encode.parts(merged)
    rings = [g for g in parts if g.is_ring]
    land = unary_union(list(polygonize(rings)))
    print(f'coast ways {len(coast)}, closed rings {len(rings)}, '
          f'open pieces {len(parts) - len(rings)}, land area {land.area:.3f} deg2')
    return land, coast, STRtree(coast)


def load_landuse(path, classes=None):
    import json

    from shapely.geometry import shape
    items, names, at_sea, size = [], {}, set(), {}
    with open(path) as fh:
        feats = json.load(fh)['features']
    classes = {**clarion_bg.AREA_CLASSES, **(classes or {})}
    for f in feats:
        kind = f['properties']['kind']
        if kind not in classes:
            raise SystemExit('no area class for kind %r; pass --area-class %s=LAYER:CLASS' % (kind, kind))
        layer, cls = classes[kind]
        g = shape(f['geometry'])
        for p in bg_encode.parts(g):
            if isinstance(p, Polygon) and not p.is_empty:
                if kind in NAME_CODES and f['properties'].get('name'):
                    names[len(items)] = (NAME_CODES[kind], f['properties']['name'].upper())
                    size[len(items)] = (p.area, g.area)
                if kind == 'bay':
                    at_sea.add(len(items))
                items.append((p, layer, cls))
    WATER_NAMES.clear(); WATER_NAMES.update(names)
    SEA_ITEMS.clear(); SEA_ITEMS.update(at_sea)
    LANDUSE['items'] = items
    tree = STRtree([p for p, _, _ in items]) if items else None
    LANDUSE['tree'] = tree
    NAME_SHAPES.clear()
    if tree is not None:
        for i in names:
            poly = items[i][0]
            # a lake that is also one part of a named group of lakes keeps its own name
            inner = [items[j][0] for j in map(int, tree.query(poly))
                     if j in names and size[j] < size[i] and items[j][0].intersects(poly)]
            if inner:   # factory water shapes never overlap, so a spot carries one name
                NAME_SHAPES[i] = poly.difference(unary_union(inner))
    print(f'land use {len(items)} polygons from {path}')


def load_pois(path):
    """Facility icons from extract_pois.py, binned by level-1 and level-2 parcel."""
    import json
    with open(path) as fh:
        pois = json.load(fh)
    for p in pois:
        code = p['sub'] if p['sub'] != 0xffff else clarion_bg.ICON_CODES[p['cat']]
        for level in (1, 2):
            row, col, x, y = clarion_bg.parcel_of(level, p['lat'], p['lon'])
            POIS.setdefault((level, row, col), []).append((x, y, code))
    for v in POIS.values():
        v.sort()
    print(f'pois {len(pois)} from {path}')


def poi_icons(level, lon0, lat0):
    """The icons of the parcel whose south-west corner is (lon0, lat0)."""
    if not POIS:
        return ()
    per_lon, per_lat = clarion_bg.PARCELS_PER_DEG[level]
    return POIS.get((level, round(lat0 * per_lat), round((lon0 + 924) * per_lon)), ())


def landuse_layers(level, rect, lon0, lat0, w, h, land=None, water=None):
    """{layer: shapes} of the land use inside one parcel, outer rings only. land, when
    given, cuts woods and parks that run out over the sea to the parcel's actual land.
    Bays are cut to water, the parcel's sea, and left out where it has none; they have no
    area floor. Water (bays, lakes, rivers) keeps its holes."""
    if LANDUSE['tree'] is None:
        return {}
    prefix = LEVELS[level]['seatype'] & 0xf000
    out = {}
    for i in LANDUSE['tree'].query(rect):
        poly, layer, cls = LANDUSE['items'][i]
        if not poly.intersects(rect):
            continue
        if int(i) in SEA_ITEMS:
            if water is None:
                continue
            inter = poly.intersection(water)
        else:
            inter = poly.intersection(rect if land is None else land)
        bay = int(i) in SEA_ITEMS
        for p in bg_encode.parts(inter):
            if not isinstance(p, Polygon):
                continue
            # a bay is cut out of the sea whole, so a piece left undrawn would show as land
            if not bay and p.area < LANDUSE_MIN.get(level, 0):
                DROPPED['landuse'] += 1
                continue
            if p.is_empty:
                continue
            # an island in a bay or a lake is a hole in it, and a ring fills its holes
            for q in (bg_encode.no_holes(p) if cls in WATER_CLASSES else [p]):
                s = bg_encode.ring_shape(q.exterior, lon0, lat0, w, h, prefix | cls)
                if s:
                    out.setdefault(layer, []).append(s)
    return out


def bays_in(rect):
    """The bays that reach into a parcel as one geometry, or None."""
    if not SEA_ITEMS:
        return None
    hit = [LANDUSE['items'][i][0] for i in LANDUSE['tree'].query(rect) if int(i) in SEA_ITEMS]
    hit = [p for p in hit if p.intersects(rect)]
    return unary_union(hit) if hit else None


def water_labels(level, rect, lon0, lat0, w, h, sea=None):
    """Names of the lakes and bays in one parcel. A band's entries sit on the sea label's
    grid where the water is wide enough to hold a grid point; a smaller one gets one entry
    at a point inside it. A bay's entries stay on sea, the parcel's sea water."""
    from shapely.geometry import Point
    out = []
    tree = LANDUSE['tree']
    if tree is None or not WATER_NAMES or level not in bg_encode.LABEL_BANDS:
        return out
    for i in tree.query(rect):
        text = WATER_NAMES.get(int(i))
        if text is None:
            continue
        code, text = text
        poly = NAME_SHAPES.get(int(i), LANDUSE['items'][i][0])
        if (int(i) in SEA_ITEMS and sea is None) or not poly.intersects(rect):
            continue
        bay_sea = sea if int(i) in SEA_ITEMS and sea is not rect else None      # test each point against the parcel's sea
        for k, band in enumerate(bg_encode.LABEL_BANDS[level]):
            floor = NAME_MIN.get((level, band))
            if floor is None or poly.area < floor * L1_PARCEL:
                continue
            sx, sy = bg_encode.SEA_GRID.get(level, (1.0, 1.0))
            step = (sx * w * 2 ** k, sy * h * 2 ** k)
            x0, y0, x1, y1 = poly.bounds
            if level in bg_encode.SEA_GRID and any(
                    poly.contains(Point(p)) for p in bg_encode.grid_points(x0, y0, x1 - x0, y1 - y0, *step)):
                pts = [p for p in bg_encode.grid_points(lon0, lat0, w, h, *step) if poly.contains(Point(p))]
            else:
                rp = poly.representative_point()
                pts = [(rp.x, rp.y)] if lon0 <= rp.x < lon0 + w and lat0 <= rp.y < lat0 + h else []
                if pts and bay_sea is not None and not bay_sea.contains(rp):   # the bay's own point is on land here
                    part = poly.intersection(bay_sea)
                    pts = [part.representative_point().coords[0]] if part.area > 0 else []
            out += [(band | code, 0x2800, bg_encode.quant(lon, lon0, w), bg_encode.quant(lat, lat0, h), text)
                    for lon, lat in pts if bay_sea is None or bay_sea.contains(Point(lon, lat))]
    return out


def clean_land(land, level):
    """Land, coast lines and their index for one level; islands below the level's area
    floor are dropped and the rest simplified."""
    min_area, tol = LAND[level]
    polys = [p.simplify(tol) for p in bg_encode.parts(land)
             if p.area >= min_area]
    land2 = unary_union(polys)
    coast2 = [LineString(p.exterior.coords)
              for p in bg_encode.parts(land2) if isinstance(p, Polygon)]
    return land2, coast2, STRtree(coast2)


def encode_level_fast(level, y0, x0, land_local, coast, tree, coverage, sea=None, around=None):
    """Background records for every parcel of one directory that the coverage touches.
    around: the land with what lies just past the directory's edge, where land_local stops there."""
    if sea is None:
        sea = SEA
    L = LEVELS[level]
    out = {}
    pl = prep(land_local)
    # a sea name at the directory's edge keeps off the land of the next one too
    near = land_local if around is None else around
    clear = bg_encode.clear_of(near)
    named = bg_encode.coarse_sea_points(level, land_local, coverage, sea) if level in bg_encode.SEA_COARSE else ()
    for row in range(L['rows']):
        for col in range(L['cols']):
            lon0, lat0, w, h = parcel_geo(level, y0, x0, row, col)
            rect = box(lon0, lat0, lon0 + w, lat0 + h)
            if rect.intersection(coverage).area <= 0:
                continue
            sea_polys, coastl, labels = [], [], []
            area_polys, extra_lines, extra_labels = [], [], []
            for poly, text in MARKERS['areas']:
                if not poly.intersects(rect):
                    continue
                inter = poly.intersection(rect)
                for p in bg_encode.parts(inter):
                    if isinstance(p, Polygon) and not p.is_empty:
                        shp = bg_encode.ring_shape(p.exterior, lon0, lat0, w, h, L['areatype'])
                        if shp:
                            area_polys.append(shp)
            for ln in MARKERS['lines']:
                if ln.intersects(rect):
                    extra_lines += bg_encode.line_shapes(ln.intersection(rect), lon0, lat0, w, h, L['coasttype'])
            for plon, plat, text, *code in MARKERS['points']:
                if lon0 <= plon < lon0 + w and lat0 <= plat < lat0 + h:
                    extra_labels += bg_encode.point_labels(level, code[0] if code else 0x68,
                                                           bg_encode.quant(plon, lon0, w),
                                                           bg_encode.quant(plat, lat0, h), text)
            icons = poi_icons(level, lon0, lat0)
            if not pl.intersects(rect):
                wet = rect if SEA_ITEMS else None
                extra = landuse_layers(level, rect, lon0, lat0, w, h, NOWHERE, wet) if SEA_ITEMS else {}
            elif pl.contains(rect):
                wet = None
                extra = landuse_layers(level, rect, lon0, lat0, w, h)
            else:
                wet = rect.difference(land_local) if SEA_ITEMS else None
                extra = landuse_layers(level, rect, lon0, lat0, w, h, land_local.intersection(rect), wet)
            extra_labels += water_labels(level, rect, lon0, lat0, w, h, wet)
            bays = bays_in(rect)
            # a bay has its own name, so the sea's keeps as clear of it as of land
            off = clear if bays is None else bg_encode.clear_of(unary_union([near.intersection(rect.buffer(w)), bays]))
            if not pl.intersects(rect) and bays is None:          # open sea
                sea_polys = [clarion_bg.Shape(type=L['seatype'], ref=0xffff,
                                              pts=bg_encode.densify([(0, 0), (0, 2047), (2047, 2047), (2047, 0), (0, 0)]))]
                labels = bg_encode.sea_labels(level, lon0, lat0, w, h, sea, off, named)
                if not sea: DROPPED['empty_sea_label'] += 1
            elif pl.contains(rect):
                # all land: header-only record, so every parcel exists
                out.setdefault(row, {})[col] = bg_encode.build_parcel_record(
                    level, y0, x0, row, col, [], extra_lines, extra_labels, area_polys=area_polys, extra_layers=extra,
                    icons=icons)
                continue
            else:
                water = rect.difference(land_local)
                if bays is not None:             # a bay has its own shape and name, as shipped
                    water = water.difference(bays)
                polys = [p for p in bg_encode.parts(water)
                         if isinstance(p, Polygon) and not p.is_empty]
                for p in polys:
                    for piece in bg_encode.no_holes(p):
                        s = bg_encode.ring_shape(piece.exterior, lon0, lat0, w, h, L['seatype'])
                        if s:
                            sea_polys.append(s)
                pieces = []
                for i in tree.query(rect):
                    inter = coast[i].intersection(rect)
                    if inter.is_empty:
                        continue
                    pieces += [g for g in bg_encode.parts(inter)
                               if g.geom_type == 'LineString']
                if pieces:
                    merged = linemerge(MultiLineString(pieces)) if len(pieces) > 1 else pieces[0]
                    coastl = bg_encode.line_shapes(merged, lon0, lat0, w, h, L['coasttype'])
                # A group holds at most 255 shapes: keep the largest.
                if len(sea_polys) > 255: DROPPED['sea_polys'] += len(sea_polys) - 255
                if len(coastl) > 255: DROPPED['coastl'] += len(coastl) - 255
                sea_polys = sorted(sea_polys, key=lambda s: -len(s['pts']))[:255]
                coastl = sorted(coastl, key=lambda s: -len(s['pts']))[:255]
                if polys:
                    labels = bg_encode.sea_labels(level, lon0, lat0, w, h, sea, off, named)
                    if not sea: DROPPED['empty_sea_label'] += 1
            out.setdefault(row, {})[col] = bg_encode.build_parcel_record(
                level, y0, x0, row, col, sea_polys, coastl + extra_lines,
                labels + extra_labels, area_polys=area_polys, extra_layers=extra, icons=icons)
    return out


EDGE = 0.1      # of a directory's width: more than a sea name keeps off land


def build_cell(name, land, coast, tree, template, bounds=None, data_version=None, road_section=True):
    pland = prep(land)
    yb, xb = tile_cell(name)
    cell = box(mesh_to_lon(xb), mesh_to_lat(yb), mesh_to_lon(xb + 8), mesh_to_lat(yb + 8))
    dirs: dict[int, list[Dir]] = {2: [], 1: []}
    for level in (2, 1):
        parcels = 0
        n = LEVELS[level]['dir_meshes']
        for y0 in range(yb, yb + 8, n):
            for x0 in range(xb, xb + 8, n):
                area = box(mesh_to_lon(x0), mesh_to_lat(y0), mesh_to_lon(x0 + n), mesh_to_lat(y0 + n))
                land_local = land.intersection(area) if pland.intersects(area) else box(0, 0, 0, 0).buffer(0)
                edge = area.buffer(EDGE * (area.bounds[2] - area.bounds[0]))
                around = land.intersection(edge) if pland.intersects(edge) else land_local
                recs = encode_level_fast(level, y0, x0, land_local, coast, tree, cell, around=around)
                if not recs:
                    continue
                D = bg_encode.make_dir(level, y0, x0, recs)
                D['_recs'] = recs
                dirs[level].append(D)
                parcels += sum(len(c) for c in recs.values())
        print(f'  {name} level {level}: {len(dirs[level])} dirs, {parcels} parcels, {time.time()-t0:.0f}s')
    return bg_encode.assemble_tile(name, template, dirs, bounds or BOUNDS, data_version, road_section)


def main():
    argv = sys.argv[1:]
    P = clarion_profile.take_arg(argv)
    use_profile(P)
    coast_path = P.coastline
    if '--coastline' in argv:
        i = argv.index('--coastline'); coast_path = argv[i + 1]; del argv[i:i + 2]
    version = None
    if '--data-version' in argv:
        i = argv.index('--data-version'); version = argv[i + 1]; del argv[i:i + 2]
    classes = {}
    while '--area-class' in argv:
        i = argv.index('--area-class'); kind, lc = argv[i + 1].split('='); del argv[i:i + 2]
        classes[kind] = (int(lc.split(':')[0]), int(lc.split(':')[1], 16))
    if '--landuse' in argv:
        i = argv.index('--landuse'); load_landuse(argv[i + 1], classes); del argv[i:i + 2]
    if '--pois' in argv:
        i = argv.index('--pois'); load_pois(argv[i + 1]); del argv[i:i + 2]
    road_section = '--no-road-section' not in argv
    if not road_section:
        argv.remove('--no-road-section')
    if version is None:
        template, outdir, cells = argv[0], argv[1], argv[2:]
    else:
        template, outdir, cells = None, argv[0], argv[1:]
    cells = cells or P.cells
    if not cells:
        raise SystemExit('no cells: give them on the command line or in a profile')
    if not coast_path:
        raise SystemExit('no coastline: set source.coastline in the profile')
    land, coast, tree = load_land(coast_path)
    tmpl = open(template, 'rb').read() if template else None
    os.makedirs(outdir, exist_ok=True)
    for name in cells:
        tile = build_cell(name, land, coast, tree, tmpl, P.bounds, version, road_section)
        open(f'{outdir}/{name}.DAT', 'wb').write(tile)
        print(name, len(tile), 'bytes')
    dropped = dict(DROPPED, oversize_rings=bg_encode.COUNTS.oversize, short_rings=bg_encode.COUNTS.dropped)
    if any(dropped.values()):
        print('dropped silently:', ', '.join(f'{k} {v}' for k, v in dropped.items() if v))


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main()
