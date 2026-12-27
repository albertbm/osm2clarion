#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Facility icons on the map of an area build (QY7 x08-02): restaurants, hotels, hospitals,
rest areas, and chain outlets with their own icon code.

The map draws a layer-25 point of type 0x00ff whose 12-byte side entry carries 0x2000|code;
the unit looks the code up in BICON001.DAT (binary search on code & 0x1fff) and draws that
PNG, or the kind's generic icon when the code has no entry. Only the kinds of Settings >
Navigation > Landmark Icons are drawn (restaurant, hotel, rest area, hospital, charging);
petrol stations and shops never are, whatever their code. So a chain outside those kinds
can show only under a code of one of them, which the profile chooses.

    map_icons.py extract poland.osm.pbf icons.json [--chains chains.json] [--bbox LON0,LAT0,LON1,LAT1]
        [--relations ID,ID --boundary-out boundary.wkb] [--plain restaurant,hotel,hospital,rest_area,fuel]
    map_icons.py write icons.json TILEDIR OUTDIR [--format x08-02] [--boundary boundary.wkb]
        [--plain restaurant,hotel,hospital,rest_area,fuel]

--relations keeps only the objects inside those boundary relations and --boundary-out
saves that boundary; with --boundary the write drops the card's own icons inside it first,
those of the kinds drawn from OSM (KIND_CODES): the 2011 restaurants and hotels would stay
next to OSM's. One boundary serves both, so across the border the card's icons stay and
OSM's are not added. An icon of another kind (a petrol station or a dealer emblem in the
fuel range, unless 'fuel' is drawn) stays where it is.

