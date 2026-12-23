#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""A ferry that calls at a quay and leaves along its own line, as two pieces.

    ferry_calls.py PLAN.json ROADS.json

ROADS.json and PLAN.json are what roads_join.py --ferries wrote. OSM draws the Finnøy boat
(NO, way 898471802) into Østhusvik and out again half a metre from its way in, so two of its
points share a map unit. rd_build.py makes a node of a point two links touch: the way got a
node with itself off the quay, each level dropped another of the doubled links, and the
level-1 shapes of two level-2 links no longer ran from their first node. Two ways that pass
within a unit are kept apart there already, so the way is cut at the quay between the two
passes, where a node is anyway. Stock B58R060R: a line that calls at a quay has two ferry
ends there and its legs meet nowhere else (59.345 N 5.858 E, the legs 43 units apart 1142
units out).

The plan gets the whole piece under `gone` and the two pieces under `water`, which is where
roads_join.py --plan takes pieces to drop and to add; the cells read the same plan.
"""
import collections, json, sys

import clarion_bg, roads_join


def keys(nodes, level):
    """The map unit each point rounds to at a level, as rd_build.py's quant does."""
    per_lon, per_lat = clarion_bg.PARCELS_PER_DEG[level]
    return [(round((p[0] + 924) * per_lon * 2048), round(p[1] * per_lat * 2048)) for p in nodes]


def comes_back(nodes):
    """(i, j) of the first two points that share a unit with the line off it between them, or None."""
    for level in (2, 1):
        seen, ks = {}, keys(nodes, level)
        for j, k in enumerate(ks):
            if k in seen and ks[j - 1] != k: return seen[k], j
            seen[k] = j
    return None


def cut(nodes, ends):
    """The point lists of a line cut at a quay between each two passes of one unit. A quay is
    a point where another way ends; with none between the passes the line stays whole."""
    pair = comes_back(nodes)
    if not pair: return [nodes]
    quays = [i for i in range(pair[0] + 1, pair[1]) if ends.get(tuple(nodes[i]))]
    if not quays: return [nodes]
    at = max(quays, key=lambda i: (ends[tuple(nodes[i])], -i))
    return cut(nodes[:at + 1], ends) + cut(nodes[at:], ends)


def calls(ways):
    """(whole pieces to drop, pieces to add in their place) for the ferries of a joined road set."""
    ends = collections.Counter(tuple(q) for w in ways for q in (w['nodes'][0], w['nodes'][-1]))
    gone, add = [], []
    for w in ways:
        if w['hw'] != 'ferry': continue
        parts = cut(w['nodes'], ends)
        if len(parts) < 2: continue
        gone.append(w); add += [dict(w, nodes=p) for p in parts]
    return gone, add


def main(argv):
    if len(argv) != 2: raise SystemExit(__doc__)
    with open(argv[0]) as f: plan = json.load(f)
    with open(argv[1]) as f: ways = json.load(f)
    gone, add = calls(ways)
    if gone:
        plan['gone'] += [roads_join.piece_key(w) + [roads_join.box_of(w['nodes'])] for w in gone]
        plan['water'] += add
        with open(argv[0], 'w') as f: json.dump(plan, f, ensure_ascii=False)
    print('ferry: %d ways cut at a quay they call at and leave along their own line%s'
          % (len(gone), ' (%s)' % ', '.join(str(w['id']) for w in gone) if gone else ''))


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
