#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The road sets of several countries as one, for the cells they share.

    roads_join.py OUT.json ROADS.json ROADS.json [...]
    roads_join.py --turns OUT.json TURNS.json TURNS.json [...]

Each ROADS.json is osm_roads.py's output for one country, made with --country and
--cut-at-border, so every way names its country and ends at its border. The lists are joined
in the order given. A piece another list already has, same way and same points, is left out.
The report counts the border points: where a way of one country ends on the end of the same
way in another, which is where rd_build.py makes the node the two sides share.
--turns joins osm_turns.py restriction lists the same way.

A ferry's stretches past its country's edge (osm_roads.py --ferry-water) are in no country.
Where another list has the same way, its pieces come off them. What is left crosses waters
no listed country owns: it stays when both its ends meet a road of a listed country, and
takes the country of the nearer one, so the crossing is whole. The rest is dropped, a
crossing that changes way at sea too: its far end may be a harbour of no listed country.
"""
import collections, json, math, sys

ON_LINE = 1e-5     # degrees, about a metre: another extract's piece of the same way lies on it


def _metres(a, b):
    k = math.cos(math.radians(a[1]))
    return math.hypot((a[0] - b[0]) * k, a[1] - b[1]) * 111320


def open_water(piece, others):
    """The stretches of a ferry's water piece that no piece in `others` (point lists of the
    same way in other countries) covers, as point lists. A stretch that ends where one of
    those begins ends on its very point."""
    from shapely.geometry import LineString, Point
    from shapely.ops import substring
    line = LineString(piece); L = line.length
    taken, at = [], {}
    for o in others:
        ends = [Point(o[0]), Point(o[-1])]
        if max(line.distance(e) for e in ends) > ON_LINE: continue
        a, b = sorted([(line.project(ends[0]), tuple(o[0])), (line.project(ends[1]), tuple(o[-1]))])
        taken.append((a[0], b[0])); at[a[0]] = a[1]; at[b[0]] = b[1]
    out, p = [], 0.0
    for a, b in sorted(taken) + [(L, L)]:
        if a - p > ON_LINE:
            pts = [tuple(c) for c in substring(line, p, a).coords]
            if p in at: pts[0] = at[p]
            if a in at: pts[-1] = at[a]
            pts = [q for i, q in enumerate(pts) if not i or q != pts[i - 1]]
            if len(pts) >= 2: out.append(pts)
        p = max(p, b)
    return out


def ferry_water(sets):
    """(pieces to add, report lines) from the water pieces of the road sets."""
    wet, land = {}, collections.defaultdict(list)
    for n, ways in enumerate(sets):
        mine = collections.defaultdict(list)
        for w in ways:
            if w.get('water'): mine[w['id']].append(w)
            elif w.get('hw') == 'ferry': land[w['id']].append((n, w['nodes']))
        for wid, ws in mine.items():
            wet.setdefault(wid, (n, ws))      # every list has the whole of the way's water
    if not wet: return [], []
    stretches = []
    for wid, (n, ws) in sorted(wet.items()):
        others = [nodes for m, nodes in land[wid] if m != n]
        stretches += [(w, pts) for w in ws for pts in open_water([tuple(q) for q in w['nodes']], others)]
    ends = {q for _, pts in stretches for q in (pts[0], pts[-1])}
    shore = collections.defaultdict(set)      # a stretch's end -> the countries with a road ending there
    for ways in sets:
        for w in ways:
            if w.get('water'): continue
            for q in (tuple(w['nodes'][0]), tuple(w['nodes'][-1])):
                if q in ends: shore[q].add(w['country'])
    out, per = [], collections.Counter()
    for i, (w, pts) in enumerate(stretches):
        to = {q for q in (pts[0], pts[-1]) if q in shore}
        # both ends on a listed shore: one that meets another way at sea may do so in a harbour of no listed country
        if len(to) < 2: continue
        mid = pts[len(pts) // 2] if len(pts) > 2 else ((pts[0][0] + pts[1][0]) / 2, (pts[0][1] + pts[1][1]) / 2)
        country = min((_metres(mid, q), c) for q in to for c in shore[q])[1]
        piece = {k: v for k, v in w.items() if k != 'water'}
        piece.update(nodes=[list(q) for q in pts], country=country)
        out.append(piece); per[country] += 1
    report = ['ferry water: %d stretches in no listed country, %d kept (%s), %d dropped'
              % (len(stretches), len(out), ', '.join('%d to country %d' % (v, k) for k, v in sorted(per.items())) or 'none',
                 len(stretches) - len(out))]
    return out, report


def join(sets):
    """(ways, report lines) from the road sets, in order."""
    out, seen, dropped = [], set(), 0
    water, wet = ferry_water(sets)
    for ways in sets + [water]:
        for w in ways:
            if w.get('water'): continue
            if not w.get('country'):
                raise SystemExit('way %s names no country: make each road set with osm_roads.py --country' % w.get('id'))
            key = (w['id'], tuple(map(tuple, w['nodes'])))
            if key in seen: dropped += 1; continue
            seen.add(key); out.append(w)
    per = collections.Counter(w['country'] for w in out)
    ends = collections.defaultdict(set)
    for w in out:
        for p in (w['nodes'][0], w['nodes'][-1]): ends[w['id'], tuple(p)].add(w['country'])
    meet = sum(len(c) > 1 for c in ends.values())
    ids = collections.defaultdict(set)
    for w in out: ids[w['id']].add(w['country'])
    crossing = sum(len(c) > 1 for c in ids.values())
    report = ['country %d: %d pieces' % kv for kv in sorted(per.items())]
    report.append('%d ways lie in more than one country, %d border points where their pieces meet' % (crossing, meet))
    report += wet
    if dropped: report.append('%d pieces left out, already in an earlier set' % dropped)
    return out, report


def main(argv):
    turns = '--turns' in argv
    if turns: argv.remove('--turns')
    if len(argv) < 3: raise SystemExit(__doc__)
    sets = []
    for path in argv[1:]:
        with open(path) as f: sets.append(json.load(f))
    if turns:
        out, report = [r for s in sets for r in s], ['%d turn restrictions' % sum(map(len, sets))]
    else:
        out, report = join(sets)
    with open(argv[0], 'w') as f: json.dump(out, f, ensure_ascii=False)
    for line in report: print(line)


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
