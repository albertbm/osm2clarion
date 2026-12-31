#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Drive a few hundred long routes over a card's own road graph and run the unit's lookups
for every link they use, at every level that has the link.

    drive_check.py --card A.img [--routes N] [--seed S] [--json] [--cut-off PARTS.json --profile P]
    drive_check.py --tiles TILE ... --lev LEV3456R.DAT [--routes N] [--seed S] [--json] [--cut-off PARTS.json ... --profile P ...]

A route is the quickest path between two level-1 nodes far apart, by the travel times in
the graph, going only where the one-way bits and regulation words let it. The unit plans the ends of such a route at level 1 and the rest at levels 2, 4
and 5, then needs two things of every link it planned with:

  drawn     a road shape of the link's class and id in its parcel at its level, in the
            layer the unit reads for the class (Navi.exe 0x516604); else the route line
            has a gap there
  expands   the level-1 shapes naming the link walk from its first node, each starting
            where the last ended (Navi.exe 0x34d2b8); else the close-up line stops there

A route also may not fall off a level inside a junction. Where it runs from one link of a
level to another over up to three level-1 links of the level's classes that name no link,
the two links must meet at a node, or the level's own links between them are driven in
their place; with neither, the unit cannot plan the way the road runs. Over a longer
stretch, the fewest of the level's own links that join the two, no more of them than the
stretch has level-1 links, are driven in its place. Where none do, the stretch is listed
and counted but does not fail: a level need not carry every road of its classes, and no
card has measured how often the factory leaves one. And a long route with no link of a
level at all means level 1 names none.

Apart from the routes, every level-2 edge triple must name the far node's own block (cell
word, level-1 child), as all 31,826 on the stock QY7 Finland tiles do. Ours named the far
node's level-2 index wherever a road crossed a tile line, and 300 routes never saw it.

A route that cannot be driven is a miss too. Every start draws 240 ends: those it does not
reach are counted, and so is a start that reaches no end far enough for a route. A road
net in pieces shows here as ends not reached, and as fewer routes than asked for.

One kind of unreached end is card_check's to judge and is left out of the count: an end on
a part of the net that the OSM extract gives no public way to within the road filter's
reach (osm_roads.within_reach). --cut-off names osm_roads.py's list of every part off the
net with the way in the extract has for it. The list is used only when card_check's parts
rule passes on this card under the profile's limits, only for a part of the card made of
one listed part's ways alone, and for a part over 5 km only when the profile's [roads]
cut_off_named gives one of its ways and the reason. A part that has a way in within reach
and is cut off on the card all the same counts as before: the build lost that way. Each
part left out is printed.

Every miss is listed with its place. Exit status 1 when a driven link is not drawn or does
not expand, when a tenth of the routes use no link of a level the card has, when fewer
routes were driven than asked for, when more ends go unreached or more starts drive no
route than on a stock tile, or when an edge triple is wrong.

No link may fail to expand because every one that did was a fault: our Iceland card had 4
of 5,595 at level 2 and 5 of 1,505 at level 4, from junctions sharing a level-2 unit,
crossings beside a parcel corner and dips over a level-2 parcel line. Factory B50R068R
under the factory coarse file has all 41,347 driven links drawn and 11 of 5,043 not
expanding at level 2. At levels 4 and 5 its walks stop short far more often (1.5% and
11%), which this reader does not explain, so the factory is no guide there.
"""
import argparse
import collections
import gc
import heapq
import json
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import card_check
import clarion_bg
import clarion_rd
import fa_encode
import osm_roads
import rd_check
import rd_encode
from tile_scan import TileScan

JUNCTION = 3                          # level-1 links a junction may hide from a level; a longer stretch is followed or listed
OFF_LEVEL = 0.1                       # share of the routes that may use no link of a level the card has
# Ends drawn that the start does not reach, and starts that reach no end far enough. Ten runs of 300
# routes on the QY8 stock tile B28R078R (the Canary Islands, ferries and all): 14 to 25 of 6,000 ends,
# and one start with no route in two of the runs.
UNREACHED = 25 / 6000
STRANDED = 1
ON_WAY_METRES = 10                    # a card node lies this near the way it came from: the grid is 2 m and a node on a parcel line is moved less


def layer_of(cls):
    """The shape layer the unit looks a link of this class up in (table at Navi.exe 0xf46a0)."""
    return 7 if cls <= 2 else 6 if cls <= 7 else 5 if cls == 8 else 4 if cls == 9 else 0


def load_level2_shapes(paths):
    """{level-2 parcel: plain 0x00fa record} over a set of tiles."""
    out = {}
    for p in paths:
        with TileScan(p) as t:
            for code, rec in rd_check.shape_records(t, 2).items():
                try:
                    out[clarion_bg.parcel_rowcol(2, *code)] = rec.plain()
                except Exception:
                    continue
    return out


class Card:
    """What the lookups need of a card, read with card_check's loaders."""

    def __init__(self, tiles, lev, names=None):
        self.L1, self.L2, self.SH1, self.tile_of = {}, {}, {}, {}
        for t, name in zip(tiles, names or tiles):
            l1, l2, sh1 = card_check.load_road_tiles([t])
            self.L1.update(l1)
            self.L2.update(l2)
            self.SH1.update(sh1)
            name = os.path.basename(name)[:-4] if isinstance(name, str) else '?'
            self.tile_of.update((pc, name) for pc in l2)
        self.SH2 = load_level2_shapes(tiles)
        levd = card_check.load_lev(lev)
        self.lev = {4: levd.get(4, {}), 5: levd.get(5, {})}
        self.origin = levd.get('origin')
        self.coarse = card_check.load_lev_shapes(lev)


