#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Section-2 level-1 records for every parcel of a tile cell, from OSM ways. Ways are cut at parcel edges into edge nodes linked through a pseudo-entry across parcels."""
import collections, collections.abc, dataclasses, itertools, json, math, os, struct, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_tile, clarion_bg, clarion_format, clarion_profile, rd_encode, fa_encode, shape_index, osm_roads, sec4_write
from clarion_bg import tile_cell, mesh_to_lon, mesh_to_lat, parcel_geo

PSIZE = {1: (1.875 / 60, 1.25 / 60), 2: (7.5 / 60, 5 / 60)}   # degrees per parcel
DIRM = {1: 1, 2: 4}
SIDES = {'top': 0x8000, 'right': 0xa000, 'bottom': 0xc000, 'left': 0xe000}
FACING = {'top': 'bottom', 'bottom': 'top', 'left': 'right', 'right': 'left'}

# keeps level-2 directories on the card's existing grid (only the remainder mod directory size matters)
ORIGIN = (32, 904)
COUNTRY = None     # ISO 3166 numeric code for every section-2 record, from the profile
SPEED_UNIT = 'km/h'   # the unit the country's signs are posted in, from the profile
FMT = clarion_format.DEFAULT
# --keep-names: (level, y, x, row, col) -> (label bytes, count) of the place, water and POI names
# already in that parcel's background record
KEEP_BASE = None
# --drop-names BOUNDARY: (level, lon0, lat0, w, h) -> gone(x, y) or None (lev_add_roads.drop_inside):
# the card's place, water and POI labels inside the area boundary are left out, as the background
# step writes OSM's there
DROP_NAMES = None
# QY7: (level, y, x, row, col) -> the three area codes the source tile's own names items carry there
AREA_BASE = None
AREA_OTHER = {}    # country -> the same for a neighbour's roads in this cell
PARCEL_COUNTRIES = None   # (level, y, x, row, col) -> the countries the source tile names there, for a joined road set


@dataclasses.dataclass
class EncodeState:
    """What encode_parcels counted and produced on its last call."""
    regs_written: int = 0
    regs_dropped: int = 0
    regs_covered: int = 0
    no_twin: int = 0
    l1_missing: int = 0
    l1_mismatch: int = 0
    l1_near: int = 0
    l1_next_missing: int = 0
    l1_next_across: int = 0
    unpaired: list = dataclasses.field(default_factory=list)
    index: dict = dataclasses.field(default_factory=dict)
    signposts: dict = dataclasses.field(default_factory=dict)
    oversize: list = dataclasses.field(default_factory=list)     # (parcel, bytes) of level-1 road records past ROAD_RECORD_BYTES


@dataclasses.dataclass
class BuildState:
    """Tallies and caches the passes keep between calls."""
    signpost_dropped: collections.Counter = dataclasses.field(default_factory=collections.Counter)
    lane_dropped: collections.Counter = dataclasses.field(default_factory=collections.Counter)
    find_dropped: collections.Counter = dataclasses.field(default_factory=collections.Counter)
    road_signs: int = 0     # ordinary roads signed where their way starts
    near_cache: dict = dataclasses.field(default_factory=dict)
    near_max_m: float = 0.0
    near_other_way: int = 0
    by_heading: int = 0
    stats: collections.Counter = dataclasses.field(default_factory=collections.Counter)   # upper_links, last call
    against: dict = dataclasses.field(default_factory=dict)
    stale_replaced: int = 0
    names_dropped: int = 0
    area_grid: dict | None = None
    area_grids: dict = dataclasses.field(default_factory=dict)
    blank_header: dict = dataclasses.field(default_factory=dict)
    untouched: int = 0
    blank: int = 0
    lost: int = 0


@dataclasses.dataclass
class Fold:
    l1: dict
    upper: dict
    turned: int
    new: dict = dataclasses.field(default_factory=dict)


ENC = EncodeState()
STATE = BuildState()


def use_profile(P):
    global ORIGIN, COUNTRY, SPEED_UNIT, FMT
    ORIGIN = P.mesh_origin
    COUNTRY = P.country
    SPEED_UNIT = P.speed_unit
    FMT = rd_encode.FMT = fa_encode.FMT = P.fmt
    fa_encode.LIFT_SECONDARY = P.lift_secondary
    fa_encode.LIFT_ROUTES = frozenset(P.lift_routes)
    fa_encode.LEVEL5_FIRST = frozenset(P.level5_routes)


def parcel_of(lon, lat, level=1):
    PW, PH = PSIZE[level]; m = DIRM[level]
    oy, ox = ORIGIN
    x = 924 + math.floor(lon); y = math.floor(lat * 1.5)
    y -= (y - oy) % m; x -= (x - ox) % m       # snap to the directory grid
    col = int((lon - mesh_to_lon(x)) / PW); row = int((lat - mesh_to_lat(y)) / PH)
    return (y, x, min(row, 31), min(col, 31))

def beside_corner(i, crossings, a, b, size, near):
    """Crossing i of the segment a-b, moved one unit along its line where it sits on a parcel
    corner. A corner key reads as a left or right edge node, so a crossing of the top or bottom
    line there found no twin, and a road through the corner itself lost the parcel in between."""
    t, axis, _ = crossings[i]
    p = [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]
    o = 1 - axis
    line = round(p[o] / size[o]) * size[o]
    if abs(p[o] - line) / size[o] * 2048 < near:
        # the side of that line the road is on here: b's once this segment has crossed it
        j = next((j for j, c in enumerate(crossings) if c[1] == o and abs(c[2] - line) < size[o] / 2), None)
        if j is None: side = 1 if a[o] + b[o] >= 2 * line else -1
        else: side = (1 if b[o] > a[o] else -1) * (1 if j < i else -1)
        p[o] = line + side * size[o] / 2048
    return tuple(p)

def cut(pts, level=1):
    """Insert points where a polyline crosses a parcel edge; yield (parcel, [pts]) runs."""
    PW, PH = PSIZE[level]
    # level 2 gets the level-1 cut points (pin_crossings) and reads them in units four times the size
    near = ON_LINE * (PSIZE[2][0] / PW if level == 1 else 1)
    out = []; cur = None; run = []
    for a, b in zip(pts, pts[1:]):
        crossings = []      # (t, 0 for a line of longitude or 1 for one of latitude, the line)
        for k in itertools.count(1):
            lon = math.floor(min(a[0], b[0]) / PW) * PW + k * PW
            if lon >= max(a[0], b[0]): break
            if b[0] != a[0]: crossings.append(((lon - a[0]) / (b[0] - a[0]), 0, lon))
        for k in itertools.count(1):
            lat = math.floor(min(a[1], b[1]) / PH) * PH + k * PH
            if lat >= max(a[1], b[1]): break
            if b[1] != a[1]: crossings.append(((lat - a[1]) / (b[1] - a[1]), 1, lat))
        # a crossing at a point the line already has (pin_crossings) is not cut again
        crossings = sorted(c for c in crossings if ON_POINT < c[0] < 1 - ON_POINT)
        seg = [a, *(beside_corner(i, crossings, a, b, (PW, PH), near) for i in range(len(crossings))), b]
        for p, q in zip(seg, seg[1:]):
            mid = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2); pc = parcel_of(*mid, level)
            if pc != cur:
                if run: out.append((cur, run))
                cur, run = pc, [p]
            run.append(q)
    if run: out.append((cur, run))
    return out

ON_POINT = 1e-9
ON_LINE = 1e-3      # units from a parcel line within which a point has the line's key

def pin_crossings(ways):
    """Give each way the points where it crosses a level-2 parcel line, as level 1 cuts them, and
    return those points. Level 2 simplifies harder, so it would cut the line a little off the
    level-1 node; kept through its simplify, the two levels share the node. Factory B50R068R:
    41,875 of 41,875 level-2 nodes sit on a level-1 node. Where a way dips over a line and
    comes back, its farthest point over the line is returned too: without one the level-2
    simplify flattens the dip onto the line and level 2 has no link in that parcel for the
    level-1 links there to name."""
    def above(pc): return (pc[0] * 32 + pc[2]) // 4, (pc[1] * 32 + pc[3]) // 4
    pinned = set()
    for w in ways:
        runs = cut(w['nodes'], 1)
        if len(runs) < 2: continue
        nodes = list(runs[0][1]); visit = None
        for (prev, _), (pc, run) in zip(runs, runs[1:]):
            if above(prev) != above(pc):
                if visit is not None:
                    a, b = nodes[visit], run[0]; inner = nodes[visit + 1:]
                    axis = 0 if abs(a[0] - b[0]) < abs(a[1] - b[1]) else 1
                    if inner and abs(a[axis] - b[axis]) < ON_POINT:
                        pinned.add(tuple(max(inner, key=lambda p: abs(p[axis] - a[axis]))))
                pinned.add(tuple(run[0])); visit = len(nodes) - 1
            nodes += run[1:]
        w['nodes'] = nodes
    return pinned

def quant(p, pc, level=1):
    lon0, lat0, w, h = parcel_geo(level, *pc)
    return (max(0, min(2047, round((p[0] - lon0) / w * 2048))), max(0, min(2047, round((p[1] - lat0) / h * 2048))))

def dist(a, b):
    m = math.radians((a[1] + b[1]) / 2)
    return math.hypot((b[0] - a[0]) * 111320 * math.cos(m), (b[1] - a[1]) * 111320)

MAX_INNER = 40    # longer runs get a graph node instead of riding inside the link
MAX_POINTS = 64

def off_parcel_lines(ways):
    """Move a junction that quantizes onto a level-1 parcel line (level-2 lines are a subset) one unit
    into the parcel east or north of it. A factory parcel-edge node has exactly one real link (113,466 of
    113,466 L1 and 69,498 of 69,498 L2 nodes on B30R070R/B48R060R): a junction never sits on a line.
    Left there, the hierarchy pass takes the edge entry's twin index for a node of the own record
    (seen on two test cards, PC 0x364d44)."""
    shared = collections.Counter(tuple(p) for w in ways for p in w['nodes'])
    def off(v, per):
        # within half a unit of a line at this level's scale (32 x 48 parcels per degree at level 1,
        # 8 x 12 at level 2): 2046.5 and up rounds to the cut node's key 2047 (2048 is clamped)
        f = v * per * 2048; r = f - math.floor(f / 2048) * 2048
        if r < 0.5 or r > 2046.5: return (math.floor(f / 2048 + 0.5) * 2048 + 1.125) / (per * 2048)
        return None
    moved = {}
    for p, n in shared.items():
        if n < 2: continue
        lon, lat = p
        # each axis on its own: a level-2 line is a level-1 line too, so the level-2 step
        # (1.125 level-2 units = 4.5 level-1 units, about 3 m) clears both; else 4.5 level-1 units
        nlon = off(lon + 924, 8) or off(lon + 924, 32)
        nlat = off(lat, 12) or off(lat, 48)
        if nlon is not None or nlat is not None:
            moved[p] = [nlon - 924 if nlon is not None else lon, nlat if nlat is not None else lat]
    for w in ways: w['nodes'] = [moved.get(tuple(q), q) for q in w['nodes']]
    return moved

def split_keys(runs, force: collections.abc.Set = frozenset()):
    """{(key, point): free key next to it} for the points of one parcel that round to a key
    another point has. Junctions two or three metres apart are one level-2 unit, and merged
    into one node the links from the second have no level-1 shape at the node's level-1
    twin. Factory B50R068R keeps them apart: 154 of 41,875 level-2 nodes share a place.
    The same goes for two ways that only pass within a unit of each other."""
    seen = collections.Counter(tuple(p) for q, _ in runs for _, p in q)
    ends = {tuple(q[i][1]) for q, _ in runs for i in (0, -1)}
    at = collections.defaultdict(set); used = set()
    for q, _ in runs:
        for key, p in q:
            used.add(key); p = tuple(p)
            if (p in ends or seen[p] > 1 or p in force) and 0 < key[0] < 2047 and 0 < key[1] < 2047: at[key].add(p)
    def free_key(key):
        return next((k for d in range(1, 2046) for dx in range(-d, d + 1) for dy in range(-d, d + 1)
                     for k in [(key[0] + dx, key[1] + dy)]
                     if max(abs(dx), abs(dy)) == d and 0 < k[0] < 2047 and 0 < k[1] < 2047 and k not in used), None)
    out = {}
    for key in sorted(k for k, pts in at.items() if len(pts) > 1):
        for p in sorted(at[key])[1:]:
            nk = free_key(key)
            if nk: used.add(nk); out[key, p] = nk
    # A plain point of one way on the key of another way's point makes a node of both too
    # (touch counts keys), and level 1 gets its node at one of the two places only. The way
    # with a junction there keeps the key, else the first; each other way's points move.
    held = collections.defaultdict(lambda: collections.defaultdict(set))
    for n, (q, _) in enumerate(runs):
        for key, p in q:
            p = tuple(p)
            if (key, p) not in out and 0 < key[0] < 2047 and 0 < key[1] < 2047: held[key][n].add(p)
    for key in sorted(k for k, by in held.items() if len(by) > 1):
        by = held[key]
        stay = [n for n in sorted(by) if by[n] & at[key]] or [min(by)]
        kept = set().union(*(by[n] for n in stay))
        for n in sorted(by):
            pts = by[n] - kept
            if n in stay or not pts: continue
            nk = free_key(key)
            if nk:
                used.add(nk)
                for p in pts: out[key, p] = nk
    return out

