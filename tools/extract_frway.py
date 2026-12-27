#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Motorway and expressway ramps from an OSM extract, for the card's FRWAY list.

    extract_frway.py OSM.pbf OUT.json [--refs '^[AS][0-9]+[a-z]?$'] [--names road]

A route is every highway=motorway or trunk way whose ref or int_ref (one of them, where a
way has several) matches --refs. A one-way link road that leaves such a way at its first node is an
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

--names road names a ramp as the 2014 Nordic files do, by the road at its other end: its
name, else its number. An exit takes the junction's exit number first, 49(TRONDHEIMSVEGEN),
or the number alone where no road is found. A road named in two languages (name:fi and
name:sv) gives an entry under each, as the factory lists KEHÄ I and RING I.
"""
import json
import math
import re
import sys

ALONG_M = 40
NEAR_M = 2500
MAIN = ('motorway', 'trunk')
LINK = ('motorway_link', 'trunk_link')
# the roads a ramp may lead to, best first: a service road is a rest area's
ROADS = ('motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'unclassified', 'residential', 'living_street')
HOPS = 4            # link roads followed to find that road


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
    # E 08 is E8: one route, not two
    refs = (re.sub('^E0+', 'E', x.strip().replace(' ', '')) for x in (ref or '').split(';'))
    return [r for r in refs if pattern.match(r)]


def numbers(ref):
    return [x.strip().replace(' ', '') for x in (ref or '').split(';') if x.strip()]


def road_names(seq, onward, roads, route):
    """The names of the first road along the nodes seq, other than the route itself: on these
    nodes, else along the link roads onward(node) gives, a few of them deep."""
    seen, level = set(), [seq]
    for _ in range(HOPS):
        nxt = []
        for nodes in level:
            for n in nodes[1:]:
                there = [r for r in roads.get(n, ()) if route not in numbers(r[2])]
                if there:
                    _rank, name, ref, second = min(there)
                    first = name or next(iter(numbers(ref)), '')
                    return [x for x in (first, second) if x]
            if nodes[-1] not in seen:
                seen.add(nodes[-1])
                nxt += onward.get(nodes[-1], ())
        level = nxt
    return []


def ramps(mains, links, junctions, loc, roads=None, exits=None):
    """[entry], {reason: count} from mains [(refs, nodes)], links [(nodes in travel order,
    destination, way id, two-way)], junctions {node: name} and loc {node: (lat, lon)}.
    With roads {node: [(rank, name, numbers, second name)]} a ramp is named by the road at
    its other end, an exit by exits {node: exit number} first."""
    ahead, behind = {}, {}        # node -> the link roads that go on from it, and that lead to it
    if roads is not None:
        for nodes, _d, _w, both in links:
            for seq in (nodes, nodes[::-1]) if both else (nodes,):
                ahead.setdefault(seq[0], []).append(seq)
                behind.setdefault(seq[-1], []).append(seq[::-1])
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
        ends = [('exit', nodes[0], pts, nodes), ('entrance', nodes[-1], pts[::-1], nodes[::-1])]
        if both:
            ends += [('entrance', nodes[0], pts, nodes), ('exit', nodes[-1], pts[::-1], nodes[::-1])]
        for kind, node, line, seq in ends:
            for route in sorted(on.get(node, ())):
                at = along(line, ALONG_M)
                if roads is not None:
                    names = road_names(seq, ahead if kind == 'exit' else behind, roads, route)
                    number = (exits or {}).get(node) if kind == 'exit' else None
                    if number:
                        names = ['%s(%s)' % (number, n) for n in names] or [number]
                else:
                    name = junctions.get(node) if kind == 'exit' else None
                    if not name:
                        near = min(named.get(route, []), key=lambda t: metres(t[0], loc[node]), default=None)
                        if near and metres(near[0], loc[node]) <= NEAR_M:
                            name = near[1]
                    if not name and destination:
                        name = destination.split(';')[0].strip()
                    # rest_area and the like are tag values, not sign text
                    names = [name] if name and '_' not in name else []
                if not names:
                    left[kind + ' without a name'] = left.get(kind + ' without a name', 0) + 1
                for name in names:
                    out.append(dict(route=route, kind=kind, name=' '.join(name.split()), way=way,
                                    lat=round(at[0], 7), lon=round(at[1], 7)))
    out.sort(key=lambda e: (e['route'], e['lat'], e['lon'], e['kind'], e['name']))
    return out, left


def second_name(tags):
    """The other name of a road tagged in two languages, else ''."""
    name, fi, sv = (tags.get(k) or '' for k in ('name', 'name:fi', 'name:sv'))
    return next((x for x in (fi, sv) if x != name), '') if fi and sv else ''


def main(argv):
    import osmium
    import osm_roads
    pattern = re.compile('^[AS][0-9]+[a-z]?$')
    if '--refs' in argv:
        i = argv.index('--refs')
        pattern = re.compile(argv[i + 1])
        del argv[i:i + 2]
    by_road = False
    if '--names' in argv:
        i = argv.index('--names')
        if argv[i + 1] != 'road':
            raise SystemExit('--names takes road')
        by_road = True
        del argv[i:i + 2]
    src, dest = argv
    mains, links, want = [], [], set()

    class Ways(osmium.SimpleHandler):
        def way(self, w):
            hw = w.tags.get('highway')
            if hw in MAIN:
                refs = route_refs(w.tags.get('ref'), pattern) + route_refs(w.tags.get('int_ref'), pattern)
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

    loc, junctions, exits, roads = {}, {}, {}, {}

    class Nodes(osmium.SimpleHandler):
        def node(self, n):
            if n.id in want:
                loc[n.id] = (n.location.lat, n.location.lon)
                if n.tags.get('highway') == 'motorway_junction':
                    junctions[n.id] = n.tags.get('name') or ''
                    exits[n.id] = (n.tags.get('ref') or '').split(';')[0].strip()

    class Roads(osmium.SimpleHandler):
        def way(self, w):
            hw = w.tags.get('highway')
            if hw in ROADS:
                t = w.tags
                road = (ROADS.index(hw), t.get('name') or '', ';'.join(x for x in (t.get('ref'), t.get('int_ref')) if x),
                        second_name(t))
                for n in w.nodes:
                    if n.ref in on_links:
                        roads.setdefault(n.ref, []).append(road)

    Ways().apply_file(src)
    Nodes().apply_file(src)
    if by_road:
        on_links = {n for nodes, _d, _w, _b in links for n in nodes}
        Roads().apply_file(src)
    out, left = ramps(mains, links, junctions, loc, roads if by_road else None, exits)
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