def parent(level, pc, origin):
    """The parcel at this level over a level-1 parcel."""
    if level == 2:
        return pc[0] // 4, pc[1] // 4
    span = card_check.COARSE_SPAN[level]
    return (pc[0] - origin[0] * 32) // span, (pc[1] - origin[1] * 32) // span


def level1_shapes(card):
    """{(parcel, class, link id): (in its class's layer, {level: link key above})} of the
    level-1 shape links."""
    out = {}
    for pc, w, shapes in card_check.road_shapes(card.SH1):
        for S in shapes:
            q = S['at'] + 6 + (w[S['at'] + 3] & 3)
            above = {}
            for u in w[q:q + (w[S['at']] >> 13)]:
                level = card_check.UPPER_CODE.get(u & 0xe000)
                if level == 2 or (level and card.origin is not None):
                    above[level] = parent(level, pc, card.origin) + (S['cls'], u & 0x1fff)
            for lid in S['links']:
                out[pc, S['cls'], lid & 0x1fff] = (S['layer'] == layer_of(S['cls']), above)
    return out


def drawn_links(card):
    """{level: {link key: what is wrong with its shape, or None}} for levels 2, 4 and 5."""
    out = {2: {}, 4: {}, 5: {}}
    for pc, pl in card.SH2.items():
        try:
            shapes = fa_encode.parse_record(pl, 2)[2]
        except Exception:
            continue
        for S in shapes:
            for lid in S['links']:
                out[2][pc + (S['cls'], lid & 0x1fff)] = None if S['layer'] == layer_of(S['cls']) else 'shape in the wrong layer'
    for level in (4, 5):
        for par, (a, b) in card.lev[level].items():
            ends = collections.defaultdict(dict)
            for nd in a['nodes']:
                for e in nd['entries']:
                    if not e['cls'] & 0x8000:
                        ends[e['cls'] & 0xf, e['id'] & 0x1fff][bool(e['id'] & 0x2000)] = (nd['x'], nd['y'])
            for layer, cls, links, above, named in card.coarse.get(level, {}).get(par, ()):
                for lid, first, last, way, npts in links:
                    g = ends.get((cls, lid), {})
                    out[level][par + (cls, lid)] = ('shape in the wrong layer' if layer != layer_of(cls)
                                                    else 'shape of more than %d points' % card_check.LINK_POINTS if npts > card_check.LINK_POINTS
                                                    else 'shape not from node to node' if (g.get(False), g.get(True)) != (first, last) else None)
    return out


def walks(card):
    """{level: {link key: how the walk down its level-1 shapes ends}} for levels 2, 4 and 5."""
    out = {2: {}, 4: {}, 5: {}}
    loaded = {pc for pc, w, shapes in card_check.road_shapes(card.SH1)}
    for pc2, cls, lid, status in card_check.upper_link_walks(card.L1, card.L2, card.SH1, loaded):
        out[2][pc2 + (cls, lid)] = status
    if card.lev[4] and card.origin is not None:
        for level, par, cls, lid, status in card_check.coarse_link_walks(card.L1, card.L2, card.SH1, card.lev[4], card.lev[5], card.origin, loaded):
            out[level][par + (cls, lid)] = status
    return out


