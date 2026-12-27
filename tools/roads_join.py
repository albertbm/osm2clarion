#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The road sets of several countries as one, for the cells they share.

    roads_join.py [--cells CELL,CELL,...] [--ferries PLAN.json] OUT.json ROADS.json [ROADS.json ...]
    roads_join.py --plan PLAN.json OUT.json ROADS.json [ROADS.json ...]
    roads_join.py --turns OUT.json TURNS.json [TURNS.json ...]

Each ROADS.json is osm_roads.py's output for one country, made with --country and
--cut-at-border, so every way names its country and ends at its border. The lists are joined
in the order given. A piece another list already has, same way and same points, is left out,
and so is a ferry piece between the same two points as another ferry way: Judaberg (NO) has
two crossings drawn four times each, 17 link ends at the quay where a node holds 15, and no
stock QY7 node has more than 4 ferry link ends (B58R060R).
The report counts the border points: where a way of one country ends on the end of the same
way in another, which is where rd_build.py makes the node the two sides share.
--turns joins osm_turns.py restriction lists the same way.

A ferry's stretches past its country's edge (osm_roads.py --ferry-water) are in no country.
Where another list has the same way, its pieces come off them. What is left crosses waters
no listed country owns: it stays when both its ends meet a road of a listed country, and
takes the country of the nearer one, so the crossing is whole. The rest is dropped, a
crossing that changes way at sea too: its far end may be a harbour of no listed country.

--cells names the cells the card is built in. A stretch that would stay but runs through
another cell is dropped, since no road is written there, and so is what it leaves of the
ferry with no road at either end.

A ferry line that does not run from road to road once the sets are joined is left out: a
line through a country's waters to harbours of no listed country, or one whose quay has no
kept road (adrift). On the 13 Nordic tiles of the 2014 QY7 card no ferry link ends on a node
with nothing else: 0 of 27,380 link ends at level 1 and 0 of 16,082 at level 2, where
SCAN-004 had 75 and 159.

