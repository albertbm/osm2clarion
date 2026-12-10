#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""One country's motorway entrances and exits (REFER001/FRWAY<nnn>.DAT, X08-02) from OSM.

Destination > M-way Entrance/Exit lists the routes of this file and, under each, its
ramps. An area build keeps the base card's file, which knows the motorways of the card's
year. This writes the country's file anew from extract_frway.py's ramps; the header, type
block and definition region are those of the card's own file for the country.

A ramp keeps its own position. Its references are every point of the nearest link in its
level-1 parcel or the eight around it; one with no road within 50 m is left out, which
is what drops the ramps of the neighbouring countries an extract carries. Its ladder is
that of the nearest record in the card's POI file of the country, which is what the unit
shows in brackets after the name. Ramps of one route, kind and name closer than 300 m to
one another are one entry.

    build_frway.py OUTDIR --profile NAME --card CARD.img --ramps RAMPS.json --tiles TILE.DAT ...

Writes FRWAY<ordinal + 1>.DAT (packed as the card's is) and card.json naming what goes on the card.
"""
import argparse
import collections
import json
import math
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
from build_inter import card_file  # noqa: E402
from build_point import Ladders  # noqa: E402

TWIN_M = 300
ON_ROAD_M = 50        # a ramp farther than this from any road of the card is one the card does not draw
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


def link_points(tile_recs, la, lo, x, y, lat):
    """(references, parcel code) of the link nearest a point, in its own parcel or the eight
    around it: every point of the link, tag 2 with tag 3 last, flag 0x40 on its two nodes."""
    import struct
    rc = code_rc(la, lo)
    mx, my = poi_point.parcel_metres(lat)
    best = None
    for dr in (0, -1, 1):
        for dc in (0, -1, 1):
            code = clarion_bg.parcel_code(1, rc[0] + dr, rc[1] + dc)
            rec = tile_recs.get(code)
            if not rec:
                continue
            plain, bg = rec
            _code, g, shapes = shape_index.shapes_of(plain, bg)
            w = struct.unpack('>%dH' % (len(plain) // 2), plain)
            px, py = (x - 2048 * dc) * mx, (y - 2048 * dr) * my
            for _shape, _lid, qs in poi_point.shape_links(shapes):
                for a, b in zip(qs, qs[1:]):
                    dist = poi_point.seg_dist(px, py, (w[a] & 0x7ff) * mx, (w[a + 1] & 0x7ff) * my,
                                              (w[b] & 0x7ff) * mx, (w[b + 1] & 0x7ff) * my)[0]
                    if best is None or dist < best[0]:
                        best = (dist, [q - g for q in qs], code)
    if best is None:
        return None
    dist, vs, code = best
    if dist > ON_ROAD_M:
        return None
    if len(vs) > REFS_MAX:      # the nodes and an even pick of the points between them
        step = (len(vs) - 1) / (REFS_MAX - 1)
        vs = [vs[round(i * step)] for i in range(REFS_MAX)]
    refs = [(2, 0x40 if i in (0, len(vs) - 1) else 0, v) for i, v in enumerate(vs)]
    refs[-1] = (3,) + refs[-1][1:]
    return tuple(refs), code


def build(ramps, ladder, tile_recs):
    """([(route bytes, [main record fields])], stats, skipped)."""
    st, skipped, routes, kept = collections.Counter(), [], {}, {}
    for r in ramps:
        name = latin(r['name'], frway_io.NAME_MAX)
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
        got = link_points(tile_recs, la, lo, x, y, r['lat'])
        if got is None:
            skipped.append(dict(r, why='no road of the card within %d m' % ON_ROAD_M))
            st['left out: no road'] += 1
            continue
        refs, (gla, glo) = got
        twins.append((r['lat'], r['lon']))
        routes.setdefault(route, []).append(dict(
            name=name, levels=ladder(r['lat'], r['lon']), attr=ATTR[r['kind']], lat=la, lon=lo, xw=0x800 | x, y=y,
            refs=refs, glat=gla, glon=glo))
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
    ap.add_argument('--tiles', nargs='+', required=True)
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
    fields = [point_v5.parse_name_record(r) for r in point_v5.Point(poi).names]
    routes, st, skipped = build(json.load(open(a.ramps)), Ladders(fields), poi_point.road_tile_records(a.tiles))
    if not routes:
        raise SystemExit('no ramp lands on a road of these tiles')
    out = frway_io.assemble(template, routes, P.fmt.deflate)
    back = frway_io.Frway(out)
    assert [(n, len(r)) for n, r in back.routes] == [(n, len(r)) for n, r in routes]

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