def link_nodes(card):
    """{level: {link key: the places of its nodes}} for levels 2, 4 and 5, a node on a parcel
    line at the same place from both sides."""
    out = {}
    for level, recs in ((2, card_check.L2nodes(card.L2)), (4, {pc: a for pc, (a, b) in card.lev[4].items()}),
                        (5, {pc: a for pc, (a, b) in card.lev[5].items()})):
        at = out[level] = collections.defaultdict(set)
        for pc, a in recs.items():
            for nd in a['nodes']:
                place = pc[1] * 2048 + card_check.far_edge(nd['x']), pc[0] * 2048 + card_check.far_edge(nd['y'])
                for e in nd['entries']:
                    if not e['cls'] & 0x8000:
                        at[pc + (e['cls'] & 0xf, e['id'] & 0x1fff)].add(place)
    return out


def edge_triples(L1, L2, tile_of=None):
    """Every level-2 part-B edge triple against the far node's own block, which is what the
    factory writes (stock QY7 Finland: 31,826 of 31,826). Returns (Counter, per-tile Counters,
    notes for each wrong triple)."""
    st, per, notes = collections.Counter(), collections.defaultdict(collections.Counter), []
    blocks = {pc: {x['upper'] & 0x3fff: x for x in b['nodes']} for pc, (a, b) in L2.items()}
    for pc, (a, b) in sorted(L2.items()):
        T = per[(tile_of or {}).get(pc, '?')]
        for k, nd in enumerate(a['nodes']):
            blk = blocks[pc].get(k)
            if blk is None:
                continue
            for j, (e, (w0, w2, w4)) in enumerate(zip(nd['entries'], blk['entries'])):
                if not e['cls'] & 0x8000:
                    continue
                T['L2 edge triples'] += 1
                dr, dc = card_check.SIDE[e['cls'] & 0xe000]
                fpc, other = (pc[0] + dr, pc[1] + dc), e['other'] & 0x3fff
                if fpc not in L2:
                    T['L2 edge triples off the card'] += 1
                    continue
                fb = blocks[fpc].get(other)
                what = []
                if fb is None:
                    what.append('far node %d has no block' % other)
                    T['L2 edge triples far node with no block'] += 1
                elif (w2, w4) != (fb['parcel'], fb['child']):
                    what.append('names (%04x, %d), far block is (%04x, %d)%s' % (w2, w4, fb['parcel'], fb['child'],
                                ', the far level-2 index' if w4 == other else ''))
                    T['L2 edge triples wrong'] += 1
                far1 = L1.get((fpc[0] * 4 + (w2 >> 14), fpc[1] * 4 + (w2 >> 6 & 3)))
                if far1 is not None and w4 >= len(far1['nodes']):
                    what.append('child %d past the %d nodes of its level-1 record' % (w4, len(far1['nodes'])))
                    T['L2 edge triples child out of range'] += 1
                if what:
                    notes.append('level 2 edge triple in parcel %s node %d entry %d, far %s node %d: %s'
                                 % (pc, k, j, fpc, other, '; '.join(what)))
    for T in per.values():
        st.update(T)
    return st, dict(per), notes


def where(node):
    """(lat, lon) of a level-1 node given as (parcel, x, y)."""
    pc, x, y = node
    per_lon, per_lat = clarion_bg.PARCELS_PER_DEG[1]
    return (pc[0] + y / 2048) / per_lat, (pc[1] + x / 2048) / per_lon - 924


def km(p, q):
    return 111.2 * math.hypot(p[0] - q[0], (p[1] - q[1]) * math.cos(math.radians(p[0])))


def by_cell(place):
    """The south-west corner of the 1/12 by 1/8 degree cell a place is in."""
    return math.floor(place[0] * 12) / 12, math.floor(place[1] * 8) / 8


