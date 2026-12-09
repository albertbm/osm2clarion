#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Charging stations from an OSM extract, for the card's REFER002 layer.

    extract_ev.py OSM.pbf OUT.json [--plugs chademo,type2,type1,schuko]

Takes every amenity=charging_station that a car with the given plugs can use: one with a
socket:* tag for any of them, or with no socket tag at all. A station that names only
other sockets (CCS, Tesla) is left out. The default plugs are a 2011 Leaf's: CHAdeMO for
quick charging; Type 1 on the car, and Type 2 or a household socket by cable.

Each station: id, lat, lon, name (name, else operator, brand or network; may be empty),
street, housenumber, postcode, phone, quick (CHAdeMO outlets) and normal (the others),
fee (true or false, where OSM says) and always (open 24/7).
Stations of bicycles and motorcycles only are left out. Twins within 25 m keep the node.
"""
import json
import math
import sys

QUICK = ('chademo',)
DEFAULT = 'chademo,type2,type2_cable,type1,type1_cable,schuko,typee'
DUP_M = 25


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
    sockets = {k: n for k, n in sockets.items() if n}
    if not sockets:
        return 0, max(1, count(tags.get('capacity')))
    quick = sum(n for k, n in sockets.items() if k in plugs and k in QUICK)
    normal = sum(n for k, n in sockets.items() if k in plugs and k not in QUICK)
    return (quick, normal) if quick or normal else None


def main(argv):
    import osmium
    from shapely import wkb
    plugs = DEFAULT
    if '--plugs' in argv:
        i = argv.index('--plugs')
        plugs = argv[i + 1]
        del argv[i:i + 2]
    plugs = set(plugs.split(','))
    src, dest = argv
    fab = osmium.geom.WKBFactory()
    out, skipped = [], 0

    def take(kind, oid, tags, lon, lat):
        nonlocal skipped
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
    rank = {'n': 0, 'w': 1, 'r': 2}
    kept, cells, twins = [], {}, 0
    for s in sorted(out, key=lambda s: (rank[s['id'][0]], s['id'])):
        cy, cx = int(s['lat'] * 2000), int(s['lon'] * 2000)
        near = (q for dy in (-1, 0, 1) for dx in (-1, 0, 1) for q in cells.get((cy + dy, cx + dx), ()))
        if any(math.hypot((s['lat'] - q['lat']) * 111195,
                          (s['lon'] - q['lon']) * 111195 * math.cos(math.radians(s['lat']))) <= DUP_M for q in near):
            twins += 1
            continue
        kept.append(s)
        cells.setdefault((cy, cx), []).append(s)
    kept.sort(key=lambda s: (s['lat'], s['lon'], s['id']))
    with open(dest, 'w') as f:
        json.dump(kept, f, ensure_ascii=False, indent=0)
    print('stations %d: %d with quick charging, %d named; %d the car cannot use, %d twins within %d m'
          % (len(kept), sum(1 for s in kept if s['quick']), sum(1 for s in kept if s['name']), skipped, twins, DUP_M))


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
