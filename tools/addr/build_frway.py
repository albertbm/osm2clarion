#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""One country's motorway entrances and exits (REFER001/FRWAY<nnn>.DAT, X08-02) from OSM.

Destination > M-way Entrance/Exit lists the routes of this file and, under each, its
ramps. An area build keeps the base card's file, which knows the motorways of the card's
year. This writes the country's file anew from extract_frway.py's ramps; the header, type
block and definition region are those of the card's own file for the country.

A ramp keeps its own position. Its references are every point of the link the roads step
drew from the ramp's own OSM way (the --shapes sidecars name each link's way), the nearest
one where the way became several links; a ramp whose way is not on the card, or is a road of
the country next door, is left out.
Its ladder is that of the nearest record in the card's POI file of the country, which is
what the unit shows in brackets after the name. Ramps of one route, kind and name closer
than 300 m to one another are one entry.

The file is the whole country's while the build may cover a part of it. The card's own
records outside the rebuilt cells (--tiles) stay as they are, in their routes; those inside
a rebuilt cell go, because the strip step took their roads, and the OSM ramps stand in.

    build_frway.py OUTDIR --profile NAME --card CARD.img --ramps RAMPS.json --tiles TILE.DAT ...
                   --shapes TILE.shapes.json ...

Writes FRWAY<ordinal + 1>.DAT (packed as the card's is) and card.json naming what goes on the card.
"""
import argparse
import collections
import json
import math
import struct
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / 'addr'))
import addre_io  # noqa: E402
import clarion_bg  # noqa: E402
import clarion_profile  # noqa: E402
import fatread  # noqa: E402
import frway_io  # noqa: E402
import icode_io  # noqa: E402
import point_v5  # noqa: E402
import poi_point  # noqa: E402
import shape_index  # noqa: E402
from addr_resolve import code_rc  # noqa: E402
from build_inter import card_file, point_ll  # noqa: E402
from build_point import Ladders, StreetLadders  # noqa: E402

TWIN_M = 300
REFS_MAX = 30          # the most references of a factory record (FRWAY021)
ATTR = dict(exit=frway_io.EXIT, entrance=frway_io.ENTRANCE)


def latin(s, limit):
    """Upper-case Latin-1 as the factory stores names, cut at a word where it is too long."""
    t = point_v5.facility_text(' '.join(s.upper().split()))
    if t is None:
        return None
    if len(t) > limit:
        t = t[:limit + 1].rsplit(b' ', 1)[0][:limit]
    return t.strip()


def way_links(sidecars, ways, country=None):
    """{way id: {(parcel code, class, link id)}} of the links the roads step drew from these
    OSM ways, out of its shape sidecars (already parsed). With country only that country's
    roads: an extract reaches over the border, and those ramps are the neighbour's list's."""
    out = {}
    for side in sidecars:
        for R in side['records']:
            code = tuple(R['code'])
            for S in shape_index.own(R['shapes'], country):
                for ln in S.get('links', ()):
                    if ln.get('way') in ways:
                        out.setdefault(ln['way'], set()).add((code, S['cls'], ln['id']))
    return out


def link_points(tile_recs, la, lo, x, y, lat, links):
    """(references, parcel code) of the nearest of these links {(parcel code, class, link id)}
    to a point, in its own parcel or the eight around it: every point of the link, tag 2
    with tag 3 last, flag 0x40 on its two nodes. None when none of them is there."""
    rc = code_rc(la, lo)
    if rc is None:
        return None
    mx, my = poi_point.parcel_metres(lat)
    best = None
    for dr in (0, -1, 1):
        for dc in (0, -1, 1):
            code = clarion_bg.parcel_code(1, rc[0] + dr, rc[1] + dc)
            rec = tile_recs.get(code)
            if not rec or not any(k[0] == code for k in links):
                continue
            plain, bg = rec
            _code, g, shapes = shape_index.shapes_of(plain, bg)
            w = struct.unpack('>%dH' % (len(plain) // 2), plain)
            px, py = (x - 2048 * dc) * mx, (y - 2048 * dr) * my
            for shape, lid, qs in poi_point.shape_links(shapes):
                if (code, shape['cls'], lid) not in links:
                    continue
                for a, b in zip(qs, qs[1:]):
                    dist = poi_point.seg_dist(px, py, (w[a] & 0x7ff) * mx, (w[a + 1] & 0x7ff) * my,
                                              (w[b] & 0x7ff) * mx, (w[b + 1] & 0x7ff) * my)[0]
                    if best is None or dist < best[0]:
                        best = (dist, [q - g for q in qs], code)
    if best is None:
        return None
    _dist, vs, code = best
    if len(vs) > REFS_MAX:      # the nodes and an even pick of the points between them
        step = (len(vs) - 1) / (REFS_MAX - 1)
        vs = [vs[round(i * step)] for i in range(REFS_MAX)]
    refs = [(2, 0x40 if i in (0, len(vs) - 1) else 0, v) for i, v in enumerate(vs)]
    refs[-1] = (3,) + refs[-1][1:]
    return tuple(refs), code


def in_cells(f, boxes):
    """True where a record's point lies in one of the (lon0, lat0, lon1, lat1) boxes."""
    lat, lon = point_ll(f['lat'], f['lon'], f['xw'] & 0x7ff, f['y'])
    return any(a <= lon < c and b <= lat < d for a, b, c, d in boxes)


def build(ramps, ladder, tile_recs, links, old=(), boxes=(), limit=frway_io.NAME_MAX):
    """([(route bytes, [main record fields])], stats, skipped). links is way_links(); old the
    card's own [(route, [fields])], of which the records outside the rebuilt cells' boxes stay.
    limit: the longest name the card's file allows."""
    st, skipped, kept = collections.Counter(), [], {}
    routes: dict[bytes, list[frway_io.Ramp]] = {}
    for route, recs in old:
        stay = [f for f in recs if not in_cells(f, boxes)]
        st["the card's records outside the rebuilt cells, kept"] += len(stay)
        st["the card's records in the rebuilt cells, replaced"] += len(recs) - len(stay)
        if stay:
            routes[route] = stay
    for r in ramps:
        name = latin(r['name'], limit)
        route = r['route'].upper().encode('ascii', 'ignore')
        if not name or not route or len(route) > frway_io.ROUTE_MAX:
            skipped.append(dict(r, why='name or route number does not fit'))
            st['left out: text'] += 1
            continue
        twins = kept.setdefault((route, r['kind'], name), [])
        k = math.cos(math.radians(r['lat']))
        if any(111320 * math.hypot(r['lat'] - a, (r['lon'] - b) * k) < TWIN_M for a, b in twins):
            st['twins merged'] += 1
            continue
        la, lo, y, x = addre_io.parcel_point(r['lat'], r['lon'])
        got = link_points(tile_recs, la, lo, x, y, r['lat'], links.get(r['way'], ()))
        if got is None:
            skipped.append(dict(r, why='its way is not a road of the card'))
            st['left out: way not on the card'] += 1
            continue
        refs, (gla, glo) = got
        twins.append((r['lat'], r['lon']))
        routes.setdefault(route, []).append(frway_io.Ramp(
            name=name, levels=tuple(ladder(r['lat'], r['lon'])), attr=ATTR[r['kind']], lat=la, lon=lo, xw=0x800 | x,
            y=y, refs=refs, glat=gla, glon=glo))
        st[r['kind'] + 's'] += 1
    for recs in routes.values():
        recs.sort(key=lambda f: (f['lat'], f['y'], f['lon'], f['xw'], f['attr'], f['name']))
    return sorted(routes.items()), st, skipped


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('outdir')
    ap.add_argument('--profile', required=True)
    ap.add_argument('--card', required=True, help='the base card image')
    ap.add_argument('--ramps', required=True, help="extract_frway.py's output")
    ap.add_argument('--tiles', nargs='+', required=True, help='the rebuilt level-1 tiles, named by their cell')
    ap.add_argument('--streets', help="the addr step's street_ladders.json (a tree written anew): the ladder of the nearest addresses")
    ap.add_argument('--shapes', nargs='+', required=True, help="the roads step's sidecars of those tiles")
    a = ap.parse_args()
    P = clarion_profile.load(a.profile)
    if not P.fmt.refer_v5:
        raise SystemExit('profile %s is format %s; this writes X08-02 files only' % (P.name, P.fmt.name))
    with fatread.Fat32(a.card) as fs:
        ic, _ = card_file(fs, '/REFER001/ICODE001.DAT')
        ordinal = icode_io.iso_ordinal(ic, P.country)
        name = 'FRWAY%03d.DAT' % (ordinal + 1)
        poi, _ = card_file(fs, '/REFER001/POINT%03d.DAT' % (ordinal + 1))
        try:
            factory, packed = card_file(fs, '/REFER001/' + name)
        except FileNotFoundError:
            raise SystemExit('the card has no %s to take the frame layout from' % name)
    template = frway_io.Frway(factory)
    if template.area != ordinal:
        raise SystemExit('%s on the card is area %d, not ordinal %d' % (name, template.area, ordinal))
    if frway_io.assemble(template, template.routes, P.fmt.deflate) != factory:
        raise SystemExit("%s on the card does not come back byte for byte from what this reads of it; "
                         "its layout is one this does not write" % name)
    fields = [point_v5.parse_name_record(r) for r in point_v5.Point(poi).names]
    ramps = json.load(open(a.ramps))
    ways, links = {r['way'] for r in ramps}, {}
    for p in a.shapes:           # one at a time: a sidecar is hundreds of megabytes
        with open(p) as f:
            links.update(way_links([json.load(f)], ways, P.country))
    boxes = [clarion_profile.cell_box(Path(t).name.split('.')[0]) for t in a.tiles]
    ladders = StreetLadders(a.streets) if a.streets else Ladders(fields)
    routes, st, skipped = build(ramps, ladders, poi_point.road_tile_records(a.tiles), links,
                                template.routes, boxes, frway_io.name_limit(template.df))
    if not routes:
        raise SystemExit('no ramp lands on a road of these tiles')
    out = frway_io.assemble(template, routes, P.fmt.deflate)
    back = frway_io.Frway(out)
    assert back.routes == [(n, [frway_io.numbered(f, j) for j, f in enumerate(recs)]) for n, recs in routes]

    od = Path(a.outdir)
    od.mkdir(parents=True, exist_ok=True)
    (od / name).write_bytes(out)
    files = {'REFER001/' + name: name}
    if packed:
        import card_pack
        c, i = card_pack.wrap(out)
        (od / (name + '.cmp')).write_bytes(c)
        (od / (name + '.ind')).write_bytes(i)
        files = {'REFER001/%s.%s' % (name, x): '%s.%s' % (name, x) for x in ('cmp', 'ind')}
    (od / 'card.json').write_text(json.dumps(dict(files=files, index={'REFER001:' + name: len(out)}), indent=1))
    (od / 'frway_skipped.json').write_text(json.dumps(skipped, ensure_ascii=False, indent=1))
    print('%s: area %d; %d routes (factory %d), %d records (factory %d); %s'
          % (name, ordinal, len(routes), len(template.routes), sum(len(r) for _n, r in routes),
             len(template.main_recs), ', '.join('%s %d' % kv for kv in sorted(st.items()))))
    print('routes: ' + ' '.join('%s:%d' % (n.decode(), len(r)) for n, r in routes))
    print('%s %d B (factory %d B)%s' % (name, len(out), len(factory), ', packed' if packed else ''))


if __name__ == '__main__':
    main()