class Graph:
    """The level-1 graph as arrays: node i sits at place[i], and out[i] lists (node, tenths
    of a second, link key or None for the step over a parcel line, entry left by, entry
    arrived by at the far node or -1).

    A route goes the way the card lets it: never out along a link end with one-way bit
    0x8000 (traffic arrives there) or towards one with 0x4000, and never from an entry into
    one whose regulation words bar it unconditionally (low byte 0xff, from-entry in bits
    12-15, 15 for every entry). Other words are counted and left open; the stock QY7 tiles
    have 912,533 of them, all with low byte 0x01-0x0a, flag bit 7 clear. bars[i] maps an
    entry of node i to the from-entries barred."""

    def __init__(self, L1):
        index = {}
        for pc in sorted(L1):
            for k in range(len(L1[pc]['nodes'])):
                index[pc, k] = len(index)
        self.place = [(0.0, 0.0)] * len(index)    # every slot is set below
        self.out = [[] for _ in index]
        self.bars = [None] * len(index)
        self.st = collections.Counter()
        self.unreached = collections.Counter()    # ends no route reached, by cell
        self.stranded = []                        # starts that reached no far end
        self.owned = {}                           # node: the part it is on, where the extract has no way in within reach
        self.excused = collections.Counter()      # ends not reached on such a part, by (km, lat, lon, names, why)
        back = {}
        for pc in L1:
            for k, nd in enumerate(L1[pc]['nodes']):
                at = back[pc, k] = {}
                for t, e in enumerate(nd['entries']):
                    at['edge' if e['cls'] & 0x8000 else e['cls'] & 0xf, e['cls'] & 0xe000 if e['cls'] & 0x8000 else e['id'] & 0x1fff, e['other'] & 0x3fff] = t
        for (pc, k), i in index.items():
            nd = L1[pc]['nodes'][k]
            self.place[i] = where((pc, nd['x'], nd['y']))
            for t, e in enumerate(nd['entries']):
                regs = e.get('extra', ())[:clarion_rd.reg_count(e.get('w5', 0))]
                barred = {w >> 12 for w in regs if w & 0xff == 0xff}
                self.st['L1 regulation words other than 0xff'] += sum(w & 0xff != 0xff for w in regs)
                if barred:
                    self.bars[i] = self.bars[i] or {}
                    self.bars[i][t] = barred
                if e['cls'] & 0x8000:
                    far = card_check.cross(L1, pc, e)
                    if far is not None:
                        arr = back[far].get(('edge', card_check.OPPOSITE[e['cls'] & 0xe000], k), -1)
                        self.out[i].append((index[far], 0, None, t, arr))
                elif (pc, e['other'] & 0x3fff) in index:
                    far = pc, e['other'] & 0x3fff
                    arr = back[far].get((e['cls'] & 0xf, e['id'] & 0x1fff, k), -1)
                    there = L1[pc]['nodes'][far[1]]['entries'][arr].get('w5', 0) & 0xc000 if arr >= 0 else 0
                    if e.get('w5', 0) & 0xc000 == 0x8000 or there == 0x4000:
                        self.st['L1 link directions closed by one-way bits'] += 1
                        continue
                    self.out[i].append((index[far], max(1, rd_encode.unscaled(e['a'], rd_encode.TIME_UNITS)),
                                        (pc, e['cls'] & 0xf, e['id'] & 0x1fff), t, arr))

    def states(self, start):
        """Quickest paths from one node over (node, entry arrived by) states, a state packed
        as node << 4 | entry + 1: ({state: time}, {state: (state before, link key)})."""
        s0 = start << 4
        best, heap = {s0: 0}, [(0, s0)]
        before: dict[int, tuple[int | None, tuple | None]] = {s0: (None, None)}
        while heap:
            t, s = heapq.heappop(heap)
            if t > best[s]:
                continue
            i, came = s >> 4, (s & 15) - 1
            bars = self.bars[i]
            for j, dt, link, leave, arr in self.out[i]:
                if bars and leave in bars and (15 in bars[leave] or came in bars[leave]):
                    continue
                if link is None and leave == came:
                    continue            # straight back over the parcel line it just crossed
                n = j << 4 | arr + 1
                if t + dt < best.get(n, 1 << 60):
                    best[n] = t + dt
                    before[n] = (s, link)
                    heapq.heappush(heap, (t + dt, n))
        return best, before

    @staticmethod
    def ends(best):
        """{node: its quickest state} over a states() result."""
        out = {}
        for s, t in best.items():
            if s >> 4 not in out or t < best[out[s >> 4]]:
                out[s >> 4] = s
        return out

    def tree(self, start):
        """Quickest-path tree from one node: {node: (node before, link key)}."""
        best, before = self.states(start)
        out = {}
        for i, s in self.ends(best).items():
            prev, link = before[s]
            out[i] = (prev >> 4 if prev is not None else None, link)
        return out

    def path(self, before, s):
        """[(node the link is left from, link key)] up to state s."""
        out = []
        while True:
            prev, link = before[s]
            if prev is None:
                break
            if link is not None:
                out.append((prev >> 4, link))
            s = prev
        return out[::-1]

    def parts(self):
        """The nodes of each connected part but the one with the most nodes, whatever way a link may be driven."""
        up = list(range(len(self.out)))

        def find(a):
            while up[a] != a:
                up[a] = a = up[up[a]]
            return a
        for i, links in enumerate(self.out):
            for link in links:
                up[find(i)] = find(link[0])
        found = collections.defaultdict(list)
        for i in range(len(up)):
            found[find(i)].append(i)
        return sorted(found.values(), key=len, reverse=True)[1:]

    def accept(self, cut_off, named):
        """Leave the parts the extract gives no way in to the parts rule; returns notes on those refused.

        cut_off is osm_roads.py's --cut-off list, named the profile's {way id: reason}. A part
        of the card is one of the list's when every node of it lies on that part's ways."""
        own = [p for p in cut_off
               if not osm_roads.within_reach(1000 * p['km'], None if p['chain_km'] is None else 1000 * p['chain_km'])]
        near = collections.defaultdict(set)       # 0.01 degree square: the parts with a way through it
        for k, p in enumerate(own):
            for line in p['lines']:
                for a, b in zip(line, line[1:]):
                    for x in range(math.floor(min(a[0], b[0]) * 100) - 1, math.floor(max(a[0], b[0]) * 100) + 2):
                        for y in range(math.floor(min(a[1], b[1]) * 100) - 1, math.floor(max(a[1], b[1]) * 100) + 2):
                            near[x, y].add(k)
        notes = []
        for nodes in self.parts():
            lat, lon = self.place[nodes[0]]
            for k in sorted(near.get((math.floor(lon * 100), math.floor(lat * 100)), ())):
                p = own[k]
                if any(off_ways(self.place[i], p['lines']) > ON_WAY_METRES for i in nodes):
                    continue
                if p['km'] > card_check.PART_LISTED_KM and not any(named.get(w) for w in p['ways']):
                    notes.append('the part of %.1f km at %.4f,%.4f has no way in within reach but is over %d km: its ends count until the profile\'s '
                                 '[roads] cut_off_named gives one of its ways (%s) and the reason'
                                 % (p['km'], *p['at'], card_check.PART_LISTED_KM, ', '.join(map(str, p['ways'][:3]))))
                    break
                why = 'no way in' if p['chain_km'] is None else 'its way in is %.1f km of left-out way' % p['chain_km']
                self.owned.update((i, (p['km'], *p['at'], ', '.join(p['names']), why)) for i in nodes)
                break
        return notes

    def routes(self, count, seed=1, per=12):
        """[(start, end, [(node the link is left from, link key)])] for `count` routes, `per` from each start.

        The ends are at least a quarter of the map's width apart, drawn parcel by parcel so
        towns do not take them all."""
        rng = random.Random(seed)
        if not self.place:
            return []
        by_parcel = collections.defaultdict(list)
        for i, p in enumerate(self.place):
            by_parcel[int(p[0] * 12), int(p[1] * 8)].append(i)
        cells = sorted(by_parcel)
        pick = lambda: rng.choice(by_parcel[rng.choice(cells)])
        lats, lons = [p[0] for p in self.place], [p[1] for p in self.place]
        far = km((min(lats), min(lons)), (max(lats), max(lons))) / 4
        out = []
        for _ in range(4 * count):
            if len(out) >= count:
                break
            start = pick()
            best, before = self.states(start)
            reach = self.ends(best)
            drawn = [pick() for _ in range(20 * per)]
            lost = [j for j in drawn if j not in reach]
            ends = [j for j in drawn if j in reach and km(self.place[start], self.place[j]) >= far]
            self.st['starts'] += 1
            if ends:
                mine = [j for j in lost if j in self.owned]
                self.st['ends drawn'] += len(drawn)
                self.st['ends on a part the extract has no way in to'] += len(mine)
                self.st['ends not reached'] += len(lost) - len(mine)
                self.excused.update(self.owned[j] for j in mine)
                self.unreached.update(by_cell(self.place[j]) for j in lost if j not in self.owned)
            else:
                self.st['starts without a route'] += 1
                self.stranded.append(self.place[start])
            for end in ends[:min(per, count - len(out))]:
                out.append((start, end, self.path(before, reach[end])))
        return out


