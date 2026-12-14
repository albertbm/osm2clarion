#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Motorway and expressway ramps from an OSM extract, for the card's FRWAY list.

    extract_frway.py OSM.pbf OUT.json [--refs '^[AS][0-9]+[a-z]?$']

A route is every highway=motorway or trunk way whose ref (one of them, where a way has
several) matches --refs. A one-way link road that leaves such a way at its first node is an
exit of that route; one that joins it at its last node is an entrance. A link is one-way
where the road builder draws it one-way (osm_roads.oneway: a trunk_link with no oneway tag
is two-way); a two-way link is both an exit and an entrance at each end it meets a route.
Each becomes one entry: route, kind, name, way (the link's OSM id, which build_frway.py
finds the link on the card by), lat, lon, 40 m along the link from the route (the middle
of a shorter one). The ramps of the whole extract are written; build_frway.py leaves out
those whose way the roads step did not draw, which is every ramp outside the area.

The name is the junction's: the name of the highway=motorway_junction node the exit starts
at, else of the nearest named junction node of the same route within 2.5 km, else the
link's first destination. A ramp with none of them is left out and counted.
"""
import json
import math
import re
import sys

ALONG_M = 40
NEAR_M = 2500
MAIN = ('motorway', 'trunk')
LINK = ('motorway_link', 'trunk_link')


def metres(a, b):
    """Distance between two (lat, lon)."""
    k = math.cos(math.radians((a[0] + b[0]) / 2))
    return 111320 * math.hypot(a[0] - b[0], (a[1] - b[1]) * k)


def along(pts, dist):
    """The point dist metres along a polyline of (lat, lon), or its middle when it is shorter than twice that."""
    seg = [metres(a, b) for a, b in zip(pts, pts[1:])]
    total = sum(seg)
    want = dist if total >= 2 * dist else total / 2
    for (a, b), s in zip(zip(pts, pts[1:]), seg):
        if want <= s and s > 0:
            t = want / s
            return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
        want -= s
    return pts[-1]


def route_refs(ref, pattern):
    return [r for r in (x.strip().replace(' ', '') for x in (ref or '').split(';')) if pattern.match(r)]


def ramps(mains, links, junctions, loc):
    """[entry], {reason: count} from mains [(refs, nodes)], links [(nodes in travel order,
    destination, way id, two-way)], junctions {node: name} and loc {node: (lat, lon)}."""
    on = {}                  # node -> routes through it
    for refs, nodes in mains:
        for n in nodes:
            on.setdefault(n, set()).update(refs)
    named = {}               # route -> [(lat, lon, name)]
    for n, name in junctions.items():
        if name and n in loc:
            for r in on.get(n, ()):
                named.setdefault(r, []).append((loc[n], name))
    out, left = [], {}
    for nodes, destination, way, both in links:
        if any(n not in loc for n in nodes) or len(nodes) < 2:
            continue
        pts = [loc[n] for n in nodes]
        ends = [('exit', nodes[0], pts), ('entrance', nodes[-1], pts[::-1])]
        if both:
            ends += [('entrance', nodes[0], pts), ('exit', nodes[-1], pts[::-1])]
        for kind, node, line in ends:
            for route in sorted(on.get(node, ())):
                at = along(line, ALONG_M)
                name = junctions.get(node) if kind == 'exit' else None
                if not name:
                    near = min(named.get(route, []), key=lambda t: metres(t[0], loc[node]), default=None)
                    if near and metres(near[0], loc[node]) <= NEAR_M:
                        name = near[1]
                if not name and destination:
                    name = destination.split(';')[0].strip()
                if not name:
                    left[kind + ' without a name'] = left.get(kind + ' without a name', 0) + 1
                    continue
                out.append(dict(route=route, kind=kind, name=' '.join(name.split()), way=way,
                                lat=round(at[0], 7), lon=round(at[1], 7)))
    out.sort(key=lambda e: (e['route'], e['lat'], e['lon'], e['kind']))
    return out, left


def main(argv):
    import osmium
    import osm_roads
    pattern = re.compile('^[AS][0-9]+[a-z]?$')
    if '--refs' in argv:
        i = argv.index('--refs')
        pattern = re.compile(argv[i + 1])
        del argv[i:i + 2]
    src, dest = argv
    mains, links, want = [], [], set()

    class Ways(osmium.SimpleHandler):
        def way(self, w):
            hw = w.tags.get('highway')
            if hw in MAIN:
                refs = route_refs(w.tags.get('ref'), pattern)
                if refs:
                    nodes = [n.ref for n in w.nodes]
                    mains.append((refs, nodes))
                    want.update(nodes)
            elif hw in LINK:
                nodes = [n.ref for n in w.nodes]
                way = osm_roads.oneway(w.tags)
                if way < 0:
                    nodes.reverse()
                links.append((nodes, w.tags.get('destination') or '', w.id, way == 0))
                want.update(nodes)

    loc, junctions = {}, {}

    class Nodes(osmium.SimpleHandler):
        def node(self, n):
            if n.id in want:
                loc[n.id] = (n.location.lat, n.location.lon)
                if n.tags.get('highway') == 'motorway_junction':
                    junctions[n.id] = n.tags.get('name') or ''

    Ways().apply_file(src)
    Nodes().apply_file(src)
    out, left = ramps(mains, links, junctions, loc)
    with open(dest, 'w') as f:
        json.dump(out, f, ensure_ascii=False, indent=0)
    routes = sorted({e['route'] for e in out})
    print('%d ramps of %d routes (%d exits, %d entrances) from %d link roads; %d named junctions; %s'
          % (len(out), len(routes), sum(e['kind'] == 'exit' for e in out), sum(e['kind'] == 'entrance' for e in out),
             len(links), sum(1 for v in junctions.values() if v),
             ', '.join('%s %d' % kv for kv in sorted(left.items())) or 'none left out'))


if __name__ == '__main__':
    import os
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