def build_graphs(ways, cell, level=1, chain=True, force: collections.abc.Set = frozenset(), only: collections.abc.Set | None = None):
    """Per parcel: nodes {key: ...} and links [(from, to, length, way id, name, hw, ref, maxspeed, inner points, chain id, one-way)].
    force: points that become nodes wherever a way passes them (level 1: the level-2 nodes).
    only: the points a node may be made at where no junction asks for one (the folded level 2:
    the nodes level 1 already has)."""
    def free(p): return only is None or tuple(p) in only
    yb, xb = tile_cell(cell)
    def inside(pc): return yb <= pc[0] < yb + 8 and xb <= pc[1] < xb + 8
    parcels = {}; raw = collections.defaultdict(list)
    for wy in ways:
        for pc, run in cut(wy['nodes'], level):
            # parcels just outside the cell are built too, so a border edge node finds its twin
            if not inside(pc) and not any(inside(neighbour(pc, sd, level)) for sd in SIDES): continue
            q = []
            lon0, lat0, w, h = parcel_geo(level, *pc)
            for p in run:
                key = quant(p, pc, level)
                ux, uy = (p[0] - lon0) / w * 2048, (p[1] - lat0) / h * 2048
                # only a cut point sits on a parcel line, and only on the line it was cut at. Anything
                # else stays a unit inside, or it merges with the cut node into two real links (never
                # on factory tiles), or beside a corner its twin is sought across the wrong line
                key = tuple(k if min(abs(u), abs(u - 2048)) < ON_LINE else min(2046, max(1, k)) for k, u in zip(key, (ux, uy)))
                q.append((key, p))
            raw[pc].append((q, wy))
    for pc, runs in raw.items():
        P = parcels.setdefault(pc, dict(nodes={}, links=[], runs=[], touch=collections.Counter(),
                                         touch_pts=collections.defaultdict(list)))
        # with the fold, what was a node before it keeps its own key as it did then
        moved = split_keys(runs, force | only if only else force)
        for full, wy in runs:
            q = []
            for key, p in full:
                key = moved.get((key, tuple(p)), key)
                if not q or q[-1][0] != key: q.append((key, p))
                # a point made a node for the fold is the one kept of two that share a key
                elif only is not None and tuple(p) in force and tuple(q[-1][1]) not in force and len(q) > 1: q[-1] = (key, p)
            if len(q) < 2: continue
            P['runs'].append((q, wy))
            P['touch'][q[0][0]] += 2; P['touch'][q[-1][0]] += 2   # a run end is always a node
            P['touch_pts'][q[0][0]].append(q[0][1]); P['touch_pts'][q[-1][0]].append(q[-1][1])
            for key, p in q[1:-1]: P['touch'][key] += 1; P['touch_pts'][key].append(p)
    # two ways crossing the parcel line within one unit of each other get one key, which would
    # make a border node with two real links (the factory has none). Give
    # the second and later crossing points the nearest free keys along the line. Both parcels
    # rank the union of their points at the key and of their used keys on the line, so the
    # twins still mirror even when one side dropped a run.
    def mirror(key, sd):
        gx, gy = key
        return (0 if sd == 'right' else 2047 if sd == 'left' else gx, 0 if sd == 'top' else 2047 if sd == 'bottom' else gy)
    def on_side(key, sd):
        gx, gy = key
        return {'right': gx == 2047, 'left': gx == 0, 'top': gy == 2047, 'bottom': gy == 0}[sd]
    def corner(key): return key[0] in (0, 2047) and key[1] in (0, 2047)
    remaps = {}
    for pc, P in parcels.items():
        remap = {}
        for sd in SIDES:
            N = parcels.get(neighbour(pc, sd, level))
            mine = {k: {tuple(p) for p in v} for k, v in P['touch_pts'].items() if on_side(k, sd)}
            # the neighbour meets this line on its opposite side; its keys are read in this parcel's frame
            theirs = {mirror(k, FACING[sd]): {tuple(p) for p in v}
                      for k, v in N['touch_pts'].items() if on_side(k, FACING[sd])} if N else {}
            used = set(mine) | set(theirs)
            along = 1 if sd in ('left', 'right') else 0
            for key in sorted(used):
                if corner(key): continue
                pts = mine.get(key, set()) | theirs.get(key, set())
                for pt in sorted(pts)[1:]:
                    nk = next((k for d in range(1, 2047) for s in (d, -d)
                               for k in [key[:along] + (key[along] + s,) + key[along + 1:]]
                               if 1 <= k[along] <= 2046 and k not in used), None)
                    if nk is None: continue
                    used.add(nk)
                    if pt in mine.get(key, ()): remap[(key, pt)] = nk
        if remap: remaps[pc] = remap
    for pc, remap in remaps.items():
        P = parcels[pc]
        P['touch'] = collections.Counter(); P['touch_pts'] = collections.defaultdict(list)
        for q, wy in P['runs']:
            q[:] = [(remap.get((key, tuple(p)), key), p) for key, p in q]
            P['touch'][q[0][0]] += 2; P['touch'][q[-1][0]] += 2
            P['touch_pts'][q[0][0]].append(q[0][1]); P['touch_pts'][q[-1][0]].append(q[-1][1])
            for key, p in q[1:-1]: P['touch'][key] += 1; P['touch_pts'][key].append(p)
    # a junction that only lands on the parcel line by quantization coincidence (not a
    # real crossing, since nothing matching touches the mirrored point in the neighbour) is
    # pulled 1 unit inward, so it can't be taken for an edge-crossing node with a twin. A
    # junction that is also a real crossing is left on the line instead: the neighbour has
    # the same input point at the mirrored key, so it mirrors like any other parcel-edge
    # node rather than splitting into two disconnected copies. All nudges are decided before
    # any parcel's touch_pts is touched, since a neighbour's crossing check reads them too.
    def crosses(pc, P, key, gx, gy, sd):
        npc = neighbour(pc, sd, level)
        if npc not in parcels: return False
        tw = (0 if sd == 'right' else 2047 if sd == 'left' else gx,
              0 if sd == 'top' else 2047 if sd == 'bottom' else gy)
        mine = P['touch_pts'][key][0]
        return any(dist(p, mine) < 0.5 for p in parcels[npc]['touch_pts'].get(tw, ()))
    all_nudges = {}
    for pc, P in parcels.items():
        touch = P['touch']
        nudge = {}
        for key, n in touch.items():
            gx, gy = key
            if n > 2 and (gx in (0, 2047) or gy in (0, 2047)):
                sides = [sd for sd, ok in (('right', gx == 2047), ('left', gx == 0),
                                            ('top', gy == 2047), ('bottom', gy == 0)) if ok]
                if any(crosses(pc, P, key, gx, gy, sd) for sd in sides): continue
                nk = (1 if gx == 0 else 2046 if gx == 2047 else gx,
                      1 if gy == 0 else 2046 if gy == 2047 else gy)
                if nk != key: nudge[key] = nk
        all_nudges[pc] = nudge
    for pc, P in parcels.items():
        touch = P['touch']
        nudge = all_nudges[pc]
        if nudge:
            for k, nk in nudge.items(): touch[nk] = touch.pop(k)
            kept = []
            for q, wy in P['runs']:
                for i, (key, p) in enumerate(q):
                    if key in nudge: q[i] = (nudge[key], p)
                dedup = [q[0]]
                for item in q[1:]:
                    if item[0] != dedup[-1][0]: dedup.append(item)
                if len(dedup) >= 2: kept.append((dedup, wy))
            P['runs'] = kept
        cands = []   # (part, way, run) of every link, in run order
        for rid, (q, wy) in enumerate(P['runs']):
            start = 0
            def emit(seg):
                # split a run that closes on itself, so no link joins a node to itself
                m = min((j for j in range(1, len(seg) - 1) if free(seg[j][1])), key=lambda j: abs(j - len(seg) // 2), default=len(seg) // 2)
                parts = [seg[:m + 1], seg[m:]] if seg[0][0] == seg[-1][0] and len(seg) > 2 else [seg]
                for part in parts:
                    if part[0][0] != part[-1][0]: cands.append((part, wy, rid))
            for i in range(1, len(q)):
                if chain and touch[q[i][0]] < 2 and tuple(q[i][1]) not in force:
                    if i - start <= MAX_INNER: continue
                    if only is not None:
                        ok = [j for j in range(start + 1, i) if tuple(q[j][1]) in only]
                        if ok: emit(q[start:ok[-1] + 1]); start = ok[-1]
                        continue
                emit(q[start:i + 1]); start = i
        del P['runs'], P['touch'], P['touch_pts']
        # Two links between one pair of nodes: a crescent that leaves a street and comes back
        # to it, or the two sides of a split road. One stays whole and each other one is cut
        # at a middle point, which becomes a node, so both roads are on the map. The one that
        # stays is one with no point to cut at, else the shortest. A second with no point
        # is the same path twice and is dropped.
        pairs = collections.defaultdict(list)
        for i, (part, wy, rid) in enumerate(cands):
            pairs[frozenset((part[0][0], part[-1][0]))].append(i)
        def length(part): return sum(dist(part[j][1], part[j + 1][1]) for j in range(len(part) - 1))
        def has_middle(i, ends):
            part, wy, _ = cands[i]
            inner = part[1:-1] if len(part) > 2 else dropped_point(part, wy, pc, level, ends)
            return any(key not in ends and free(p) for key, p in inner)
        cut_at = {}
        for ends, idx in pairs.items():
            if len(idx) == 1: continue
            short = min(idx, key=lambda i: (has_middle(i, ends), length(cands[i][0])))
            for i in idx:
                if i == short: continue
                part = cands[i][0]
                if len(part) == 2: part[1:1] = dropped_point(part, cands[i][1], pc, level, ends)
                mids = [j for j in range(1, len(part) - 1) if part[j][0] not in ends and free(part[j][1])]
                cut_at[i] = mids[len(mids) // 2] if mids else None
        for i, (part, wy, rid) in enumerate(cands):
            j = cut_at.get(i, 0)
            if j is None: continue
            for piece in ([part[:j + 1], part[j:]] if j else [part]):
                for key, p in (piece[0], piece[-1]): P['nodes'].setdefault(key, dict(geo=p, edge=None))
                P['links'].append((piece[0][0], piece[-1][0], max(1.0, length(piece)), wy['id'], wy.get('name'),
                                   wy['hw'], wy.get('ref'), wy.get('maxspeed'), [k for k, _ in piece[1:-1]], rid,
                                   wy.get('dir', 0), wy.get('junction'),
                                   inside_piece(tuple(piece[0][1]), tuple(piece[-1][1]), wy), wy.get('country'),
                                   wy.get('assumed'), wy.get('avoid')))
        if chain: P['links'] = chain_links(P['links'])
        P['links'] = layer_order(P['links'], level)
    for pc, P in parcels.items():
        y, x, row, col = pc
        for key, nd in P['nodes'].items():
            gx, gy = key
            side = 'right' if gx == 2047 else 'left' if gx == 0 else 'top' if gy == 2047 else 'bottom' if gy == 0 else None
            if side: nd['edge'] = side
    # a node on the line with nothing at the mirrored point in an already-built neighbour was
    # never a real crossing either (typically a dead end that just happens to quantize onto
    # the line); nudge it off the line rather than leave it looking like a crossing with no
    # edge entry; a neighbour that was never built at all (genuinely outside this run) is left
    # alone, since that is the ordinary tile-edge case, not this defect
    for pc, P in parcels.items():
        renames = {}
        for key, nd in P['nodes'].items():
            if not nd['edge']: continue
            npc = neighbour(pc, nd['edge'], level)
            if npc not in parcels: continue
            gx, gy = key
            tw = (0 if nd['edge'] == 'right' else 2047 if nd['edge'] == 'left' else gx,
                  0 if nd['edge'] == 'top' else 2047 if nd['edge'] == 'bottom' else gy)
            if tw in parcels[npc]['nodes']: continue
            nk = (1 if gx == 0 else 2046 if gx == 2047 else gx,
                  1 if gy == 0 else 2046 if gy == 2047 else gy)
            if nk != key and nk not in P['nodes']: renames[key] = nk
        for key, nk in renames.items():
            nd = P['nodes'].pop(key); nd['edge'] = None; P['nodes'][nk] = nd
        if renames:
            P['links'] = [(renames.get(l[0], l[0]), renames.get(l[1], l[1])) + l[2:] for l in P['links']]
    for pc, P in parcels.items():
        # factory order: node class (lowest class among its links), then x, y; the unit-0 pair
        # table counts nodes per class slot, so a slot must be one contiguous index range
        ncls = {}
        for l in P['links']:
            c = fa_encode.layer_class(l[5], level)[1]
            for k in (l[0], l[1]): ncls[k] = min(c, ncls.get(k, c))
        keys = sorted(P['nodes'], key=lambda k: (ncls.get(k, 15), k[0], k[1]))
        P['order'] = keys; P['index'] = {k: i for i, k in enumerate(keys)}
        P['ring'] = not inside(pc)
    return parcels


def dropped_point(part, wy, pc, level, ends):
    """The middle point the level-2 simplify took from a two-point link, as [(key, point)], or
    []. With it the second side of a traffic island can be cut and kept: without, level 2
    has one side only and loses the other direction."""
    full = [tuple(p) for p in wy.get('full', ())]
    a, b = tuple(part[0][1]), tuple(part[1][1])
    if a not in full or b not in full: return []
    i, j = sorted((full.index(a), full.index(b)))
    inner = [(tuple(min(2046, max(1, v)) for v in quant(p, pc, level)), list(p)) for p in full[i + 1:j]]
    inner = [x for x in inner if x[0] not in ends]
    return inner[len(inner) // 2:len(inner) // 2 + 1]

def own(parcels):
    """The parcels of the cell itself, without the ring around it."""
    return {pc: P for pc, P in parcels.items() if not P['ring']}

def flip(c):
    """A chain of links turned to run the other way."""
    return [(l[1], l[0]) + l[2:8] + (l[8][::-1], l[9], -l[10]) + l[11:] for l in reversed(c)]

SLIP_METRES = 120     # fitted: the rule then matches 87.1% of the factory's one-way class 6-7 shapes on UK B50R068R, 88.2% on QY7 Finland
SLIP_WAYS = frozenset()
FOLD = True         # level 2 folds a way boundary where nothing differs (join_ways)

def slip_ways(ways):
    """Ids of the ways that take link code 3: a motorway_link, or a one-way *_link whose
    connector, the links joined through shared points, is SLIP_METRES long or more."""
    links = [w for w in ways if w['hw'].endswith('_link')]
    top = {}
    def find(i):
        while top.setdefault(i, i) != i: top[i] = top[top[i]]; i = top[i]
        return i
    first = {}
    for w in links:
        for p in map(tuple, w['nodes']):
            if p in first: top[find(w['id'])] = find(first[p])
            else: first[p] = w['id']
    length = collections.defaultdict(float)
    for w in links: length[find(w['id'])] += sum(dist(a, b) for a, b in zip(w['nodes'], w['nodes'][1:]))
    return frozenset(w['id'] for w in links if w['hw'] == 'motorway_link'
                     or w['dir'] != 0 and length[find(w['id'])] >= SLIP_METRES)

CARRIAGEWAY_METRES = 40      # across the median, to the carriageway the other way
CARRIAGEWAY_CLASSES = (3, 4)
CARRIAGEWAYS = frozenset()

def carriageways(ways, kind=lambda hw: fa_encode.layer_class(hw, 1)[1]):
    """Ids of the one-way trunk and primary ways that are one carriageway of a divided road:
    for half their length or more, a one-way way of the same name or number runs the other way
    within CARRIAGEWAY_METRES. Factory one-way links of class 3 and 4 with such a twin in their
    parcel have link code 1 on 27,240 of 29,401 (QY8 B50R068R and B58R060R), two-way ones on 18
    of 102,295. Class 5 is left at 0: 4,013 of 5,604."""
    def xy(p): return p[0] * 111320 * math.cos(math.radians(p[1])), p[1] * 111320
    cell = 4 * CARRIAGEWAY_METRES
    grid = collections.defaultdict(list)
    own = {}
    for n, w in enumerate(ways):      # by place in the list: an id can be shared by the pieces of a cut way
        if (not w.get('dir') or w['hw'].endswith('_link') or w.get('junction') in ('roundabout', 'circular')
                or kind(w['hw']) not in CARRIAGEWAY_CLASSES): continue
        keys = [k for k in (('name', w.get('name')), ('ref', w.get('ref'))) if k[1]]
        pts = [xy(p) for p in (w['nodes'] if w['dir'] > 0 else w['nodes'][::-1])]
        own[n] = segs = [(a, b, keys) for a, b in zip(pts, pts[1:]) if a != b]
        for a, b, _ in segs:
            for cx in range(int(min(a[0], b[0]) // cell) - 1, int(max(a[0], b[0]) // cell) + 2):
                for cy in range(int(min(a[1], b[1]) // cell) - 1, int(max(a[1], b[1]) // cell) + 2):
                    for k in keys: grid[k, cx, cy].append((n, a, b))
    def near(p, a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)))
        return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy) < CARRIAGEWAY_METRES
    def against(a, b, c, d):
        """The two run more than 140 degrees apart."""
        return ((b[0] - a[0]) * (d[0] - c[0]) + (b[1] - a[1]) * (d[1] - c[1])) < -0.766 * math.dist(a, b) * math.dist(c, d)
    out = set()
    for i, segs in own.items():
        twinned = 0.0
        for a, b, keys in segs:
            mid = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
            if any(j != i and against(a, b, c, d) and near(mid, c, d)
                   for k in keys for j, c, d in grid.get((k, int(mid[0] // cell), int(mid[1] // cell)), ())):
                twinned += math.dist(a, b)
        if segs and 2 * twinned >= sum(math.dist(a, b) for a, b, _ in segs): out.add(ways[i]['id'])
    return frozenset(out)

CELL_MARGIN = 0.5     # degrees: four level-2 parcels east and west, six north and south

def near_cell(ways, cell):
    """The ways with a point in the cell or within CELL_MARGIN of it. The rules that look at a
    way's neighbours (slips, junction marks, ramps, rings, joined ways) reach a few hundred
    metres, and the graphs take the cell and one parcel around it."""
    x0, y0, x1, y1 = clarion_profile.cell_box(cell)
    x0 -= CELL_MARGIN; y0 -= CELL_MARGIN; x1 += CELL_MARGIN; y1 += CELL_MARGIN
    return [w for w in ways if any(x0 <= p[0] <= x1 and y0 <= p[1] <= y1 for p in w['nodes'])]

def home_water(ways):
    """The ways without the ferry water that leaves the country for good.

    A country's own set has each ferry's stretches past its border (osm_roads.py
    --ferry-water) for roads_join.py to keep or drop. One with a way of the country at both
    ends is a crossing at home through open water (Køge to Rønne) and roads_join keeps it
    whatever the other countries are. The rest run to harbours the set has no road in, where
    they meet each other: Finland's pick took two Helsinki lines that land on no level-5
    road for landed, by way of Tallinn."""
    ends = {tuple(q) for w in ways if w.get('water') for q in (w['nodes'][0], w['nodes'][-1])}
    if not ends: return ways
    shore = {q for w in ways if not w.get('water') for q in (tuple(w['nodes'][0]), tuple(w['nodes'][-1])) if q in ends}
    return [w for w in ways if not w.get('water') or (tuple(w['nodes'][0]) in shore and tuple(w['nodes'][-1]) in shore)]


def whole_set(rpath, skip, coarse, P, report, l2=None):
    """The road set, with what only the whole of it can say: which links end a carriageway,
    which minor ways level 2 needs to be one net (l2 is its road kinds) and, for the coarse
    levels, which routes level 5 takes."""
    if not rpath:
        raise SystemExit('no road set: set source.roads in the profile or pass roads.json')
    ways = home_water([w for w in json.load(open(rpath)) if w['hw'] not in skip])
    derive_dir(ways)
    ends = carriageway_links(ways)
    if ends: report.append(f'motorway links that are the end of a carriageway: {len(ends)}')
    both = two_way_motorways(ways)
    if both: report.append(f'motorway ways that run both ways, written as trunk roads: {both}')
    for w in ways: w['hw'] = fa_encode.road_kind(w['hw'], w.get('ref'))
    if coarse:
        # from every way, before any cell is cut out, so all cells pick the same routes
        km5, km4 = fa_encode.pick_level5(ways, *([P.level5_share] if P.level5_share is not None else []))
        report.append(f'level 5: {len(fa_encode.LEVEL5_ROUTES)} routes, {km5:.0f} of {km4:.0f} level-4 km; '
                      f'{len(fa_encode.PIECES)} unnumbered pieces between numbered roads')
    if l2:
        landed = []
        lifted, joined, left = lift_ways(ways, l2, landed)
        report.append('level 2: %d minor ways lifted to join %d parts to its net; %d parts still apart, %.1f km; '
                      '%d ferry ends landed on a level-2 road, %d left loose'
                      % (lifted, joined, len(left), sum(p[0] for p in left) / 1000,
                         sum(m is not None for m in landed), sum(m is None for m in landed)))
        if coarse:
            for level, (took, joined, left, on, loose, off, ashore) in sorted(join_levels(ways, l2).items()):
                report.append('level %d: %d ways put on it to join %d parts to its net; %d ways of small parts nothing '
                              'reaches taken off it; %d parts still apart, %.1f km'
                              % (level, took, joined, off, len(left), sum(p[0] for p in left) / 1000)
                              + ('; %d ferry ends landed on a level-4 road, %d left loose' % (on, loose) if on or loose else '')
                              + ('; %d ferries that land on a road off the level taken off it' % ashore if ashore else ''))
    return ways

def lift_ways(ways, l2, landed=None):
    """Mark the ways below level 2 that join a part of the level-2 net to the rest of it
    (w['lift']); returns (ways marked, parts joined, the parts left as osm_roads.joiners gives them).

    Level 2 takes roads by class, so a ferry that lands on a harbour road, or a main road
    that reaches the next one over a short street, is a piece of its own there and no route
    planned on level 2 gets to it. The factory's level 2 is one net: no ferry end of the QY7
    tiles B50R058R and B50R060R is loose on it, and the road at the landing is class 7 at 85
    of 179. The chain is the shortest by osm_roads.joiners. A ferry's own ends are landed one
    by one (landed, as joiners takes it): a line across a fjord cuts no part off, and a chain
    to one end would leave it a dead end."""
    l2 = set(l2) | {fa_encode.UNNUMBERED[h] for h in l2 if h in fa_encode.UNNUMBERED}
    rings = ring_kinds(ways, l2)
    fa_encode.RING_LEVELS.clear()           # main() fills it again, cell by cell
    ids = {}
    upper, lower, which = [], [], []
    for w in ways:
        refs = [ids.setdefault(tuple(p), len(ids)) for p in w['nodes']]
        if rings.get(w['id'], 'ring7') != 'ring9' and (w['id'] in rings or w['hw'] in l2):
            upper.append((refs, 1000 * fa_encode.way_km(w['nodes']), w['hw'] != 'ferry'))
        else:
            lower.append((refs, osm_roads._along(w['nodes']))); which.append(w)
    picked, joined, left = osm_roads.joiners(upper, lower, landed=[] if landed is None else landed)
    for k in {k for k, _, _ in picked}: which[k]['lift'] = True
    return len({k for k, _, _ in picked}), joined, left

def joined_minor(w):
    """Whether a way below class 6 is on level 4, where join_levels put it: it is class 6 then (fa_encode.RAMPS)."""
    return (7 <= fa_encode.CLASSES.get(w['hw'], fa_encode.DEFAULT)[1] <= 9
            and bool(fa_encode.coarse_levels(w['hw'], w.get('ref'), w.get('junction'), w['id'])))


def join_levels(ways, l2):
    """Put the level-2 ways that join a part of level 4 to the rest of it on level 4, then the
    level-4 ways that do so for level 5 on level 5 (fa_encode.JOINED). Returns {level: (ways
    put on it, parts joined, parts left, ferry ends landed, ferry ends left loose, ways taken
    off it, ferries taken off it by ferries_ashore)}.

    The coarse levels take roads by route number, so an island's main road, or a ferry that
    lands on a harbour street, is a part of its own there and a long route cannot use it.
    The factory's are close to one net: over the Nordic tiles of the 2014 QY7 card 107 of
    73,597 km of level 4 lie outside the largest part and no ferry is a part by itself. The
    chain is the shortest by osm_roads.joiners. On level 4 it may be any length: the roads it
    takes are level-2 roads, and a numbered road that reaches the rest only over a longer one
    of a lower class is cut off otherwise (Norway's 221, 22 km, behind 218). On level 5 it
    stays within osm_roads.within_reach, so a far part does not pull a long road up. Ferry
    ends are landed where the format's stock card lands them (Format.ferries_land4), over
    osm_roads.JOIN_CAP_M at most. A part no chain reaches, with less road than that, comes
    off the level: nothing gets to it there, and fa_encode.pick_level5 does the same with the
    small parts of level 5. A longer one stays and is counted as left. A way in two pieces
    under one id is never taken: the levels go by id, and the other piece would come along
    and lie on the level by itself. Call it after lift_ways."""
    l2 = set(l2) | {fa_encode.UNNUMBERED[h] for h in l2 if h in fa_encode.UNNUMBERED}
    loops = {k for k, kind in ramp_kinds(ways, slip_ways(ways)).items() if kind == 'loop'}
    rings = ring_kinds(ways, l2)
    fa_encode.RING_LEVELS.clear()           # main() fills it again, cell by cell
    on2 = [w for w in ways if w['id'] not in loops and rings.get(w['id'], 'ring7') != 'ring9'
           and (w['id'] in rings or w['hw'] in l2 or w.get('lift'))]
    pieces = collections.Counter(w['id'] for w in ways)
    ids, out = {}, {}

    def one(level, land, ashore=frozenset()):
        upper, lower, which, held = [], [], [], []
        for w in on2:
            if w['id'] in ashore: continue
            on = fa_encode.coarse_levels(w['hw'], w.get('ref'), w.get('junction'), w['id'])
            if level not in on and level == 5 and 4 not in on: continue
            refs = [ids.setdefault(tuple(p), len(ids)) for p in w['nodes']]
            if level in on:
                upper.append((refs, 1000 * fa_encode.way_km(w['nodes']), w['hw'] != 'ferry')); held.append(w)
            elif pieces[w['id']] == 1:
                lower.append((refs, osm_roads._along(w['nodes']))); which.append(w)
        landed = [] if land else None
        picked, joined, left = osm_roads.joiners(upper, lower, math.inf if level == 4 else osm_roads.JOIN_CAP_M,
                                                 landed=landed, land_cap=osm_roads.JOIN_CAP_M)
        took = {k for k, _, _ in picked}
        took |= ways_back(held, which, took)
        took |= ways_on(held, which, took)
        for k in took: fa_encode.JOINED[which[k]['id']] = (5, 4) if level == 5 else (4,)
        off = 0
        for part in [p for p in left if p[0] < osm_roads.JOIN_CAP_M]:
            for k in part[2]:
                # a ferry stays on level 4, where the check counts a ferry by itself apart
                if level == 4 and not upper[k][2]: continue
                fa_encode.JOINED[held[k]['id']] = (4,) if level == 5 else (); off += 1
            left.remove(part)
        return [len(took), joined, left, sum(m is not None for m in landed or ()), sum(m is None for m in landed or ()), off]

    def on4():
        return {w['id'] for w in on2 if 4 in fa_encode.coarse_levels(w['hw'], w.get('ref'), w.get('junction'), w['id'])}

    for level, land in ((4, FMT.ferries_land4), (5, False)):
        before = dict(fa_encode.JOINED)
        res, ashore = one(level, land), set()
        if level == 4 and land:
            ashore = ferries_ashore(ways, on4())
            if ashore:
                # again without them, so that no road is put on the level to land a ferry that is not on it
                fa_encode.JOINED.clear(); fa_encode.JOINED.update(before)
                for k in ashore: fa_encode.JOINED[k] = ()
                res = one(level, land, frozenset(ashore))
                more = ferries_ashore(ways, on4())
                for k in more: fa_encode.JOINED[k] = ()
                ashore |= more
        out[level] = (*res, len(ashore))
    return out


def ferries_ashore(ways, on4):
    """The ids of the level-4 ferries of the lines that do not run between two level-4 roads.

    A ferry follows the roads it lands on. On the 2014 QY7 tiles B58R050R and B58R060R, of the
    ferry lines with a road at both ends, the 26 with a level-4 road at both are on level 4 or
    5, and of the 253 with a lower road at one end or both, 2 are: Turku to Långnäs, which
    goes on to Stockholm. Ours all were, so Finland's 180 lay on level 4 as three ferries with
    no road between.

    on4 is the ids of the ways on level 4. Ferry ways that meet where no road is are one line.
    A line stays with a level-4 road at two of its quays, and with an end on nothing: it runs
    on past the set, to a road nothing here tells of."""
    ferries = [w for w in ways if w['hw'] == 'ferry' and w['id'] in on4]
    ends = collections.Counter(tuple(p) for f in ferries for p in (f['nodes'][0], f['nodes'][-1]))
    road, road4 = set(), set()
    for w in ways:
        if w['hw'] == 'ferry': continue
        for p in map(tuple, w['nodes']):
            if p in ends:
                road.add(p)
                if w['id'] in on4: road4.add(p)
    line = list(range(len(ferries)))
    def find(a):
        while line[a] != a:
            line[a] = line[line[a]]; a = line[a]
        return a
    at = {}
    for i, f in enumerate(ferries):
        for p in (tuple(f['nodes'][0]), tuple(f['nodes'][-1])):
            if p not in road: line[find(i)] = find(at.setdefault(p, i))
    quays, open_end = collections.defaultdict(set), set()
    for i, f in enumerate(ferries):
        for p in (tuple(f['nodes'][0]), tuple(f['nodes'][-1])):
            if p in road: quays[find(i)].add(p)
            elif ends[p] == 1: open_end.add(find(i))
    return {f['id'] for i, f in enumerate(ferries) if find(i) not in open_end and len(quays[find(i)] & road4) < 2}


def two_way_motorways(ways):
    """Class a motorway way that runs both ways as a trunk road, and return how many.

    OSM keeps the motorway tag where the carriageways come together before the motorway ends
    (Finland's road 4 north of Jyväskylä, road 5 at Heinola). The stock card has no motorway
    link that runs both ways, 0 of 4,784 ends on the 2014 QY7 tile there, and draws those
    stretches as class 3. Call it after carriageway_links, which looks for motorway ends."""
    both = [w for w in ways if w['hw'] == 'motorway' and not w.get('dir') and w.get('junction') not in ('roundabout', 'circular')]
    for w in both: w['hw'] = 'trunk'
    return len(both)


def ways_back(upper, lower, took):
    """The indexes into `lower` of the ways that carry traffic back past each one-way way of `took`.

    osm_roads.joiners picks a chain whatever way its ways run, so of a divided road or of the
    two arms at a roundabout it takes one side, and a route the other way falls off the level
    there: SCAN-004 had Finland's 180 on level 4 through Parainen on one arm of each side of
    a roundabout. For each one-way way taken, the shortest drive from its end back to its
    start over the level's ways and the lower ones goes on the level too, when it is no more
    than the way's length and osm_roads.JOIN_CAP_M. upper and lower are ways, took indexes
    into lower."""
    import heapq
    out = collections.defaultdict(list)
    for k, w in [(-1, w) for w in upper] + list(enumerate(lower)):
        pts = [tuple(p) for p in w['nodes']]
        d = w.get('dir') or 0
        for a, b in zip(pts, pts[1:]):
            m = osm_roads._metres(a, b)
            if d >= 0: out[a].append((b, m, k))
            if d <= 0: out[b].append((a, m, k))
    more, todo = set(), sorted(took)
    while todo:
        w = lower[todo.pop()]
        if not w.get('dir'): continue
        a, b = tuple(w['nodes'][0]), tuple(w['nodes'][-1])
        if w['dir'] < 0: a, b = b, a
        if a == b: continue
        most = osm_roads._length(w['nodes']) + osm_roads.JOIN_CAP_M
        best, before, heap = {b: 0.0}, {}, [(0.0, b)]
        while heap:
            m, p = heapq.heappop(heap)
            if p == a: break
            if m > best[p]: continue
            for q, step, k in out[p]:
                if m + step <= most and m + step < best.get(q, math.inf):
                    best[q] = m + step; before[q] = (p, k); heapq.heappush(heap, (m + step, q))
        p = a if a in before else None
        while p in before:
            p, k = before[p]
            if k >= 0 and k not in took and k not in more:
                more.add(k); todo.append(k)
    return more


def ways_on(upper, lower, took, cap=None):
    """The indexes into `lower` of the ways a drive needs from each way of `took` on to the
    level's net, and from the net to it.

    osm_roads.joiners joins by place, whatever way the ways run. SCAN-006 had the Stadsgården
    ferries in Stockholm landed on the end of the one-way arm of road 222 that runs towards
    the quay: on level 4 a route off the boat could only circle there, as the arm that leads
    away starts 80 m on. The net is the largest set of the level's points a drive joins both
    ways. For a taken way outside it, the shortest drive on to the net and the shortest from
    the net to it go on the level, each when no longer than `cap`, osm_roads.JOIN_CAP_M when
    not given. upper and lower are ways, took indexes into lower."""
    import heapq
    cap = osm_roads.JOIN_CAP_M if cap is None else cap
    ids = {}
    def steps(w):
        pts = [ids.setdefault(tuple(p), len(ids)) for p in w['nodes']]
        d = w.get('dir') or 0
        for (a, pa), (b, pb) in zip(zip(pts, w['nodes']), zip(pts[1:], w['nodes'][1:])):
            m = osm_roads._metres(pa, pb)
            if d >= 0: yield a, b, m
            if d <= 0: yield b, a, m
    on = collections.defaultdict(list)                     # the level alone, to find its net
    fwd, back = collections.defaultdict(list), collections.defaultdict(list)
    for k, w in [(-1, w) for w in upper] + list(enumerate(lower)):
        level = k < 0 or k in took
        for a, b, m in steps(w):
            if level: on[a].append(b)
            fwd[a].append((b, m, -1 if level else k)); back[b].append((a, m, -1 if level else k))
    net = largest_loop(on)
    more = set()
    for k in sorted(took):
        pts = [ids[tuple(p)] for p in lower[k]['nodes']]
        if all(p in net for p in pts): continue
        for out in (fwd, back):
            best, before, heap, end = {p: 0.0 for p in pts}, {}, [(0.0, p) for p in pts], None
            heapq.heapify(heap)
            while heap:
                m, p = heapq.heappop(heap)
                if m > best[p]: continue
                if p in net:
                    end = p; break
                for q, step, j in out[p]:
                    if m + step <= cap and m + step < best.get(q, math.inf):
                        best[q] = m + step; before[q] = (p, j); heapq.heappush(heap, (m + step, q))
            while end in before:
                end, j = before[end]
                if j >= 0: more.add(j)
    return more - took


def largest_loop(out):
    """The largest set of points of {point: [points a step leads to]} in which a drive leads
    from each to every other (a strongly connected component)."""
    index, low, stack, on_stack, best = {}, {}, [], set(), set()
    for root in list(out):
        if root in index: continue
        index[root] = low[root] = len(index); stack.append(root); on_stack.add(root)
        work = [(root, iter(out.get(root, ())))]
        while work:
            p, it = work[-1]
            for q in it:
                if q not in index:
                    index[q] = low[q] = len(index); stack.append(q); on_stack.add(q)
                    work.append((q, iter(out.get(q, ()))))
                    break
                if q in on_stack: low[p] = min(low[p], index[q])
            else:
                work.pop()
                if work: low[work[-1][0]] = min(low[work[-1][0]], low[p])
                if low[p] == index[p]:
                    part = set()
                    while True:
                        q = stack.pop(); on_stack.discard(q); part.add(q)
                        if q == p: break
                    if len(part) > len(best): best = part
    return best


def carriageway_links(ways):
    """Give a motorway_link that is the road itself its road's class and number, and return the
    ids. Where a divided motorway narrows to one two-way road, OSM ends one carriageway at a
    short link onto the other: the link touches that motorway only, which reads as a loop back
    onto it (ramp_kinds), a level-1 road, and level 2 and the levels above then end with the
    carriageway. Such a link has, at one end, nothing but the end of one motorway way."""
    links = [w for w in ways if w['hw'] == 'motorway_link' and w['nodes'][0] != w['nodes'][-1]]
    on = {tuple(p) for w in links for p in w['nodes']}
    at = collections.defaultdict(list)
    for w in ways:
        for p in {tuple(p) for p in w['nodes']} & on: at[p].append(w)
    found = set()
    for w in links:
        ends = [[v for v in at[tuple(p)] if v is not w] for p in (w['nodes'][0], w['nodes'][-1])]
        if any(v['hw'] != 'motorway' for vs in ends for v in vs): continue
        if any(v['hw'] != 'motorway' for p in w['nodes'][1:-1] for v in at[tuple(p)] if v is not w): continue
        for p, vs in zip((w['nodes'][0], w['nodes'][-1]), ends):
            if len(vs) == 1 and tuple(p) in (tuple(vs[0]['nodes'][0]), tuple(vs[0]['nodes'][-1])):
                w['hw'] = 'motorway'; w['ref'] = vs[0].get('ref'); found.add(w['id'])
                break
    return found

def ramp_kinds(ways, slips):
    """{way id: kind} for the ways whose class is not their road's (fa_encode.RAMPS). A
    motorway_link whose connector touches motorways only is a loop back onto the one road, or
    a connector between two. Factory Finland has code 6 on 98 of 105 such loops, and code 2 on
    34 of 34 connectors where its map has motorways at both ends too (51 of 78 over all). Any
    other way in `slips` is a slip, of the class level 4 gives it.

    One road at both ends is still a connector where the road stops and starts again on the
    links: two motorway ways of the same ref, each ending at the links with no motorway way going
    on from there (S1 at Tychy, 50.157,19.146: the links named Tyska carry it). As a loop the
    road would be cut on level 2 and above."""
    links = [w for w in ways if w['hw'].endswith('_link')]
    at = collections.defaultdict(list)
    for w in ways:
        for p in map(tuple, w['nodes']): at[p].append(w)
    top = {}
    def find(i):
        while top.setdefault(i, i) != i: top[i] = top[top[i]]; i = top[i]
        return i
    for w in links:
        for p in map(tuple, w['nodes']):
            for v in at[p]:
                if v['hw'].endswith('_link'): top[find(w['id'])] = find(v['id'])
    touched = collections.defaultdict(set)
    for w in links:
        for p in map(tuple, w['nodes']):
            touched[find(w['id'])].update((v['hw'], v.get('ref')) for v in at[p] if not v['hw'].endswith('_link'))
    ends = collections.Counter()            # link group: motorway way ends with no motorway going on
    for w in links:
        for p in map(tuple, w['nodes']):
            mw = [v for v in at[p] if v['hw'] == 'motorway']
            if len(mw) == 1 and p in (tuple(mw[0]['nodes'][0]), tuple(mw[0]['nodes'][-1])):
                ends[find(w['id']), p] = 1
    stops = collections.Counter(g for g, _ in ends)
    out = {}
    for w in links:
        g = find(w['id'])
        roads = touched[g]
        if w['hw'] == 'motorway_link' and roads and all(hw == 'motorway' for hw, _ in roads):
            out[w['id']] = 'loop' if len(roads) == 1 and stops[g] < 2 else 'connector'
        elif w['id'] in slips:
            out[w['id']] = 'slip6' if fa_encode.coarse_levels(w['hw'], w.get('ref'), w.get('junction'), w['id']) else 'slip'
    return out

def street_kinds(ways, l2):
    """Give the one-way streets of class 8 the kind 'oneway9', and count them. The factory
    writes a one-way local street as class 9: in Helsinki 49 of 69 against 36 of 305 two-way
    ones, and no class-8 link of its cards is one-way. A way with a kind already, or one
    level 2 carries, keeps its class."""
    n = 0
    for w in ways:
        if ':' in w['hw'] or not w.get('dir') or w['hw'] in l2: continue
        if fa_encode.layer_class(w['hw'], 1) == (5, 8): w['hw'] = 'oneway9:' + w['hw']; n += 1
    return n


def ring_kinds(ways, l2):
    """{way id: kind} for the ways of a roundabout (fa_encode.RAMPS): 'ring6' where level 4
    has the ring, 'ring7' where only level 2 does, 'ring9' for a level-1 ring. A factory ring
    is on the levels its roads are on: a road of the level comes in at two or more of its
    nodes on 99.9% of 82,244 rings, at level 2 and at level 4. That count puts a ring of
    minor ways on level 2, and settles the ways of a ring that disagree about level 4 or 5
    (fa_encode.RING_LEVELS). No factory ring is half on a level. l2 is the level-2 road kinds."""
    def levels(w): return fa_encode.coarse_levels(w['hw'], w.get('ref'), w.get('junction'), w['id'])
    rings = [w for w in ways if w.get('junction') in fa_encode.JUNCTIONS]
    top = {}
    def find(i):
        while top.setdefault(i, i) != i: top[i] = top[top[i]]; i = top[i]
        return i
    first = {}
    for w in rings:
        for p in map(tuple, w['nodes']):
            if p in first: top[find(w['id'])] = find(first[p])
            else: first[p] = w['id']
    arms = collections.defaultdict(set)     # ring point: the levels of the roads that meet the ring there
    for w in ways:
        if w.get('junction') in fa_encode.JUNCTIONS: continue
        on = None
        for p in map(tuple, w['nodes']):
            if p not in first: continue
            if on is None: on = set(levels(w)) | ({2} if w['hw'] in l2 or w.get('lift') else set())
            arms[p] |= on
    parts = collections.defaultdict(list)
    for w in rings: parts[find(w['id'])].append(w)
    out = {}
    for part in parts.values():
        pts = {p for w in part for p in map(tuple, w['nodes'])}
        def joined(lv): return sum(lv in arms[p] for p in pts if p in arms) >= 2
        had = {levels(w) for w in part}
        coarse = next(iter(had))
        if len(had) > 1:
            coarse = tuple(lv for lv in (5, 4) if joined(lv))
            for w in part: fa_encode.RING_LEVELS[w['id']] = coarse
        kind = 'ring6' if coarse else 'ring7' if joined(2) or any(w['hw'] in l2 or w.get('lift') for w in part) else 'ring9'
        for w in part: out[w['id']] = kind
    return out

INSIDE: dict = {}   # end-point pair of a marked link -> the ids of its ways (inside_links)
INSIDE_METRES = 34    # 30 parcel units; past that the factory's share of marked links falls under 2 in 3
INSIDE_CLASS = 8      # service roads (class 9) are left out: the factory marks 2 in 3 of those

def inside_links(ways, kind=lambda hw: fa_encode.layer_class(hw, 1)[1]):
    """{end-point pair: way ids} of the links that take the junction mark: a link of up to INSIDE_METRES
    that joins the two carriageways of one road. At each end a one-way road of the same name
    runs through, the two in opposite directions, and the link crosses them. Factory links of
    that shape carry the mark (or the turning-link value the unit reads the same way) on 20,962
    of 21,129 in Germany, 3,046 of 3,078 in the UK and 1,628 of 1,652 in Finland."""
    count = collections.Counter()
    for w in ways:
        for p in {tuple(p) for p in w['nodes']}: count[p] += 1
        count[tuple(w['nodes'][0])] += 1; count[tuple(w['nodes'][-1])] += 1
    def head(a, b): return math.degrees(math.atan2(b[1] - a[1], (b[0] - a[0]) * math.cos(math.radians(a[1]))))
    def apart(a, b): return abs((a - b + 180) % 360 - 180)
    at = collections.defaultdict(list)      # point -> (stretch, travel heading there, leaves) of each one-way stretch
    stretches = []
    for w in ways:
        pts = [tuple(p) for p in w['nodes']]
        cuts = [i for i, p in enumerate(pts) if count[p] > 1 or i in (0, len(pts) - 1)]
        for i, j in zip(cuts, cuts[1:]):
            n = len(stretches); stretches.append((w, pts[i:j + 1]))
            d = w.get('dir', 0)
            if not d or pts[i] == pts[j]: continue
            for end, a, b in ((pts[i], pts[i], pts[i + 1]), (pts[j], pts[j - 1], pts[j])):
                at[end].append((n, head(a, b) if d > 0 else head(b, a), (end == pts[i]) == (d > 0)))
    def through(p, own):
        """(heading, road names) of each one-way road that arrives at p and leaves about in line."""
        ins = [(h, n) for n, h, leaves in at[p] if not leaves and n != own]
        outs = [(h, n) for n, h, leaves in at[p] if leaves and n != own]
        found = []
        for h, n in ins:
            for h2, n2 in outs:
                if apart(h, h2) >= 40: continue
                pair = [stretches[k][0] for k in (n, n2)]
                if any(kind(v['hw']) > INSIDE_CLASS for v in pair): continue
                found.append((h, {(v.get('name'), v.get('ref') or None) for v in pair} - {(None, None)}))
        return found
    marked = collections.defaultdict(set)
    for n, (w, pts) in enumerate(stretches):
        if pts[0] == pts[-1] or w.get('junction') in ('roundabout', 'circular') or kind(w['hw']) > INSIDE_CLASS: continue
        if sum(dist(a, b) for a, b in zip(pts, pts[1:])) >= INSIDE_METRES: continue
        own = head(pts[0], pts[-1])
        if any(apart(ha, hb) > 140 and na & nb and 30 < apart(ha, own) < 150
               for ha, na in through(pts[0], n) for hb, nb in through(pts[-1], n)):
            marked[frozenset((pts[0], pts[-1]))].add(w['id'])
    return {pair: frozenset(ids) for pair, ids in marked.items()}

JOINED = {}       # way id -> the id of the level-2 way it was joined into (join_ways)

def join_ways(ways):
    """Level 2: ways joined end to end where exactly two meet and nothing else touches the
    point, so the way boundary is no graph node. A factory tile keeps a two-link node where
    class, link code, one-way sense, the levels above, name or route number changes (100% of
    the places where one differs, 0.01% of the places it folds). The speed is held to as
    well, so a link keeps one travel time. Returns the new list and fills JOINED."""
    ids = collections.Counter(w['id'] for w in ways)
    uses = collections.Counter(tuple(p) for w in ways for p in w['nodes'])
    ends = collections.defaultdict(list)
    for i, w in enumerate(ways):
        a, b = tuple(w['nodes'][0]), tuple(w['nodes'][-1])
        if a == b or ids[w['id']] > 1: continue          # a closed way, or an id two ways share
        ends[a].append((i, 0)); ends[b].append((i, 1))
    def same(wa, wb):
        return (wa['hw'] == wb['hw'] and (wa.get('name') or None) == (wb.get('name') or None)
                and (wa.get('ref') or None) == (wb.get('ref') or None) and wa.get('junction') == wb.get('junction')
                and wa.get('country') == wb.get('country') and wa.get('avoid') == wb.get('avoid')
                and (wa['id'] in SLIP_WAYS) == (wb['id'] in SLIP_WAYS)
                and (wa['id'] in CARRIAGEWAYS) == (wb['id'] in CARRIAGEWAYS)
                and fa_encode.coarse_levels(wa['hw'], wa.get('ref'), wa.get('junction'), wa['id'])
                == fa_encode.coarse_levels(wb['hw'], wb.get('ref'), wb.get('junction'), wb['id'])
                and rd_encode.speed_of(wa['hw'], wa.get('maxspeed'), SPEED_UNIT, wa.get('assumed'))
                == rd_encode.speed_of(wb['hw'], wb.get('maxspeed'), SPEED_UNIT, wb.get('assumed')))
    nxt = {}                                             # (way, end) -> (way, end) it joins
    for p in sorted(ends):
        if len(ends[p]) != 2 or uses[p] != 2: continue
        (i, ei), (j, ej) = ends[p]
        if i == j or not same(ways[i], ways[j]): continue
        # the sense of travel through the point: out of i's end, into j's
        if (ways[i]['dir'] if ei else -ways[i]['dir']) != (ways[j]['dir'] if not ej else -ways[j]['dir']): continue
        nxt[i, ei] = (j, ej); nxt[j, ej] = (i, ei)
    out = []; done = set(); JOINED.clear()
    def walk(i, e_in):
        """The chain from way i, entered at end e_in, as [(way, reversed)]."""
        chain = []; start = tuple(ways[i]['nodes'][-1 if e_in else 0])
        while i not in done:
            done.add(i); chain.append((i, bool(e_in)))
            step = nxt.get((i, 1 - e_in))
            if step is None or step[0] in done: break
            if tuple(ways[step[0]]['nodes'][0 if step[1] else -1]) == start: break    # it would close on itself
            i, e_in = step
        return chain
    heads = [(i, e) for i in range(len(ways)) for e in (0, 1) if (i, e) not in nxt]
    for i, e in heads + [(i, 0) for i in range(len(ways))]:      # then what is left: rings of joins
        if i in done: continue
        chain = walk(i, e)
        if len(chain) == 1:
            out.append(ways[i]); continue
        first, rev = chain[0]; w = dict(ways[first]); nodes = []
        for k, r in chain:
            part = ways[k]['nodes'][::-1] if r else ways[k]['nodes']
            nodes += part[1:] if nodes else part
            JOINED[ways[k]['id']] = w['id']
        w['nodes'] = nodes; w['dir'] = -w['dir'] if rev else w['dir']; w['joined'] = len(chain)
        out.append(w)
    return out

L2_LINK_METRES = 3500    # no factory QY7 level-2 link is longer (2 of 831,832); on QY8 23 and 65 of two tiles' are

def on_line(p, level=1):
    """Whether a point lies on a parcel line of the level."""
    return any(abs((v / size + 0.5) % 1 - 0.5) < 1e-7 for v, size in zip(p, PSIZE[level]))

def stretches(w, stops):
    """A way's node lists between the points that are level-2 nodes whatever is done here."""
    out = []; cur = [w['nodes'][0]]
    for p in w['nodes'][1:]:
        cur.append(p)
        if tuple(p) in stops: out.append(cur); cur = [p]
    if len(cur) > 1: out.append(cur)
    return out

def cap_cuts(ways, nodes, *choices):
    """Points to make level-2 nodes of so no link passes L2_LINK_METRES: on each stretch between
    two nodes, the last point a link can reach that the first of choices with any allows, again
    and again. nodes are the points that are nodes anyway, besides the ones two ways share.
    Returns (points, links left long for want of a point)."""
    uses = collections.Counter(tuple(p) for w in ways for p in w['nodes'])
    cuts = set(); left = 0
    for w in ways:
        stops = {tuple(p) for p in w['nodes'] if uses[tuple(p)] > 1 or tuple(p) in nodes}
        for st in stretches(w, stops):
            at = [0.0]
            for a, b in zip(st, st[1:]): at.append(at[-1] + dist(a, b))
            pos = 0.0
            while at[-1] - pos > L2_LINK_METRES:
                reach = [k for k in range(1, len(st) - 1) if pos < at[k] <= pos + L2_LINK_METRES]
                pick = next((got for ok in choices for got in [[k for k in reach if ok(tuple(st[k]))]] if got), None)
                if not pick:
                    # nothing in reach: this link stays long, and the count starts again at the next point
                    left += 1
                    pick = [k for k in range(1, len(st) - 1) if at[k] > pos and any(ok(tuple(st[k])) for ok in choices)][:1]
                    if not pick: break
                cuts.add(tuple(st[pick[-1]])); pos = at[pick[-1]]
    return cuts, left

def turning_points(parcels):
    """The two-link nodes where the links do not run on through: both start or both end there.
    The level-1 links under them were turned to run their way, so one link over both would
    have level-1 links running against it."""
    out = set()
    for P in parcels.values():
        ends = collections.defaultdict(list)
        for l in P['links']: ends[l[0]].append(0); ends[l[1]].append(1)
        out |= {tuple(P['nodes'][k]['geo']) for k, e in ends.items() if len(e) == 2 and e[0] == e[1]}
    return out

def shape_breaks(parcels, upper, chain=True):
    """The level-1 nodes where one shape ends and the next of the same road starts: a level-2
    node there changes no level-1 shape."""
    out = set()
    for pc, P in parcels.items():
        if pc not in upper: continue
        L = P['links']
        for g in link_groups(L, chain, upper[pc])[1:]:
            a, b = L[g[0] - 1], L[g[0]]
            if a[9] == b[9] and a[1] == b[0]: out.add(tuple(P['nodes'][b[0]]['geo']))
    return out

def turn_to_level1(l2_parcels, parcels, upper, against):
    """Turn each level-2 link that the level-1 links under it run against, since level 1 stays
    as it is. Returns (links turned, links with level-1 links running both ways, the points
    where those turn round: a level-2 node there leaves no such link)."""
    tally = collections.defaultdict(lambda: [0, 0]); ways_at = collections.defaultdict(set)
    for (y, x, row, col), P in parcels.items():
        if (y, x, row, col) not in upper: continue
        for l, up, ag in zip(P['links'], upper[y, x, row, col], against[y, x, row, col]):
            if up is None: continue
            over = (y * 32 + row) // 4, (x * 32 + col) // 4, fa_encode.layer_class(l[5], 1)[1], up
            t = tally[over]; t[0] += ag; t[1] += 1
            for k in l[:2]: ways_at[over, tuple(P['nodes'][k]['geo'])].add(ag)
    turns = {geo for (_, geo), v in ways_at.items() if len(v) == 2}
    turned = mixed = 0
    for (y, x, row, col), P in l2_parcels.items():
        if P.get('ring'): continue
        L = P['links']; hit = False
        for k, (l, lid) in enumerate(zip(L, link_ids(L, 2))):
            ag, n = tally.get((y * 8 + row, x * 8 + col, fa_encode.layer_class(l[5], 2)[1], lid), (0, 0))
            mixed += 0 < ag < n
            if 2 * ag > n: L[k] = flip([l])[0]; turned += 1; hit = True
        if not hit: continue
        cid = 0; was = None         # a shape is links that run on from each other
        for k, l in enumerate(L):
            if k and (l[9] != was or L[k - 1][1] != l[0]): cid += 1
            was = l[9]; L[k] = l[:9] + (cid,) + l[10:]
    return turned, mixed, turns

_RUNS: tuple[dict | None, frozenset, dict] = (None, frozenset(), {})   # INSIDE as last seen, its end points, {id of a way: (the way, its points, marked runs)}

def inside_piece(a, b, wy):
    """Whether the link from a to b on way wy takes the junction mark: it is a stretch of
    INSIDE, or a piece a parcel line cut out of one. A level-1 line can cut a link that
    level 2 has whole, and a level-2 link has the mark of every level-1 link under it.
    The marked link is one of wy's own: another way can run round the same two points."""
    global _RUNS
    if _RUNS[0] is not INSIDE: _RUNS = (INSIDE, frozenset(p for pair in INSIDE for p in pair), {})
    _, ends, runs = _RUNS
    hit = runs.get(id(wy))
    if hit is None or hit[0] is not wy:
        # level 2 thins a way's points and a cut can fall on one it dropped (dropped_point)
        pts = [tuple(p) for p in wy.get('full', wy['nodes'])]
        at = [i for i, p in enumerate(pts) if p in ends]
        # a longer way round between the two points is another road
        own = JOINED.get(wy.get('id'), wy.get('id'))
        found = [(i, j) for n, i in enumerate(at) for j in at[n + 1:]
                 if any(JOINED.get(m, m) == own for m in INSIDE.get(frozenset((pts[i], pts[j])), ()))
                 and sum(dist(u, v) for u, v in zip(pts[i:j], pts[i + 1:j + 1])) < INSIDE_METRES + 3]   # ends may have moved off a parcel line
        if not found: return False
        hit = runs[id(wy)] = (wy, pts, found)
    _, pts, found = hit
    def on(p, i, j):
        return any(p == pts[k] or k < j and dist(pts[k], p) + dist(p, pts[k + 1]) - dist(pts[k], pts[k + 1]) < 0.05 for k in range(i, j + 1))
    return any(on(a, i, j) and on(b, i, j) for i, j in found)

def is_slip(l):
    """The link's way is one of SLIP_WAYS: the factory's link code 3."""
    return l[3] in SLIP_WAYS

def link_country(l):
    """The country a link's road lies in: its way's, else the profile's."""
    return (l[13] if len(l) > 13 else None) or COUNTRY

def assumed_of(l):
    return l[14] if len(l) > 14 else None

def avoid_of(l):
    return len(l) > 15 and l[15]

def is_inside(l):
    """The link is one of INSIDE: the factory's mark on a link inside a junction."""
    return len(l) > 12 and l[12]

RAMP_CODES = {'connector': 0x2000, 'loop': 0x6000}
CARRIAGEWAY = 0x1000    # every factory class-1 link that is no ramp has code 1: 2,355 of 2,355 on QY7 B58R050R, 59,552 of 59,552 on QY8 B48R060R

def ramp_code(l):
    """The link code of a ramp: 2 on a connector, 6 on a loop, the format's slip code on any other
    slip. A motorway carriageway has 1, and so has a carriageway of a divided trunk or primary road."""
    if l[5] == 'motorway' or l[3] in CARRIAGEWAYS: return CARRIAGEWAY
    return RAMP_CODES.get(l[5].partition(':')[0], FMT.slip_code if is_slip(l) else 0)

def link_code(l):
    """The link code in graph w4 and in shape word 3: 7 on a ring, the ramp's code, else 0,
    with the junction mark beside it."""
    code = 0x7000 if l[11] in ('roundabout', 'circular') else ramp_code(l)
    return code | (fa_encode.INSIDE if is_inside(l) else 0)

def chain_links(links):
    """Reorder links so the ones drawn as one shape are consecutive; chains sharing a node, class, name and ref join."""
    chains = {}
    for l in links: chains.setdefault(l[9], []).append(l)
    # a shape carries one set of coarse words, so a roundabout the coarse levels keep stays apart
    def key(c): return (c[0][5], c[0][4], c[0][6], fa_encode.coarse_levels(c[0][5], c[0][6], c[0][11], c[0][3]), link_country(c[0]))
    ends = collections.defaultdict(list)
    for cid, c in chains.items(): ends[c[0][0]].append((cid, 'a')); ends[c[-1][1]].append((cid, 'b'))
    for node in sorted(ends):
        bykey = collections.defaultdict(list)
        for c, s in ends[node]: bykey[key(chains[c])].append((c, s))
        pairs = [p for p in bykey.values() if len(p) == 2 and p[0][0] != p[1][0]]
        if len(pairs) != 1: continue                         # one road, two ends, nothing ambiguous
        (ca, sa), (cb, sb) = pairs[0]
        A, B = chains[ca], chains[cb]
        if sa == 'a': A = flip(A)
        if sb == 'b': B = flip(B)
        if A[0][0] == B[-1][1]: continue                     # joining would close the loop
        chains[ca] = A + B; del chains[cb]
        ends[A[0][0]] = [(ca, 'a') if c in (ca, cb) else (c, s) for c, s in ends[A[0][0]]]
        ends[B[-1][1]] = [(ca, 'b') if c in (ca, cb) else (c, s) for c, s in ends[B[-1][1]]]
    out = []; cid = 0
    for c in chains.values():
        # a closed way (roundabout, turning circle) is two shapes, as the factory draws them
        for part in ([c[:len(c) // 2], c[len(c) // 2:]] if c[0][0] == c[-1][1] and len(c) > 1 else [c]):
            out += [l[:9] + (cid,) + l[10:] for l in part]; cid += 1
    return out

def layer_order(links, level=1):
    """Links in section-1 drawing order: by layer, chains kept whole."""
    return sorted(links, key=lambda l: fa_encode.layer_class(l[5], level)[0])

def link_ids(links, level=1):
    """The link id per link: 1..n within each class; a link is named by (class, id)."""
    n = collections.Counter(); out = []
    for l in links:
        cls = fa_encode.layer_class(l[5], level)[1]
        n[cls] += 1; out.append(n[cls])
    return out

def link_groups(links, chain=True, upper=None, also=None):
    """Link positions grouped into shapes, broken before a group passes MAX_POINTS, where the
    level-2 link (upper, from upper_links) changes, since a shape names one, and where the
    link code changes: no factory shape has links that differ in it (0 of 195,027 at level 2).
    also: a second list to break at, the level-2 links before the fold, so level 1 keeps its shapes."""
    groups = []; npts = 0
    for k, l in enumerate(links):
        n = len(l[8]) + 1
        same = (upper is None or upper[k - 1] == upper[k]) and (not k or link_code(links[k - 1]) == link_code(l))
        same = same and (also is None or also[k - 1] == also[k])
        if chain and groups and links[k - 1][9] == l[9] and links[k - 1][1] == l[0] and same and npts + n <= MAX_POINTS:
            groups[-1].append(k); npts += n
        else:
            groups.append([k]); npts = n + 1
    return groups

def neighbour(pc, side, level=1):
    y, x, row, col = pc
    m = DIRM[level]   # a directory spans m meshes, so a row/col wrap steps y/x by m, not 1
    dr, dc = {'top': (1, 0), 'bottom': (-1, 0), 'right': (0, 1), 'left': (0, -1)}[side]
    row += dr; col += dc
    if row < 0: row, y = 31, y - m
    if row > 31: row, y = 0, y + m
    if col < 0: col, x = 31, x - m
    if col > 31: col, x = 0, x + m
    return (y, x, row, col)

UPPER_NAMES = False   # factory labels are upper case, accents kept (1=ÅRHUSVEJ)

def label(name, ref):
    """The shipped label text: `1=NAME;2=REF`, either part alone when the other is missing."""
    # ';' parts two names in OSM and two fields in a label: the first name, as label_name reads it
    name = next((n.strip() for n in (name or '').split(';') if n.strip()), None)
    if name and UPPER_NAMES: name = name.upper()
    # a '?' in an OSM name stands for a word the mapper did not know; no stock label has one
    if name: name = shape_index.label_text(FMT.spellable(' '.join(name.replace('?', ' ').split())))
    ref = shape_index.label_number(ref)
    parts = ([f'1={name}'] if name else []) + ([f'2={ref}'] if ref else [])
    return ';'.join(parts)

def map_turns(parcels, turns, level=1):
    """{parcel: [(node index, from link index, to link index)]} and a Counter of drops.

    An only_* restriction bars every link at the node but the one it came in on and those of
    its `to` way. The U-turn stays open, as OSM leaves it."""
    out = {}; stats = collections.Counter(); inc = {}
    for pc, P in parcels.items():
        m = {}
        for li, l in enumerate(P['links']):
            for key in (l[0], l[1]): m.setdefault(P['index'][key], []).append((li, l[3]))
        inc[pc] = m
    for r in turns:
        lon, lat = r['via']
        pc = parcel_of(lon, lat, level)
        P = parcels.get(pc)
        if P is None or P.get('ring'): stats['via outside this cell'] += 1; continue   # a ring parcel is another cell's to write
        nd = P['index'].get(quant((lon, lat), pc, level))
        if nd is None: stats['via is not a graph node'] += 1; continue
        cand = inc[pc].get(nd, [])
        f = sorted({li for li, w in cand if w == r['from']})
        t = sorted({li for li, w in cand if w == r['to']})
        if not f or not t: stats['from or to link not at the node'] += 1; continue
        if r.get('kind', '').startswith('only_'):
            # a `to` way running through the node leaves both its links open: which one is meant cannot be told
            if len(f) > 1: stats['way runs through the node, ambiguous'] += 1; continue
            barred = sorted({li for li, _ in cand} - set(f) - set(t))
            out.setdefault(pc, []).extend((nd, f[0], li) for li in barred)
            stats['mapped'] += 1; stats['only_ restrictions'] += 1; stats['turns they bar'] += len(barred)
            continue
        if len(f) > 1 or len(t) > 1: stats['way runs through the node, ambiguous'] += 1; continue
        out.setdefault(pc, []).append((nd, f[0], t[0])); stats['mapped'] += 1
    return out, stats

SPAN_TIE = 5.0          # metres: two stretches of a way fit a link's length this nearly alike
SPAN_TIE_SHARE = 0.2    # or this share of the length

class WayLine:
    """A way's polyline with the distance along it of any point on it."""
    def __init__(self, nodes):
        self.pts = [tuple(p) for p in nodes]
        self.cum = [0.0]
        for a, b in zip(self.pts, self.pts[1:]): self.cum.append(self.cum[-1] + dist(a, b))
        self.at = collections.defaultdict(list)
        for p, s in zip(self.pts, self.cum): self.at[p].append(s)

    def along(self, geo):
        """(metres off the line, [distances along it]); a way node gives every visit to it."""
        geo = tuple(geo)
        if geo in self.at: return 0.0, self.at[geo]
        kx = 111320 * math.cos(math.radians(geo[1])); best = (float('inf'), 0.0)
        for (a, b), s in zip(zip(self.pts, self.pts[1:]), self.cum):
            ux, uy = (b[0] - a[0]) * kx, (b[1] - a[1]) * 111320
            px, py = (geo[0] - a[0]) * kx, (geo[1] - a[1]) * 111320
            n = ux * ux + uy * uy
            t = max(0.0, min(1.0, (px * ux + py * uy) / n)) if n else 0.0
            d = math.hypot(px - t * ux, py - t * uy)
            if d < best[0]: best = (d, s + t * math.sqrt(n))
        return best[0], [best[1]]

    def span(self, ga, gb, length, inner=()):
        """(metres off the line, from, to, runs the way's direction) of a link; a node
        visited twice is taken where it fits the link's length. Where two stretches fit
        about as well, the two halves of a ring from its closing node, the link's inner
        points say which: a level-2 length is measured on thinned points."""
        da, sa = self.along(ga); db, sb = self.along(gb)
        fits = sorted((abs(abs(y - x) - length), min(x, y), max(x, y), x <= y) for x in sa for y in sb)
        close = [f for f in fits if f[0] - fits[0][0] <= max(SPAN_TIE, SPAN_TIE_SHARE * length)]
        if len(close) > 1 and inner:
            at = [self.along(p)[1] for p in inner]
            close.sort(key=lambda f: sum(min(max(f[1] - s, s - f[2], 0.0) for s in ss) for ss in at))
        _, lo, hi, fwd = close[0]
        return da + db, lo, hi, fwd

def inner_geo(l, pc, level):
    """Where a link's inner points lie, from their keys in parcel pc."""
    lon0, lat0, w, h = parcel_geo(level, *pc)
    return [(lon0 + k[0] / 2048 * w, lat0 + k[1] / 2048 * h) for k in l[8] if isinstance(k, tuple)]


def upper_links(ways, l2_parcels, parcels, l2_hw, ways2=None):
    """Per level-1 parcel, per link: the id of the level-2 link it is part of, or None. That
    is the link of the same way, in the level-2 parcel over it, whose stretch of the way
    holds the level-1 link's middle. The unit pairs the two by class and id, so a road
    whose class differs between the levels gets None. STATE.against marks the links
    that run against their level-2 link, for follow_upper."""
    lines = collections.defaultdict(list)
    for w in ways: lines[w['id']].append(WayLine(w['nodes']))
    for w in ways2 or ():
        if w.get('joined'): lines[w['id']] = [WayLine(w['full'])]    # one line over every way joined into it
    def place(wid, ga, gb, length, inner=()):
        wid = JOINED.get(wid, wid)
        return min(((n,) + line.span(ga, gb, length, inner) for n, line in enumerate(lines[wid])), key=lambda v: v[1])
    index = collections.defaultdict(list)
    for (y, x, row, col), P in l2_parcels.items():
        if P.get('ring'): continue
        for l, lid in zip(P['links'], link_ids(P['links'], 2)):
            n, _, lo, hi, fwd = place(l[3], P['nodes'][l[0]]['geo'], P['nodes'][l[1]]['geo'], l[2], inner_geo(l, (y, x, row, col), 2))
            index[l[3], n, y * 8 + row, x * 8 + col].append((lo, hi, fa_encode.layer_class(l[5], 2)[1], lid, fwd))
    out = {}; against = {}; stats = collections.Counter()
    for (y, x, row, col), P in parcels.items():
        if P.get('ring'): continue
        found = out[y, x, row, col] = []; turned = against[y, x, row, col] = []
        for l in P['links']:
            turned.append(False)
            if l[5] not in l2_hw: found.append(None); continue
            n, _, lo, hi, fwd = place(l[3], P['nodes'][l[0]]['geo'], P['nodes'][l[1]]['geo'], l[2], inner_geo(l, (y, x, row, col), 1))
            mid = (lo + hi) / 2
            near = sorted((max(a - mid, mid - b, 0.0), cls, lid, f2)
                          for a, b, cls, lid, f2 in index.get((JOINED.get(l[3], l[3]), n, (y * 32 + row) // 4, (x * 32 + col) // 4), ()))
            if not near or near[0][0] > UPPER_REACH: stats['no level-2 link'] += 1; found.append(None)
            elif near[0][1] != fa_encode.layer_class(l[5], 1)[1]: stats['class differs'] += 1; found.append(None)
            else: stats['found'] += 1; found.append(near[0][2]); turned[-1] = fwd != near[0][3]
    bridge_dropped(l2_parcels, parcels, l2_hw, out, against, stats)
    STATE.stats = stats; STATE.against = against
    return out

BRIDGE_HOPS = 4     # level-1 links of dropped ways between a level-2 node and its link's own way

def bridge_dropped(l2_parcels, parcels, l2_hw, out, against, stats):
    """Name the links of a way level 2 drops under the level-2 link that runs through them.
    A short way whose ends share a level-2 point leaves the links at its far end with a node
    at its near end, so they expand through it, and on factory tiles every link on such a
    path names the level-2 link."""
    under = collections.defaultdict(list)
    for pc in parcels:
        if not parcels[pc].get('ring'): under[(pc[0] * 32 + pc[2]) // 4, (pc[1] * 32 + pc[3]) // 4].append(pc)
    for (y, x, row, col), P2 in l2_parcels.items():
        if P2.get('ring'): continue
        on = collections.defaultdict(set); free = collections.defaultdict(list)
        for pc in under[y * 8 + row, x * 8 + col]:
            N = parcels[pc]['nodes']
            for k, l in enumerate(parcels[pc]['links']):
                ga, gb = tuple(N[l[0]]['geo']), tuple(N[l[1]]['geo'])
                cls = fa_encode.layer_class(l[5], 1)[1]
                if out[pc][k] is not None: on[cls, out[pc][k]] |= {ga, gb}
                elif l[5] in l2_hw: free[ga].append((gb, pc, k, cls, True)); free[gb].append((ga, pc, k, cls, False))
        if not free: continue
        for l, lid in zip(P2['links'], link_ids(P2['links'], 2)):
            cls = fa_encode.layer_class(l[5], 2)[1]; own = on.get((cls, lid))
            # a link none of whose level-1 links is of its way (two ways drawn over each other, each
            # level keeping another of them) is named by the free links that join its two ends
            if not own: own = {tuple(P2['nodes'][l[1]]['geo'])}; ends = (0,)
            else: ends = (0, 1)
            for end in ends:
                g = tuple(P2['nodes'][l[end]]['geo'])
                if g in own: continue
                paths = [(g, [])]; seen = {g}; hit = None
                for _ in range(BRIDGE_HOPS):
                    nxt = []
                    for at, path in paths:
                        for to, pc, k, c, fwd in free[at]:
                            if c != cls or to in seen or out[pc][k] is not None: continue
                            seen.add(to); nxt.append((to, path + [(pc, k, fwd)]))
                            if to in own and hit is None: hit = nxt[-1][1]
                    paths = nxt
                    if hit or not paths: break
                for pc, k, fwd in hit or ():
                    # walked from the link's first node the path runs its way, from its last against it
                    out[pc][k] = lid; against[pc][k] = fwd == (end == 1); stats['through a dropped way'] += 1

def follow_upper(parcels, upper, against):
    """Turn the links under each level-2 link to run its way; returns how many turned. The
    unit walks them by taking the shape that starts where the last one ended (Navi.exe 0x34d2b8)."""
    turned = 0
    for pc, up in upper.items():
        L = parcels[pc]['links']; k = 0
        while k < len(L):
            j = k + 1
            while j < len(L) and L[j][9] == L[k][9] and up[j] == up[k]: j += 1
            if up[k] is not None and 2 * sum(against[pc][k:j]) > j - k:
                L[k:j] = flip(L[k:j]); turned += j - k
            k = j
    return turned

UPPER_REACH = 10    # metres a level-1 link's middle may sit outside its level-2 link's stretch

def levels_above(links, level, up):
    """Per link, how many upper-link words its shape carries with --coarse-words: the levels
    above that have the link."""
    return [0 if level == 1 and (not up or up[k] is None) else
            len(fa_encode.coarse_words(l[5], l[6], l[11], l[3])) + (level == 1) for k, l in enumerate(links)]

def coarse_runs(parcels):
    """Per level-2 parcel, a number per link that changes where the level-4 graph can keep a
    node: a junction, a chain's end, a change of one-way sense or of link code, a loop closing
    on itself. A level-2 shape names one level-4 link, so link_groups ends it there
    (lev_graph.collapse joins no further). Two runs between one pair of nodes, the sides of a
    split road, would be two level-4 links between them, and the unit reads only the first
    (Navi.exe 0x339af4). One stays whole, the fewest links or else the shortest, and each
    other is cut at a middle node."""
    out = {}
    for pc, P in parcels.items():
        if P.get('ring'): continue
        L = P['links']; deg = collections.Counter(k for l in L for k in l[:2]); runs = []; seen = set()
        for k, l in enumerate(L):
            joined = (k and L[k - 1][9] == l[9] and L[k - 1][1] == l[0] and deg[l[0]] == 2 and L[k - 1][10] == l[10]
                      and link_code(L[k - 1]) == link_code(l) and l[1] not in seen)
            if not joined: seen = {l[0]}
            seen.add(l[1])
            runs.append(runs[-1] if joined else k)
        spans = collections.defaultdict(list); k = 0
        while k < len(L):
            j = k
            while j + 1 < len(L) and runs[j + 1] == runs[k]: j += 1
            if L[k][0] != L[j][1] and fa_encode.coarse_levels(L[k][5], L[k][6], L[k][11], L[k][3]):
                spans[frozenset((L[k][0], L[j][1]))].append((j - k, sum(l[2] for l in L[k:j + 1]), k, j))
            k = j + 1
        for same in spans.values():
            for _, _, k, j in sorted(same)[1:]:
                if j > k:
                    mid = (k + j + 1) // 2
                    runs[mid:j + 1] = [mid] * (j + 1 - mid)
        out[pc] = runs
    return out


def chains_of(links, idx, chain=True, ids=None, groups=None):
    """Shapes as [(link id, from index, to index, inner points)] chains over link_groups."""
    if groups is None: groups = link_groups(links, chain)
    return [[(ids[k] if ids else k + 1, idx[links[k][0]], idx[links[k][1]], links[k][8]) for k in g] for g in groups]

def heading(a, b, kx=1.0):
    return math.atan2(b[1] - a[1], (b[0] - a[0]) * kx)

def turn_deg(h_in, h_out):
    """Signed turn from one heading to the next, -180..180, left positive."""
    d = math.degrees(h_out - h_in)
    return d - 360 if d > 180 else d + 360 if d <= -180 else d

def next_point(l, node, idx):
    """The point of link l beside the node that is one of its ends."""
    inner = l[8]
    if idx[l[0]] == node: return inner[0] if inner else l[1]
    return inner[-1] if inner else l[0]

SECOND_ARM_MAX = 110   # degrees: under it the factory signs a second approach on 2 exits in 3, past 120 on 1 in 70
def sign_starts(ways):
    """{way id: {along the way or against it: nodes}} for ordinary roads whose destination
    tags begin where only two links meet: the first junction on from there, where the
    sign goes instead. The walk follows the tags on to the next way and stops where they
    end. ways are (id, nodes, tags along, tags against) of every road of the build."""
    deg = collections.Counter(); ends = collections.defaultdict(list)
    for n, (_, nodes, _, _) in enumerate(ways):
        for i, p in enumerate(nodes): deg[p] += 1 if i in (0, len(nodes) - 1) else 2
        ends[nodes[0]].append((n, True)); ends[nodes[-1]].append((n, False))
    def leaving(p, but):
        """(way, along) of the ways other than but that start at p."""
        return [(n, a) for n, a in ends[p] if n != but]
    out = {}
    for n, (_, nodes, along, against) in enumerate(ways):
        for a, text in ((True, along), (False, against)):
            start = nodes[0] if a else nodes[-1]
            if not text or deg[start] > 2: continue
            # tags that run on from the way before began further back
            if any(ways[m][3 if b else 2] == text for m, b in leaving(start, n)): continue
            cur, way_a = n, a
            for _ in range(32):
                wid, pts = ways[cur][0], ways[cur][1] if way_a else ways[cur][1][::-1]
                at = next((p for p in pts[1:-1] if deg[p] > 2), None)
                if at is not None: out.setdefault(wid, {}).setdefault(way_a, set()).add(at); break
                on = [(m, b) for m, b in leaving(pts[-1], cur) if ways[m][2 if b else 3] == text]
                if deg[pts[-1]] > 2:
                    for m, b in on: out.setdefault(ways[m][0], {}).setdefault(b, set()).add(pts[-1])
                    break
                if not on: break
                cur, way_a = on[0]
    return out

RING = ('roundabout', 'circular')
LIST_PAST_RING = 130   # metres up the road that enters: the factory's median on 763 first lists of one tile
LIST_LINKS_PAST = 4    # 748 of 840 such factory lists stop within four links of the ring
LIST_STRAIGHT = 45     # degrees: past it the road behind is another road
UNIT_M = 1.25 * 1852 / 2048   # metres in a level-1 parcel's y unit

def ring_lists(L, nodes, idx, inc, pos, k, J, kk, kx):
    """In-link lists for the sign of link k, which leaves a roundabout at node J over ring
    link kk: one per road that enters the ring before J, as [(chain, near occurrence, far
    occurrence)] per link walking back from J. Each runs back round the ring to its road
    and LIST_PAST_RING metres up it. The road of the highest class goes first and the
    nearest of a class before the others, as on 530 of 598 factory exits whose roads differ
    in class. The other carriageway of the signed road, which enters at the ring node after
    J, gets none (0 of 160). Without a road in, the one ring link."""
    def arrives(q, n): return L[q][10] == 0 or idx[L[q][1] if L[q][10] > 0 else L[q][0]] == n
    def far(q, n): a, b = idx[L[q][0]], idx[L[q][1]]; return a if b == n else b
    def step(q, n):
        i, m = pos[q]
        return (i, m + 1, m) if idx[L[q][1]] == n else (i, m, m + 1)
    def metres(q):
        pts = [L[q][0]] + list(L[q][8]) + [L[q][1]]
        return UNIT_M * sum(math.hypot((b[0] - a[0]) * kx, b[1] - a[1]) for a, b in zip(pts, pts[1:]))
    def back_of(q, n):
        """The link the road of q runs on from behind node n, when one arrives nearly straight."""
        h = heading(nodes[n], next_point(L[q], n, idx), kx)
        arms = [(abs(turn_deg(heading(next_point(L[a], n, idx), nodes[n], kx), h)), a) for a in inc[n]
                if a != q and arrives(a, n) and L[a][11] not in RING]
        return min(arms)[1] if arms and min(arms)[0] <= LIST_STRAIGHT else None
    twin = (L[k][4], L[k][6]) if L[k][10] and (L[k][4] or L[k][6]) else None
    ring, n, q, roads = [], J, kk, []
    for _ in range(12):
        ring.append(step(q, n)); n = far(q, n)
        if n == J:
            roads = [r for r in roads if not (r[1] == len(ring) - 1 and r[3])]
            break
        for a in inc[n]:
            if L[a][11] in RING or not arrives(a, n): continue
            path, m, at, b = list(ring), 0.0, n, a
            while b is not None and len(path) - len(ring) < LIST_LINKS_PAST:
                path.append(step(b, at)); m += metres(b); at = far(b, at)
                if m >= LIST_PAST_RING: break
                b = back_of(b, at)
            roads.append((fa_encode.layer_class(L[a][5], 1)[1], len(ring), path, bool(twin and L[a][10] and (L[a][4], L[a][6]) == twin)))
        on = [a for a in inc[n] if a != q and L[a][11] in RING and arrives(a, n)]
        if len(on) != 1: break
        q = on[0]
    roads.sort(key=lambda r: r[:2])
    return [r[2] for r in roads[:sec4_write.MAX_ENTRIES]] or [ring[:1]]

def find_signposts(L, nodes, idx, groups, signs, upper=False, kx=1.0, roads=None, geo=None):
    """Signposts of one level-1 parcel, before the record is laid out.

    A sign hangs on a ramp (any *_link way with destination tags) at the node where it
    leaves. The approach is the link the ramp turns least from, among those traffic can
    arrive on, at any angle; other links that turn SECOND_ARM_MAX or less get the sign too.
    A one-way ramp that arrives counts only at a fork, where a second ramp leaves, and is
    then the one approach. A ramp that runs on from one with the same sign gets no second one. On three
    factory QY8 cards that is the factory's set of approaches on 94% of signed slip exits
    (docs/GEOMETRY.md).

    An ordinary road with destination tags is signed where its way starts, for the travel
    its tags name, or at the first junction after when only two links meet there: roads is
    {way id: [(tags along the way, tags against it, WayLine, sign_starts' nodes for the way)]}
    and geo the parcel's nodes. The approaches follow the same angles, and a ramp that arrives
    counts: the factory signs a slip that turns onto a plain road on 683 of 725 such arms.
    Returns [dict(exit=(chain, occurrence),
    approach=(chain, occurrence), in_occ=(chain, occurrence), side, heading, bits, text, path)],
    where occurrence n of a chain is the start node of its link n and len(chain) its last
    node (fa_encode.shape_words). approach is the node before the junction, in_occ the
    junction on the approach's own chain. path is the in-link list, [(chain, near occurrence,
    far occurrence)] per link walking back: the approach alone, or ring_lists' where the
    road leaves a roundabout, one sign per list. kx is the parcel's x unit over its y unit."""
    pos = {k: (i, n) for i, g in enumerate(groups) for n, k in enumerate(g)}
    inc = collections.defaultdict(list)
    for k, l in enumerate(L):
        inc[idx[l[0]]].append(k); inc[idx[l[1]]].append(k)
    def roads_at(n, k): return [kk for kk in inc[n] if kk != k and not L[kk][5].endswith('_link')]
    def one_way_ramp(kk): return L[kk][10] != 0 and L[kk][5].endswith('_link')
    def arrives(kk, n): return L[kk][10] == 0 or idx[L[kk][1] if L[kk][10] > 0 else L[kk][0]] == n
    def text_of(kk):
        dest = signs.get(L[kk][3]) if signs else None
        return sec4_write.sign_text(dest, upper, FMT) if dest else None
    def road_text(kk, storage):
        """(sign text of an ordinary link for travel in storage order or against it,
        whether the link is its way's first that way, whether the sign was moved on to
        the node it leaves)."""
        best = None
        if not roads or geo is None: return None, False, False
        for along, against, line, *moved in roads.get(L[kk][3], ()):
            off, lo, hi, fwd = line.span(geo[L[kk][0]]['geo'], geo[L[kk][1]]['geo'], L[kk][2])
            if best is None or off < best[0]: best = (off, lo, hi, fwd, along, against, line.cum[-1], moved)
        if best is None: return None, False, False
        _, lo, hi, fwd, along, against, total, moved = best
        dest = along if fwd == storage else against
        here = tuple(geo[L[kk][0 if storage else 1]]['geo'])
        return (sec4_write.sign_text(dest, upper, FMT) if dest else None,
                lo <= 1.0 if fwd == storage else hi >= total - 1.0,
                bool(moved) and here in moved[0].get(fwd == storage, ()))
    def text_into(kk, n):
        """The sign a link carries for travel that arrives at node n."""
        if L[kk][5].endswith('_link'): return text_of(kk) if one_way_ramp(kk) else None
        return road_text(kk, idx[L[kk][1]] == n)[0]
    exits = []   # (link, node it leaves, leaves in storage order, text, a ramp, a sign moved on from where its tags begin)
    for k, l in enumerate(L):
        a, b = idx[l[0]], idx[l[1]]
        if not l[5].endswith('_link'):
            for storage in (True, False):
                if l[10] and (l[10] > 0) != storage: continue
                text, first, moved = road_text(k, storage)
                if text and (first or moved): exits.append((k, a if storage else b, storage, text, False, moved))
            continue
        text = text_of(k)
        if text is None: continue   # blank destination tags name nothing; skip at the source
        if l[10] > 0: J, fwd = a, True
        elif l[10] < 0: J, fwd = b, False
        else:   # a two-way ramp: the end that meets a road, when only one does
            if pos[k][1] != 0: continue   # not the chain's first link: its far end is the merge, not a departure
            ends = [(n, f) for n, f in ((a, True), (b, False)) if roads_at(n, k)]
            if len(ends) != 1: continue
            J, fwd = ends[0]
        exits.append((k, J, fwd, text, True, False))
    out = []
    for k, J, fwd, text, ramp, moved in exits:
        l = L[k]
        arms = [kk for kk in inc[J] if kk != k and arrives(kk, J)]
        if not arms: continue
        h_out = heading(nodes[J], next_point(l, J, idx), kx)
        turn = {kk: abs(turn_deg(heading(next_point(L[kk], J, idx), nodes[J], kx), h_out)) for kk in arms}
        arms.sort(key=lambda kk: turn[kk])
        ramps_in = [kk for kk in arms if one_way_ramp(kk)]
        fork = False
        if ramp:
            if arms[0] in ramps_in and text_of(arms[0]) == text: continue   # the factory repeats a ramp's sign on 1% of the nodes along it
            fork = bool(ramps_in) and any(one_way_ramp(kk) and not arrives(kk, J) for kk in inc[J] if kk != k)
            if not fork: arms = [kk for kk in arms if kk not in ramps_in]   # staying on the one ramp is no turn to sign
            if not arms: continue
        else:
            if not moved and text_into(arms[0], J) == text: continue   # the way before it said so already
        # a sign needs a turn to show at: the factory has 57 of 18,307 entries where only two links meet
        if len(inc[J]) < 3: STATE.find_dropped['only two links meet where the sign would stand'] += 1; continue
        if not ramp: STATE.road_signs += 1
        ie, ne = pos[k]
        for kk in arms[:1] + ([] if fork else [kk for kk in arms[1:] if turn[kk] <= SECOND_ARM_MAX]):
            into_fwd = idx[L[kk][1]] == J           # travelling the approach in storage order ends at J
            ia, na = pos[kk]
            near, far = (na + 1, na) if into_fwd else (na, na + 1)
            sign = dict(exit=(ie, ne if fwd else ne + 1), approach=(ia, far), in_occ=(ia, near), side=1 if fwd else 2,
                        heading=round(h_out / (math.pi / 8)) % 16,
                        bits=sec4_write.APPROACH_FWD if into_fwd else sec4_write.APPROACH_BWD, text=text)
            if L[kk][11] in RING and l[11] not in RING:
                out += [dict(sign, path=path) for path in ring_lists(L, nodes, idx, inc, pos, k, J, kk, kx)]
            else:
                out.append(dict(sign, path=[(ia, near, far)]))
    return out

def ring_hops(plain):
    """hops(a, b) over a level-1 road record: steps along the identical-node keys from the
    node record at word a to the one at word b, as the unit counts them, or None."""
    base = 2 * struct.unpack_from('>H', plain, 14)[0]
    key = {pt[0]: pt[5]['key'] for s in fa_encode.link_strings(plain) for pt in s['pts'] if pt[5] is not None}
    def hops(a, b):
        cur = a
        for n in range(16):
            if cur == b: return n
            k = key.get(cur)
            if k is None or k == 0xffff: return None
            cur = k + base
        return None
    return hops

def list_pairs(path, occ_words):
    """The (flag, ref) pairs of an in-link list from find_signposts' path. Each ref is the
    node record at the far end of a link; where the walk changes string the node is listed
    again on the new one. Bits 10-9 say which way along its string the next ref lies.
    A walk that comes to a node its own string passes twice ends there: none of 33,677
    factory changes of string stays on its own."""
    def side(near, far): return sec4_write.LIST_AFTER if far > near else sec4_write.LIST_BEFORE
    for n in range(1, len(path)):
        if path[n][0] == path[n - 1][0] and path[n][1] != path[n - 1][2]: path = path[:n]; break
    pairs = []
    for n, (i, near, far) in enumerate(path):
        if n and path[n - 1][::2] != (i, near):
            pairs.append((sec4_write.LIST_NODE | side(near, far), occ_words[i][near] - 22))
        nxt = path[n + 1] if n + 1 < len(path) else None
        flag = sec4_write.FLAG if nxt is None else sec4_write.LIST_NODE | (side(*nxt[1:]) if nxt[:2] == (i, far) else 0)
        pairs.append((flag, occ_words[i][far] - 22))
    return pairs

def signpost_subs(found, occ_words, hops):
    """Section-4 sub-records from find_signposts' list once the record is laid out: one per
    exit node occurrence, in node-key order, and in it one group per side the exit leaves
    on. An entry's dir names the in link by its ring distance from the exit's node record;
    hops is ring_hops of the record. The unit returns the first entry of a group whose dir
    fits and reads three entries at most, so a later sign with the same dir is dropped and
    counted in STATE.signpost_dropped, as is one whose in link is not on the ring. A later
    entry with the same text and another list stays, as the factory writes a roundabout exit."""
    per_node = collections.defaultdict(list)
    for s in found: per_node[s['exit']].append(s)
    subs = []
    for (ie, ne), lst in per_node.items():
        groups = {}
        for s in lst:
            h = hops(occ_words[ie][ne], occ_words[s['in_occ'][0]][s['in_occ'][1]])
            if h is None: STATE.signpost_dropped['in link not on the ring'] += 1; continue
            g = groups.setdefault(s['side'], dict(hdr=sec4_write.group_hdr(s['side'], s['heading']), entries=[]))
            d = sec4_write.dir_word(h, s['bits'])
            pairs = list_pairs(s['path'], occ_words)
            for cut in range(1, len(s['path'])):
                if len(pairs) <= sec4_write.MAX_PAIRS: break
                pairs = list_pairs(s['path'][:-cut], occ_words)   # a big ring: the list ends short of the road
            # the unit returns the first entry for an in link, so a second one may differ in its list only
            if any(e['dir'] == d and (e['text'] != s['text'] or len(pairs) < 2 or e['pairs'] == pairs) for e in g['entries']):
                STATE.signpost_dropped['second sign for one in link'] += 1; continue
            if len(g['entries']) == sec4_write.MAX_ENTRIES: STATE.signpost_dropped['fourth sign of a group'] += 1; continue
            g['entries'].append(dict(dir=d, text=s['text'], pairs=[] if FMT.sign_bare and len(pairs) == 1 else pairs))
        if groups:
            subs.append(dict(key=occ_words[ie][ne] - 22, exit=(ie, ne), groups=[groups[k] for k in sorted(groups)]))
    subs.sort(key=lambda s: s['key'])
    return subs

# turn:lanes values and the turn each one stands for, in degrees, left positive
LANE_TURNS = {'through': 0, 'merge_to_left': 0, 'merge_to_right': 0, 'slight_left': 45, 'left': 90, 'sharp_left': 135,
              'slight_right': -45, 'right': -90, 'sharp_right': -135, 'reverse': 180}
LANE_SIDE_MIN = 15      # our choice: an exit takes a left or right lane only if it turns at least this far that way
LANE_THROUGH_MAX = 45   # our choice: and a through lane only if it turns no further than this
LANE_ON_MAX = 45        # parcel units, about 50 m: how far past the node a lane's turn may lie (99% of factory junction links are shorter)
LANE_FORK_MAX = 60      # degrees: the unit takes arms within this of ahead as a fork, and so do 3,360 of 3,367 factory motorway entries

def lane_exit(value, turns, ahead=None):
    """Which exit a turn:lanes value points down, as an index into turns (degrees, left
    positive), or None. `none` and a blank field take the exit ahead, the straightest unless given."""
    if ahead is None: ahead = min(range(len(turns)), key=lambda i: abs(turns[i]))
    if value in ('', 'none'): return ahead
    want = LANE_TURNS.get(value)
    if want is None: return None
    if want == 0: return ahead if abs(turns[ahead]) <= LANE_THROUGH_MAX else None
    if want == 180: side = [i for i, t in enumerate(turns) if abs(t) >= 135]
    else: side = [i for i, t in enumerate(turns) if (t >= LANE_SIDE_MIN if want > 0 else t <= -LANE_SIDE_MIN)]
    return min(side, key=lambda i: abs(abs(turns[i]) - abs(want))) if side else None

def lane_tags(l, geo, lanes) -> tuple[str | None, str | None]:
    """(turn:lanes value for travel in storage order, value for travel against it) of a
    link, each None unless the link reaches that end of its OSM way: the tag describes the
    lanes where the way ends. lanes is {way id: [(tags, WayLine)]}, geo the parcel's nodes."""
    best = None
    for tags, line in lanes.get(l[3], ()):
        off, lo, hi, fwd = line.span(geo[l[0]]['geo'], geo[l[1]]['geo'], l[2])
        if best is None or off < best[0]: best = (off, lo, hi, fwd, tags, line.cum[-1])
    if best is None: return None, None
    _, lo, hi, fwd, tags, total = best
    def value(with_way):
        if l[10] and 'turn:lanes' in tags: return tags['turn:lanes']
        return tags.get('turn:lanes:forward' if with_way else 'turn:lanes:backward')
    at_end = hi >= total - 1.0, lo <= 1.0   # the way's last node, its first
    return (value(fwd) if l[10] >= 0 and at_end[not fwd] else None,
            value(not fwd) if l[10] <= 0 and at_end[fwd] else None)

def find_lanes(L, nodes, idx, groups, geo, lanes, kx=1.0):
    """Lane guidance of one level-1 parcel, before the record is laid out.

    An entry hangs on the end of a link whose way has turn:lanes for that direction of
    travel, at a node with two or more links to leave by. Each lane's values pick exits by
    their turn; an exit's mask has bit 15 for the leftmost lane. A lane whose turn comes a
    short link further on, across the far carriageway of a divided road, rides on the exit
    ahead, as the factory writes it on a link it does not mark as inside the junction. At
    a fork, two or three arms within LANE_FORK_MAX of ahead, a left or right lane takes the
    outer arm on its side however little it turns, and on a motorway every arm needs a lane:
    the unit shows lanes only there and only when the entry lists each arm. Where a motorway
    carriageway forks into one carriageway and slips, the carriageway is the arm ahead even
    when a slip leaves straighter. An exit no lane
    points down is left out, and the entry too when a lane is left with no
    exit, since the factory's masks cover every lane, or when one exit takes them all and
    the format has no such entry. Returns [dict(in_occ=(chain,
    occurrence), end, lanes, exits=[dict(occ=(chain, occurrence), side, mask)])],
    occurrences as in find_signposts, end 1 for travel in storage order and 2 against it,
    exits from left to right."""
    pos = {k: (i, n) for i, g in enumerate(groups) for n, k in enumerate(g)}
    inc = collections.defaultdict(list)
    for k, l in enumerate(L):
        inc[idx[l[0]]].append(k); inc[idx[l[1]]].append(k)
    def head(a, b): return math.atan2(b[1] - a[1], (b[0] - a[0]) * kx)
    def leaving(J, k, h_in):
        """(turn from h_in, link, leaves in storage order) of the links travel may leave J by, but for link k."""
        outs = []
        for kk in inc[J]:
            la = L[kk]; away = idx[la[0]] == J
            if kk == k or (la[10] > 0 and not away) or (la[10] < 0 and away): continue
            outs.append((turn_deg(h_in, head(nodes[J], next_point(la, J, idx))), kk, away))
        return outs
    def turns_later(value, ahead, h_in):
        """Whether a left or right value finds its exit within LANE_ON_MAX on along the exit ahead."""
        if not LANE_TURNS.get(value) or abs(ahead[0]) > LANE_THROUGH_MAX: return False
        _, kk, away = ahead; gone = 0.0
        for _ in L:
            la = L[kk]; pts = [nodes[idx[la[0]]], *la[8], nodes[idx[la[1]]]]
            gone += sum(math.hypot((b[0] - a[0]) * kx, b[1] - a[1]) for a, b in zip(pts, pts[1:]))
            if gone > LANE_ON_MAX: return False
            J2 = idx[la[1]] if away else idx[la[0]]
            outs = leaving(J2, kk, h_in)
            if not outs: return False
            if lane_exit(value, [o[0] for o in outs]) is not None: return True
            _, kk, away = min(outs, key=lambda o: abs(o[0]))
        return False
    out = []
    for k, l in enumerate(L):
        if l[3] not in lanes: continue
        for into_fwd, value in zip((True, False), lane_tags(l, geo, lanes)):
            if not value: continue
            fields = [f.strip() for f in value.split('|')]
            if len(fields) > sec4_write.MAX_LANES: STATE.find_dropped['more than %d lanes' % sec4_write.MAX_LANES] += 1; continue
            J = idx[l[1]] if into_fwd else idx[l[0]]
            h_in = head(next_point(l, J, idx), nodes[J])
            outs = leaving(J, k, h_in)
            if len(outs) < 2:
                STATE.find_dropped['the way ends with one link on' if len(inc[J]) < 3 else 'the other links are one-way against'] += 1
                continue
            outs.sort(key=lambda o: -o[0])
            turns = [o[0] for o in outs]; masks = [0] * len(outs); covered = 0
            ahead = min(range(len(turns)), key=lambda i: abs(turns[i]))
            fork = len(outs) < 4 and all(abs(t) <= LANE_FORK_MAX for t in turns)
            motorway = fa_encode.layer_class(l[5], 1)[1] < 3
            if fork and motorway and not is_slip(l):
                # the unit takes the carriageway as the way on and a slip as the arm, whatever their angles (Navi.exe 0x5ed5bc)
                on = [i for i, o in enumerate(outs) if not is_slip(L[o[1]])]
                if len(on) == 1: ahead = on[0]
            picks = []; sided = set()   # (lane, value, exit), and the exits a left or right value took
            for n, f in enumerate(fields):
                for v in map(str.strip, f.split(';')):
                    i = lane_exit(v, turns, ahead); want = LANE_TURNS.get(v)
                    if want and i is None and fork and abs(want) < 180:
                        # a slip leaves a fork at a few degrees: the arm on that side, unless it is the one ahead
                        i = 0 if want > 0 else len(outs) - 1
                        if i == ahead: i = None
                    if want and i is not None: sided.add(i)
                    elif want and turns_later(v, outs[ahead], h_in): i = ahead
                    picks.append((n, v, i))
            for n, v, i in picks:
                # at a two-way fork the lanes not signed to one arm take the other
                if v in ('', 'none', 'through') and fork and len(outs) == 2 and len(sided) == 1: i = 1 - min(sided)
                if i is not None: masks[i] |= 0x8000 >> n; covered |= 0x8000 >> n
            if covered != 0xffff << 16 - len(fields) & 0xffff: STATE.find_dropped['a lane with no exit'] += 1; continue
            if fork and not all(masks) and motorway:
                STATE.find_dropped['a motorway fork arm with no lane'] += 1; continue
            ia, na = pos[k]
            exits = [dict(occ=(pos[kk][0], pos[kk][1] if away else pos[kk][1] + 1), side=1 if away else 2, mask=m)
                     for (_, kk, away), m in zip(outs, masks) if m]
            if len(exits) < 2 and not FMT.lane_one_exit: STATE.find_dropped['one exit takes every lane'] += 1; continue
            if len(exits) > sec4_write.MAX_EXITS: STATE.find_dropped['more than %d exits' % sec4_write.MAX_EXITS] += 1; continue
            out.append(dict(in_occ=(ia, na + 1 if into_fwd else na), end=1 if into_fwd else 2, lanes=len(fields), exits=exits))
    return out

def lane_subs(found, occ_words, hops):
    """{in occurrence: [lane entries for sec4_write.lane_words]} from find_lanes' list once
    the record is laid out. An exit is named by its ring distance from the in link's node
    record; hops is ring_hops of the record. An entry with an exit off the ring is dropped."""
    out = {}
    for s in found:
        hs = [hops(occ_words[s['in_occ'][0]][s['in_occ'][1]], occ_words[x['occ'][0]][x['occ'][1]]) for x in s['exits']]
        if None in hs: STATE.lane_dropped['exit not on the ring'] += 1; continue
        out.setdefault(s['in_occ'], []).append(dict(end=s['end'], lanes=s['lanes'], exits=[
            dict(hops=h, side=x['side'], mask=x['mask']) for h, x in zip(hs, s['exits'])]))
    for entries in out.values(): entries.sort(key=lambda e: e['end'])
    return out

def node_ways(P):
    """{node key: way ids of its links}, cached on the parcel."""
    if 'node_ways' not in P:
        w = collections.defaultdict(set)
        for l in P['links']:
            wid = JOINED.get(l[3], l[3])     # as level 2 knows the way
            w[l[0]].add(wid); w[l[1]].add(wid)
        P['node_ways'] = {k: frozenset(v) for k, v in w.items()}
    return P['node_ways']

def l1_twin(geo, pc, l1_index):
    """(cell word, L1 index) of geo's L1 twin inside parcel pc's 4x4 grid, or None.
    L1's own (y0, row) is unsnapped (DIRM 1), already an exact absolute row at the
    level-1 scale (32 per mesh unit); L2's is snapped to a multiple of DIRM[2]=4 mesh
    units, 8 per mesh unit. Comparing the two absolute addresses gives the L1 twin's
    cell inside pc's 4x4 grid."""
    abs_row2, abs_col2 = pc[0] * 32 + pc[2] * 4, pc[1] * 32 + pc[3] * 4
    for (y1, x1, row1, col1), idx1, *_ in l1_index.get(tuple(geo), ()):
        subrow = y1 * 32 + row1 - abs_row2
        subcol = x1 * 32 + col1 - abs_col2
        if 0 <= subrow < 4 and 0 <= subcol < 4:
            return (subrow << 14) | (subcol << 6), idx1
    return None

NEAR_EDGE_M = 60    # an L2 edge node and its L1 twin cut the parcel line from differently simplified polylines
NEAR_INNER_M = 10

def l1_nearest(geo, side, pc, l1_index, ways=frozenset(), limit=None):
    """(cell word, L1 index) of the L1 node nearest to geo inside parcel pc's 4x4 grid, when no L1
    node sits at exactly geo. A parcel-edge node must pair with an edge node on the same side: the
    firmware reads the border test's x,y off that L1 node (0x3545dc), so an inner one loses the
    border mode that keeps edge triples away from the own record's table."""
    near = STATE.near_cache.get(id(l1_index))
    if near is None:
        near = {}
        for g, infos in l1_index.items():
            for pc1, idx, key, w in infos: near.setdefault(pc1, []).append((g, idx, key, w))
        STATE.near_cache = {id(l1_index): near}
    y2, x2, row2, col2 = pc
    base_row, base_col = y2 * 32 + row2 * 4, x2 * 32 + col2 * 4
    rows = {'bottom': (0,), 'top': (3,)}.get(side, range(4))
    cols = {'left': (0,), 'right': (3,)}.get(side, range(4))
    want = {'bottom': lambda k: k[1] == 0, 'top': lambda k: k[1] == 2047,
            'left': lambda k: k[0] == 0, 'right': lambda k: k[0] == 2047}.get(side, lambda k: True)
    best = None
    for r in rows:
        for c in cols:
            ar, ac = base_row + r, base_col + c
            for g, idx, key, w in near.get((ar // 32, ac // 32, ar % 32, ac % 32), ()):
                if not want(key): continue
                d = dist(g, geo)
                if d > (limit if limit is not None else NEAR_EDGE_M if side else NEAR_INNER_M): continue
                rank = (not (w & ways), d)   # same road first, then distance
                if best is None or rank < best[0]: best = (rank, (r << 14) | (c << 6), idx)
    if best is None: return None
    STATE.near_max_m = max(STATE.near_max_m, best[0][1])
    STATE.near_other_way += best[0][0]
    return best[1], best[2]

def l1_next_node(pair, pc, l1_adj, geo_from, geo_to, link=None):
    """The L1 node next along an L2 link from its end's L1 twin: the far end of the twin's L1
    link under that L2 link (class, id). Factory: 344,147 of 344,147 link ends on five tiles
    of both formats, where heading alone names another node on 2%. A twin with no such link
    takes the neighbour that heads the L2 link's way. Returns the node's index, or on QY7
    (cell word, index) for the twin across a parcel line."""
    if pair is None or l1_adj is None: return None
    cell, idx = pair
    # L1 directories are one mesh unit, L2's four (l1_twin): rebase the absolute L1 address
    ar, ac = pc[0] * 32 + pc[2] * 4 + (cell >> 14), pc[1] * 32 + pc[3] * 4 + ((cell >> 6) & 3)
    nbrs = l1_adj.get((ar // 32, ac // 32, ar % 32, ac % 32), {}).get(idx)
    if not nbrs: return None
    own = [n for n in nbrs if link is not None and n[2] == link]
    if len(own) == 1: return own[0][0]
    if not own and link is not None and FMT.next_across:
        # the twin is an edge node and the link runs on across the line: QY7 names the node at the
        # same point in the next parcel, with that parcel's cell (4,539 of 4,539 such factory triples)
        for twin, _, _, npc in nbrs:
            if not npc: continue
            row, col = npc[0] * 32 + npc[2] - pc[0] * 32 - pc[2] * 4, npc[1] * 32 + npc[3] - pc[1] * 32 - pc[3] * 4
            if 0 <= row < 4 and 0 <= col < 4 and any(m[2] == link for m in l1_adj.get(npc, {}).get(twin, ())):
                return (row << 14) | (col << 6), twin
    if not own and link is not None: STATE.by_heading += 1
    k = math.cos(math.radians(geo_from[1]))
    dx, dy = (geo_to[0] - geo_from[0]) * k, geo_to[1] - geo_from[1]
    def cosine(g):
        ex, ey = (g[0] - geo_from[0]) * k, g[1] - geo_from[1]
        n = math.hypot(dx, dy) * math.hypot(ex, ey)
        return (dx * ex + dy * ey) / n if n else -2
    return max(own or nbrs, key=lambda n: cosine(n[1]))[0]

def encode_parcels(parcels, level=1, no_names=False, chain=True, regs=None, oneway_regs=True, l2_geo=None,
                   l1_index=None, signs=None, lanes=None, road_signs=None, l1_adj=None, l2_hw=None, upper=None, coarse=False, l2_keys: collections.abc.Set = frozenset(),
                   l2_skip: collections.abc.Set = frozenset(), upper_was=None):
    global ENC
    ENC = EncodeState()
    out = {}
    for pc, P in parcels.items():
        if P.get('ring'): continue
        keys = P['order']; idx = P['index']
        nodes = list(keys)
        links = [(idx[a], idx[b], ln) for a, b, ln, *_ in P['links']]
        ids = link_ids(P['links'], level)
        # every country of the parcel: the source tile's own list and whoever has a road in it
        here = sorted({c for c in map(link_country, P['links']) if c}
                      | set((PARCEL_COUNTRIES or {}).get((level,) + pc, ()))) or COUNTRY
        edges = {}
        for key, nd in P['nodes'].items():
            if not nd['edge']: continue
            npc = neighbour(pc, nd['edge'], level); twin = None; tw = key   # tw is reset below when the neighbour exists
            if npc in parcels:
                gx, gy = key
                tw = (0 if nd['edge'] == 'right' else 2047 if nd['edge'] == 'left' else gx, 0 if nd['edge'] == 'top' else 2047 if nd['edge'] == 'bottom' else gy)
                twin = parcels[npc]['index'].get(tw)   # a run that only grazes the neighbour leaves no twin
            if twin is None: ENC.no_twin += 1
            twin_child = None
            if twin is not None and level == 2 and l1_index is not None:
                tgeo = parcels[npc]['nodes'][tw]['geo']
                tpair = l1_twin(tgeo, npc, l1_index) or l1_nearest(tgeo, parcels[npc]['nodes'][tw]['edge'], npc, l1_index,
                                                                   node_ways(parcels[npc]).get(tw, frozenset()))
                twin_child = tpair[1] if tpair else None
            if twin is not None: edges[idx[key]] = (SIDES[nd['edge']], twin, twin_child)
        # a level-1 node also present at level 2 carries 0x2000, unrelated to the parcel-edge twin above
        l2_flags = ([tuple(P['nodes'][k]['geo']) in l2_geo and (pc, k) not in l2_skip or (pc, k) in l2_keys for k in keys]
                    if l2_geo is not None else None)
        l1_pair = None
        if level == 2 and l1_index is not None:
            l1_pair = []
            for key in keys:
                pair = l1_twin(P['nodes'][key]['geo'], pc, l1_index)
                if pair is None:
                    pair = l1_nearest(P['nodes'][key]['geo'], P['nodes'][key]['edge'], pc, l1_index,
                                      node_ways(P).get(key, frozenset()))
                    if pair is not None: ENC.l1_near += 1
                    elif l1_index.get(tuple(P['nodes'][key]['geo'])) is None:
                        ENC.l1_missing += 1
                        ENC.unpaired.append((pc, key, P['nodes'][key]['edge'], P['nodes'][key]['geo']))
                        # no L1 node near: the block must still name a real L1 node, since the
                        # descent dereferences whatever it names; take the nearest at any distance
                        pair = l1_nearest(P['nodes'][key]['geo'], None, pc, l1_index, limit=1e9)
                    else:
                        ENC.l1_mismatch += 1
                        pair = l1_nearest(P['nodes'][key]['geo'], None, pc, l1_index, limit=1e9)
                l1_pair.append(pair)
        l1_next = None
        if l1_pair is not None and l1_adj is not None:
            l1_next = []
            for l, lid in zip(P['links'], ids):
                a, b = l[0], l[1]; ga, gb = P['nodes'][a]['geo'], P['nodes'][b]['geo']
                link = (fa_encode.layer_class(l[5], 2)[1], lid)
                l1_next.append((l1_next_node(l1_pair[idx[a]], pc, l1_adj, ga, gb, link),
                                l1_next_node(l1_pair[idx[b]], pc, l1_adj, gb, ga, link)))
            ENC.l1_next_missing += sum(x is None for pair in l1_next for x in pair)
            ENC.l1_next_across += sum(isinstance(x, tuple) for pair in l1_next for x in pair)
        # the factory marks a roundabout ring's own links (not its approach/exit spokes) with
        # w4's top 3 bits all set, both ends alike, at both L1 and L2, measured on the Koln
        # and UK factory tiles, never on a plain one-way link's entries
        link_w4 = [link_code(l) for l in P['links']]
        # w4 bits 1-2 (KIWI link direction, 7.A.8): 0 on a level-1-only link, 1-3 on a link that an
        # upper-level link integrates. Factory B58R060R: set on 190,880/190,880 L1 links that an L2
        # link expands to, clear on 95,412/95,412 side links at the same nodes and on every class
        # 8/9/12 link; value 1 on every class 5 and 7 link, 1-3 by class on dual carriageways.
        integrated = None
        if level == 1 and l2_hw is not None:
            integrated = [l[5] in l2_hw for l in P['links']]
            link_w4 = [w | (0x2 if g else 0) for w, g in zip(link_w4, integrated)]
        up = upper.get(pc) if upper else None
        tops = None
        if coarse:
            # w4 bits 1-2 count the levels above (QY7: 1 for any); the length word's top bits name the highest (0 = level 5, 1 = level 4)
            above = levels_above(P['links'], level, up); most = 3 if level == 1 else 2
            link_w4 = [w & ~0x6 | (n if FMT.level_count else min(n, 1)) << 1 for w, n in zip(link_w4, above)]
            # a link no level-2 link runs through has no word: it is a level-1 link only
            if integrated: integrated = [n > 0 for n in above]
            tops = [0 if n == most else 1 if n == most - 1 else None for n in above]
        out[pc] = rd_encode.build_record_edges(level, pc[0], pc[1], pc[2], pc[3], nodes, links, edges,
                                               integrated=integrated, tops=tops,
                                               link_countries=[link_country(l) for l in P['links']],
                                               classes=[l[5] for l in P['links']],
                                               speeds=[rd_encode.travel_kmh(l[5], l[7], SPEED_UNIT, assumed_of(l), avoid_of(l)) for l in P['links']],
                                               regs=(regs or {}).get(pc), country=here,
                                               dirs=[l[10] for l in P['links']], ids=ids, link_w4=link_w4,
                                               oneway_regs=oneway_regs, l2_twin=l2_flags, l1_pair=l1_pair,
                                               l1_next=l1_next)
        ENC.regs_written += rd_encode.edge_regs.written
        ENC.regs_dropped += rd_encode.edge_regs.dropped
        ENC.regs_covered += rd_encode.edge_regs.covered
        groups = link_groups(P['links'], chain, up, upper_was.get(pc) if upper_was else None)
        chains = chains_of(P['links'], idx, chain, ids, groups)
        L = P['links']
        def words(g):
            above = fa_encode.coarse_words(L[g[0]][5], L[g[0]][6], L[g[0]][11], L[g[0]][3]) if coarse else []
            if level == 2: return above
            return above + [fa_encode.UPPER_LEVEL[2] | up[g[0]]] if up and up[g[0]] is not None else []
        uppers = [words(g) for g in groups]
        hws = [L[g[0]][5] for g in groups]
        label_of = [label(L[g[0]][4], L[g[0]][6]) for g in groups]
        labels = []
        for n in label_of:
            if n and n not in labels: labels.append(n)
        base = KEEP_BASE.get((level,) + pc, (b'', 0)) if KEEP_BASE is not None else (b'', 0)
        _, offs = fa_encode.names_section(labels, [[0] * 9] * len(chains), base)
        name_offs = [0xffff] * len(chains) if no_names else [offs.get(n, 0xffff) for n in label_of]
        # a ferry link is two-way, but style_word's oneway test would still clear its bit 12
        styles = [[FMT.ferry_style if L[k][5] == 'ferry' else
                   fa_encode.style_word(fa_encode.speed_limit(L[k][7], SPEED_UNIT), L[k][10] != 0) for k in g]
                  for g in groups]
        dirs = [[L[k][10] for k in g] for g in groups]
        rings = [all(L[k][11] in ('roundabout', 'circular') for k in g) for g in groups]
        slips = [ramp_code(L[g[0]]) if len({ramp_code(L[k]) for k in g}) == 1 else 0 for g in groups]
        insides = [all(is_inside(L[k]) for k in g) for g in groups]
        lands = [link_country(L[g[0]]) for g in groups]
        area = area_of(level, pc) if AREA_BASE is not None else None
        areas = None
        if area is not None and set(lands) != {COUNTRY}:
            by = {c: area if c == COUNTRY else area_of(level, pc, country=c) for c in set(lands)}
            areas = [by[c] for c in lands]
        # a level-1 parcel is 1.875' by 1.25' in 2048 units each way
        kx = 1.5 * math.cos(math.radians((pc[0] * 32 + pc[2] + 0.5) * 1.25 / 60))
        found = find_signposts(L, nodes, idx, groups, signs, UPPER_NAMES, kx, road_signs, P['nodes']) if (signs or road_signs) and level == 1 else []
        laned = find_lanes(L, nodes, idx, groups, P['nodes'], lanes, kx) if lanes and level == 1 else []
        gs = None
        while found or laned:
            # a first layout with G placeholders fixes the node offsets; the sub-record order
            # those give fixes each G. A sign goes on its exit's node record and a lane list
            # on its in link's. One dropped there takes its G word with it, which moves the
            # offsets, so lay out again without it.
            gs = {}
            for i, n in [s['exit'] for s in found] + [s['in_occ'] for s in laned]: gs.setdefault(i, {})[n] = 0
            fa0, _ = fa_encode.build_record(level, pc[0], pc[1], pc[2], pc[3], nodes, chains, name_offs=name_offs, hws=hws,
                                            styles=styles, country=here, dirs=dirs, gs=gs, rings=rings, area=area, uppers=uppers, slips=slips, insides=insides,
                                            countries=lands, areas=areas)
            occ = fa_encode.occurrence_words(fa_encode.LAST.index)
            before = STATE.signpost_dropped.copy(), STATE.lane_dropped.copy()
            hops = ring_hops(fa0)
            subs = signpost_subs(found, occ, hops)
            lsubs = lane_subs(laned, occ, hops)
            kept = {s['exit'] for s in subs}
            if len(kept) < len({s['exit'] for s in found}) or len(lsubs) < len({s['in_occ'] for s in laned}):
                STATE.signpost_dropped, STATE.lane_dropped = before   # counted again on the next pass
                found = [s for s in found if s['exit'] in kept]; laned = [s for s in laned if s['in_occ'] in lsubs]; gs = None
                continue
            at = {s['exit']: s for s in subs}
            for o, entries in lsubs.items():
                if o not in at: at[o] = dict(key=occ[o[0]][o[1]] - 22, exit=o); subs.append(at[o])
                at[o]['lanes'] = entries
            subs.sort(key=lambda s: s['key'])
            for s in subs: del s['exit']
            L_of_key = dict(zip((s['key'] for s in subs), sec4_write.sub_offsets(subs)))
            gs = {i: {n: L_of_key[occ[i][n] - 22] for n in o} for i, o in gs.items()}
            ENC.signposts[pc] = subs
            break
        fa = fa_encode.build_record(level, pc[0], pc[1], pc[2], pc[3], nodes, chains, name_offs=name_offs, hws=hws,
                                    styles=styles, country=here, dirs=dirs, gs=gs, rings=rings, area=area, uppers=uppers, slips=slips, insides=insides,
                                            countries=lands, areas=areas)
        if level == 1 and len(fa[0]) > ROAD_RECORD_BYTES: ENC.oversize.append((pc, len(fa[0])))
        ENC.index[pc] = shape_index_record(level, pc, fa_encode.LAST.index, groups, ids, L,
                                                      label_of, no_names)
        section, _ = fa_encode.names_section(labels, fa_encode.LAST.items, base)
        out[pc] = out[pc] + fa + (None if no_names else section,)
    return out

# The largest level-1 road record the stock card writes whole: 32,732 bytes among 432,435 on ten
# 2014 QY7 tiles. A fuller parcel it divides over several records, which this builder cannot.
ROAD_RECORD_BYTES = 32768


def oversize_lines(oversize):
    """Report lines for the level-1 road records past ROAD_RECORD_BYTES, largest first."""
    if not oversize: return []
    out = ['WARNING level 1: %d road records are larger than the stock card\'s largest (%d bytes). Whether the unit '
           'reads them is not known: look at each place on the unit' % (len(oversize), ROAD_RECORD_BYTES)]
    for pc, size in sorted(oversize, key=lambda v: -v[1]):
        lon, lat, w, h = parcel_geo(1, *pc)
        out.append('  %d bytes at %.4f,%.4f' % (size, lat + h / 2, lon + w / 2))
    return out


def pairing_fault():
    """Why the level-2 records cannot ship, or None: nodes with no level-1 node at their
    place, paired with the nearest one at any distance. The descent follows what they name."""
    n = ENC.l1_missing + ENC.l1_mismatch
    if not n: return None
    first = '; '.join(f'{pc} key {key} at {g[1]:.6f},{g[0]:.6f}' for pc, key, side, g in ENC.unpaired[:3])
    return (f'level 2: {n} nodes have no level-1 node at their place ({ENC.l1_missing} with none near, '
            f'{ENC.l1_mismatch} with theirs outside the parcel){": " + first if first else ""}')

def shape_index_record(level, pc, ix, groups, ids, links, label_of, no_names):
    """One record of the shape index (shape_index.py): where each chain's points landed."""
    lon0, lat0, w, h = parcel_geo(level, *pc)
    def geo(k): return [round(lon0 + k[0] / 2048 * w, 7), round(lat0 + k[1] / 2048 * h, 7)]
    shapes = []
    for S in ix['shapes']:
        g = groups[S['chain']]
        keys = [links[g[0]][0]] + [key for k in g for key in links[k][8] + [links[k][1]]]
        assert len(keys) == len(S['points'])
        lab = '' if no_names else (label_of[S['chain']] or '')
        lab = FMT.label(lab).decode(FMT.codec)    # as the tile spells it
        shapes.append(dict(name=links[g[0]][4], label=lab, layer=S['layer'], cls=S['cls'], at=S['at'],
                           links=[dict(id=ids[k], way=links[k][3]) for k in g],
                           points=[dict(word=wd, link=lid, role=role, lon=pt[0], lat=pt[1])
                                   for (wd, lid, role), pt in zip(S['points'], map(geo, keys))]))
        # a joined road set: the search files of a country take only its own roads
        if PARCEL_COUNTRIES is not None: shapes[-1]['country'] = link_country(links[g[0]])
    y, x, row, col = pc
    return dict(code=list(ix['code']), unit=ix['unit'], mesh=[y, x], row=row, col=col,
                box=[lon0, lat0, w, h], shapes=shapes)

def simplify(pts, tol, junctions: collections.abc.Set = frozenset()):
    """Douglas-Peucker in metres; endpoints and every shared-way junction point are kept."""
    if len(pts) < 3: return pts
    lat = math.radians(pts[0][1]); kx, ky = 111320 * math.cos(lat), 111320
    def d2(p, a, b):
        ax, ay = (a[0] - p[0]) * kx, (a[1] - p[1]) * ky; bx, by = (b[0] - a[0]) * kx, (b[1] - a[1]) * ky
        L = bx * bx + by * by
        t = 0 if L == 0 else max(0, min(1, -(ax * bx + ay * by) / L))
        return (ax + bx * t) ** 2 + (ay + by * t) ** 2
    keep = sorted({0, len(pts) - 1} | {i for i, p in enumerate(pts) if tuple(p) in junctions})
    stack = list(zip(keep, keep[1:]))
    while stack:
        i, j = stack.pop()
        if j - i < 2: continue
        k, dm = max(((k, d2(pts[k], pts[i], pts[j])) for k in range(i + 1, j)), key=lambda t: t[1])
        if dm > tol * tol: keep.append(k); stack += [(i, k), (k, j)]
    return [pts[k] for k in sorted(keep)]

def labels_unpadded(labels):
    """Label bytes without the section's trailing pad (entries are self-delimiting)."""
    p = 0; n = 0
    while p + 10 <= len(labels):
        typ, flags = struct.unpack_from('>HH', labels, p)
        if typ == 0 and flags == 0: break
        q = p + 8 + (2 if flags & 0x4000 else 0); ln = struct.unpack_from('>H', labels, q)[0]; p = q + 2 + ln
    return labels[:p]

def other_labels(b, gone=None):
    """(bytes, count) of the entries that are not road labels. A road label is tied to a road
    string by its offset; the other kinds carry their own position and nothing points at them.
    gone(x, y): an entry placed where it holds is left out too."""
    p = 0; out = b''; n = 0
    while p + 10 <= len(b):
        typ, flags = struct.unpack_from('>HH', b, p); q = p + 8 + (2 if flags & 0x4000 else 0)
        end = q + 2 + struct.unpack_from('>H', b, q)[0]
        if typ != fa_encode.ROAD_LABEL and not (gone and gone(*struct.unpack_from('>HH', b, p + 4))):
            out += b[p:end]; n += 1
        p = end
    return out, n

def count_labels(b):
    p = 0; n = 0
    while p + 10 <= len(b):
        typ, flags = struct.unpack_from('>HH', b, p); q = p + 8 + (2 if flags & 0x4000 else 0)
        ln = struct.unpack_from('>H', b, q)[0]; p = q + 2 + ln; n += 1
    return n

FAST_CLASSES = {'motorway', 'trunk', 'motorway_link', 'trunk_link', 'primary_link',
                'secondary_link', 'tertiary_link'}

def derive_dir(ways):
    """Fill in a missing dir with osm_roads.oneway_dir, the same rule the extractors use, so a
    way missing dir is not silently flattened to two-way; warns when a fast way has neither field."""
    bare = [w for w in ways if 'dir' not in w and 'oneway' not in w and 'junction' not in w]
    fast = [w for w in bare if w['hw'] in FAST_CLASSES]
    if fast:
        print('WARNING: %d ways have neither dir, oneway nor junction, %d of them motorway/trunk/*_link '
              '(treated as two-way)' % (len(bare), len(fast)), file=sys.stderr)
    for w in ways:
        if 'dir' not in w:
            w['dir'] = osm_roads.oneway_dir(w.get('oneway'), w.get('junction'), w['hw'])

def main():
    argv = sys.argv[1:]
    global COUNTRY
    P = clarion_profile.take_arg(argv)
    use_profile(P)
    if '--country' in argv:
        i = argv.index('--country'); COUNTRY = int(argv[i + 1]); del argv[i:i + 2]
    if not COUNTRY:
        raise SystemExit('no country: set country in the profile or pass --country N')
    skip, tol, l2 = set(P.skip), P.simplify_metres, P.l2_classes
    no_l2_graph, no_l2_names = not P.l2_graph, False
    if '--skip' in argv:
        i = argv.index('--skip'); skip = set(argv[i + 1].split(',')); del argv[i:i + 2]
    if '--simplify' in argv:
        i = argv.index('--simplify'); tol = float(argv[i + 1]); del argv[i:i + 2]
    if '--l2-simplify' in argv:
        i = argv.index('--l2-simplify'); P.l2_simplify_metres = float(argv[i + 1]); del argv[i:i + 2]
    if '--no-l2-graph' in argv: argv.remove('--no-l2-graph'); no_l2_graph = True
    if '--l2-graph' in argv: argv.remove('--l2-graph'); no_l2_graph = False
    if '--no-l2-names' in argv: argv.remove('--no-l2-names'); no_l2_names = True
    global FOLD
    if '--no-l2-fold' in argv: argv.remove('--no-l2-fold'); FOLD = False
    no_chain = '--no-chain' in argv
    if no_chain: argv.remove('--no-chain')
    oneway_regs = '--no-oneway-regs' not in argv
    if not oneway_regs: argv.remove('--no-oneway-regs')
    if '--l2-classes' in argv:
        i = argv.index('--l2-classes'); l2 = clarion_profile.l2_classes(argv[i + 1]); del argv[i:i + 2]
    global UPPER_NAMES
    if '--upper-names' in argv: argv.remove('--upper-names'); UPPER_NAMES = True
    coarse = '--coarse-words' in argv   # lev_build will run with these tiles and fill the words
    if coarse: argv.remove('--coarse-words')
    index_path = None
    if '--shape-index' in argv:
        i = argv.index('--shape-index'); index_path = argv[i + 1]; del argv[i:i + 2]
    turns = []
    if '--turn-restrictions' in argv:
        i = argv.index('--turn-restrictions'); turns = json.load(open(argv[i + 1])); del argv[i:i + 2]
    keep_names = '--keep-names' in argv
    if keep_names: argv.remove('--keep-names')
    if '--drop-names' in argv:
        global DROP_NAMES
        from lev_add_roads import drop_inside
        i = argv.index('--drop-names'); DROP_NAMES = drop_inside(argv[i + 1]); del argv[i:i + 2]
    report = []
    signs_path = None
    if '--signposts' in argv:
        i = argv.index('--signposts'); signs_path = argv[i + 1]; del argv[i:i + 2]
    if '--level5-out' in argv:
        # one country's level-5 pick, per way: rd_build.py --level5-out PICK.json roads.json
        i = argv.index('--level5-out'); dest = argv[i + 1]; del argv[i:i + 2]
        ways = whole_set(argv[0] if argv else P.roads, skip, True, P, report, l2)
        pick = fa_encode.way_levels(ways)
        with open(dest + '.tmp', 'w') as f:
            json.dump(dict(country=COUNTRY, ways=pick), f)
        os.replace(dest + '.tmp', dest)
        for r in report: print('  ' + r)
        print(f'{len(pick)} of {len(ways)} ways on the coarse levels')
        return
    picks = None
    if '--level5' in argv:
        # the picks of the countries of a joined road set, made one by one with --level5-out
        i = argv.index('--level5'); picks = argv[i + 1].split(','); del argv[i:i + 2]
    if '--split' in argv:
        # the part that reads every way of the road set, once for all the cells of a build:
        # rd_build.py --split DIR CELL,CELL roads.json writes DIR/<cell>.ways.json for each
        i = argv.index('--split'); out, cells = argv[i + 1], argv[i + 2].split(','); del argv[i:i + 3]
        ways = whole_set(argv[0] if argv else P.roads, skip, coarse and not picks, P, report, l2)
        if coarse and picks:
            fa_encode.WAY_LEVELS = fa_encode.joined_way_levels(json.load(open(p))['ways'] for p in picks)
            report.append(f'level 5: the picks of {len(picks)} countries, {len(fa_encode.WAY_LEVELS)} ways on the coarse levels')
        for c in cells:
            near = near_cell(ways, c)
            with open(os.path.join(out, c + '.ways.json'), 'w') as f:
                json.dump(dict(ways=near, of=len(ways), report=report, level5=fa_encode.level5_state()), f)
            print(f'{c}: {len(near)} of {len(ways)} ways')
        for r in report: print('  ' + r)
        return
    src, dest, cell = argv[:3]
    rpath = argv[3] if len(argv) > 3 else P.roads
    if rpath and rpath.endswith('.ways.json'):
        blob = json.load(open(rpath))
        ways, n = blob['ways'], blob['of']; report += blob['report']
        fa_encode.level5_state(blob['level5'])
    else:
        ways = whole_set(rpath, skip, coarse, P, report, l2)
        # what follows is decided by what is near: a way far from the cell has no say in it
        n = len(ways); ways = near_cell(ways, cell)
    report.append(f'{len(ways)} of {n} ways are in the cell or within {CELL_MARGIN} degrees of it')
    global SLIP_WAYS
    SLIP_WAYS = slip_ways(ways)   # before simplify, on the lengths OSM has
    global CARRIAGEWAYS
    CARRIAGEWAYS = carriageways(ways)
    report.append(f'carriageways: {len(CARRIAGEWAYS)} one-way trunk and primary ways of a divided road')
    global INSIDE
    INSIDE = inside_links(ways)
    report.append(f'junction mark: {len(INSIDE)} links between the carriageways of a divided road')
    l2 = set(l2) | {fa_encode.UNNUMBERED[h] for h in l2 if h in fa_encode.UNNUMBERED}
    kinds = ramp_kinds(ways, SLIP_WAYS)     # after pick_level5: a slip's class says whether level 4 has it
    fa_encode.RING_LEVELS.clear()
    kinds.update(ring_kinds(ways, l2))      # a ring on a ramp is a ring
    hws = {w['hw'] for w in ways}
    for w in ways:
        if w['id'] in kinds: w['hw'] = kinds[w['id']] + ':' + w['hw']
        elif joined_minor(w): w['hw'] = 'lift6:' + w['hw']
        elif w.get('lift'): w['hw'] = 'lift:' + w['hw']
    report.append('one-way streets written as class 9: %d' % street_kinds(ways, l2))
    l2 |= {k + ':' + h for h in l2 if h.endswith('_link') for k in ('slip', 'slip6', 'connector')}   # a loop is a level-1 road: 11,206 of 11,209
    l2 |= {k + ':' + h for h in hws for k in ('ring6', 'ring7', 'lift', 'lift6')}   # a ring's kind says whether level 2 has it
    tally = collections.Counter(kinds.values())
    report.append('ramps: %d slips on level 4, %d below it, %d connectors, %d loops' % (tally['slip6'], tally['slip'], tally['connector'], tally['loop']))
    report.append('rings: %d ways on level 4, %d on level 2, %d on level 1; %d ways of rings whose ways disagreed about a level' % (
        tally['ring6'], tally['ring7'], tally['ring9'], len(fa_encode.RING_LEVELS)))
    signs = {w['id']: w['dest'] for w in ways if w.get('dest')} if signs_path else None
    lanes = collections.defaultdict(list); road_signs = collections.defaultdict(list)
    if signs_path:
        tagged = []
        for w in ways:
            if w.get('lane'): lanes[w['id']].append((w['lane'], WayLine(w['nodes'])))
            # a one-way road's tags are for its travel; a two-way road needs :forward or :backward
            d = w.get('dir', 0)
            along, against = (w.get('dest'), None) if d > 0 else (None, w.get('dest')) if d < 0 else (w.get('dest_fwd'), w.get('dest_back'))
            if w['hw'].endswith('_link'): along = against = None
            tagged.append((w['id'], [tuple(p) for p in w['nodes']], along, against))
        starts = sign_starts(tagged)
        for wid, nodes, along, against in tagged:
            if along or against: road_signs[wid].append((along, against, WayLine(nodes), starts.get(wid, {})))
    if signs_path and not signs and not lanes and not road_signs:
        print('WARNING: --signposts but no way carries destination or turn:lanes tags; rebuild roads.json with osm_roads.py', file=sys.stderr)
    if tol:
        shared = collections.Counter(tuple(p) for w in ways for p in w['nodes'])
        junctions = {p for p, n in shared.items() if n > 1}
        for w in ways: w['nodes'] = simplify(w['nodes'], tol, junctions)
    moved = off_parcel_lines(ways)
    for r in turns:
        if tuple(r['via']) in moved: r['via'] = moved[tuple(r['via'])]
    INSIDE = {frozenset(tuple(moved.get(p, p)) for p in pair): ids for pair, ids in INSIDE.items()}
    ends = frozenset(p for pair in INSIDE for p in pair)     # level-2 nodes: a level-2 link has one mark along its length
    ways2 = [dict(w) for w in ways if w['hw'] in l2]
    pinned = pin_crossings(ways2)
    tol2 = P.l2_simplify_metres if P.l2_simplify_metres is not None else tol
    shared = collections.Counter(tuple(p) for w in ways2 for p in w['nodes'])
    junctions = {p for p, n in shared.items() if n > 1} | pinned
    def simplified(ws, keep):
        for w in ws:
            w['full'] = w['nodes']   # for dropped_point
            if tol2: w['nodes'] = simplify(w['nodes'], tol2, keep)
        return ws
    JOINED.clear()
    was_geo: set = set(); capped: set = set()   # read only when the fold ran
    l2_parcels = {}
    fold: Fold | None = None
    if FOLD:
        # level 1 is built on the level 2 of before the fold and stays as it was; the fold
        # then only takes nodes away, or cuts where level 1 has a node already
        was2 = build_graphs(simplified([dict(w) for w in ways2], junctions | ends), cell, 2, not no_chain, force=ends)
        was_geo = {tuple(nd['geo']) for Q in was2.values() for nd in Q['nodes'].values()}
        l1 = build_graphs(ways, cell, 1, not no_chain, force=was_geo)
        upper_was = upper_links(ways, was2, l1, set(l2))
        fold = Fold(l1=l1, upper=upper_was, turned=follow_upper(l1, upper_was, STATE.against))
        keep = turning_points(was2)
        breaks = shape_breaks(l1, upper_was, not no_chain)
        n = len(ways2); ways2 = join_ways(ways2)
        report.append(f'level 2: {n} ways joined into {len(ways2)}')
        lines = {p for p in pinned if on_line(p, 2)}       # the other pins are no nodes
        if FMT.next_across:
            # QY7 cuts a long link on a level-1 parcel line, where its level-1 twin is an edge node
            capped, left = cap_cuts(ways2, lines | keep, on_line, was_geo.__contains__, breaks.__contains__)
        else:
            # QY8 names no node across a level-1 line, so it is cut at a node of before the fold
            capped, left = cap_cuts(ways2, lines | keep, was_geo.__contains__, breaks.__contains__)
        report.append(f'level 2: {len(capped)} nodes made so no link passes {L2_LINK_METRES} m, {left} stretches left longer')
        # the points of before the fold, so every node of then is still a point to cut at
        simplified(ways2, junctions | capped | ends)
        forced = capped | keep | ends
        flipped = mixed = 0
        for _ in range(4):
            l2_parcels = build_graphs(ways2, cell, 2, not no_chain, force=frozenset(forced), only=was_geo | capped)
            fold.new = upper_links(ways, l2_parcels, l1, set(l2), ways2)
            flipped, mixed, more = turn_to_level1(l2_parcels, l1, fold.new, STATE.against)
            if more <= forced: break
            forced |= more
        report.append(f'level 2: {flipped} links turned to run as level 1 does, {mixed} over level-1 links running both ways')
    else:
        simplified(ways2, junctions | ends)
        l2_parcels = build_graphs(ways2, cell, 2, not no_chain, force=ends)
    d = open(src, 'rb').read(); t = clarion_tile.read_tile(d)
    sec1, sec2 = (next((s for s in t['sections'] if s['id'] == i), None) for i in (1, 2))
    if sec1 is None or sec2 is None:
        raise SystemExit(f'{src} has no section {1 if sec1 is None else 2}; the road build needs both (was it made with --no-road-section?)')
    if FMT.area_items:
        global AREA_BASE
        AREA_BASE = factory_areas(sec1)
        report.append(f'area codes read from {len(AREA_BASE)} parcels of the source tile')
    if any(w.get('country') for w in ways):
        global PARCEL_COUNTRIES
        PARCEL_COUNTRIES = factory_countries(sec1)
        report.append(f'country lists read from {len(PARCEL_COUNTRIES)} parcels of the source tile, '
                      f'{sum(len(v) > 1 for v in PARCEL_COUNTRIES.values())} of them on a border')
    if FMT.area_items:
        for c in sorted({w.get('country') for w in ways} - {None, COUNTRY}):
            AREA_OTHER[c] = factory_areas(sec1, c)
            report.append(f'area codes of country {c} read from {len(AREA_OTHER[c])} parcels')
    if keep_names:
        global KEEP_BASE
        KEEP_BASE, odd = factory_labels(sec1)
        report.append(f'--keep-names: labels kept in {len(KEEP_BASE)} parcels, {odd} names sections '
                      f'in an unknown form left to be replaced')
    # level 2 is needed before level 1 is encoded, so a level-1 node at the same point can carry 0x2000
    l2_geo = {tuple(nd['geo']) for P in l2_parcels.values() for nd in P['nodes'].values()}
    # the same nodes by level-1 key, for one that shares its key with a nearer point of the line
    l2_keys = {(pc, tuple(min(2046, max(1, v)) for v in quant(g, pc))) for g in l2_geo for pc in [parcel_of(*g)]}
    boxes = {}; l1_index = {}; l1_adj = {}; signposts = []; index = []
    for level, subset in ((1, ways), (2, ways2)):
        chain = not no_chain
        # every level-2 node is a level-1 node too: a level-2 link is whole level-1 links
        parcels = l2_parcels if level == 2 else fold.l1 if fold else build_graphs(subset, cell, level, chain, force=l2_geo)
        l2_skip = set()
        if level == 1:
            # the level-1 node an L2 node pairs with, by exact geo match: (parcel, index in that record)
            l1_index = {}; l1_adj = {}
            for pc, P in parcels.items():
                ways_at = node_ways(P)
                for key, nd in P['nodes'].items():
                    # the two edge nodes either side of a parcel line share one geo
                    l1_index.setdefault(tuple(nd['geo']), []).append((pc, P['index'][key], key, ways_at.get(key, frozenset())))
            # a level-2 node on a level-1 parcel line has one of the two level-1 nodes there for
            # its twin (l1_twin takes the first); the other is no level-2 node
            for pc2, Q in l2_parcels.items():
                for nd in Q['nodes'].values():
                    at = l1_index.get(tuple(nd['geo']), ())
                    if nd['edge'] or len(at) < 2: continue
                    y0, x0 = pc2[0] * 32 + pc2[2] * 4, pc2[1] * 32 + pc2[3] * 4
                    twin = next((i for i in at if 0 <= i[0][0] * 32 + i[0][2] - y0 < 4 and 0 <= i[0][1] * 32 + i[0][3] - x0 < 4), None)
                    if twin: l2_skip |= {(i[0], i[2]) for i in at if i is not twin}
        upper = (fold.new if fold and level == 1 else upper_links(ways, l2_parcels, parcels, set(l2), ways2) if level == 1
                 else coarse_runs(parcels) if coarse else None)
        if level == 1 and fold:
            turned = fold.turned
            report.append(f'level 2: {len(l2_geo - was_geo - capped)} nodes where level 1 had none')
        else: turned = follow_upper(parcels, upper, STATE.against) if level == 1 else 0
        upper_was = fold.upper if fold and level == 1 else None
        if level == 1:
            assert upper is not None   # level 1 always gets the upper table above
            # per node: (neighbour, its place, the (class, id) of the level-2 link over the link between, None),
            # and for the twin across a parcel line (twin, its place, None, its parcel)
            for pc, P in parcels.items():
                if P['ring']: continue   # indexed above all the same: a twin across the cell line pairs with a ring node
                adj = l1_adj.setdefault(pc, {})
                for l, up in zip(P['links'], upper[pc]):
                    a, b = l[0], l[1]
                    over = (fa_encode.layer_class(l[5], 1)[1], up) if up is not None else None
                    adj.setdefault(P['index'][a], []).append((P['index'][b], P['nodes'][b]['geo'], over, None))
                    adj.setdefault(P['index'][b], []).append((P['index'][a], P['nodes'][a]['geo'], over, None))
                # the parcel-edge twin, same point: chosen only when the node has no real link
                for key, nd in P['nodes'].items():
                    if not nd['edge']: continue
                    npc = neighbour(pc, nd['edge'], 1); gx, gy = key
                    tw = (0 if nd['edge'] == 'right' else 2047 if nd['edge'] == 'left' else gx,
                          0 if nd['edge'] == 'top' else 2047 if nd['edge'] == 'bottom' else gy)
                    twin = parcels[npc]['index'].get(tw) if npc in parcels else None
                    if twin is not None: adj.setdefault(P['index'][key], []).append((twin, nd['geo'], None, npc))
        regs, tstats = map_turns(parcels, turns, level) if (turns and level == 1) else ({}, None)
        recs = encode_parcels(parcels, level, no_names=(level == 2 and no_l2_names), chain=chain, regs=regs,
                              oneway_regs=oneway_regs, l2_geo=(l2_geo if level == 1 else None),
                              l1_index=(l1_index if level == 2 else None), signs=signs, lanes=lanes, road_signs=road_signs,
                              l1_adj=(l1_adj if level == 2 else None), l2_hw=(set(l2) if level == 1 else None),
                              upper=upper, coarse=coarse, l2_keys=(l2_keys if level == 1 else frozenset()),
                              l2_skip=l2_skip, upper_was=upper_was)
        if level == 2 and not no_l2_graph and pairing_fault(): raise SystemExit(pairing_fault())
        if level == 1:
            index = [ENC.index[pc] for pc in sorted(ENC.index)]
            signposts = [dict(y=pc[0], x=pc[1], row=pc[2], col=pc[3], subs=subs)
                         for pc, subs in sorted(ENC.signposts.items())]
        parcels = own(parcels)
        shapes = [c for pc, P in parcels.items()
                  for c in chains_of(P['links'], P['index'], chain,
                                     groups=link_groups(P['links'], chain, upper.get(pc) if upper else None,
                                                        upper_was.get(pc) if upper_was else None))]
        if level == 1:
            st = STATE.stats
            report.append(f"level 1: links named in a shape's level-2 word {st['found']}, on a level-2 road with "
                          f"no level-2 link found {st['no level-2 link']} ({st['through a dropped way']} of them named through a dropped way), class differs between the levels {st['class differs']}, "
                          f"turned to run the way their level-2 link runs {turned}")
        lv = [L for L in sec2['levels'] if L['level'] == level][0]; lv['dirs'] = []
        per_dir = {}
        for (y, x, row, col), (plain, comp, fplain, fcomp, _) in recs.items():
            per_dir.setdefault((y, x), {}).setdefault(row, {})[col] = (plain, comp)
        for (y, x), rows in sorted(per_dir.items()):
            if not (level == 2 and no_l2_graph): lv['dirs'].append(rd_encode.make_dir(level, y, x, rows, FMT))
        if not lv['dirs'] and not (level == 2 and no_l2_graph):
            lv['dirs'].append(rd_encode.make_dir(level, *tile_cell(cell), {}, FMT))   # a tile declaring none hangs the first draw
        bydir = {(D['y'], (D['x'] + FMT.x_base) & 0xffff): D for L in sec1['levels'] if L['level'] == level for D in L['dirs']}
        was_stale, was_dropped = STATE.stale_replaced, STATE.names_dropped
        was_untouched = STATE.untouched
        was_blank, was_lost = STATE.blank, STATE.lost
        placed = place_shapes(recs, bydir, level)
        if STATE.blank > was_blank or STATE.lost > was_lost:
            report.append(f'level {level}: {STATE.blank - was_blank} parcels with no background record given a blank one, '
                          f'{STATE.lost - was_lost} with no directory slot left without roads')
        if STATE.untouched > was_untouched:
            report.append(f'level {level}: {STATE.untouched - was_untouched} background records with an '
                          f'unreferenced block left whole, no road labels there')
        if STATE.stale_replaced > was_stale:
            report.append(f'level {level}: {STATE.stale_replaced - was_stale} stale road labels '
                          f'from an earlier pass replaced, not kept')
        if DROP_NAMES is not None:
            report.append(f'level {level}: {STATE.names_dropped - was_dropped} card labels inside the boundary left out (--drop-names)')
        PW, PH = PSIZE[level]
        if recs and lv['dirs']:
            lats = [parcel_geo(level, *pc)[1] for pc in recs] + [parcel_geo(level, *pc)[1] + PH for pc in recs]
            lons = [parcel_geo(level, *pc)[0] for pc in recs] + [parcel_geo(level, *pc)[0] + PW for pc in recs]
            boxes[level] = (math.ceil(max(lats) * 60), math.floor(min(lats) * 60),
                            math.floor(min(lons) * 60), math.ceil(max(lons) * 60))
        counts = sorted(len(Q['nodes']) for Q in parcels.values()) or [0]
        if level == 1 and moved:
            report.append(f'level 1: {len(moved)} junctions on a parcel line moved one level-2 unit inside the parcel east/north of it')
        if ENC.no_twin:
            report.append(f'level {level}: {ENC.no_twin} edge nodes with no node at the mirrored point '
                          f'across the edge, left without an edge entry')
        if level == 2:
            report.append(f'level 2: link ends without an L1 next node {ENC.l1_next_missing}, '
                          f'named across a level-1 parcel line {ENC.l1_next_across}, '
                          f'named by heading for want of a level-1 link of theirs at the twin {STATE.by_heading}')
            report.append(f'level 2: L1 twins by nearest node {ENC.l1_near} (max {STATE.near_max_m:.1f} m, '
                          f'{STATE.near_other_way} on another road), '
                          f'no L1 node at all {ENC.l1_missing}, exact twin outside the parcel {ENC.l1_mismatch}')
            for pc, key, side, g in ENC.unpaired[:12]:
                report.append(f'  unpaired L2 node {pc} key {key} side {side} at {g[1]:.6f},{g[0]:.6f}')
        report.append(f'level {level}: {len(recs)} parcels in {len(lv["dirs"])} dirs, '
                      f'{sum(len(Q["nodes"]) for Q in parcels.values())} nodes, shapes placed {placed}, '
                      f'nodes/parcel median {counts[len(counts)//2]} max {counts[-1]}')
        report += oversize_lines(ENC.oversize)
        if shapes:
            pts = sorted(1 + sum(len(inner) + 1 for _, _, _, inner in c) for c in shapes)
            multi = sum(1 for c in shapes if len(c) > 1)
            report.append(f'  shapes {len(shapes)}: points/shape median {pts[len(pts)//2]} '
                          f'mean {sum(pts)/len(pts):.2f} max {pts[-1]}, '
                          f'multi-link {100 * multi / len(shapes):.1f}%')
        if tstats is not None:
            report.append('  turn restrictions: %d listed; barred turns: %d written, %d already barred by a one-way or a twin, %d dropped in the encoder; %s'
                          % (len(turns), ENC.regs_written, ENC.regs_covered, ENC.regs_dropped,
                             ', '.join('%s %d' % kv for kv in tstats.most_common()) or 'none mapped'))
    nw, _, _ = clarion_tile.table_words(sec2); sec2['count'] = -(-2 * nw // 256)
    hdr = bytearray(t['header'])
    p = 0x1ac + 2; groups = hdr[p - 2] << 8 | hdr[p - 1]
    for _ in range(groups):
        sid, cnt = hdr[p], hdr[p + 1]; p += 2
        for _ in range(cnt):
            if sid == 2 and hdr[p] in (1, 2):
                struct.pack_into('>H', hdr, p + 2, len([L for L in sec2['levels'] if L['level'] == hdr[p]][0]['dirs']))
            p += 4
    # section 2's box rows are replaced; a group after it, such as section 4's, keeps its rows
    new = bytes(hdr[0x2ac:0x2ae]); p = 0x2ae; seen = False
    for _ in range(struct.unpack_from('>H', hdr, 0x2ac)[0]):
        sid, n = hdr[p], hdr[p + 1]
        if sid == 2:
            new += bytes([2, len(boxes)]); seen = True
            for level in sorted(boxes, reverse=True): new += struct.pack('>BB4h', level, 0, *boxes[level])
        else:
            new += bytes(hdr[p:p + 2 + 10 * n])
        p += 2 + 10 * n
    assert seen, 'the header has no box group for section 2'
    assert 0x2ac + len(new) <= 0x3ac, 'box table runs into the constant at 0x3ac'
    end = max(p, 0x2ac + 0x30, 0x2ac + len(new))
    hdr[0x2ac:end] = new + bytes([FMT.table_fill]) * (end - 0x2ac - len(new))
    t['header'] = bytes(hdr)
    out = clarion_tile.write_tile(t, clarion_tile.default_order(t)); open(dest, 'wb').write(out)
    print(f'wrote {dest} {len(out)} bytes; ways used {len(ways)}')
    for r in report: print('  ' + r)
    if signs_path:
        with open(signs_path, 'w') as f:
            json.dump(dict(cell=cell, country=COUNTRY, parcels=signposts), f, ensure_ascii=False, indent=1)
        n = sum(len(g['entries']) for P in signposts for s in P['subs'] for g in s.get('groups', ()))
        nl = sum(len(s.get('lanes', ())) for P in signposts for s in P['subs'])
        print(f'  signposts {signs_path}: {n} signs, {STATE.road_signs} ordinary roads signed, and {nl} lane entries in {sum(len(P["subs"]) for P in signposts)} sub-records, '
              f'{len(signposts)} parcels; dropped {dict(STATE.signpost_dropped + STATE.find_dropped + STATE.lane_dropped) or "none"}; '
              f'now run sec4_write.py --signposts {signs_path}')
    if index_path:
        side = dict(cell=cell, level=1, records=index)
        bad = shape_index.verify(side, out)   # read back off the written tile, not the encoder
        with open(index_path, 'w') as f: json.dump(side, f, ensure_ascii=False, indent=1)
        print(f'  shape index {index_path}: {len(index)} records, '
              f'{sum(len(R["shapes"]) for R in index)} shapes, checked against the tile: '
              + ('ok' if not bad else f'{len(bad)} PROBLEMS'))
        for b in bad[:20]: print('    ' + b)
        if bad: sys.exit(1)


def dropped_at(level, y, x, row, col):
    """DROP_NAMES for one parcel: gone(x, y) or None."""
    if DROP_NAMES is None:
        return None
    return DROP_NAMES(level, *parcel_geo(level, y, x, row, col))


def merge_names(plain, section, gone=None):
    """A background record with its names section replaced by the road pass's. Road labels of
    an earlier pass are dropped, so a second run leaves no dead ones behind. Sea, lake and
    place labels are kept: they go after the new road labels, whose offsets stay as they are;
    gone(x, y) (dropped_at) leaves out those placed where it holds."""
    r = clarion_bg.parse_record(plain)
    old = r['sections'].get('names')
    if old:
        sub_off = struct.unpack_from('>H', old, 8)[0]
        was = labels_unpadded(old[24:4 * sub_off] if sub_off != 0xffff else old[24:])
        kept, nkept = other_labels(was, gone)
        n = count_labels(was) - other_labels(was)[1]
        if n: STATE.stale_replaced += n
        if gone: STATE.names_dropped += other_labels(was)[1] - nkept
        if nkept: section = append_labels(section, kept, nkept)
    r['sections']['names'] = section
    return clarion_bg.build_record(r)


def append_labels(section, labels, n):
    """A names section with n more label entries after its own, ahead of the sub-table."""
    count, sub_off = struct.unpack_from('>H', section, 2)[0], struct.unpack_from('>H', section, 8)[0]
    has_sub = sub_off != 0xffff
    body = labels_unpadded(section[24:4 * sub_off] if has_sub else section[24:]) + labels
    body += bytes(-len(body) % 4)
    hdr = bytearray(section[:24])
    struct.pack_into('>H', hdr, 2, count + n)
    if has_sub: struct.pack_into('>H', hdr, 8, (24 + len(body)) // 4)
    return bytes(hdr) + body + (section[4 * sub_off:] if has_sub else b'')


def factory_labels(sec1):
    """{(level, y, x, row, col): (label bytes, count)} from every background record's names section, for
    --keep-names; and how many sections had a form this does not read. The factory's road labels
    are left out: their roads are gone, and a rebuilt parcel gets its own; so are those
    DROP_NAMES leaves out."""
    out, odd = {}, 0
    for L in sec1['levels']:
        for D in L['dirs']:
            x = (D['x'] + FMT.x_base) & 0xffff
            for row, s in D['slots'].items():
                for r in s['recs']:
                    if r['k'] % 2 == 0: continue
                    p = FMT.inflate(r['raw']); w = struct.unpack_from('>22H', p)
                    if w[11] == 0xffff: continue
                    sec = p[4 * w[11]:4 * (w[11] + w[12])]; h = struct.unpack_from('>12H', sec)
                    lab = labels_unpadded(sec[24:4 * h[4]] if h[4] != 0xffff else sec[24:])
                    n = count_labels(lab)
                    if h[0] == 0xffff and not lab: n = 0
                    elif h[0] != 6 or n != h[1]: odd += 1; continue
                    col = (r['k'] - 1) // 2
                    out[(L['level'], D['y'], x, row, col)] = other_labels(lab, dropped_at(L['level'], D['y'], x, row, col))
    return out, odd


def factory_countries(sec1):
    """{(level, y, x, row, col): [ISO codes]}: the countries each background record of the
    source tile names, words 20 and 21 and any that follow them (sections_start)."""
    out = {}
    for L in sec1['levels']:
        for D in L['dirs']:
            x = (D['x'] + FMT.x_base) & 0xffff
            for row, s in D['slots'].items():
                for r in s['recs']:
                    if r['k'] % 2 == 0: continue
                    p = FMT.inflate(r['raw'])
                    if len(p) < 44: continue
                    w = struct.unpack_from('>22H', p)
                    first = sections_start(p)
                    codes = [c for c in w[20:22] + struct.unpack_from('>%dH' % (2 * ((first or 11) - 11)), p, 44) if c]
                    if codes: out[(L['level'], D['y'], x, row, (r['k'] - 1) // 2)] = codes
    return out


def factory_areas(sec1, country=None):
    """{(level, y, x, row, col): (a, b, c)}: the area codes most of a parcel's names items
    carry for our country, or the one named. An item is a length-prefixed run of words, nine for one area."""
    country = country or COUNTRY
    out = {}
    for L in sec1['levels']:
        for D in L['dirs']:
            x = (D['x'] + FMT.x_base) & 0xffff
            for row, s in D['slots'].items():
                for r in s['recs']:
                    if r['k'] % 2 == 0: continue
                    p = FMT.inflate(r['raw']); w = struct.unpack_from('>22H', p)
                    if w[11] == 0xffff: continue
                    sec = p[4 * w[11]:4 * (w[11] + w[12])]; h = struct.unpack_from('>12H', sec)
                    if h[4] == 0xffff: continue
                    sub = sec[4 * h[4]:]; o = 16; seen = collections.Counter()
                    for _ in range(struct.unpack_from('>H', sub, 2)[0]):
                        if o + 18 > len(sub): break
                        it = struct.unpack_from('>9H', sub, o)
                        if it[1] < 9: break
                        if it[3:6] == (6, 0x0bc0, country): seen[it[6:9]] += 1
                        o += 2 * it[1]
                    if seen: out[(L['level'], D['y'], x, row, (r['k'] - 1) // 2)] = seen.most_common(1)[0][0]
    return out


def area_grid(base):
    return {(lv, y * (32 // DIRM[lv]) + row, x * (32 // DIRM[lv]) + col): a for (lv, y, x, row, col), a in base.items()}

def area_of(level, pc, reach=8, country=None):
    """A parcel's area codes: its own, else those of most parcels on the nearest ring within
    reach that has any, else zeros, which the factory writes too. country: a neighbour's
    codes, for its roads in this cell."""
    per = 32 // DIRM[level]   # parcels to a mesh
    if STATE.area_grid is None:
        assert AREA_BASE is not None
        STATE.area_grid = area_grid(AREA_BASE)
    grid = STATE.area_grid
    if country not in (None, COUNTRY):
        if country not in STATE.area_grids: STATE.area_grids[country] = area_grid(AREA_OTHER.get(country, {}))
        grid = STATE.area_grids[country]
    y, x, row, col = pc
    R, C = y * per + row, x * per + col
    for d in range(reach + 1):
        ring = collections.Counter(grid[(level, R + dr, C + dc)]
                                   for dr in range(-d, d + 1) for dc in range(-d, d + 1)
                                   if max(abs(dr), abs(dc)) == d and (level, R + dr, C + dc) in grid)
        if ring: return ring.most_common(1)[0][0]
    return (0, 0, 0)


def sections_start(plain):
    """The unit a record's first section starts at: 11, or past the rising ISO codes a border
    record lists after w20 and w21, zero-padded to a unit. None if those units hold anything else."""
    w = struct.unpack_from('>22H', plain)
    offs = [w[i] for i in (7, 9, 11, 13, 15, 17) if w[i] != 0xffff]
    first = min(offs) if offs else 11
    if first <= 11: return 11
    extra = list(struct.unpack_from('>%dH' % (2 * (first - 11)), plain, 44))
    if extra[-1] == 0: extra.pop()
    codes = [w[20], w[21]] + extra
    if 0 < codes[0] and all(a < b for a, b in zip(codes, codes[1:])) and codes[-1] < 1000:
        return first
    return None


def section_spans(plain):
    """(offset, units, header word) of a background record's sections, in order. A names
    section whose header points at a table just past its stated length spans that table too:
    16 factory records of B58R050R keep an item table there (names header words 6 and 7)."""
    w = struct.unpack_from('>22H', plain)
    secs = sorted([w[i], w[i + 1], i] for i in (7, 9, 11, 13, 15, 17) if w[i] != 0xffff)
    for k, sec in enumerate(secs):
        if sec[2] != 11 or k + 1 == len(secs): continue
        end, nxt = sec[0] + sec[1], secs[k + 1][0]
        h = struct.unpack_from('>12H', plain, 4 * sec[0]) if sec[1] >= 6 else ()
        if nxt > end and any(sec[0] + h[j] == end for j in (2, 4, 6, 8, 10) if j < len(h) and h[j] != 0xffff):
            sec[1] = nxt - sec[0]
    return [tuple(sec) for sec in secs]


def sections_back_to_back(plain):
    """Whether a background record's sections follow each other with no block between."""
    p = sections_start(plain)
    if p is None: return False
    for off, ln, i in section_spans(plain):
        if off != p: return False
        p += ln
    return True


def replace_names(plain, section):
    """A background record with its names section swapped for section and every other section
    kept byte for byte, in its place. The new section already starts with the record's own
    place, water and POI names (--keep-names)."""
    w = list(struct.unpack_from('>22H', plain))
    secs = section_spans(plain)
    start = sections_start(plain)
    assert start is not None, 'units 11 to %s hold no country list: %s' % (secs[0][0], w[7:22])
    p = start
    for off, ln, i in secs:
        assert off == p, 'sections are not back to back: %s' % w[7:19]
        p += ln
    assert 4 * p == len(plain), 'record does not end with its last section'
    if w[11] == 0xffff:
        secs.append((p, 0, 11))
    out = plain[44:4 * start]; p = start
    for off, ln, i in secs:
        blk = section if i == 11 else plain[4 * off:4 * (off + ln)]
        assert len(blk) % 4 == 0
        w[i], w[i + 1] = p, len(blk) // 4
        out += blk; p += len(blk) // 4
    return struct.pack('>22H', *w) + out


def unnamed(plain, level):
    """A road-shape record with every shape's name word (word 4) set to none."""
    out = bytearray(plain)
    for S in fa_encode.parse_record(bytes(plain), level)[2]:
        struct.pack_into('>H', out, 2 * (S['at'] + 4), 0xffff)
    return bytes(out)

def blank_background(level, y, x, row, col, bydir):
    """A background record for a parcel the source tile has none for (all land, nothing on
    it): the header of a factory record of our country, sections cleared, this parcel's code.
    The header's other words are one value per level on every QY7 record. None where the
    tile has no record of ours to copy."""
    if level not in STATE.blank_header:
        STATE.blank_header[level] = None
        for D in bydir.values():
            for s in D['slots'].values():
                for r in s['recs']:
                    if r['k'] % 2 == 0 or STATE.blank_header[level]: continue
                    pl = FMT.inflate(r['raw'])
                    if len(pl) < 44: continue
                    w = list(struct.unpack_from('>22H', pl))
                    if (w[20] == COUNTRY or PARCEL_COUNTRIES is not None) and w[21] == 0:      # joined roads: any one country's
                        for i in (7, 9, 11, 13, 15, 17): w[i], w[i + 1] = 0xffff, 0
                        STATE.blank_header[level] = w
    w = STATE.blank_header[level]
    if w is None: return None
    per = 32 // DIRM[level]
    w = list(w); w[0], w[1] = clarion_bg.parcel_code(level, y * per + row, x * per + col)
    return struct.pack('>22H', *w)

def place_shapes(recs, bydir, level=1):
    """Road-shape records into the even pairs of the background directories, names merged in.
    A parcel with no background record gets a blank one, so its roads are not lost."""
    placed = 0
    for (y, x, row, col), (plain, comp, fplain, fcomp, section) in recs.items():
        D = bydir.get((y, x))
        if D is None or row not in D['slots']: STATE.lost += 1; continue
        s = D['slots'][row]
        if not any(r['k'] == 2 * col + 1 for r in s['recs']):
            blank = blank_background(level, y, x, row, col, bydir)
            if blank is None: STATE.lost += 1; continue
            if PARCEL_COUNTRIES is not None:     # the countries its road record lists, not the copied header's
                blank = blank[:40] + fplain[40:44]
            raw = FMT.deflate(blank)
            s['recs'] = sorted(s['recs'] + [dict(k=2 * col + 1, raw=raw, words=len(blank) // 2)], key=lambda r: r['k'])
            body2 = bytearray(s['body']); struct.pack_into('>II', body2, 8 * (2 * col + 1), len(raw) // 2, len(blank) // 2); s['body'] = bytes(body2)
            STATE.blank += 1
        s['recs'] = [r for r in s['recs'] if r['k'] != 2 * col]
        bi = [i for i, r in enumerate(s['recs']) if r['k'] == 2 * col + 1][0]
        if section is None:   # shapes only, background record untouched
            s['recs'].insert(bi, dict(k=2 * col, raw=fcomp, words=len(fplain) // 2))
            body2 = bytearray(s['body']); struct.pack_into('>II', body2, 8 * (2 * col), len(fcomp) // 2, len(fplain) // 2); s['body'] = bytes(body2); placed += 1
            continue
        bgrec = s['recs'][bi]
        old = FMT.inflate(bgrec['raw'])
        if KEEP_BASE is not None and not sections_back_to_back(old):
            # a block no header word points at: keep the record whole, and the shapes unnamed
            STATE.untouched += 1
            fplain = unnamed(fplain, level); fcomp = FMT.deflate(fplain)
            s['recs'].insert(bi, dict(k=2 * col, raw=fcomp, words=len(fplain) // 2))
            body2 = bytearray(s['body']); struct.pack_into('>II', body2, 8 * (2 * col), len(fcomp) // 2, len(fplain) // 2); s['body'] = bytes(body2); placed += 1
            continue
        newpl = replace_names(old, section) if KEEP_BASE is not None else merge_names(old, section, dropped_at(level, y, x, row, col))
        newc = FMT.deflate(newpl)
        bgrec['raw'] = newc; bgrec['words'] = len(newpl) // 2
        s['recs'].insert(bi, dict(k=2 * col, raw=fcomp, words=len(fplain) // 2))
        body2 = bytearray(s['body']); struct.pack_into('>II', body2, 8 * (2 * col), len(fcomp) // 2, len(fplain) // 2)
        struct.pack_into('>II', body2, 8 * (2 * col + 1), len(newc) // 2, len(newpl) // 2); s['body'] = bytes(body2); placed += 1
    return placed

if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    main()