def off_ways(place, lines):
    """Metres from a (lat, lon) to the nearest of the polylines of (lon, lat) points."""
    lat, lon = place
    kx, ky = 111320 * math.cos(math.radians(lat)), 111320
    best = math.inf
    for line in lines:
        for (x0, y0), (x1, y1) in zip(line, line[1:]):
            ax, ay, bx, by = (x0 - lon) * kx, (y0 - lat) * ky, (x1 - lon) * kx, (y1 - lat) * ky
            dx, dy = bx - ax, by - ay
            t = max(0.0, min(1.0, -(ax * dx + ay * dy) / (dx * dx + dy * dy))) if dx or dy else 0.0
            best = min(best, math.hypot(ax + t * dx, ay + t * dy))
    return best


def leave_to_parts_rule(graph, card, cut_off, limits, named):
    """Graph.accept, but only on a card that passes card_check's parts rule; returns the notes."""
    if card_check.check_parts(card.L1, card.L2, card.lev[4], card.lev[5], card.origin, limits)['passed']:
        return graph.accept(cut_off, named or {})
    return ['the parts rule fails on this card, so an end on a cut-off part counts like any other']


def drive(card, count=300, seed=1, cut_off=None, limits=None, named=None):
    """Run the lookups over `count` routes on a card, then check its edge triples.

    cut_off, limits and named are osm_roads.py's --cut-off list and the profile's cut_off_km
    and cut_off_named: with them an end on a part the extract has no way in to is left to the parts rule."""
    graph = Graph(card.L1)
    notes = leave_to_parts_rule(graph, card, cut_off, limits, named) if cut_off is not None else []
    r = judge(graph, level1_shapes(card), drawn_links(card), walks(card), link_nodes(card), count, seed)
    r['notes'] = notes + r['notes']
    return add_edge_triples(r, *edge_triples(card.L1, card.L2, card.tile_of))