What happens to a ferry depends on every country of the card, so a join of only some of
them (one cell's) cannot decide it. --ferries writes what the whole join decided: the water
pieces it kept and the pieces it dropped. --plan takes such a file (or the part of it near
a cell) in place of deciding.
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


STEP = 0.05        # degrees between the points a stretch is tried at


def in_cells(pts, cells):
    """Whether a point list stays in the cells (their names), tried every STEP along it."""
    from clarion_bg import tile_cell, mesh_to_lon, mesh_to_lat
    boxes = [(mesh_to_lon(x), mesh_to_lat(y), mesh_to_lon(x + 8), mesh_to_lat(y + 8)) for y, x in map(tile_cell, cells)]
    def held(q): return any(a <= q[0] <= c and b <= q[1] <= d for a, b, c, d in boxes)
    for p, q in zip(pts, pts[1:]):
        n = max(1, math.ceil(max(abs(q[0] - p[0]), abs(q[1] - p[1])) / STEP))
        if not all(held((p[0] + (q[0] - p[0]) * i / n, p[1] + (q[1] - p[1]) * i / n)) for i in range(n + 1)): return False
    return True


def stranded(ways, ids):
    """The indexes of the pieces of the ferries `ids` that, joined end to end, meet no other way."""
    from_end, parts = collections.defaultdict(list), [i for i, w in enumerate(ways) if w['id'] in ids]
    for i in parts:
        for q in (ways[i]['nodes'][0], ways[i]['nodes'][-1]): from_end[ways[i]['id'], tuple(q)].append(i)
    group = {i: i for i in parts}
    def top(i):
        while group[i] != i: group[i] = i = group[group[i]]
        return i
    for same in from_end.values():
        for i in same[1:]: group[top(i)] = top(same[0])
    at = collections.defaultdict(set)
    for i in parts:
        for q in ways[i]['nodes']: at[tuple(q)].add(top(i))
    ashore = set()
    for w in ways:
        if w['id'] in ids: continue
        for q in w['nodes']:
            if tuple(q) in at: ashore |= at[tuple(q)]
    return {i for i in parts if top(i) not in ashore}


def adrift(ways):
    """The indexes of the ferry pieces on no line from road to road.

    A piece stays while two of its points lie on a road or on another ferry piece that
    stays; the rest come off one by one. What is left of a line with fewer than two points
    on a road goes too, so two ferries that only hold each other do not stay."""
    ferries = [i for i, w in enumerate(ways) if w['hw'] == 'ferry']
    on = collections.defaultdict(set)
    for i in ferries:
        for q in ways[i]['nodes']: on[tuple(q)].add(i)
    ashore = {q for w in ways if w['hw'] != 'ferry' for q in map(tuple, w['nodes']) if q in on}
    gone, todo = set(), list(ferries)
    def held(i):
        return sum(q in ashore or any(j != i and j not in gone for j in on[q]) for q in {tuple(q) for q in ways[i]['nodes']})
    while todo:
        i = todo.pop()
        if i in gone or held(i) >= 2: continue
        gone.add(i)
        todo += [j for q in ways[i]['nodes'] for j in on[tuple(q)] if j not in gone]
    line = {i: i for i in ferries if i not in gone}
    def top(i):
        while line[i] != i: line[i] = i = line[line[i]]
        return i
    for same in on.values():
        same = [i for i in same if i in line]
        for i in same[1:]: line[top(i)] = top(same[0])
    landings = collections.defaultdict(set)
    for q in ashore:
        for i in on[q]:
            if i in line: landings[top(i)].add(q)
    return gone | {i for i in line if len(landings[top(i)]) < 2}


def ferry_water(sets, cells=None):
    """(pieces to add, report lines, ids of the ferries with a stretch left out for the cells)
    from the water pieces of the road sets."""
    wet, land = {}, collections.defaultdict(list)
    for n, ways in enumerate(sets):
        mine = collections.defaultdict(list)
        for w in ways:
            if w.get('water'): mine[w['id']].append(w)
            elif w.get('hw') == 'ferry': land[w['id']].append((n, w['nodes']))
        for wid, ws in mine.items():
            wet.setdefault(wid, (n, ws))      # every list has the whole of the way's water
    if not wet: return [], [], set()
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
    out, per, off = [], collections.Counter(), set()
    for i, (w, pts) in enumerate(stretches):
        to = {q for q in (pts[0], pts[-1]) if q in shore}
        # both ends on a listed shore: one that meets another way at sea may do so in a harbour of no listed country
        if len(to) < 2: continue
        if cells and not in_cells(pts, cells): off.add(w['id']); continue
        mid = pts[len(pts) // 2] if len(pts) > 2 else ((pts[0][0] + pts[1][0]) / 2, (pts[0][1] + pts[1][1]) / 2)
        country = min((_metres(mid, q), c) for q in to for c in shore[q])[1]
        piece = {k: v for k, v in w.items() if k != 'water'}
        piece.update(nodes=[list(q) for q in pts], country=country)
        out.append(piece); per[country] += 1
    report = ['ferry water: %d stretches in no listed country, %d kept (%s), %d dropped'
              % (len(stretches), len(out), ', '.join('%d to country %d' % (v, k) for k, v in sorted(per.items())) or 'none',
                 len(stretches) - len(out))]
    if off: report.append('ferry water: %d ferries with a stretch through a cell that is not built, left out' % len(off))
    return out, report, off


def piece_key(w):
    return [w['id'], list(w['nodes'][0]), list(w['nodes'][-1])]


def box_of(pts):
    return [min(q[0] for q in pts), min(q[1] for q in pts), max(q[0] for q in pts), max(q[1] for q in pts)]


QUAY_ENDS = 6     # ferry link ends at one point: the stock QY7 most (B58R050R; Tallinn and Rügen 5)


def crowded(ways):
    """Ids of the ferry ways to leave out so no point has more than QUAY_ENDS ferry ends, the
    longest first: the factory calls at island quays one after another (Finnøy on stock
    B58R060R: 2 ferry ends at each of seven quays), where OSM draws a leg from the hub to each."""
    length: dict = collections.defaultdict(float)
    for w in ways:
        if w['hw'] == 'ferry': length[w['id']] += sum(_metres(a, b) for a, b in zip(w['nodes'], w['nodes'][1:]))
    out = set()
    while True:
        at = collections.defaultdict(set)
        n = collections.Counter()
        for w in ways:
            if w['hw'] != 'ferry' or w['id'] in out: continue
            for q in (tuple(w['nodes'][0]), tuple(w['nodes'][-1])):
                n[q] += 1; at[q].add(w['id'])
        full = [q for q, k in n.items() if k > QUAY_ENDS]
        if not full: return out
        q = max(full, key=lambda q: (n[q], q))
        out.add(max(at[q], key=lambda i: (length[i], i)))


def join(sets, cells=None, plan=None, decided=None):
    """(ways, report lines) from the road sets, in order. cells: the cells the card is built in.
    plan: {'water': [...], 'gone': [piece_key]} of a whole join, used in place of deciding;
    decided, a dict, gets that of this join."""
    out, seen, dropped = [], set(), 0
    lines, twins = {}, 0     # a ferry between the same two points under another id is one crossing, not two
    if plan is None:
        water, wet, off = ferry_water(sets, cells)
    else:
        water, off = plan['water'], set()
        wet = ['ferry water: %d pieces kept by the whole join' % len(water)]
    for ways in sets + [water]:
        for w in ways:
            if w.get('water'): continue
            if not w.get('country'):
                raise SystemExit('way %s names no country: make each road set with osm_roads.py --country' % w.get('id'))
            key = (w['id'], tuple(map(tuple, w['nodes'])))
            if key in seen: dropped += 1; continue
            if w['hw'] == 'ferry':
                ends = frozenset((key[1][0], key[1][-1]))
                if lines.setdefault(ends, w['id']) != w['id']: twins += 1; continue
            seen.add(key); out.append(w)
    gone_keys = []
    if plan is None:
        many = crowded(out)
        if many:
            gone_keys += [piece_key(w) + [box_of(w['nodes'])] for w in out if w['id'] in many]
            out = [w for w in out if w['id'] not in many]
            wet.append('ferry: %d ways left out at quays with more than %d ferry ends' % (len(many), QUAY_ENDS))
    if off:
        gone = stranded(out, off)
        gone_keys += [piece_key(w) + [box_of(w['nodes'])] for i, w in enumerate(out) if i in gone]
        out = [w for i, w in enumerate(out) if i not in gone]
        if gone: wet.append('ferry water: %d pieces of those ferries meet no road now and are left out' % len(gone))
    if plan is None:
        gone = adrift(out)
        if gone:
            gone_keys += [piece_key(w) + [box_of(w['nodes'])] for i, w in enumerate(out) if i in gone]
            out = [w for i, w in enumerate(out) if i not in gone]
            wet.append('ferry: %d pieces left out, on no line from road to road' % len(gone))
    if plan is not None and plan['gone']:
        drop = {json.dumps(k[:3]) for k in plan['gone']}
        n = len(out)
        out = [w for w in out if json.dumps(piece_key(w)) not in drop]
        wet.append('ferry water: %d pieces the whole join dropped are left out' % (n - len(out)))
    if decided is not None:
        decided.update(water=water, gone=gone_keys)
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
    if twins: report.append('%d ferry pieces left out, between the same two points as another ferry way' % twins)
    return out, report


def near(plan, box, margin):
    """The part of a plan with a point within `margin` degrees of box (lon0, lat0, lon1, lat1)."""
    lon0, lat0, lon1, lat1 = box[0] - margin, box[1] - margin, box[2] + margin, box[3] + margin
    def held(b): return b[0] <= lon1 and b[2] >= lon0 and b[1] <= lat1 and b[3] >= lat0
    return dict(water=[w for w in plan['water'] if held(box_of(w['nodes']))], gone=[k for k in plan['gone'] if held(k[3])])


def main(argv):
    turns = '--turns' in argv
    if turns: argv.remove('--turns')
    cells = None
    if '--cells' in argv:
        i = argv.index('--cells'); cells = [c for c in argv[i + 1].split(',') if c]; del argv[i:i + 2]
    plan = plan_out = None
    if '--plan' in argv:
        i = argv.index('--plan')
        with open(argv[i + 1]) as f: plan = json.load(f)
        del argv[i:i + 2]
    if '--ferries' in argv:
        i = argv.index('--ferries'); plan_out = argv[i + 1]; del argv[i:i + 2]
    if len(argv) < 2: raise SystemExit(__doc__)
    sets = []
    for path in argv[1:]:
        with open(path) as f: sets.append(json.load(f))
    if turns:
        out, report = [r for s in sets for r in s], ['%d turn restrictions' % sum(map(len, sets))]
    else:
        decided = {}
        out, report = join(sets, cells, plan, decided)
        if plan_out:
            with open(plan_out, 'w') as f: json.dump(decided, f, ensure_ascii=False)
    with open(argv[0], 'w') as f: json.dump(out, f, ensure_ascii=False)
    for line in report: print(line)


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main(sys.argv[1:])
