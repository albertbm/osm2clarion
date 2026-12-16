#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Charging stations from an OSM extract, for the card's REFER002 layer.

    extract_ev.py OSM.pbf OUT.json [--plugs chademo,type1,type2,schuko] [--relations ID,ID]

Takes every amenity=charging_station that a car with the given plugs can use: one with a
socket:* tag for any of them, or with no socket tag at all. A station that names only
other sockets (CCS, Tesla), or whose every socket tag says no, is left out. The default
plugs are a 2011 Leaf's: CHAdeMO for quick charging; its Type 1 inlet, which takes a
station's Type 1 cable or the car's own cable in a Type 2 or household socket. A tethered
Type 2 cable (type2_cable) does not fit it: name that in --plugs for a car with a Type 2 inlet. With --relations only stations inside those boundary relations
are taken, so one across the border does not go into this country's file.

Each station: id, lat, lon, name (name, else operator, brand or network; may be empty),
street, housenumber, postcode, phone, quick (CHAdeMO outlets) and normal (the others),
fee (true or false, where OSM says) and always (open 24/7).
Stations of bicycles and motorcycles only are left out. A node and an area within 25 m of
each other are one station mapped twice: the node stays and takes the larger outlet counts.
Two nodes, or two areas, are two stations however near.
"""
import json
import math
import sys

QUICK = ('chademo',)
DEFAULT = 'chademo,type1,type1_cable,type2,schuko,typee'
DUP_M = 25
CELLS = 2000        # merge_twins' grid: cells of 1/2000 degree, 55.6 m of latitude


def count(v):
    """A socket:* value as a count: the number, or 1 for yes and anything else that is not no."""
    v = (v or '').strip().lower()
    if v in ('', 'no', '0'):
        return 0
    try:
        return max(1, min(99, int(v.split(';')[0])))
    except ValueError:
        return 1


def station(tags, plugs):
    """(quick, normal) outlet counts, or None when the car cannot charge there."""
    if tags.get('amenity') != 'charging_station':
        return None
    if tags.get('motorcar') == 'no' or (tags.get('bicycle') in ('yes', 'designated') and tags.get('motorcar') is None
                                        and not any(k.startswith('socket:') for k in tags)):
        return None
    if tags.get('access') in ('private', 'no'):
        return None
    sockets = {k.split(':')[1]: count(v) for k, v in tags.items() if k.startswith('socket:') and k.count(':') == 1}
    if not sockets:
        return 0, max(1, count(tags.get('capacity')))
    # a socket tag that says no is a socket the station names, and has none of
    quick = sum(n for k, n in sockets.items() if k in plugs and k in QUICK)
    normal = sum(n for k, n in sockets.items() if k in plugs and k not in QUICK)
    return (quick, normal) if quick or normal else None


def metres(a, b):
    return math.hypot((a['lat'] - b['lat']) * 111195, (a['lon'] - b['lon']) * 111195 * math.cos(math.radians(a['lat'])))


def merge_twins(stations):
    """(stations kept, twins dropped). A node and an area (a way or a relation) within DUP_M
    are one station mapped twice: the node is kept, with the larger of each outlet count and
    whatever else only the area says. Distance alone never merges two nodes or two areas."""
    rank = {'n': 0, 'w': 1, 'r': 1}
    kept, cells, twins = [], {}, 0
    for s in sorted(stations, key=lambda s: (rank[s['id'][0]], s['id'])):
        cy, cx = math.floor(s['lat'] * CELLS), math.floor(s['lon'] * CELLS)
        # a longitude cell narrows with latitude: 24 m at 64 degrees north, under DUP_M
        span = math.ceil(DUP_M / (111195 / CELLS * max(math.cos(math.radians(s['lat'])), 0.01)))
        near = [q for dy in (-1, 0, 1) for dx in range(-span, span + 1) for q in cells.get((cy + dy, cx + dx), ())
                if rank[q['id'][0]] != rank[s['id'][0]] and metres(s, q) <= DUP_M]
        if near:
            q = min(near, key=lambda q: metres(s, q))
            q['quick'], q['normal'] = max(q['quick'], s['quick']), max(q['normal'], s['normal'])
            for k, v in s.items():
                if not q.get(k) and k not in ('fee', 'always'):
                    q[k] = v
            twins += 1
            continue
        kept.append(s)
        cells.setdefault((cy, cx), []).append(s)
    kept.sort(key=lambda s: (s['lat'], s['lon'], s['id']))
    return kept, twins


def main(argv):
    import osmium
    import osmium.filter
    import osmium.geom
    import shapely
    from shapely import wkb
    plugs = DEFAULT
    if '--plugs' in argv:
        i = argv.index('--plugs')
        plugs = argv[i + 1]
        del argv[i:i + 2]
    plugs = set(plugs.split(','))
    region = None
    if '--relations' in argv:
        i = argv.index('--relations')
        relations = {int(v) for v in argv[i + 1].split(',')}
        del argv[i:i + 2]
    else:
        relations = None
    src, dest = argv
    if relations:
        import osm_roads
        region = osm_roads.region(src, relations)
        shapely.prepare(region)
    outside = 0
    fab = osmium.geom.WKBFactory()
    out, skipped = [], 0

    def take(kind, oid, tags, lon, lat):
        nonlocal skipped, outside
        if region is not None and not shapely.intersects_xy(region, lon, lat):
            outside += tags.get('amenity') == 'charging_station'
            return
        got = station(tags, plugs)
        if got is None:
            skipped += tags.get('amenity') == 'charging_station'
            return
        name = tags.get('name') or tags.get('operator') or tags.get('brand') or tags.get('network') or ''
        s = dict(id='%s%d' % (kind, oid), lat=round(lat, 7), lon=round(lon, 7), name=' '.join(name.split()),
                 quick=got[0], normal=got[1])
        for k, t in (('street', 'addr:street'), ('housenumber', 'addr:housenumber'), ('postcode', 'addr:postcode'),
                     ('phone', 'phone')):
            v = tags.get(t) or (tags.get('contact:phone') if k == 'phone' else None)
            if v:
                s[k] = ' '.join(v.split(';')[0].split())
        if tags.get('fee') in ('yes', 'no'):
            s['fee'] = tags['fee'] == 'yes'
        if tags.get('opening_hours', '').replace(' ', '') == '24/7':
            s['always'] = True
        if 'street' not in s and tags.get('addr:place'):
            s['street'] = ' '.join(tags['addr:place'].split())
        out.append(s)

    class H(osmium.SimpleHandler):
        def node(self, n):
            if n.location.valid():
                take('n', n.id, {t.k: t.v for t in n.tags}, n.location.lon, n.location.lat)

        def area(self, a):
            tags = {t.k: t.v for t in a.tags}
            if tags.get('amenity') != 'charging_station':
                return
            try:
                g = wkb.loads(bytes.fromhex(fab.create_multipolygon(a)))
            except (RuntimeError, osmium.InvalidLocationError):
                return
            c = g.centroid
            take('w' if a.from_way() else 'r', a.orig_id(), tags, c.x, c.y)

    H().apply_file(src, locations=True, filters=[osmium.filter.TagFilter(('amenity', 'charging_station'))])
    kept, twins = merge_twins(out)
    with open(dest, 'w') as f:
        json.dump(kept, f, ensure_ascii=False, indent=0)
    print('stations %d: %d with quick charging, %d named; %d the car cannot use, %d mapped twice (a node and an area '
          'within %d m), %d outside the relations'
          % (len(kept), sum(1 for s in kept if s['quick']), sum(1 for s in kept if s['name']), skipped, twins, DUP_M,
             outside))


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