def add_edge_triples(r, st, per, notes):
    """Fold the edge triple counts into a drive result; any wrong one fails it."""
    bad = st['L2 edge triples wrong'] + st['L2 edge triples child out of range'] + st['L2 edge triples far node with no block']
    for k in ('L2 edge triples', 'L2 edge triples wrong', 'L2 edge triples child out of range',
              'L2 edge triples far node with no block', 'L2 edge triples off the card'):
        r['counts'][k] = st[k]
    tiles = ['%s %d of %d wrong, %d out of range' % (t, T['L2 edge triples wrong'], T['L2 edge triples'], T['L2 edge triples child out of range'])
             for t, T in sorted(per.items()) if T['L2 edge triples wrong'] or T['L2 edge triples child out of range'] or T['L2 edge triples far node with no block']]
    r['notes'] = notes + (['edge triples by tile: ' + '; '.join(tiles)] if tiles else []) + r['notes'] + [
        'pass at every level-2 edge triple naming the far node\'s own (cell, level-1 child)']
    r['passed'] = r['passed'] and not bad
    return r


def level_path(at, meeting, first, last, most):
    """The fewest links of a level, `most` at most, that run from link `first` to link `last`
    meeting node to node, not counting those two; None when there is no such run."""
    goal = at.get(last, set())
    before, ring = {first: None}, [first]
    for _ in range(most):
        nxt = []
        for z in ring:
            for p in at.get(z, ()):
                for y in meeting[p]:
                    if y in before or y == last:
                        continue
                    before[y] = z
                    if at[y] & goal:
                        way = [y]
                        while before[way[-1]] != first:
                            way.append(before[way[-1]])
                        return way[::-1]
                    nxt.append(y)
        ring = nxt
    return None


