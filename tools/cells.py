#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Which cells of a card an extract covers, and which other countries share them.

    cells.py EXTRACT.osm.pbf TILES.txt [--index FILE]

TILES.txt lists the card's tile names, one a line. The extract's header bbox gives the cells
(the sea around a country adds cells with no land; see `trim` for a country's own boxes).
With --index, the other Geofabrik countries whose areas reach those cells are listed.
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_profile
import doctor
import geofab


def bbox_of(path):
    """(lon_min, lat_min, lon_max, lat_max) from the pbf header; ValueError when it has none."""
    box = doctor.pbf_header(path)['bbox']
    if box is None:
        raise ValueError('%s has no bounding box in its header' % path)
    return box


def as_box(b):
    """The lon_min/lon_max/lat_min/lat_max table a profile uses, from a bbox tuple."""
    return {'lon_min': b[0], 'lat_min': b[1], 'lon_max': b[2], 'lat_max': b[3]}


def cells_for_bbox(bbox, tiles, boxes=None):
    """Tiles the bbox touches, or the profile-style `boxes` when given in its place."""
    return clarion_profile.cells_for(boxes or [as_box(bbox)], tiles)


def trim(cells, drop):
    """cells without the ones in drop: empty sea a person has looked at and left out."""
    return [c for c in cells if c not in set(drop)]


def land_cells(cells, feature):
    """The cells whose tile touches the country's Geofabrik polygon. A bbox also takes in empty
    sea and the neighbours' coast (Finland's box reaches Sweden and Norway); the polygon does not."""
    rings = _rings(feature)
    return [c for c in cells if any(rect_hits_ring(clarion_profile.cell_box(c), r) for r in rings)]


def _inside(pt, ring):
    x, y = pt
    hit = False
    for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            hit = not hit
    return hit


def _cross(a, b, c, d):
    def o(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return o(a, b, c) * o(a, b, d) < 0 and o(c, d, a) * o(c, d, b) < 0


def rect_hits_ring(rect, ring):
    """True when a (lon_min, lat_min, lon_max, lat_max) rectangle and a closed ring share any area."""
    x0, y0, x1, y1 = rect
    if any(x0 < x < x1 and y0 < y < y1 for x, y in ring):
        return True
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    if any(_inside(c, ring) for c in corners) or _inside(ring[0], [*corners]):
        return True
    pts = ring if ring[0] != ring[-1] else ring[:-1]
    for a, b in zip(pts, pts[1:] + pts[:1]):
        for c, d in zip(corners, corners[1:] + corners[:1]):
            if _cross(a, b, c, d):
                return True
    return False


def _rings(feature):
    g = feature['geometry']
    polys = g['coordinates'] if g['type'] == 'MultiPolygon' else [g['coordinates']]
    return [poly[0] for poly in polys]


def _contains(outer, inner):
    """True when every vertex of `inner` lies in one ring of `outer`: a regional extract around a country."""
    pts = [p for r in _rings(inner) for p in r]
    return all(any(_inside(p, r) for r in _rings(outer)) for p in pts)


def neighbours(cells, features, own):
    """{id: {'name': ..., 'cells': [...]}} for every other extract whose area reaches one of
    the cells. `own` is the country's feature; extracts that wholly contain it (Britain and
    Ireland around Ireland) are skipped. Extract areas run past the border into the sea, so a
    name here can be a coastal overlap and not a shared road."""
    me = own['properties']['id']
    boxes = {c: clarion_profile.cell_box(c) for c in cells}
    out = {}
    for f in features:
        p = f['properties']
        if p['id'] == me or _contains(f, own):
            continue
        rings = _rings(f)
        hit = [c for c, b in boxes.items() if any(rect_hits_ring(b, r) for r in rings)]
        if hit:
            out[p['id']] = {'name': re.sub(r'\s*<br\s*/?>\s*', ' ', p['name']), 'cells': sorted(hit),
                            'parent': p.get('parent')}
    return out


def main(argv):
    import cli_help
    cli_help.help_exit(__doc__)
    argv = list(argv)
    index = None
    if '--index' in argv:
        i = argv.index('--index')
        index = argv[i + 1]
        del argv[i:i + 2]
    if len(argv) != 2:
        raise SystemExit('usage: cells.py EXTRACT.osm.pbf TILES.txt [--index FILE]')
    with open(argv[1], encoding='utf-8') as f:
        tiles = [t.strip() for t in f if t.strip()]
    cells = cells_for_bbox(bbox_of(argv[0]), tiles)
    print('cells:', ' '.join(cells) or 'none')
    if index and cells:
        feats = geofab.load_index(index)
        stem = os.path.basename(argv[0]).split('-latest')[0]
        try:
            own = geofab.find(feats, stem)
        except geofab.GeofabError as e:
            raise SystemExit('cannot tell which country %s is: %s' % (argv[0], e))
        for k, v in sorted(neighbours(cells, feats, own).items()):
            print('shares cells: %s (%s)' % (v['name'], ' '.join(v['cells'])))


if __name__ == '__main__':
    main(sys.argv[1:])