chains.json (or the profile's [icons] chains) is a list of {"brand": ..., "code": ...}: an
object whose brand= (or, without one, name=) is that brand or starts with it plus a space
gets that code, whatever its kind. Needs osmium and shapely for extract.
"""
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_bg as cb
import clarion_tile

RESTAURANT, HOTEL, HOSPITAL, REST_AREA, FUEL = 0x384, 0xdac, 0x7d0, 0xcc8, 0x190   # the kinds' generic codes
KEYS = ('amenity', 'tourism', 'healthcare', 'highway', 'shop', 'brand', 'operator')
# Icons one parcel record takes at most, by level (chains and big kinds first): the most one
# record of the 2011 EU card (QSD-309-101) holds, 1,553 on level 1 (Barcelona) and 4,054 on
# level 2 (Paris and Barcelona), counted over its 47 tiles.
PER_RECORD = {1: 1553, 2: 4054}
# The codes of each kind, as the unit's Landmark Icons setting groups them (EU 2011 Navi.exe):
# what the card's own icons of a kind carry, brand logos included.
KIND_CODES = {'fuel': [(400, 499)], 'restaurant': [(900, 1099), (2324, 2324)], 'hotel': [(3500, 3699), (2204, 2204)],
              'hospital': [(2000, 2099)], 'rest_area': [(3272, 3272)]}


def fold(s):
    return ' '.join((s or '').casefold().split())


def has(value, want):
    """A chain entry's tag test: "*" any value, a list any of its values, else that value."""
    if want == '*':
        return value is not None
    return value in want if isinstance(want, list) else value == want


def chain_code(tags, chains):
    """The code of the first chain whose brand matches brand=, operator= or name= (in that
    order), or None. Any other key of a chain entry is a tag the object must have with that
    value ("*": any value, a list: one of them), e.g. {"brand": "Max", "code": 960,
    "amenity": "fast_food"} or {"brand": "Lidl", "code": 422, "shop": "*"}."""
    for key in ('brand', 'operator', 'name'):
        v = fold(tags.get(key))
        if not v:
            continue
        for c in chains:
            b = fold(c['brand'])
            if (v == b or v.startswith(b + ' ')) and all(
                    has(tags.get(k), want) for k, want in c.items() if k not in ('brand', 'code')):
                return c['code']
    return None


PLAIN = ('restaurant', 'hotel', 'hospital', 'rest_area')   # generic kinds drawn by default


def classify(tags, chains=(), plain=PLAIN):
    """(code, rank) of an object's map icon, or None. rank 0 = a chain (or a hotel of a chain
    the card has a logo for), 1 = hospital, rest area, hotel or petrol station, 2 = an ordinary
    restaurant: the order a full record keeps them in, and only ranks 0 and 1 go on level 2.
    plain: the generic kinds to draw besides the chains; 'fuel' (0x190) only for a card whose
    Navi.exe draws the fuel range (OSM2Leaf tools/landmark_kinds.py)."""
    code = chain_code(tags, chains) if chains else None
    if code is not None:
        return code, 0
    a, t = tags.get('amenity'), tags.get('tourism')
    if t in ('hotel', 'motel', 'guest_house', 'hostel'):
        import clarion_format, extract_pois
        if clarion_format.MARKET == 'usa':      # that card's chain codes are its own (3516 is LA QUINTA INN)
            sub = extract_pois.brand_code(tags, extract_pois.NA_CHAINS, extract_pois.CHAIN_OTHERS)
        else:
            sub = extract_pois.chain_code(tags.get('brand'))     # the card's own hotel chain logos
        if sub != extract_pois.CHAIN_OTHERS:
            return sub, 0
        return (HOTEL, 1) if 'hotel' in plain and t in ('hotel', 'motel') else None
    if a == 'hospital' or tags.get('healthcare') == 'hospital':
        return (HOSPITAL, 1) if 'hospital' in plain else None
    if tags.get('highway') in ('rest_area', 'services'):
        return (REST_AREA, 1) if 'rest_area' in plain else None
    if a in ('restaurant', 'fast_food', 'cafe'):
        return (RESTAURANT, 2) if 'restaurant' in plain else None
    if a == 'fuel':
        return (FUEL, 1) if 'fuel' in plain else None
    return None


def kind_of(code):
    """The Landmark Icons kind an icon code belongs to, or None."""
    code &= 0x1fff
    return next((k for k, spans in KIND_CODES.items() if any(a <= code <= b for a, b in spans)), None)


def replaced_kinds(plain=PLAIN):
    """The kinds whose card icons make way: those drawn from OSM. Hotels always are (a hotel
    of a chain the card has a logo for is drawn whatever `plain` says)."""
    return set(plain) | {'hotel'}


def extract(src, dest, chains=(), bbox=None, plain=PLAIN, region=None):
    """region: a shapely geometry outside which nothing is taken."""
    import osmium
    import osmium.filter
    import osmium.geom
    import shapely
    from shapely import wkb
    fab = osmium.geom.WKBFactory()
    out = []
    if region is not None:
        shapely.prepare(region)

    def take(oid, tags, lon, lat):
        if bbox and not (bbox[0] <= lon <= bbox[2] and bbox[1] <= lat <= bbox[3]):
            return
        if region is not None and not shapely.intersects_xy(region, lon, lat):
            return
        got = classify(tags, chains, plain)
        if got:
            out.append(dict(id=oid, code=got[0], rank=got[1], lat=round(lat, 7), lon=round(lon, 7)))

    class H(osmium.SimpleHandler):
        def node(self, n):
            if n.location.valid():
                take('n%d' % n.id, {t.k: t.v for t in n.tags}, n.location.lon, n.location.lat)

        def area(self, a):
            tags = {t.k: t.v for t in a.tags}
            if classify(tags, chains, plain) is None:
                return
            try:
                c = wkb.loads(bytes.fromhex(fab.create_multipolygon(a))).centroid
            except (RuntimeError, osmium.InvalidLocationError):
                return
            take('%s%d' % ('w' if a.from_way() else 'r', a.orig_id()), tags, c.x, c.y)

    H().apply_file(src, locations=True, filters=[osmium.filter.KeyFilter(*KEYS)])
    out = dedupe(out)
    out.sort(key=lambda p: (p['rank'], p['lat'], p['lon'], p['id']))
    with open(dest, 'w') as f:
        json.dump(out, f, indent=0)
    per = {}
    for p in out:
        per[p['code']] = per.get(p['code'], 0) + 1
    print('map icons %d: %s' % (len(out), ', '.join('0x%x %d' % kv for kv in sorted(per.items()))))
    return out


def dedupe(icons, metres=30):
    """A node and the building around it with one code are one icon (the node wins)."""
    rank = {'n': 0, 'w': 1, 'r': 2}
    cells, kept = {}, []
    step = metres / 111195
    for p in sorted(icons, key=lambda p: (rank[p['id'][0]], p['id'])):
        cy, cx = int(p['lat'] / step), int(p['lon'] / step)
        near = (q for dy in (-1, 0, 1) for dx in (-1, 0, 1) for q in cells.get((cy + dy, cx + dx), ()))
        if any(q['code'] == p['code'] for q in near):
            continue
        kept.append(p)
        cells.setdefault((cy, cx), []).append(p)
    return kept


def place(rec, icons, lon0, lat0, w, h, level):
    """Add the icons inside one parcel to a parsed record; returns how many went in."""
    mine = [p for p in icons if lon0 <= p['lon'] < lon0 + w and lat0 <= p['lat'] < lat0 + h
            and (level == 1 or p['rank'] < 2)]
    mine.sort(key=lambda p: p['rank'])
    mine = mine[:PER_RECORD[level]]
    for p in mine:
        x = max(0, min(2047, round((p['lon'] - lon0) / w * 2048)))
        y = max(0, min(2047, round((p['lat'] - lat0) / h * 2048)))
        cb.add_point(rec, cb.ICON, x, y, side=cb.emblem_entry(p['code']))
    return len(mine)


def strip_icons(rec, inside, lon0, lat0, w, h, kinds=None):
    """Drop the card's own facility icons (0x00ff points with a side entry) of the given
    kinds (KIND_CODES; None: replaced_kinds()) where inside(lon, lat) holds, and close the
    gaps in the point side section; icons of other kinds and other indexed points (cameras)
    keep their entries. Returns how many went."""
    import struct
    kinds = replaced_kinds() if kinds is None else kinds
    g = rec['layers'].get(25)
    if g is None or 'shapes' not in g or g.get('more'):
        return 0
    sec = rec['sections'].get('points', b'')
    starts = sorted({sh['idx'] for sh in g['shapes'] if 'idx' in sh})
    ends = dict(zip(starts, starts[1:] + [len(sec) // 2]))

    def gone(sh):
        if sh['type'] != cb.ICON or 'idx' not in sh:
            return False
        if kind_of(struct.unpack_from('>H', sec, 2 * sh['idx'] + 8)[0]) not in kinds:
            return False
        x, y = sh['pts'][0]
        return inside(lon0 + x / 2048 * w, lat0 + (y & 0x7fff) / 2048 * h)
    drop = [sh for sh in g['shapes'] if gone(sh)]
    if not drop:
        return 0
    keep = [sh for sh in g['shapes'] if not gone(sh)]
    new, moved = b'', {}
    for sh in keep:
        if 'idx' in sh:
            i = sh['idx']
            if i not in moved:
                moved[i] = len(new) // 2
                new += sec[2 * i:2 * ends[i]]
            sh['idx'] = moved[i]
    g['shapes'] = keep
    rec['sections']['points'] = new
    return len(drop)


def write_icons_area(icons, tiledir, outdir, fmt, levels=(1, 2), boundary=None, kinds=None):
    """Icons onto every B*.DAT of tiledir, written to outdir (touched tiles only). boundary:
    a shapely geometry inside which the card's own icons of `kinds` (strip_icons) are
    dropped first. Returns {tile: icons placed}."""
    import bg_osm
    inside = touched = None
    if boundary is not None:
        import shapely
        from shapely.geometry import box
        shapely.prepare(boundary)
        inside = lambda lon, lat: shapely.contains_xy(boundary, lon, lat)
        touched = lambda lon0, lat0, w, h: boundary.intersects(box(lon0, lat0, lon0 + w, lat0 + h))
    os.makedirs(outdir, exist_ok=True)
    report, dropped = {}, {}
    for f in sorted(glob.glob(os.path.join(tiledir, 'B*.DAT'))):
        if f.endswith('.nosec4.DAT'):
            continue
        name = os.path.basename(f)
        t = clarion_tile.read_tile(open(f, 'rb').read())
        n = 0
        for level, (lon0, lat0, w, h), plain, store in bg_osm.tile_parcels(t, fmt):
            if level not in levels:
                continue
            touches = touched is not None and touched(lon0, lat0, w, h)
            if not touches and not any(lon0 <= p['lon'] < lon0 + w and lat0 <= p['lat'] < lat0 + h for p in icons):
                continue
            rec = cb.parse_record(plain)
            gone = strip_icons(rec, inside, lon0, lat0, w, h, kinds) if touches else 0
            k = place(rec, icons, lon0, lat0, w, h, level)
            if k or gone:
                store(cb.build_record(rec))
                n += k
                dropped[name] = dropped.get(name, 0) + gone
        if n or dropped.get(name):
            open(os.path.join(outdir, name), 'wb').write(clarion_tile.write_tile(t))
            report[name] = n
    if dropped:
        print('card icons dropped inside the boundary: %s' % ', '.join('%s %d' % kv for kv in sorted(dropped.items())))
    return report


def load_boundary(path):
    """The area boundary extract --boundary-out saved."""
    from shapely import wkb
    with open(path, 'rb') as f:
        return wkb.loads(f.read())


def main(argv):
    def opt(name, default=None):
        if name in argv:
            i = argv.index(name)
            v = argv[i + 1]
            del argv[i:i + 2]
            return v
        return default
    chains = opt('--chains')
    chains = json.load(open(chains)) if chains else []
    bbox = opt('--bbox')
    bbox = [float(v) for v in bbox.split(',')] if bbox else None
    fmt_name = opt('--format', 'x08-02')
    boundary = opt('--boundary')
    plain = opt('--plain')
    plain = tuple(k for k in plain.split(',') if k) if plain is not None else PLAIN
    relations = opt('--relations')
    boundary_out = opt('--boundary-out')
    if argv[:1] == ['extract'] and len(argv) == 3:
        region = None
        if relations:
            import osm_roads
            region = osm_roads.region(argv[1], {int(v) for v in relations.split(',')})
            if boundary_out:
                from shapely import wkb
                with open(boundary_out, 'wb') as f:
                    f.write(wkb.dumps(region))
        extract(argv[1], argv[2], chains, bbox, plain, region)
    elif argv[:1] == ['write'] and len(argv) == 4:
        import clarion_format
        report = write_icons_area(json.load(open(argv[1])), argv[2], argv[3], clarion_format.get(fmt_name),
                                  boundary=load_boundary(boundary) if boundary else None, kinds=replaced_kinds(plain))
        print('icons placed: %s' % ', '.join('%s %d' % kv for kv in sorted(report.items())))
    else:
        raise SystemExit(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