def judge(graph, shapes, drawn, walked, nodes, count=300, seed=1):
    """Route over the graph and look every link up in the tables the functions above make.

    Returns card_check's result dict. Its notes list every miss once, where a route first met it."""
    st, misses, left, strayed, followed = collections.Counter(), {}, {}, {}, set()
    classes = {level: {key[2] for key in at} for level, at in nodes.items()}
    meeting = {level: collections.defaultdict(set) for level in nodes}
    for level, at in nodes.items():
        for key, places in at.items():
            for p in places:
                meeting[level][p].add(key)
    seen = {1: set(), 2: set(), 4: set(), 5: set()}
    # a parcel whose record did not load has links nothing can be said of
    parcels = {1: {key[0] for key in shapes}, **{level: {key[:2] for key in at} for level, at in nodes.items()}}

    def miss(level, key):
        """What the unit would not find of one upper link, or None."""
        if key not in nodes[level]:
            return 'named from level 1 but not in the graph'
        if key not in drawn[level]:
            return 'no shape'
        if drawn[level][key]:
            return drawn[level][key]
        if walked[level].get(key, 'walked') not in ('walked', 'walk leaves the loaded tiles'):
            return 'does not expand: ' + walked[level][key]

    def use(level, key, place):
        if key[:2] in parcels[level] and key not in seen[level]:
            seen[level].add(key)
            what = miss(level, key)
            if what:
                misses[level, key] = (what, place)

    driven = 0.0
    for start, end, path in graph.routes(count, seed):
        st['routes'] += 1
        driven += km(graph.place[start], graph.place[end])
        on = {}             # level: (the last link of the level, the level-1 links since that named none)
        used = set()
        for i, link in path:
            shape = shapes.get(link)
            if link not in seen[1] and link[0] in parcels[1]:
                seen[1].add(link)
                if shape is None or not shape[0]:
                    misses[1, link] = ('no shape' if shape is None else 'shape in the wrong layer', graph.place[i])
            for level in (2, 4, 5):
                key = shape[1].get(level) if shape else None
                if key is None:
                    if level in on and link[1] in classes[level]:
                        on[level][1].append((i, link))
                    else:
                        on.pop(level, None)
                    continue
                last, gap = on.get(level, (key, []))
                if gap and last != key and not nodes[level].get(last, set()) & nodes[level].get(key, set()):
                    # the level's own links from the one to the other stand in for the level-1 links that name none
                    through = {z for p in nodes[level].get(last, ()) for z in meeting[level][p]
                               if z not in (last, key) and nodes[level][z] & nodes[level].get(key, set())}
                    for z in sorted(through):
                        use(level, z, graph.place[gap[0][0]])
                    loaded = last[:2] in parcels[level] and key[:2] in parcels[level]
                    if not through and len(gap) <= JUNCTION and loaded:
                        left.setdefault((level, gap[0][1]), (graph.place[gap[0][0]], len(gap)))
                    elif not through and loaded:
                        way = level_path(nodes[level], meeting[level], last, key, len(gap))
                        for z in way or ():
                            use(level, z, graph.place[gap[0][0]])
                        if way is None:
                            strayed.setdefault((level, gap[0][1]), (graph.place[gap[0][0]], len(gap)))
                        else:
                            followed.add((level, gap[0][1]))
                    elif not through:
                        st['L%d stretches into a parcel not loaded' % level] += 1
                on[level] = (key, [])
                used.add(level)
                use(level, key, graph.place[i])
        for level in (2, 4, 5):
            st['L%d routes with no link' % level] += bool(nodes[level]) and level not in used
    st['km'] = round(driven)
    st.update(graph.st)
    notes = ['level %d link class %d id %d in parcel %s at %.4f,%.4f: %s' % (level, key[-2], key[-1], key[:-2] if level > 1 else key[0], *place, what)
             for (level, key), (what, place) in sorted(misses.items(), key=lambda kv: (kv[0][0], kv[1][1]))]
    notes += ['level %d: a route falls off it at %.4f,%.4f for %d level-1 links of its classes (class %d id %d in parcel %s the first)'
              % (level, *place, n, link[1], link[2], link[0]) for (level, link), (place, n) in sorted(left.items(), key=lambda kv: (kv[0][0], kv[1][0]))]
    notes += ['level %d: a route leaves it at %.4f,%.4f for %d level-1 links of its classes and no run of its own links of that length joins the two ends (class %d id %d in parcel %s the first)'
              % (level, *place, n, link[1], link[2], link[0]) for (level, link), (place, n) in sorted(strayed.items(), key=lambda kv: (kv[0][0], kv[1][0]))]
    ok = True
    for level in (1, 2, 4, 5):
        stuck = sum(k[0] == level and v[0].startswith('does not expand') for k, v in misses.items()) + sum(k[0] == level for k in left)
        st['L%d links driven' % level] = len(seen[level])
        if level > 1:
            st['L%d stretches not followed' % level] = sum(k[0] == level for k in strayed)
            st['L%d stretches followed on its own links' % level] = sum(k[0] == level for k in followed)
        st['L%d not drawn' % level] = sum(k[0] == level for k in misses) + sum(k[0] == level for k in left) - stuck
        ok = ok and not st['L%d not drawn' % level]
        if level > 1:
            st['L%d not expanding' % level] = stuck
            ok = ok and not stuck and st['L%d routes with no link' % level] <= OFF_LEVEL * st['routes']
    if st['routes'] < count:
        ok = False
        notes.append('%d routes driven of the %d asked for' % (st['routes'], count))
    judged = st['ends drawn'] - st['ends on a part the extract has no way in to']
    share = st['ends not reached'] / judged if judged else 0.0
    if share > UNREACHED:
        ok = False
        notes.append('%d of %d ends were not reached from their start (%.2f%%, the limit is %.2f%%)'
                     % (st['ends not reached'], judged, 100 * share, 100 * UNREACHED))
    if st['starts without a route'] > STRANDED:
        ok = False
        notes.append('%d starts drove no route, the limit is %d' % (st['starts without a route'], STRANDED))
    if graph.unreached:
        notes.append('ends not reached, by the corner of their cell: ' + ', '.join(
            '%.3f,%.3f x%d' % (lat, lon, n) for (lat, lon), n in graph.unreached.most_common(12)))
    notes += ['the start at %.4f,%.4f drove no route' % p for p in graph.stranded[:12]]
    notes += ['%d ends left to the parts rule: on the part of %.2f km at %.4f,%.4f%s, %s in the extract'
              % (n, km, lat, lon, ' (%s)' % names if names else '', why) for (km, lat, lon, names, why), n in graph.excused.most_common()]
    notes.append('pass at every driven link drawn and expanding, %d%% of the routes using no link of a level, every route asked for driven, '
                 '%.2f%% of the ends not reached and %d start with no route' % (100 * OFF_LEVEL, 100 * UNREACHED, STRANDED))
    return card_check.result('drives', ok, st, notes)


def cut_off_lists(lists, profiles):
    """(parts, limits, named) of a card: every country's --cut-off list in one, the parts rule's
    limits of the first profile, as card_check.py takes them, and the parts any profile names."""
    if not lists:
        return None, None, None
    cut_off = [p for path in lists for p in json.load(open(path))]
    limits, named = None, None
    if profiles:
        import clarion_profile
        loaded = [clarion_profile.load(p) for p in profiles]
        limits, named = loaded[0].cut_off_km, {k: v for P in loaded for k, v in P.cut_off_named.items()}
    return cut_off, limits, named


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--card')
    ap.add_argument('--tiles', nargs='*', default=[])
    ap.add_argument('--lev')
    ap.add_argument('--routes', type=int, default=300)
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--cut-off', nargs='+', help='osm_roads.py --cut-off\'s list of the parts off the net, one for each country of the card')
    ap.add_argument('--profile', nargs='+', help='the profile the card was built from, for the parts rule\'s limits and the parts it names; '
                    'more of them, one for each country, add the parts they name')
    args = ap.parse_args(argv)
    cut_off, limits, named = cut_off_lists(args.cut_off, args.profile)
    if args.card:
        files = card_check.extract_card(args.card)
        names = [k for k in sorted(files) if k.upper().startswith('MAPAL001/') and not k.upper().endswith('LEV3456R.DAT')]
        tiles = [files[k] for k in names]
        lev = next((v for k, v in files.items() if k.upper().endswith('LEV3456R.DAT')), None)
    else:
        tiles, lev, names = args.tiles, args.lev, None
    r = drive(Card(tiles, lev, names), args.routes, args.seed, cut_off, limits, named)
    card_check.print_report(os.path.basename(args.card or 'tiles'), [r])
    if args.json:
        print(json.dumps(r, indent=2, default=str))
    return 0 if r['passed'] else 1


if __name__ == '__main__':
    gc.disable()    # millions of live records, collected over and over; the peak is the same without
    sys.exit(main(sys.argv[1:]))
